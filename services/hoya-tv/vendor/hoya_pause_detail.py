"""Detailed pause history: one original interval per endpoint, without merging.

Only explicit breakStartTime values within [start, end) qualify. Durations use
the original endpoints, while secondsInPeriod is a separate intersection.
This module performs no file access or network operations and does not mutate
input records. Diagnostics contain counts and rules, never source identities.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hoya_pause_normalize import (
    _first_text, _numeric_duration, _seconds, _text, _timestamp,
)


_TOLERANCE_SECONDS = 1.0
_IDENTITY_FIELDS = (
    "campaignName", "userName", "name", "breakStartTime", "breakEndTime",
    "freeReasonDescription", "currFreeReasonDescription", "freeReasonState",
    "unavailableReason",
)


def _identity(record: Mapping[str, Any]) -> str:
    # Preserve exact source values (including missing versus null and whitespace).
    # Code fields affect identity only; neither becomes a descriptive reason.
    values = [[key, key in record, record.get(key)] for key in _IDENTITY_FIELDS]
    return json.dumps(
        values, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        default=lambda value: value.isoformat() if isinstance(value, datetime)
        else {"type": type(value).__name__, "value": str(value)},
    )


def _number(value: float | None) -> int | float | None:
    if value is None:
        return None
    return int(value) if value.is_integer() else value


def normalize_pause_history(
    events: Iterable[Mapping[str, Any]],
    start: datetime | str,
    end: datetime | str,
    timezone: str = "America/Sao_Paulo",
    user_labels: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return endpoint detail rows, aggregate diagnostics, and selection scope.

    Dates are emitted with the configured timezone's explicit UTC offset.
    Missing ends are retained as unconfirmed, not labelled as open pauses.
    Invalid/sentinel/reversed ends and zero intervals are excluded. Missing
    reported durations are derived from valid dates. Invalid reported values
    or differences above one second leave both duration outputs unavailable.
    Exact source identities are deduplicated; overlapping endpoints remain.
    """
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError("Fuso horário inválido ou indisponível.") from exc
    window_start, start_status, start_naive = _timestamp(start, zone)
    window_end, end_status, end_naive = _timestamp(end, zone)
    if start_status != "ok" or end_status != "ok":
        raise ValueError("A janela exige início e fim completos, válidos e com ano >= 2000.")
    assert window_start is not None and window_end is not None
    if window_end <= window_start:
        raise ValueError("O fim da janela deve ser posterior ao início.")
    labels = user_labels if isinstance(user_labels, Mapping) else {}
    diagnostics: dict[str, Any] = {
        "timezone": timezone,
        "window_start": window_start.astimezone(zone).isoformat(),
        "window_end": window_end.astimezone(zone).isoformat(),
        "scope": "started_in_period",
        "window_semantics": "start <= breakStartTime < end",
        "count_rule": "Exact distinct source intervals per campaign/user/endpoint; no union.",
        "duration_tolerance_seconds": _TOLERANCE_SECONDS,
        "window_naive_timestamps_localized": int(start_naive) + int(end_naive),
        "event_naive_timestamps_localized": 0,
        "events_received": 0, "non_mapping_events": 0,
        "missing_start_events": 0, "invalid_start_events": 0,
        "sentinel_start_events": 0, "outside_window_events": 0,
        "missing_end_events": 0, "invalid_end_events": 0,
        "sentinel_end_events": 0, "end_before_start_events": 0,
        "zero_duration_events": 0, "duplicate_intervals": 0,
        "reported_duration_missing_rows": 0,
        "reported_duration_non_numeric_rows": 0,
        "reported_duration_negative_rows": 0,
        "duration_numeric_checked_rows": 0,
        "duration_mismatch_rows": 0, "derived_duration_rows": 0,
        "verified_duration_rows": 0, "missing_end_rows": 0,
        "ends_after_period_rows": 0,
        "missing_user_rows": 0, "missing_endpoint_rows": 0,
        "missing_campaign_rows": 0, "missing_queue_rows": 0,
        "missing_reason_rows": 0, "reason_field_omitted_rows": 0,
        "missing_current_reason_rows": 0,
        "current_reason_field_omitted_rows": 0,
    }
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for event in events:
        diagnostics["events_received"] += 1
        if not isinstance(event, Mapping):
            diagnostics["non_mapping_events"] += 1
            continue
        began, began_status, began_naive = _timestamp(event.get("breakStartTime"), zone)
        diagnostics["event_naive_timestamps_localized"] += int(began_naive)
        if began_status != "ok":
            diagnostics[f"{began_status}_start_events"] += 1
            continue
        assert began is not None
        if not window_start <= began < window_end:
            diagnostics["outside_window_events"] += 1
            continue
        ended, ended_status, ended_naive = _timestamp(event.get("breakEndTime"), zone)
        diagnostics["event_naive_timestamps_localized"] += int(ended_naive)
        if ended_status != "ok":
            diagnostics[f"{ended_status}_end_events"] += 1
            if ended_status != "missing":
                continue
        if ended is not None and ended < began:
            diagnostics["end_before_start_events"] += 1
            continue
        if ended == began:
            diagnostics["zero_duration_events"] += 1
            continue
        identity = _identity(event)
        if identity in seen:
            diagnostics["duplicate_intervals"] += 1
            continue
        seen.add(identity)
        reported, reported_status = _numeric_duration(event.get("breakDuration"))
        reported_seconds = _number(reported)
        if reported_status == "missing":
            diagnostics["reported_duration_missing_rows"] += 1
        elif reported_status != "numeric":
            diagnostics["reported_duration_non_numeric_rows"] += 1
        elif reported is not None and reported < 0:
            diagnostics["reported_duration_negative_rows"] += 1
        seconds = seconds_in_period = None
        if ended is None:
            quality = "missing_end"
            diagnostics["missing_end_rows"] += 1
        else:
            elapsed = _seconds(began, ended)
            if ended > window_end:
                diagnostics["ends_after_period_rows"] += 1
            if reported_status == "missing":
                quality = "derived"
                diagnostics["derived_duration_rows"] += 1
                seconds = elapsed
                seconds_in_period = _seconds(began, min(ended, window_end))
            elif reported_status != "numeric" or reported is None or reported < 0:
                quality = "invalid_reported_duration"
            else:
                diagnostics["duration_numeric_checked_rows"] += 1
                if abs(reported - elapsed) > _TOLERANCE_SECONDS:
                    quality = "duration_mismatch"
                    diagnostics["duration_mismatch_rows"] += 1
                else:
                    quality = "verified"
                    diagnostics["verified_duration_rows"] += 1
                    seconds = elapsed
                    seconds_in_period = _seconds(began, min(ended, window_end))
        user = _text(event.get("userName")) or None
        endpoint = _text(event.get("name")) or None
        campaign = _text(event.get("campaignName")) or None
        queue = _text(event.get("queueName")) or None
        reason = _text(event.get("freeReasonDescription")) or None
        current_reason = _text(event.get("currFreeReasonDescription")) or None
        agent = (_text(labels.get(user)) if user else "") or _first_text(
            event, "agentDescription", "agentName", "userName", "name"
        ) or None
        for field, value in (("user", user), ("endpoint", endpoint),
                             ("campaign", campaign), ("queue", queue),
                             ("reason", reason), ("current_reason", current_reason)):
            if value is None:
                diagnostics[f"missing_{field}_rows"] += 1
        if "freeReasonDescription" not in event:
            diagnostics["reason_field_omitted_rows"] += 1
        if "currFreeReasonDescription" not in event:
            diagnostics["current_reason_field_omitted_rows"] += 1
        rows.append({
            "id": "pause-" + hashlib.sha256(identity.encode("utf-8")).hexdigest(),
            "campaign": campaign, "user": user, "agent": agent,
            "endpoint": endpoint, "start": began.astimezone(zone).isoformat(),
            "end": ended.astimezone(zone).isoformat() if ended is not None else None,
            "reason": reason, "currentReason": current_reason,
            "seconds": seconds, "secondsInPeriod": seconds_in_period,
            "reportedSeconds": reported_seconds, "open": False,
            "quality": quality, "channel": None, "queue": queue,
        })
    rows.sort(key=lambda row: (row["start"], row["id"]))
    diagnostics.update({
        "row_count": len(rows),
        "excluded_events": diagnostics["events_received"] - len(rows),
        "users_count": len({row["user"] for row in rows if row["user"] is not None}),
        "endpoints_count": len({row["endpoint"] for row in rows if row["endpoint"] is not None}),
        "campaigns_count": len({row["campaign"] for row in rows if row["campaign"] is not None}),
    })
    return {"rows": rows, "diagnostics": diagnostics, "scope": "started_in_period"}


if __name__ == "__main__":
    # Synthetic, local checks only; no source files or personal data are read.
    base = {"campaignName": "sample", "userName": "user-1", "name": "Voice",
            "breakStartTime": "2026-11-27 12:00:00",
            "breakEndTime": "2026-11-27 12:00:02", "breakDuration": 2,
            "freeReasonDescription": "", "unavailableReason": 0}
    result = normalize_pause_history(
        [base, dict(base), {**base, "name": "Text1"},
         {**base, "name": "Text2", "breakDuration": 5}],
        "2026-11-27 11:59:00", "2026-11-27 12:01:00",
    )
    assert len(result["rows"]) == 3
    assert result["diagnostics"]["duplicate_intervals"] == 1
    assert result["diagnostics"]["endpoints_count"] == 3
    assert result["diagnostics"]["duration_mismatch_rows"] == 1
    assert all(row["reason"] is None and row["currentReason"] is None
               for row in result["rows"])
    assert all(row["start"].endswith("-03:00") for row in result["rows"])
    assert next(row for row in result["rows"] if row["endpoint"] == "Text2")["seconds"] is None
    print("Synthetic endpoint, duration and missing-reason checks passed.")
