"""Bounded, read-only HOYA snapshots. No login, logout, printing or file output.

Historical pagination is checked against a 20-row reference before traversing.
`coverage.complete` concerns returned rows in the fixed query, not KPI semantics
or uniqueness of state-transition events. Raw rows and summaries stay separate.
"""

import datetime as dt
import hashlib
import http.client
import json
from zoneinfo import ZoneInfo

from hoya_colab_core import ClienteHOYA, FalhaAPI


LIVE_FIELDS = {
    "agents": ("Agent", [
        "agentDescription", "agentName", "campaignName", "currentState",
        "userName", "mediaType", "queueName",
        "waitingTime", "wrappingTime", "talkTimeLive", "talkTimeNonLive",
        "durationState", "loginTime", "freeReasonDescription", "unavailableReason",
    ]),
    "users": ("User", [
        "userName", "displayName", "userState", "endpointsStatus",
        "numberOfVoiceSessions", "numberOfChatSessions", "numberOfEmailSessions",
        "LogonTime", "LogOfTime", "LoginDuration",
    ]),
    "queues": ("inboundqueue", [
        "campaignName", "queueName", "mediaType", "waiting", "inProgress",
        "answered", "completed", "abandoned", "sla", "longSla", "talkTime",
        "queueTime",
    ]),
}

# The additional fields are listed as HistoryAllowed=1 and systemUseOnly=0 in
# KPIs Hoya.xlsx. UI-hidden fields are retained as explicit API probes; their
# presence/non-nullness is still checked after receiving each query.
SESSION_FIELDS = [
    "sessionUuid", "sessionId", "timestamp", "tenantName", "agentUuid",
    "campaignName", "queueName", "team", "userName", "agentName",
    "telephoneNumber", "mediaType", "agentOutcomeDescription",
    "generalOutcomeName", "agentOutcomeName", "ciTimestamp", "acTimestamp",
    "cdTimestamp", "tcTimestamp", "totalTalkTime", "totalQueueTime",
    "totalWrapTime", "chatAgentFirstResponseTime", "secondAgentName",
    "AgentTalkFlag", "agentConnectedTime", "talkTime", "queueTime",
    "queuedTime", "handleTimeForm",
]
STATE_FIELDS = [
    "name", "timestamp", "agentUuid", "userName", "agentDescription",
    "campaignName", "queueName", "currentState", "oldState", "durationState",
    "breakStartTime", "breakEndTime", "breakDuration", "unavailableReason",
    "freeReasonDescription", "freeReasonState", "currFreeReasonDescription",
    "sessionId", "loginTime", "logoffTime",
]


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).digest()


