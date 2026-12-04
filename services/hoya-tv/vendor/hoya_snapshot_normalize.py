"""Normalização conservadora para o HTML offline da HOYA (somente stdlib)."""
import datetime as dt
import json
import math
import re
from collections import Counter, defaultdict
from zoneinfo import ZoneInfo

from hoya_pause_normalize import normalize_pauses, _timestamp
from hoya_pause_detail import normalize_pause_history


def texto(value, fallback=""):
    if value is None or isinstance(value, (dict, list)):
        return fallback
    result = str(value).strip()
    return result if result else fallback


def numero(value):
    if isinstance(value, bool) or value is None or isinstance(value, (dict, list)):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) and result >= 0 else None


def data_api(value, timezone="America/Sao_Paulo"):
    if not isinstance(value, str) or len(value.strip()) < 10:
        return None
    try:
        result = dt.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if result.year < 2000:
        return None
    return result if result.tzinfo else result.replace(tzinfo=ZoneInfo(timezone))


def iso_api(value, timezone):
    result = data_api(value, timezone)
    return result.isoformat() if result else None


def duracao(value, numeric_seconds=False):
    # Durações textuais admitem mais de 23 horas.
    if isinstance(value, str):
        match = re.fullmatch(r"\s*(\d+):([0-5]\d):([0-5]\d(?:\.\d+)?)\s*", value)
        if match:
            return int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    return numero(value) if numeric_seconds else None


def mascara_telefone(value):
    original = texto(value)
    if not original:
        return None
    digits = re.sub(r"\D", "", original)
    return "•••• " + digits[-4:] if len(digits) > 4 else "••••"


def canal(value, campaign, whatsapp_campaigns):
    raw = texto(value)
    low = raw.casefold()
    if low in ("voice", "voz", "phone", "telephone"):
        return "Voz"
    if low == "whatsapp":
        return "WhatsApp"
    if low in ("chat", "webchat", "messaging"):
        return "WhatsApp" if campaign in whatsapp_campaigns else "Chat"
    if low in ("email", "e-mail"):
        return "E-mail"
    return raw or "Canal não identificado na origem"


def validar_unidades(items, timezone):
    """Teste de escala em segundos, sem substituir a validação dos KPIs."""
    anchors = matches = 0
    for row in items:
        if texto(row.get("secondAgentName")):
            continue
        start = data_api(row.get("ciTimestamp"), timezone)
        end = data_api(row.get("cdTimestamp"), timezone)
        talk = numero(row.get("totalTalkTime"))
        queue = numero(row.get("totalQueueTime"))
        if not start or not end or talk is None or queue is None:
            continue
        elapsed = (end - start).total_seconds()
        if elapsed < 10 or elapsed > 86400 or talk + queue <= 0:
            continue
        anchors += 1
        if abs(talk + queue - elapsed) <= max(3, elapsed * .02):
            matches += 1
    # A amostra precisa conter evidência não nula; zeros não validam uma unidade.
    validated = anchors >= 5 and matches / anchors >= .80
    return {
        "validated": validated,
        "anchors": anchors,
        "matches": matches,
        "method": "totalTalkTime + totalQueueTime comparados a cdTimestamp − ciTimestamp; sem segundo agente; tolerância maior de 3 s ou 2%; mínimo 5 âncoras e 80% compatíveis",
    }


def _coverage(block):
    coverage = dict(block.get("coverage") or {})
    coverage.setdefault("complete", False)
    coverage.setdefault("received", len(block.get("items", [])))
    coverage.setdefault("total", None)
    return coverage


_LOGIN_TIMING_TOLERANCE_SECONDS = 30


def _timing_date(value, timezone):
    """Parse an actual date-time, preserving offsets and rejecting date-only values."""
    if isinstance(value, str) and value.strip():
        if not re.search(r"(?:[Tt]|\s)\d{1,2}:\d{2}", value.strip()):
            return None, "invalid", False
    return _timestamp(value, ZoneInfo(timezone))


def _timing_observation(block, timezone):
    observation = block.get("observation")
    if not isinstance(observation, dict):
        return None, None, "missing_observation"
    began, _, _ = _timing_date(observation.get("requestStartedAt"), timezone)
    ended, _, _ = _timing_date(observation.get("responseReceivedAt"), timezone)
    if not began or not ended or ended < began:
        return None, None, "invalid_observation"
    return began, ended, "available"


def _timing_observation_metadata(block):
    observation = block.get("observation")
    return dict(observation) if isinstance(observation, dict) else {}


