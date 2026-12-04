"""Private stdio bridge: API credentials/cookies never travel through HTTP to the TV.

One bounded invocation per shared job. Session cookies are restored from the
encrypted server cache; they are not persisted to a file or sent on argv.
"""
from __future__ import annotations

import datetime as dt
import http.cookiejar
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).parent / "vendor"))
from hoya_colab_core import ClienteHOYA, FalhaAPI
from hoya_snapshot_collect import LIVE_FIELDS, SESSION_FIELDS, STATE_FIELDS, collect_live, collect_history
from hoya_snapshot_normalize import normalize_snapshot


def utcnow():
    return dt.datetime.now(dt.timezone.utc).isoformat()


class SessionClient(ClienteHOYA):
    def __init__(self, config, cookies):
        super().__init__(perfil="manual", origem=config["base_url"])
        self.config = config
        self.renewed = False
        self.requests = 0
        self.logins = 0
        for attributes in cookies:
            attributes = dict(attributes)
            attributes["rest"] = attributes.pop("_rest", {})
            self.cookies.set_cookie(http.cookiejar.Cookie(**attributes))
        self.cookies.clear_expired_cookies()
        self.autenticado = bool(list(self.cookies))

    def authenticate(self):
        self.logins += 1
        return self.login(self.config["username"], self.config["password"])

    def requisitar(self, caminho, metodo="GET", parametros=None, corpo=None):
        self.requests += 1
        try:
            return super().requisitar(caminho, metodo, parametros, corpo)
        except FalhaAPI as error:
            if (metodo == "GET" and not self.renewed
                    # This source returns 400 for a cached cookie it cannot decode.
                    # Renew once, without following redirects or retrying a login loop.
                    and (error.http in (400, 401) or not self.autenticado)):
                self.renewed = True
                self.authenticate()
                self.requests += 1
                return super().requisitar(caminho, metodo, parametros, corpo)
            raise


def collect(request):
    config = request["config"]
    previous = request.get("previous", {})
    client = SessionClient(config, request.get("cookies", []))
    started = time.monotonic()
    statuses = {}
    blocks = dict(previous)
    group = request["group"]
    begin, end = request["start"], request["end"]
    sources = list(LIVE_FIELDS.items()) if group == "live" else [
        ("sessions", ("sessionsummary", SESSION_FIELDS)),
        ("states", ("agenttimescale", STATE_FIELDS)),
    ]
    stopped = None
    for name, (kind, fields) in sources:
        attempt = utcnow()
        source_started = time.monotonic()
        try:
            if stopped:
                raise FalhaAPI("Consulta suspensa após falha de acesso ou limite", stopped)
            if not client.autenticado:
                client.authenticate()
            if group == "live":
                block = collect_live(client, kind, fields)
            else:
                block = collect_history(client, kind, fields, begin, end,
                                        page_size=500, row_cap=5000, max_pages=40)
            coverage = block["coverage"]
            if coverage.get("http") != 200 or coverage.get("reason") in (
                    "api_request_failed", "transport_or_decode_failed", "authentication_required_or_expired"):
                raise FalhaAPI("Falha ao consultar a fonte; última leitura preservada", coverage.get("http"))
            # Replace whole bounded results, never append overlapping windows.
            block["observation"] = block.get("observation", {
                "requestStartedAt": attempt, "responseReceivedAt": utcnow()})
            block["query_window"] = [begin, end]
            blocks[name] = block
            statuses[name] = {"ok": True, "last_success_at": utcnow(), "error": None, "http": 200,
                              "period": [begin, end] if group == "history" else None,
                              "coverage": {key: coverage.get(key) for key in ("complete", "received", "total", "reason", "requests")}}
        except FalhaAPI as error:
            statuses[name] = {"ok": False, "error": error.categoria, "http": error.http}
            if error.http in (401, 403, 429):
                stopped = error.http
        statuses[name].update(attempted_at=attempt, latency_ms=round((time.monotonic() - source_started) * 1000))
    peer = request.get("peer", {})
    raw = {"live": blocks if group == "live" else peer,
           "history": blocks if group == "history" else {},
           "meta": {"captured_at_utc": utcnow()}}
    options = {"timezone": "America/Sao_Paulo", "whatsapp_campaigns": config.get("whatsapp_campaigns", [])}
    session_window = blocks.get("sessions", {}).get("query_window", [begin, end]) if group == "history" else [begin, end]
    normalized = normalize_snapshot(raw, *session_window, **options)
    if group == "history":
        # A failure of one source must not move its last valid rows to a new window.
        state_window = blocks.get("states", {}).get("query_window", [begin, end])
        pauses = normalize_snapshot({**raw, "history": {"states": blocks.get("states", {})}}, *state_window, **options)
        for name in ("pauses", "pauseHistory"):
            normalized[name] = pauses[name]
        for name in ("eventCoverage", "pauseDiagnostics", "pauseHistoryCoverage", "pauseHistoryDiagnostics", "pauseHistoryScope"):
            normalized["meta"][name] = pauses["meta"][name]
        normalized["meta"]["pausePeriodStart"] = pauses["meta"]["periodStart"]
        normalized["meta"]["pausePeriodEnd"] = pauses["meta"]["periodEnd"]
    normalized["meta"]["notes"] = [note for note in normalized["meta"].get("notes", [])
                                     if not note.startswith(("HTML estático:", "Coleta dos dados atuais iniciada"))]
    normalized["meta"]["notes"].insert(0, "Coleta contínua: fontes lidas em sequência, com horários independentes. Tempos exibidos são leituras, sem estimativa entre consultas.")
    if normalized["meta"].get("agentTimings", {}).get("login", {}).get("statusCountsBySourceUser", {}).get("inconsistent_duration"):
        normalized["meta"]["notes"].append("Alguns tempos de login não foram exibidos porque a duração retornada não corresponde aos horários da sessão na fonte. A validação foi preservada, sem inventar um contador.")
    normalized["meta"]["static"] = False
    return {"data": normalized, "sources": statuses, "raw": blocks,
            "cookies": [vars(cookie) for cookie in client.cookies],
            "latency_ms": round((time.monotonic() - started) * 1000),
            "requests": client.requests, "logins": client.logins}


def main():
    try:
        result = collect(json.load(sys.stdin))
    except Exception:
        # Do not print exception strings, traceback, request inputs or API bodies.
        result = {"error": "collector_failed"}
    sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
