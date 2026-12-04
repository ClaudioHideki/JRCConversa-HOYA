"""Normalize completed pause intervals from HOYA agenttimescale records.

No network calls, dependencies, file access or credentials are required.  The
function returns JSON-serializable data and never mutates its input records.

Counting rule: a pause is a unique, completed interval identified by explicit
start/end timestamps on one record with a non-empty userName.  Repeated
intervals are deduplicated and overlapping intervals for the same user are
united across endpoints.  Merely adjacent intervals remain separate.  Counts
refer to intervals intersecting [start, end), not to rows or pauses started in
that window.  Valid zero-length intervals inside the window are retained and
also reported separately, so a caller can choose a positive-duration count.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone as datetime_timezone
from numbers import Real
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_UTC = datetime_timezone.utc
_DURATION_TOLERANCE_SECONDS = 1.0
_NUMERIC_TEXT = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_API_TIMESTAMP_FORMATS = (
    "%d/%m/%Y %H:%M:%S.%f",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%Y/%m/%d %H:%M:%S.%f",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)


def _text(value: Any) -> str:
    """Accept scalar identifiers/labels, never stringify containers or bools."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, Real) and math.isfinite(float(value)):
        return str(value)
    return ""


def _first_text(record: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(record.get(key))
        if value:
            return value
    return ""


def _timestamp(value: Any, zone: ZoneInfo) -> tuple[datetime | None, str, bool]:
    """Return a UTC datetime, status, and whether a naive time was localized.

    ISO 8601 and explicit day-first/year-first API date-time strings are
    supported. Numeric epochs/OLE dates and time-only strings are deliberately
    not guessed. Date-only strings are not pause timestamps.
    """
    parsed: datetime | None = None
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw or raw.lower() in {"none", "null", "nan", "nat"}:
            return None, "missing", False
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return None, "invalid", False
        if raw[-1:] in {"Z", "z"}:
            raw = raw[:-1] + "+00:00"
        elif raw.upper().endswith(" UTC"):
            raw = raw[:-4] + "+00:00"
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            for pattern in _API_TIMESTAMP_FORMATS:
                try:
                    parsed = datetime.strptime(raw, pattern)
                    break
                except ValueError:
                    pass
        if parsed is None:
            return None, "invalid", False
    elif value is None:
        return None, "missing", False
    else:
        return None, "invalid", False

    if parsed.year < 2000:
        return None, "sentinel", False
    naive = parsed.tzinfo is None or parsed.utcoffset() is None
    if naive:
        parsed = parsed.replace(tzinfo=zone)
        # A local time skipped by a clock change cannot identify an interval.
        round_trip = parsed.astimezone(_UTC).astimezone(zone)
        if round_trip.replace(tzinfo=None) != parsed.replace(tzinfo=None):
            return None, "invalid", True
        # A repeated local time needs an explicit offset; guessing fold changes
        # the elapsed duration. Sao Paulo's current dates are unambiguous.
        if parsed.replace(fold=0).utcoffset() != parsed.replace(fold=1).utcoffset():
            return None, "invalid", True
    return parsed.astimezone(_UTC), "ok", naive


def _numeric_duration(value: Any) -> tuple[float | None, str]:
    """Parse finite numeric seconds; do not guess a formatted duration unit."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "missing"
    if isinstance(value, bool):
        return None, "non_numeric"
    if isinstance(value, Real):
        number = float(value)
    elif isinstance(value, str) and _NUMERIC_TEXT.fullmatch(value.strip()):
        try:
            number = float(value.strip())
        except (OverflowError, ValueError):
            return None, "non_numeric"
    else:
        return None, "non_numeric"
    if not math.isfinite(number):
        return None, "non_numeric"
    return number, "numeric"


def _short_labels(values: set[str], limit: int = 180) -> str:
    labels = sorted(value for value in values if value)
    visible = [value if len(value) <= 64 else value[:61] + "..." for value in labels[:3]]
    if len(labels) > 3:
        visible.append(f"+{len(labels) - 3}")
    result = "; ".join(visible)
    return result if len(result) <= limit else result[: limit - 3] + "..."


def _seconds(start: datetime, end: datetime) -> int | float:
    number = round((end - start).total_seconds(), 6)
    return int(number) if number.is_integer() else number


def normalize_pauses(
    events: Iterable[Mapping[str, Any]],
    start: datetime | str,
    end: datetime | str,
    timezone: str = "America/Sao_Paulo",
) -> dict[str, Any]:
    """Return ``{'pauses': [...], 'diagnostics': {...}}``.

    Every output pause has exactly user, agent, start, end, seconds, reason.
    Output dates have an explicit offset in the configured timezone. All
    comparisons and durations use UTC instants, including clipping/merging.

    Only records with userName and both explicit pause timestamps qualify.
    Year < 2000, malformed/reversed dates and numerical breakDuration values
    inconsistent with the *original* interval are excluded. Duration matching
    allows one second for the source's whole-second SQL/date serialization.
    A missing or non-numeric breakDuration does not prevent independently
    computing duration from valid timestamps; that case is counted separately.

    Missing endpoints are never inferred, and events for one user are never
    paired with start/end events from another row or user.
    """
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError(f"Fuso horário inválido ou indisponível: {timezone!r}") from exc
    window_start, start_status, start_naive = _timestamp(start, zone)
    window_end, end_status, end_naive = _timestamp(end, zone)
    if start_status != "ok" or end_status != "ok":
        raise ValueError("A janela exige início e fim completos, válidos e com ano >= 2000.")
    assert window_start is not None and window_end is not None
    if window_end <= window_start:
        raise ValueError("O fim da janela deve ser posterior ao início.")
    if isinstance(events, (str, bytes, Mapping)) or not isinstance(events, Iterable):
        raise TypeError("events deve ser um iterável de registros, não um registro isolado.")

    diagnostics: dict[str, Any] = {
        "timezone": timezone,
        "window_start": window_start.astimezone(zone).isoformat(),
        "window_end": window_end.astimezone(zone).isoformat(),
        "window_semantics": "[start, end)",
        "count_rule": "unique completed intervals overlapping the window, merged per user",
        "duration_tolerance_seconds": _DURATION_TOLERANCE_SECONDS,
        "window_naive_timestamps_localized": int(start_naive) + int(end_naive),
        "event_naive_timestamps_localized": 0,
        "events_received": 0,
        "excluded_events": 0,
        "non_mapping_events": 0,
        "missing_user_events": 0,
        "missing_start_events": 0,
        "missing_end_events": 0,
        "invalid_start_events": 0,
        "invalid_end_events": 0,
        "sentinel_start_events": 0,
        "sentinel_end_events": 0,
        "end_before_start_events": 0,
        "duration_numeric_checked": 0,
        "duration_discrepancies": 0,
        "duration_missing": 0,
        "duration_non_numeric": 0,
        "outside_window_events": 0,
        "clipped_events": 0,
        "accepted_interval_events": 0,
        "duplicate_intervals": 0,
        "unique_intervals_before_union": 0,
        "overlapping_intervals_merged": 0,
        "pause_count": 0,
        "positive_pause_count": 0,
        "zero_duration_pause_count": 0,
        "total_seconds": 0,
    }
    unique: dict[tuple[str, datetime, datetime], dict[str, Any]] = {}

    for event in events:
        diagnostics["events_received"] += 1
        if not isinstance(event, Mapping):
            diagnostics["non_mapping_events"] += 1
            diagnostics["excluded_events"] += 1
            continue
        user = _text(event.get("userName"))
        if not user:
            diagnostics["missing_user_events"] += 1
            diagnostics["excluded_events"] += 1
            continue

        pause_start, left_status, left_naive = _timestamp(event.get("breakStartTime"), zone)
        pause_end, right_status, right_naive = _timestamp(event.get("breakEndTime"), zone)
        diagnostics["event_naive_timestamps_localized"] += int(left_naive) + int(right_naive)
        if left_status != "ok" or right_status != "ok":
            if left_status != "ok":
                diagnostics[f"{left_status}_start_events"] += 1
            if right_status != "ok":
                diagnostics[f"{right_status}_end_events"] += 1
            diagnostics["excluded_events"] += 1
            continue
        assert pause_start is not None and pause_end is not None
        if pause_end < pause_start:
            diagnostics["end_before_start_events"] += 1
            diagnostics["excluded_events"] += 1
            continue

        stated_duration, duration_status = _numeric_duration(event.get("breakDuration"))
        if duration_status == "numeric":
            diagnostics["duration_numeric_checked"] += 1
            assert stated_duration is not None
            original_seconds = (pause_end - pause_start).total_seconds()
            if stated_duration < 0 or abs(stated_duration - original_seconds) > _DURATION_TOLERANCE_SECONDS:
                diagnostics["duration_discrepancies"] += 1
                diagnostics["excluded_events"] += 1
                continue
        else:
            diagnostics[f"duration_{duration_status}"] += 1

        if pause_end == pause_start:
            intersects = window_start <= pause_start < window_end
        else:
            intersects = pause_start < window_end and pause_end > window_start
        if not intersects:
            diagnostics["outside_window_events"] += 1
            diagnostics["excluded_events"] += 1
            continue
        clipped_start = max(window_start, pause_start)
        clipped_end = min(window_end, pause_end)
        if clipped_start != pause_start or clipped_end != pause_end:
            diagnostics["clipped_events"] += 1

        agent = _first_text(event, "agentDescription", "name", "agentName") or user
        # Motivo histórico não é o motivo atual nem o código técnico UR.
        reason = _text(event.get("freeReasonDescription"))
        diagnostics["accepted_interval_events"] += 1
        key = (user, clipped_start, clipped_end)
        if key in unique:
            diagnostics["duplicate_intervals"] += 1
            unique[key]["agents"].add(agent)
            unique[key]["reasons"].add(reason)
        else:
            unique[key] = {
                "user": user,
                "start": clipped_start,
                "end": clipped_end,
                "agents": {agent},
                "reasons": {reason},
            }

    diagnostics["unique_intervals_before_union"] = len(unique)
    by_user: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for interval in unique.values():
        by_user[interval["user"]].append(interval)

    united: list[dict[str, Any]] = []
    for user in sorted(by_user):
        intervals = sorted(by_user[user], key=lambda row: (row["start"], row["end"]))
        current: dict[str, Any] | None = None
        for interval in intervals:
            if current is None:
                current = interval
            elif interval["start"] < current["end"] and interval["end"] > current["start"]:
                current["end"] = max(current["end"], interval["end"])
                current["agents"].update(interval["agents"])
                current["reasons"].update(interval["reasons"])
                diagnostics["overlapping_intervals_merged"] += 1
            else:
                united.append(current)
                current = interval
        if current is not None:
            united.append(current)

    pauses = [
        {
            "user": interval["user"],
            "agent": _short_labels(interval["agents"]),
            "start": interval["start"].astimezone(zone).isoformat(),
            "end": interval["end"].astimezone(zone).isoformat(),
            "seconds": _seconds(interval["start"], interval["end"]),
            "reason": _short_labels(interval["reasons"]),
        }
        for interval in sorted(united, key=lambda row: (row["start"], row["user"], row["end"]))
    ]
    diagnostics["pause_count"] = len(pauses)
    diagnostics["positive_pause_count"] = sum(pause["seconds"] > 0 for pause in pauses)
    diagnostics["zero_duration_pause_count"] = sum(pause["seconds"] == 0 for pause in pauses)
    diagnostics["total_seconds"] = round(sum(pause["seconds"] for pause in pauses), 6)
    return {"pauses": pauses, "diagnostics": diagnostics}


if __name__ == "__main__":
    # Small synthetic checks. No real users, API calls or output files.
    import copy

    def event(user: str, begin: str | None, finish: str | None, duration: Any, **extra: Any) -> dict[str, Any]:
        return {"userName": user, "breakStartTime": begin, "breakEndTime": finish,
                "breakDuration": duration, **extra}

    sample = [
        event("demo-a", "2026-11-27 10:55:00", "2026-11-27 11:10:00", 900,
              agentDescription="Agente de exemplo", freeReasonDescription="Intervalo"),
        event("demo-a", "2026-11-27T10:55:00-03:00", "2026-11-27T11:10:00-03:00", "900",
              agentDescription="Agente de exemplo", freeReasonDescription="Intervalo"),
        event("demo-a", "2026-11-27T14:05:00Z", "2026-11-27T14:15:00Z", 600,
              name="endpoint-2", freeReasonDescription="Retorno"),
        event("demo-a", "27/11/2026 11:15:00", "27/11/2026 11:20:00", 300),
        event("demo-b", "2026-11-27 11:03:00", "2026-11-27 11:08:00", None),
        event("demo-a", "2026-11-27 11:20:00", "2026-11-27 11:30:00", 3),
        event("demo-a", "2026-11-27 11:25:00", None, None),
        event("demo-a", "1900-01-01 11:00:00", "1900-01-01 11:10:00", 600),
        event("demo-a", "2026-11-27 11:30:00", "2026-11-27 11:29:00", 60),
        event("demo-a", "2026-11-27 12:00:00", "2026-11-27 12:10:00", 600),
        event("demo-zero", "2026-11-27 11:40:00", "2026-11-27 11:40:00", 0),
    ]
    original = copy.deepcopy(sample)
    result = normalize_pauses(sample, "2026-11-27 11:00:00", "2026-11-27 12:00:00")
    checks = result["diagnostics"]
    assert sample == original, "Input records must remain unchanged."
    assert checks["pause_count"] == 4 and checks["positive_pause_count"] == 3
    assert checks["zero_duration_pause_count"] == 1
    assert checks["total_seconds"] == 1500
    assert checks["duplicate_intervals"] == 1
    assert checks["overlapping_intervals_merged"] == 1
    assert checks["duration_discrepancies"] == 1
    assert checks["missing_end_events"] == 1
    assert checks["sentinel_start_events"] == 1 and checks["sentinel_end_events"] == 1
    assert checks["end_before_start_events"] == 1
    assert checks["outside_window_events"] == 1
    assert checks["excluded_events"] == 5
    assert result["pauses"][0]["seconds"] == 900
    assert "Intervalo" in result["pauses"][0]["reason"]
    assert "Retorno" in result["pauses"][0]["reason"]
    assert all(set(p) == {"user", "agent", "start", "end", "seconds", "reason"}
               for p in result["pauses"])
    print("OK: synthetic pause normalization checks passed.")