def _exact_user_key(value):
    # Case, punctuation and surrounding characters are not normalized for joins.
    return value if isinstance(value, str) and value.strip() else None


def _user_login_timing(row, observed, timezone):
    began, ended, observation_status = observed
    result = {
        "seconds": None, "loginAt": None, "status": "missing_login_time",
        "source": "User.LoginDuration",
        "observedAt": ended.isoformat() if ended else None,
    }
    login, login_status, _ = _timing_date(row.get("LogonTime"), timezone)
    if not login:
        result["status"] = ("missing_login_time" if login_status in ("missing", "sentinel")
                            else "invalid_login_time")
        return result
    if observation_status != "available":
        result["status"] = observation_status
        return result
    if login > ended:
        result["status"] = "future_login_time"
        return result
    logoff, logoff_status, _ = _timing_date(row.get("LogOfTime"), timezone)
    if logoff_status not in ("ok", "missing", "sentinel"):
        result["status"] = "invalid_logoff_time"
        return result
    if logoff and logoff > ended:
        result["status"] = "future_logoff_time"
        return result
    if logoff and logoff >= login:
        # LoginDuration can describe a completed connection; not a current login.
        result["status"] = "closed_session"
        return result
    seconds = numero(row.get("LoginDuration"))
    if seconds is None:
        result["status"] = ("missing_duration" if row.get("LoginDuration") is None
                            else "invalid_duration")
        return result
    lower = max(0.0, (began - login).total_seconds())
    upper = (ended - login).total_seconds()
    tolerance = _LOGIN_TIMING_TOLERANCE_SECONDS
    if seconds < max(0.0, lower - tolerance) or seconds > upper + tolerance:
        result["status"] = "inconsistent_duration"
        return result
    result.update(seconds=seconds, loginAt=login.isoformat(), status="available")
    return result


def _live_user_timings(block, timezone):
    observed = _timing_observation(block, timezone)
    groups = defaultdict(list)
    missing_keys = 0
    for row in block.get("items", []):
        key = _exact_user_key(row.get("userName"))
        if key is None:
            missing_keys += 1
        else:
            groups[key].append(row)
    timings = {}
    conflicts = duplicates = 0
    fields = ("LogonTime", "LogOfTime", "LoginDuration")
    for key, rows in groups.items():
        duplicates += int(len(rows) > 1)
        signature = [(field in rows[0], rows[0].get(field)) for field in fields]
        if any([(field in row, row.get(field)) for field in fields] != signature
               for row in rows[1:]):
            conflicts += 1
            timings[key] = {
                "seconds": None, "loginAt": None, "status": "duplicate_conflict",
                "source": "User.LoginDuration",
                "observedAt": observed[1].isoformat() if observed[1] else None,
            }
        else:
            timings[key] = _user_login_timing(rows[0], observed, timezone)
    return timings, {
        "source": "User.LoginDuration", "unit": "seconds", "scope": "user",
        "match": "exact_userName", "sourceRows": len(block.get("items", [])),
        "distinctSourceUsers": len(groups), "rowsWithoutUserName": missing_keys,
        "duplicateUserKeys": duplicates, "conflictingUserKeys": conflicts,
        "availableSourceUsers": sum(row["seconds"] is not None for row in timings.values()),
        "statusCountsBySourceUser": dict(Counter(row["status"] for row in timings.values())),
        "observation": _timing_observation_metadata(block),
        "coherenceToleranceSeconds": _LOGIN_TIMING_TOLERANCE_SECONDS,
        "timezoneForNaiveTimestamps": timezone,
        "isShiftStart": False,
    }