def _total(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value >= 0 and value == int(value):
        return int(value)
    return None


def _decode(document, http):
    if not isinstance(document, dict):
        raise FalhaAPI("Resposta de relatório não é objeto JSON", http)
    if document.get("success") is False or document.get("error") or document.get("errors"):
        raise FalhaAPI("Resposta de relatório contém erro de aplicação", http)
    status = document.get("status")
    if isinstance(status, str) and status.casefold() not in ("ok", "success", "successful"):
        raise FalhaAPI("Status de aplicação do relatório não confirmado", http)
    rows = document.get("items")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise FalhaAPI("Resposta sem lista válida de items", http)
    summary = document.get("totalSummary")
    if summary is None:
        summary = []
    elif isinstance(summary, dict):
        summary = [summary] if summary else []
    elif not isinstance(summary, list) or any(not isinstance(row, dict) for row in summary):
        raise FalhaAPI("Formato de totalSummary não confirmado", http)
    return {"items": rows, "summary": summary,
            "total": _total(document.get("total")), "http": http}


class _Stop(Exception):
    def __init__(self, code):
        self.code = code


class _Reader:
    def __init__(self, client, subset, kind, fields, start=None, end=None,
                 filters=None, request_cap=200, progress=None):
        self.client = client
        self.subset = subset
        self.kind = kind
        self.fields = list(dict.fromkeys(fields))
        self.start = start
        self.end = end
        self.filters = filters
        self.request_cap = request_cap
        self.requests = 0
        self.total = None
        self.total_seen = False
        self.summary = []
        self.summary_seen = False
        self.summary_stable = True
        self.diagnostics = []
        self.last_http = None
        self.last_payload = None
        self.progress = progress

    def add(self, code, **metadata):
        # Only caller-controlled labels, HTTP codes, booleans and counts.
        self.diagnostics.append({"code": code, **metadata})

    def fetch(self, page=1, offset=0, limit=100):
        if not self.client.autenticado:
            raise _Stop("authentication_required_or_expired")
        if self.requests >= self.request_cap:
            raise _Stop("request_cap_reached")
        if page > 1 and offset != 0:
            raise ValueError("Não avançar page e offset simultaneamente.")
        params = {
            "type": self.kind, "fields": json.dumps(self.fields, ensure_ascii=False),
            "page": page, "offset": offset, "limit": limit,
        }
        if self.subset == "history":
            params.update(start=self.start, end=self.end)
        if self.filters:
            params["filter"] = json.dumps(self.filters, ensure_ascii=False)
        self.requests += 1
        if self.progress is not None:
            try:
                self.progress("Consultando " + self.subset + "/" + self.kind
                              + ": requisição " + str(self.requests) + ".")
            except Exception:
                # A display callback must not alter query/coverage semantics.
                pass
        try:
            info, document = self.client.requisitar(
                self.client.prefixo + "/repserver/hoya/" + self.subset,
                parametros=params,
            )
            self.last_http = info.get("http")
            payload = _decode(document, self.last_http)
        except FalhaAPI as error:
            self.last_http = error.http if error.http is not None else self.last_http
            self.add("api_request_failed", http=self.last_http)
            raise _Stop("api_request_failed") from None
        except (OSError, http.client.HTTPException, ValueError, TypeError):
            # No exception string or response body is included in diagnostics.
            self.add("transport_or_decode_failed", http=self.last_http)
            raise _Stop("transport_or_decode_failed") from None
        self.last_payload = payload
        if not self.total_seen:
            self.total = payload["total"]
            self.total_seen = True
        elif payload["total"] != self.total:
            self.add("reported_total_changed", initial_total=self.total,
                     subsequent_total=payload["total"])
            raise _Stop("reported_total_changed")
        if not self.summary_seen:
            self.summary = payload["summary"]
            self.summary_seen = True
        elif payload["summary"] != self.summary:
            if self.summary_stable:
                self.add("summary_changed_not_combined")
            self.summary_stable = False
        if len(payload["items"]) > limit:
            self.add("requested_limit_not_respected", requested=limit,
                     received=len(payload["items"]))
            raise _Stop("requested_limit_not_respected")
        return payload


def _field_presence(rows, fields):
    return {field: {"present": sum(field in row for row in rows),
                    "non_null": sum(row.get(field) is not None for row in rows)}
            for field in fields}


def _finish(reader, rows, complete, reason, strategy=None, pagination=False,
            terminal=False, row_cap=None, page_size=None):
    rows = list(rows)
    identity = "not_verified"
    record_identity = {"status": identity, "deduplicated": False,
                       "semantic_identity_verified": False}
    if reader.kind.casefold() == "sessionsummary":
        seen = {}
        occurrences = {}
        duplicates = 0
        conflicts = 0
        missing = 0
        for row in rows:
            key = row.get("sessionUuid")
            if key is None:
                key = row.get("sessionUUID")
            if not isinstance(key, (str, int)) or isinstance(key, bool) or key == "":
                missing += 1
                continue
            encoded = _digest(row)
            typed_key = (type(key).__name__, key)
            occurrences[typed_key] = occurrences.get(typed_key, 0) + 1
            previous = seen.get(typed_key)
            if previous is not None:
                if previous == encoded:
                    duplicates += 1
                else:
                    conflicts += 1
            else:
                seen[typed_key] = encoded
        if duplicates or conflicts:
            reader.add("session_uuid_repeated_rows_preserved",
                       identical_repetitions=duplicates, conflicting_rows=conflicts)
            # A UUID can span multiple legitimate session/agent segments. Row
            # coverage and business identity are separate questions: never
            # discard segments or invalidate a verified traversal for this.
        if missing:
            reader.add("session_uuid_missing", rows=missing)
        identity = ("repeated_session_uuid_observed" if duplicates or conflicts else
                    "unique_session_uuid_observed" if rows and not missing else
                    "not_verified")
        record_identity = {
            "status": identity, "field": "sessionUuid", "deduplicated": False,
            "semantic_identity_verified": False, "rows_with_uuid": len(rows) - missing,
            "distinct_uuids": len(seen),
            "repeated_uuid_groups": sum(count > 1 for count in occurrences.values()),
            "same_uuid_identical_payload_rows": duplicates,
            "same_uuid_different_payload_rows": conflicts, "rows_without_uuid": missing,
        }
    elif reader.kind.casefold() == "agenttimescale":
        reader.add("event_uniqueness_not_verified_rows_preserved")
        identity = "event_uniqueness_not_verified"
        record_identity["status"] = identity
    return {
        "items": rows,
        "coverage": {
            "complete": bool(complete), "capture_complete": bool(complete),
            "received": len(rows), "total": reader.total,
            "reason": reason, "subset": reader.subset, "type": reader.kind,
            "pagination_strategy": strategy, "pagination_validated": bool(pagination),
            "terminal_page_verified": bool(terminal), "requests": reader.requests,
            "http": reader.last_http, "row_cap": row_cap, "page_size": page_size,
            "request_cap": reader.request_cap, "summary_stable": reader.summary_stable,
            "row_identity": identity, "recordIdentity": record_identity,
            "fields": _field_presence(rows, reader.fields),
        },
        "summary": reader.summary,
        "diagnostics": reader.diagnostics,
    }


def refresh_identity_metadata(result):
    """Recompute identity metadata of an existing result WITHOUT any request.

    A legacy result whose only failure was UUID repetition can regain verified
    row coverage only when total/received, pagination and terminal evidence are
    already present and no other diagnostic reports a collection problem.
    Raw records are preserved. This never infers unique business interactions.
    """
    old = dict(result.get("coverage", {}))
    rows = list(result.get("items", []))
    diagnostics = list(result.get("diagnostics", []))
    identity_codes = {"session_uuid_repeated_rows_preserved", "session_uuid_missing",
                      "event_uniqueness_not_verified_rows_preserved"}
    complete = bool(old.get("capture_complete", old.get("complete", False)))
    reason = old.get("reason", "not_verified")
    legacy_uuid_only = (
        reason == "session_uuid_repetitions_need_review"
        and old.get("pagination_validated") is True
        and old.get("terminal_page_verified") is True
        and old.get("pagination_strategy") in ("offset", "page")
        and _total(old.get("total")) == len(rows) == old.get("received")
        and all(d.get("code") in identity_codes for d in diagnostics)
    )
    if legacy_uuid_only:
        complete, reason = True, "all_reported_rows_received"
    reader = _Reader(None, old.get("subset", "history"), old.get("type", ""),
                     list(old.get("fields", {})), request_cap=old.get("request_cap", 200))
    reader.requests = old.get("requests", 0)
    reader.total = old.get("total")
    reader.last_http = old.get("http")
    reader.summary = result.get("summary", [])
    reader.summary_stable = old.get("summary_stable", True)
    reader.diagnostics = [d for d in diagnostics if d.get("code") not in identity_codes]
    if legacy_uuid_only:
        reader.add("capture_flag_reconciled_from_verified_pagination")
    updated = _finish(
        reader, rows, complete, reason, old.get("pagination_strategy"),
        pagination=old.get("pagination_validated", False),
        terminal=old.get("terminal_page_verified", False),
        row_cap=old.get("row_cap"), page_size=old.get("page_size"),
    )
    updated["coverage"] = {**old, **updated["coverage"]}
    return {**result, **updated}


def collect_live(client: ClienteHOYA, kind, fields, limit=1000, *, progress=None):
    """One bounded live page; a full page is always inconclusive."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError("O limite live deve estar entre 1 e 1000.")
    reader = _Reader(client, "live", kind, fields, request_cap=1, progress=progress)
    request_started_at = dt.datetime.now(dt.timezone.utc).isoformat()
    try:
        payload = reader.fetch(limit=limit)
        rows = payload["items"]
        complete = payload["total"] == len(rows) and len(rows) < limit
        reason = ("single_page_total_consistent" if complete else
                  "full_live_page_requires_pagination" if len(rows) == limit else
                  "live_total_missing_or_inconsistent")
    except _Stop as error:
        rows = (reader.last_payload or {}).get("items", [])[:limit]
        complete, reason = False, error.code
    response_received_at = dt.datetime.now(dt.timezone.utc).isoformat()
    result = _finish(reader, rows, complete, reason, strategy="single_page",
                     row_cap=limit, page_size=limit)
    result["observation"] = {
        "requestStartedAt": request_started_at,
        "responseReceivedAt": response_received_at,
    }
    return result


def _validate_window(start, end):
    begin = dt.datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
    finish = dt.datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
    if not dt.timedelta(0) < finish - begin <= dt.timedelta(days=7):
        raise ValueError("O histórico exige intervalo positivo de até sete dias.")


def _bounded_single_page(reader, row_cap):
    """Independent fallback when cross-limit comparison is inconclusive.

    Same query/fields/window, two requests with the SAME larger limit, stable
    total, all reported rows below the bound, and an empty terminal request.
    The large result is not compared to a differently-sized earlier query.
    """
    rows = []
    stable = False
    terminal = False
    requests_before = reader.requests
    try:
        if reader.total is None or not 0 <= reader.total < row_cap:
            raise _Stop("bounded_single_page_total_not_below_cap")
        rows = reader.fetch(limit=row_cap)["items"]
        if len(rows) != reader.total:
            raise _Stop("bounded_single_page_count_mismatch")
        if len(rows) >= row_cap:
            raise _Stop("bounded_single_page_full_limit")
        repeated = reader.fetch(limit=row_cap)["items"]
        if repeated != rows:
            raise _Stop("bounded_single_page_changed_on_repeat")
        stable = True
        if not rows:
            terminal = True
        else:
            tail = reader.fetch(offset=len(rows), limit=row_cap)["items"]
            if tail:
                # Offset may be ignored; page=2 with the SAME bound is the
                # alternative endpoint position. The two are never advanced
                # together, and no returned tail is combined with the rows.
                tail = reader.fetch(page=2, limit=row_cap)["items"]
            terminal = not tail
            if not terminal:
                raise _Stop("bounded_single_page_terminal_not_empty")
        reader.add("bounded_single_page_stable_and_terminal_verified",
                   received=len(rows), requested_limit=row_cap)
        return rows, True, "all_reported_rows_received_single_page", stable, terminal
    except _Stop as error:
        reader.add("bounded_single_page_fallback_failed", reason=error.code)
        # If the large response arrived with a changed total, fetch() retained
        # it before stopping. Keep that coherent response as partial data.
        if not rows and reader.requests > requests_before and reader.last_payload:
            rows = reader.last_payload["items"][:row_cap]
        return rows, False, error.code, stable, terminal


def collect_history(client: ClienteHOYA, kind, fields, start, end, *,
                    row_cap=5000, max_pages=200, page_size=500, filters=None,
                    progress=None):
    """Collect a fixed historical query after an empirical pagination check.

    max_pages bounds ALL requests, including probes and terminal checks.
    No row is deduplicated. A repeated page stops traversal. Repeated UUIDs
    remain in items and get a separate recordIdentity diagnostic; they do not
    negate verified row coverage. Cross-limit inconsistencies may use a
    same-limit, repeated bounded single-page fallback below row_cap.
    """
    _validate_window(start, end)
    if not isinstance(row_cap, int) or isinstance(row_cap, bool) or not 1 <= row_cap <= 5000:
        raise ValueError("row_cap deve estar entre 1 e 5000.")
    if not isinstance(max_pages, int) or isinstance(max_pages, bool) or not 2 <= max_pages <= 200:
        raise ValueError("max_pages deve estar entre 2 e 200.")
    if not isinstance(page_size, int) or isinstance(page_size, bool) or not 20 <= page_size <= 1000:
        raise ValueError("page_size deve estar entre 20 e 1000.")
    if filters is not None:
        operators = {"eq", "gte", "lte", "ne", "lt", "gt", "like"}
        if not isinstance(filters, list) or any(
            not isinstance(f, dict) or set(f) != {"property", "filterOperator", "value"}
            or f["filterOperator"] not in operators for f in filters
        ):
            raise ValueError("Formato de filtro inválido.")

    reader = _Reader(client, "history", kind, fields, start, end, filters,
                     max_pages, progress=progress)
    rows = []
    reference = []
    strategy = None
    pagination_validated = False
    terminal = False
    complete = False
    reason = "not_started"
    pagination_issue = None
    fallback_attempted = False
    single_page_stability_verified = False
    effective_page_size = page_size
    try:
        reference = reader.fetch(limit=20)["items"]
        rows = reference[:row_cap]
        if reader.total is None:
            raise _Stop("reported_total_unavailable")
        if reader.total < len(reference):
            raise _Stop("reported_total_smaller_than_received")

        # Small closed queries do not need a traversal strategy. A repeated
        # first page and an empty offset at the boundary still verify the end.
        if reader.total <= 20:
            repeated = reader.fetch(limit=20)["items"]
            if repeated != reference:
                raise _Stop("reference_changed")
            if len(reference) != reader.total:
                raise _Stop("first_page_shorter_than_reported_total")
            if len(reference) > row_cap:
                raise _Stop("row_cap_reached")
            if reader.total == 0:
                terminal = True
            else:
                terminal = not reader.fetch(offset=reader.total, limit=10)["items"]
                if not terminal:
                    terminal = not reader.fetch(page=2, limit=20)["items"]
                    if not terminal:
                        raise _Stop("terminal_page_not_empty")
            complete, reason, strategy = True, "all_reported_rows_received", "single_page_verified"
        else:
            if len(reference) != 20:
                raise _Stop("reference_limit_not_confirmed")
            first_half = reader.fetch(limit=10)["items"]
            offset_half = reader.fetch(offset=10, limit=10)["items"]
            repeated = reader.fetch(limit=20)["items"]
            if repeated != reference:
                raise _Stop("reference_changed")
            if first_half != reference[:10]:
                raise _Stop("first_half_does_not_match_reference")
            if first_half + offset_half == reference:
                strategy = "offset"
            else:
                page_half = reader.fetch(page=2, limit=10)["items"]
                repeated = reader.fetch(limit=20)["items"]
                if repeated != reference:
                    raise _Stop("reference_changed")
                if first_half + page_half != reference:
                    raise _Stop("pagination_not_confirmed")
                strategy = "page"
            pagination_validated = True

            # Restart traversal with the selected larger page size, never
            # append probe rows to real pages. The first 20 rows must match.
            rows = []
            page_fingerprints = set()
            page = 1
            while True:
                remaining = row_cap - len(rows)
                if remaining <= 0:
                    raise _Stop("row_cap_reached")
                # Page-based addressing must keep its limit unchanged. An
                # offset traversal may shrink its last request to fit the cap.
                limit = page_size if strategy == "page" else min(page_size, remaining)
                payload = reader.fetch(
                    page=page if strategy == "page" else 1,
                    offset=len(rows) if strategy == "offset" else 0,
                    limit=limit,
                )
                batch = payload["items"]
                if page == 1 and batch[:20] != reference:
                    rows = batch[:row_cap]
                    raise _Stop("collection_prefix_changed")
                if not batch:
                    terminal = True
                    if len(rows) != reader.total:
                        raise _Stop("empty_page_before_reported_total")
                    break
                fingerprint = _digest(batch)
                if fingerprint in page_fingerprints:
                    reader.add("repeated_page_not_appended", page_number=page)
                    raise _Stop("repeated_page")
                page_fingerprints.add(fingerprint)
                keep = min(remaining, len(batch))
                rows.extend(batch[:keep])
                if keep < len(batch):
                    raise _Stop("row_cap_reached")
                if len(rows) > reader.total:
                    raise _Stop("received_more_than_reported_total")
                if len(rows) == reader.total:
                    # Confirm the terminal position instead of trusting that
                    # `total` is the global result size (some live replies
                    # appear to report the current page length).
                    if strategy == "offset":
                        tail = reader.fetch(offset=len(rows), limit=10)["items"]
                    else:
                        tail = reader.fetch(page=page + 1, limit=page_size)["items"]
                    if tail:
                        raise _Stop("terminal_page_not_empty")
                    terminal = True
                    break
                if len(batch) < limit:
                    raise _Stop("short_page_before_reported_total")
                page += 1
            # Recheck the original prefix after traversing the entire window.
            if reader.fetch(limit=20)["items"] != reference:
                raise _Stop("reference_changed_after_collection")
            complete, reason = True, "all_reported_rows_received"
    except _Stop as error:
        reason = error.code
        reader.add(reason)
        if not rows and reference:
            rows = reference[:row_cap]
        eligible = {
            "first_half_does_not_match_reference", "pagination_not_confirmed",
            "collection_prefix_changed",
        }
        if (reason in eligible and reader.total is not None and reader.total < row_cap
                and reader.client.autenticado):
            pagination_issue = reason
            fallback_attempted = True
            reader.add("pagination_inconclusive_try_bounded_single_page", reason=reason)
            fallback_rows, complete, reason, single_page_stability_verified, terminal = (
                _bounded_single_page(reader, row_cap)
            )
            if fallback_rows or complete:
                rows = fallback_rows
            strategy = "bounded_single_page"
            pagination_validated = False
            effective_page_size = row_cap
    result = _finish(reader, rows, complete, reason, strategy,
                     pagination=pagination_validated, terminal=terminal,
                     row_cap=row_cap, page_size=effective_page_size)
    result["coverage"].update({
        "pagination_issue": pagination_issue,
        "bounded_single_page_fallback_attempted": fallback_attempted,
        "single_page_stability_verified": single_page_stability_verified,
    })
    return result


def collect_snapshot(client: ClienteHOYA, start, end, timezone="America/Sao_Paulo", *,
                     progress=None, page_size=500, row_cap=5000, max_pages=200):
    """Return live/history snapshots; the caller owns authentication/logout."""
    _validate_window(start, end)
    ZoneInfo(timezone)  # Validate the label; do not silently shift API dates.
    captured = dt.datetime.now(dt.timezone.utc).isoformat()
    live = {}
    history = {}
    halted = False

    def skipped(subset, kind, fields):
        reader = _Reader(client, subset, kind, fields)
        reader.add("remaining_queries_skipped_after_access_or_rate_limit")
        return _finish(reader, [], False, "remaining_queries_skipped_after_access_or_rate_limit")

    def must_halt(result):
        return not client.autenticado or result["coverage"]["http"] in (401, 403, 429)

    for name, (kind, fields) in LIVE_FIELDS.items():
        live[name] = (skipped("live", kind, fields) if halted else
                      collect_live(client, kind, fields, progress=progress))
        halted = halted or must_halt(live[name])
    session_kind = "SessionSummary" if client.perfil == "exemplo_python" else "sessionsummary"
    for name, kind, fields in [("sessions", session_kind, SESSION_FIELDS),
                               ("states", "agenttimescale", STATE_FIELDS)]:
        history[name] = (skipped("history", kind, fields) if halted else
                         collect_history(client, kind, fields, start, end,
                                         page_size=page_size, row_cap=row_cap,
                                         max_pages=max_pages, progress=progress))
        halted = halted or must_halt(history[name])
    return {
        "meta": {
            "captured_at_utc": captured,
            "finished_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "start": start, "end": end, "timezone": timezone,
            "timezone_confirmed": False, "profile": client.perfil,
            "is_live_refreshing": False,
            "scope": "Static snapshot; fixed history interval and separate live capture",
        },
        "live": live, "history": history,
    }


def _self_test():
    """Offline pagination tests. No credentials, network, files or personal data."""
    class Fake:
        autenticado = True
        perfil = "manual"
        prefixo = "/softdial"

        def __init__(self, count=63, mode="offset", change_total_at=None,
                     failure_at=None, duplicate_uuid=False, live=False):
            self.rows = [{"sessionUuid": "test-" + str(i), "timestamp": i} for i in range(count)]
            if duplicate_uuid and count > 30:
                self.rows[30]["sessionUuid"] = self.rows[29]["sessionUuid"]
            self.mode = mode
            self.change_total_at = change_total_at
            self.failure_at = failure_at
            self.calls = []
            self.live = live

        def requisitar(self, path, parametros=None):
            p = dict(parametros)
            self.calls.append(p)
            if self.failure_at == len(self.calls):
                raise FalhaAPI("Synthetic failure", 503)
            if self.mode == "page":
                begin = (p["page"] - 1) * p["limit"]
            elif self.mode == "ignored":
                begin = 0
            else:
                begin = p["offset"]
            if self.mode == "repeat_after_first" and p["limit"] == 20 and begin >= 20:
                begin = 0
            total = len(self.rows) + (1 if self.change_total_at == len(self.calls) else 0)
            batch = [dict(row) for row in self.rows[begin:begin + p["limit"]]]
            if self.mode == "limit_derived":
                for row in batch:
                    row["breakDuration"] = p["limit"]
            return {"http": 200}, {
                "status": "OK", "total": total,
                "items": batch,
                "totalSummary": [{"testMetric": {"count": len(self.rows)}}],
            }

    begin, end = "2026-11-27 08:00:00", "2026-11-27 09:00:00"
    for mode in ("offset", "page"):
        fake = Fake(mode=mode)
        out = collect_history(fake, "sessionsummary", ["sessionUuid", "timestamp"],
                              begin, end, page_size=20)
        assert out["coverage"]["complete"] and out["coverage"]["received"] == 63
        assert out["coverage"]["pagination_strategy"] == mode
        assert all(p["page"] == 1 or p["offset"] == 0 for p in fake.calls)
        assert len(out["summary"]) == 1
    for settings, reason in [
        ({"mode": "ignored"}, "bounded_single_page_terminal_not_empty"),
        ({"change_total_at": 3}, "reported_total_changed"),
        ({"failure_at": 6}, "api_request_failed"),
        ({"mode": "repeat_after_first"}, "repeated_page"),
    ]:
        out = collect_history(Fake(**settings), "sessionsummary", ["sessionUuid", "timestamp"],
                              begin, end, page_size=20)
        assert not out["coverage"]["complete"], settings
        assert out["coverage"]["reason"] == reason, (settings, out["coverage"])
    conflict = collect_history(Fake(duplicate_uuid=True), "sessionsummary",
                               ["sessionUuid", "timestamp"], begin, end, page_size=20)
    assert len(conflict["items"]) == 63
    assert conflict["coverage"]["complete"]
    assert conflict["coverage"]["recordIdentity"]["same_uuid_different_payload_rows"] == 1
    fallback = collect_history(Fake(mode="limit_derived"), "agenttimescale",
                               ["timestamp", "breakDuration"], begin, end, page_size=20)
    assert fallback["coverage"]["complete"]
    assert fallback["coverage"]["pagination_strategy"] == "bounded_single_page"
    assert fallback["coverage"]["single_page_stability_verified"]
    assert fallback["coverage"]["pagination_issue"] == "first_half_does_not_match_reference"
    assert len(fallback["items"]) == 63
    unstable_fallback = collect_history(
        Fake(mode="limit_derived", change_total_at=6), "agenttimescale",
        ["timestamp", "breakDuration"], begin, end, page_size=20,
    )
    assert not unstable_fallback["coverage"]["complete"]
    assert unstable_fallback["coverage"]["reason"] == "reported_total_changed"
    assert len(unstable_fallback["items"]) == 63
    capped = collect_history(Fake(), "sessionsummary", ["sessionUuid"], begin, end,
                             row_cap=35, page_size=20)
    assert not capped["coverage"]["complete"] and len(capped["items"]) == 35
    empty = collect_history(Fake(count=0), "sessionsummary", ["sessionUuid"], begin, end)
    assert empty["coverage"]["complete"] and empty["items"] == []
    full_live = collect_live(Fake(count=20), "Agent", ["sessionUuid"], limit=20)
    assert not full_live["coverage"]["complete"]
    small_live = collect_live(Fake(count=7), "Agent", ["sessionUuid"], limit=20)
    assert small_live["coverage"]["complete"]
    states = collect_history(Fake(), "agenttimescale", ["timestamp"], begin, end, page_size=20)
    assert states["coverage"]["complete"]
    assert states["coverage"]["row_identity"] == "event_uniqueness_not_verified"
    return {"offline_tests": "passed"}


if __name__ == "__main__":
    _self_test()