def normalize_snapshot(snapshot, start, end, timezone="America/Sao_Paulo", whatsapp_campaigns=None):
    whatsapp_campaigns = set(whatsapp_campaigns or [])
    live = snapshot.get("live", {})
    history = snapshot.get("history", {})
    session_block = history.get("sessions", {})
    state_block = history.get("states", {})
    raw_sessions = session_block.get("items", [])
    user_labels = {
        texto(row.get("userName")): texto(row.get("displayName"))
        for row in live.get("users", {}).get("items", [])
        if texto(row.get("userName")) and texto(row.get("displayName"))
    }
    uuid_groups = defaultdict(list)
    for row in raw_sessions:
        uuid = texto(row.get("sessionUuid"))
        if uuid:
            uuid_groups[(texto(row.get("tenantName")), uuid)].append(row)
    identity = {
        "recordCount": len(raw_sessions),
        "uniqueSessionUuids": len(uuid_groups),
        "uniqueSessionIds": len({texto(row.get("sessionId")) for row in raw_sessions if texto(row.get("sessionId"))}),
        "repeatedUuidGroups": sum(len(group) > 1 for group in uuid_groups.values()),
    }
    units = validar_unidades(raw_sessions, timezone)
    seconds = units["validated"]
    sessions = []
    anomalies = Counter()
    for index, row in enumerate(raw_sessions):
        campaign = texto(row.get("campaignName"), "Não informado")
        talk = duracao(row.get("totalTalkTime"), seconds)
        queue = duracao(row.get("totalQueueTime"), seconds)
        wrap = duracao(row.get("totalWrapTime"), True)  # TIMESTAMPDIFF(SECOND,...)
        started = data_api(row.get("ciTimestamp"), timezone)
        answered = data_api(row.get("acTimestamp"), timezone)
        disconnected = data_api(row.get("cdTimestamp"), timezone)
        ended = data_api(row.get("tcTimestamp"), timezone)
        if answered and ((started and answered < started) or (disconnected and answered > disconnected)):
            answered = None
            anomalies["incoherent_connection_timestamp"] += 1
        for raw_name, value in (("totalTalkTime", talk), ("totalQueueTime", queue), ("totalWrapTime", wrap)):
            if row.get(raw_name) is not None and value is None:
                anomalies["unusable_" + raw_name] += 1
        sessions.append({
            "id": texto(row.get("sessionUuid")) or texto(row.get("sessionId")) or f"registro-{index + 1}",
            "reference": texto(row.get("sessionId")),
            "user": texto(row.get("userName")) or texto(row.get("agentName"), "Não informado"),
            "agent": user_labels.get(texto(row.get("userName"))) or texto(row.get("agentName")) or texto(row.get("userName"), "Não informado"),
            "endpointName": texto(row.get("agentName")),
            "campaign": campaign,
            "queue": texto(row.get("queueName"), "Não informado"),
            "team": texto(row.get("team"), "Não informado"),
            "channel": canal(row.get("mediaType"), campaign, whatsapp_campaigns),
            "phone": mascara_telefone(row.get("telephoneNumber")),
            "result": texto(row.get("agentOutcomeDescription")) or texto(row.get("agentOutcomeName")) or texto(row.get("generalOutcomeName"), "Não informado"),
            "startedAt": started.isoformat() if started else None,
            "recordedAt": iso_api(row.get("timestamp"), timezone),
            "answeredAt": answered.isoformat() if answered else None,
            "endedAt": (ended or disconnected).isoformat() if (ended or disconnected) else None,
            "talkSeconds": talk,
            "queueSeconds": queue,
            "wrapSeconds": wrap,
            "handlingSeconds": talk + wrap if talk is not None and wrap is not None else None,
            "secondAgent": texto(row.get("secondAgentName")) or None,
            "transferConfirmed": None,
            "protocol": None,
            "endedBy": None,
        })

    queues = []
    for row in live.get("queues", {}).get("items", []):
        campaign = texto(row.get("campaignName"), "Não informado")
        sla = row.get("sla") if isinstance(row.get("sla"), dict) else {}
        within = numero(sla.get("callsWithinTargetCount"))
        denominator = numero(sla.get("totalAnsweredCount"))
        sla_pct = 100 * within / denominator if within is not None and denominator and within <= denominator else None
        def current(key):
            obj = row.get(key)
            return numero(obj.get("cur")) if isinstance(obj, dict) else None
        queues.append({
            "campaign": campaign,
            "queue": texto(row.get("queueName"), "Não informado"),
            "channel": canal(row.get("mediaType"), campaign, whatsapp_campaigns),
            "waiting": current("waiting"),
            "inProgress": current("inProgress"),
            # Contagens de answered/completed não são inferidas do atributo sum.
            "answered": None,
            "completed": None,
            "slaPct": sla_pct,
            "slaTargetSeconds": numero(sla.get("targetTime")),
            "slaTargetPct": numero(sla.get("targetPct")),
            "slaWithin": within,
            "slaAnswered": denominator,
        })

    agents = []
    user_timings, login_timing_metadata = _live_user_timings(live.get("users", {}), timezone)
    agent_observed = _timing_observation(live.get("agents", {}), timezone)
    state_observed_at = agent_observed[1].isoformat() if agent_observed[1] else None
    user_observed = _timing_observation(live.get("users", {}), timezone)
    login_observed_at = user_observed[1].isoformat() if user_observed[1] else None
    available_matched_users = set()
    for index, row in enumerate(live.get("agents", {}).get("items", [])):
        campaign = texto(row.get("campaignName"), "Não informado")
        # Only the validated live durationState is used, never cumulative counters.
        state_seconds = numero(row.get("durationState"))
        state_status = ("available" if state_seconds is not None else
                        "missing" if row.get("durationState") is None else "invalid")
        user_key = _exact_user_key(row.get("userName"))
        login_timing = user_timings.get(user_key, {
            "seconds": None, "loginAt": None, "status": "user_not_found",
            "source": None, "observedAt": login_observed_at,
        })
        if login_timing["seconds"] is not None:
            available_matched_users.add(user_key)
        agents.append({
            "id": texto(row.get("agentUuid")) or texto(row.get("agentName")) or f"endpoint-{index + 1}",
            "user": texto(row.get("userName")) or texto(row.get("agentName"), "Não informado"),
            "name": user_labels.get(texto(row.get("userName"))) or texto(row.get("agentDescription")) or texto(row.get("agentName"), "Não informado"),
            "campaign": campaign,
            "queue": texto(row.get("queueName"), "Não informado"),
            "channel": canal(row.get("mediaType"), campaign, whatsapp_campaigns),
            "state": texto(row.get("currentState"), "Não informado"),
            "unavailableReason": texto(row.get("freeReasonDescription")) or None,
            "stateSeconds": state_seconds,
            "stateTimingSource": "Agent.durationState" if "durationState" in row else None,
            "stateTimingStatus": state_status,
            "stateObservedAt": state_observed_at,
            "loggedSeconds": login_timing["seconds"],
            "loginAt": login_timing["loginAt"],
            "loginTimingSource": login_timing["source"],
            "loginTimingStatus": login_timing["status"],
            "loginObservedAt": login_timing["observedAt"],
            "loginScope": "user",
            "phone": mascara_telefone(row.get("telephoneNumber")),
        })

    login_timing_metadata.update({
        "matchedUsersWithAvailableTiming": len(available_matched_users),
        "availableEndpoints": sum(row["loggedSeconds"] is not None for row in agents),
        "totalEndpoints": len(agents),
        "statusCountsByEndpoint": dict(Counter(row["loginTimingStatus"] for row in agents)),
    })
    timing_metadata = {
        "state": {
            "source": "Agent.durationState", "unit": "seconds", "scope": "endpoint",
            "availableEndpoints": sum(row["stateSeconds"] is not None for row in agents),
            "totalEndpoints": len(agents),
            "statusCountsByEndpoint": dict(Counter(row["stateTimingStatus"] for row in agents)),
            "observation": _timing_observation_metadata(live.get("agents", {})),
        },
        "login": login_timing_metadata,
    }

    queues.sort(key=lambda row: (-(row["inProgress"] or 0), -(row["waiting"] or 0), -(row["slaAnswered"] or 0), row["campaign"], row["queue"]))
    state_priority = {"Talking":0, "InWrap":1, "BeingOfferedACall":2, "WaitingForCall":3, "LoggedInAndNotACDAvailable":4, "NotLoggedIn":9}
    agents.sort(key=lambda row: (state_priority.get(row["state"],5), row["name"]))
    pauses = normalize_pauses(state_block.get("items", []), start, end, timezone)
    positive_pauses = [row for row in pauses.get("pauses", []) if row.get("seconds", 0) > 0]
    pause_history = normalize_pause_history(state_block.get("items", []), start, end,
                                           timezone, user_labels=user_labels)
    session_coverage = _coverage(session_block)
    event_coverage = _coverage(state_block)
    notes = [
        "HTML estático: os dados só mudam ao executar novamente o Colab. Filtros e CSV usam os registros já incluídos neste arquivo.",
        "O histórico segue a janela enviada à API; ela pode ser aplicada ao evento de resumo, e não ao início da sessão. A data inicial de uma linha pode anteceder o período.",
        "Fuso assumido para datas sem offset: " + timezone + ". Confirmar com um atendimento conhecido na origem.",
        "Chat só é identificado como WhatsApp quando a mídia ou um mapeamento confirmado da campanha o permite.",
        "A proporção no alvo é calculada pelos contadores SLA da fila. O período de acumulação não foi confirmado; não equivale automaticamente ao SLA do dia.",
        "Tempo de fala é a duração total reportada da sessão, incluindo componentes como espera e transferência; em chat, tempos simultâneos se acumulam.",
        "Média de fala + pós = soma de fala e pós ÷ quantidade de registros. Totais e médias de tempo exigem valores em todos os registros selecionados; não validam a regra oficial de TMA.",
        "No Desempenho do Atendente, pausas completas com duração positiva são recortadas ao período e unidas por usuário quando sobrepostas; não são repartidas por canal.",
        "O Histórico de Pausas mantém uma linha por endpoint, com início no período e horários completos originais. O fim pode ultrapassar a janela; essas durações não devem ser somadas como tempo de pausa da pessoa. Marcas com duração zero ficam no diagnóstico.",
        "O motivo da pausa e o motivo atual são campos distintos. Um motivo ausente não é preenchido com o outro campo nem com o código técnico de indisponibilidade.",
        "Protocolo comercial, transferência confirmada e responsável pela finalização ainda não estão validados.",
        "Os indicadores contam registros da origem, não atendimentos únicos. Um UUID pode aparecer em mais de um registro; as durações não são repartidas entre agentes além do que a fonte informa.",
        "Tempo no estado usa Agent.durationState, em segundos, na leitura dos endpoints. Para NotLoggedIn, o valor mede o tempo nesse estado desconectado.",
        "Tempo logado usa User.LoginDuration da sessão atual, associado pelo userName exato e conferido com LogonTime, LogOfTime e o instante da leitura de usuários. A mesma duração pode se repetir em vários endpoints da pessoa; não somar essas linhas.",
        "Login de usuário e início de jornada de trabalho são conceitos diferentes. Estes campos não confirmam o primeiro login do dia nem o início de uma jornada de seis horas.",
    ]
    capture_start = data_api(snapshot.get("meta", {}).get("captured_at_utc"), timezone)
    if capture_start:
        notes.append("Coleta dos dados atuais iniciada em " + capture_start.astimezone(ZoneInfo(timezone)).strftime("%d/%m/%Y às %H:%M:%S") + "; filas e endpoints foram lidos em sequência, sem atualização contínua.")
    if not seconds:
        notes.append("A escala dos tempos numéricos de fala/fila não passou no teste de coerência; esses valores permanecem indisponíveis.")
    for name, coverage in (("Registros de sessão", session_coverage), ("Eventos de agentes", event_coverage)):
        if not coverage.get("complete"):
            notes.append(name + ": coleta parcial ou paginação não validada; os indicadores mostram somente os registros carregados.")
    for name in ("agents", "users", "queues"):
        if not _coverage(live.get(name, {})).get("complete"):
            notes.append("Captura atual de " + {"agents":"endpoints", "users":"usuários", "queues":"filas"}[name] + ": completude não confirmada.")

    generated = snapshot.get("meta", {}).get("finished_at_utc") or snapshot.get("meta", {}).get("generatedAt") or dt.datetime.now(ZoneInfo(timezone)).isoformat()
    if not isinstance(generated, str):
        generated = generated.isoformat()
    return {
        "meta": {
            "generatedAt": generated,
            "captureStartedAt": snapshot.get("meta", {}).get("captured_at_utc"),
            "periodStart": iso_api(start, timezone),
            "periodEnd": iso_api(end, timezone),
            "timezone": timezone,
            "static": True,
            "sessionCoverage": session_coverage,
            "eventCoverage": event_coverage,
            "liveCoverage": {name:_coverage(live.get(name, {})) for name in ("agents", "users", "queues")},
            "agentTimings": timing_metadata,
            "notes": notes,
            "phoneMasked": True,
            "sessionIdentity": identity,
            "durationUnitCheck": units,
            "pauseDiagnostics": pauses.get("diagnostics", {}),
            "pauseHistoryCoverage": event_coverage,
            "pauseHistoryDiagnostics": pause_history["diagnostics"],
            "pauseHistoryScope": pause_history["scope"],
            "anomalies": dict(anomalies),
        },
        "queues": queues,
        "agents": agents,
        "sessions": sessions,
        "pauses": positive_pauses,
        "pauseHistory": pause_history["rows"],
        "validation": {
            "durationsValidated": seconds,
            "durationValidationScope": "Coerência da escala em segundos; regras operacionais dos KPIs ainda sujeitas a validação.",
            "queueTimeDefinition": "total_reported",
            "slaDayValidated": False,
        },
    }


def render_snapshot_html(template, payload):
    if template.count("__HOYA_DATA_JSON__") != 1:
        raise ValueError("O modelo HTML precisa conter um único marcador de dados.")
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # Evita que qualquer valor da API encerre o elemento script.
    encoded = encoded.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    encoded = encoded.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return template.replace("__HOYA_DATA_JSON__", encoded)
