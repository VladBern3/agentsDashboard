"""Reads a team directory and computes the dashboard state. Stdlib only, never writes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

NO_SIGNAL_IDLE = timedelta(minutes=10)
NO_SIGNAL_TOOL = timedelta(minutes=30)
OFFLINE_AFTER = timedelta(hours=12)

SCHEMA_VERSION = 1
AGENT_NAMES = ("team-lead", "frontend-dev", "backend-dev", "qa-engineer")
SUBAGENTS = AGENT_NAMES[1:]
MAX_EVENTS = 2000
MAX_ACTIVITY = 5000
MAX_RECENT = 5

LIVE_FILE = "live.json"
ACTIVITY_FILE = "activity.jsonl"
TASKS_FILE = "tasks.json"
EVENTS_FILE = "events.jsonl"
META_FILE = "meta.json"
INPUT_FILES = (LIVE_FILE, ACTIVITY_FILE, TASKS_FILE, EVENTS_FILE, META_FILE)

TASK_STR_FIELDS = ("id", "title", "description", "owner", "priority", "status", "branch")
TASK_STR_FIELDS += ("worktree", "base_commit", "commit_sha", "blocker")
TASK_LIST_FIELDS = ("depends_on", "files", "acceptance_criteria", "verification")
TASK_TIME_FIELDS = ("created_at", "started_at", "updated_at", "completed_at")
REVIEW_STATUSES = ("review", "testing", "merging")

_MIN = datetime.min.replace(tzinfo=UTC)


# --- small helpers ---------------------------------------------------------------------------


def parse_ts(value: Any) -> datetime | None:
    """Parse an ISO 8601 timestamp into an aware UTC datetime, or None."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def fmt_ts(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _key(value: datetime | None) -> datetime:
    return value or _MIN


def _read_text(path: Path, source: str, warnings: list[dict[str, str]]) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
    except OSError:
        warnings.append({"source": source, "message": "file could not be read"})
        return ""


def _read_json(path: Path, source: str, warnings: list[dict[str, str]]) -> Any:
    text = _read_text(path, source, warnings)
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        warnings.append({"source": source, "message": "file is not valid JSON (skipped)"})
        return None


def _read_jsonl(
    path: Path, source: str, warnings: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], int]:
    """Return the JSON objects of a JSONL file and the number of unparsable lines."""
    rows: list[dict[str, Any]] = []
    bad = 0
    for line in _read_text(path, source, warnings).split("\n"):
        line = line.removesuffix("\r")
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            bad += 1
            continue
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    return rows, bad


def _warn_skipped(warnings: list[dict[str, str]], source: str, count: int, what: str) -> None:
    if count:
        warnings.append({"source": source, "message": f"{count} {what} skipped"})


# --- readers ---------------------------------------------------------------------------------


def _norm_tool(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    return {
        "name": _str_or_none(raw.get("name")),
        "detail": _str_or_none(raw.get("detail")) or "",
        "started": parse_ts(raw.get("started")),
    }


def _norm_entry(key: str, raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("state"), str):
        return None
    calls = raw.get("tool_calls")
    return {
        "id": key,
        "state": raw["state"],
        "since": parse_ts(raw.get("since")),
        "last_seen": parse_ts(raw.get("last_seen")),
        "ended_at": parse_ts(raw.get("ended_at")),
        "agent_type": _str_or_none(raw.get("agent_type")),
        "tool": _norm_tool(raw.get("tool")),
        "tool_calls": calls if isinstance(calls, int) and not isinstance(calls, bool) else None,
    }


def read_live(
    team_dir: Path, warnings: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = _read_json(team_dir / LIVE_FILE, LIVE_FILE, warnings)
    leads: list[dict[str, Any]] = []
    instances: list[dict[str, Any]] = []
    if data is None:
        return leads, instances
    if not isinstance(data, dict):
        warnings.append({"source": LIVE_FILE, "message": "unexpected structure (skipped)"})
        return leads, instances
    skipped = 0
    for field, target in (("leads", leads), ("instances", instances)):
        section = data.get(field)
        if section is None:
            continue
        if not isinstance(section, dict):
            skipped += 1
            continue
        for key, raw in section.items():
            entry = _norm_entry(str(key), raw)
            if entry is None:
                skipped += 1
            else:
                target.append(entry)
    _warn_skipped(warnings, LIVE_FILE, skipped, "invalid entries")
    return leads, instances


def read_activity(team_dir: Path, warnings: list[dict[str, str]]) -> list[dict[str, Any]]:
    rows, bad = _read_jsonl(team_dir / ACTIVITY_FILE, ACTIVITY_FILE, warnings)
    out: list[dict[str, Any]] = []
    for row in rows:
        ts = parse_ts(row.get("ts"))
        agent, state = row.get("agent"), row.get("state")
        if ts is None or not isinstance(agent, str) or not isinstance(state, str):
            bad += 1
            continue
        out.append(
            {
                "ts": ts,
                "agent": agent,
                "agent_id": _str_or_none(row.get("agent_id")),
                "state": state,
                "detail": _str_or_none(row.get("detail")) or "",
            }
        )
    _warn_skipped(warnings, ACTIVITY_FILE, bad, "malformed lines")
    return out


def read_events(team_dir: Path, warnings: list[dict[str, str]]) -> list[dict[str, Any]]:
    rows, bad = _read_jsonl(team_dir / EVENTS_FILE, EVENTS_FILE, warnings)
    out: list[dict[str, Any]] = []
    for row in rows:
        ts = parse_ts(row.get("ts"))
        agent, kind = row.get("agent"), row.get("type")
        if ts is None or not isinstance(agent, str) or not isinstance(kind, str):
            bad += 1
            continue
        out.append(
            {
                "ts": ts,
                "agent": agent,
                "task_id": _str_or_none(row.get("task_id")),
                "type": kind,
                "message": _str_or_none(row.get("message")) or "",
            }
        )
    _warn_skipped(warnings, EVENTS_FILE, bad, "malformed lines")
    return out


def read_tasks(team_dir: Path, warnings: list[dict[str, str]]) -> list[dict[str, Any]]:
    data = _read_json(team_dir / TASKS_FILE, TASKS_FILE, warnings)
    if data is None:
        return []
    if not isinstance(data, list):
        warnings.append({"source": TASKS_FILE, "message": "unexpected structure (skipped)"})
        return []
    out: list[dict[str, Any]] = []
    bad = 0
    for raw in data:
        if not (
            isinstance(raw, dict)
            and all(isinstance(raw.get(k), str) for k in ("id", "title", "status"))
        ):
            bad += 1
            continue
        task: dict[str, Any] = {k: _str_or_none(raw.get(k)) for k in TASK_STR_FIELDS}
        for k in TASK_LIST_FIELDS:
            value = raw.get(k)
            task[k] = list(value) if isinstance(value, list) else []
        for k in TASK_TIME_FIELDS:
            task[k] = parse_ts(raw.get(k))
        attempts = raw.get("attempts")
        ok = isinstance(attempts, int) and not isinstance(attempts, bool)
        task["attempts"] = attempts if ok else 0
        out.append(task)
    _warn_skipped(warnings, TASKS_FILE, bad, "invalid tasks")
    return out


def read_meta(team_dir: Path, warnings: list[dict[str, str]]) -> dict[str, str | None]:
    data = _read_json(team_dir / META_FILE, META_FILE, warnings)
    if data is not None and not isinstance(data, dict):
        warnings.append({"source": META_FILE, "message": "unexpected structure (skipped)"})
        data = None
    data = data or {}
    # Built from exactly these two keys: nothing else (e.g. lead_token) can reach the output.
    return {
        "milestone": _str_or_none(data.get("milestone")),
        "integration_branch": _str_or_none(data.get("integration_branch")),
    }


# --- state rules -----------------------------------------------------------------------------


def is_silent(entry: dict[str, Any], now: datetime) -> bool:
    if entry["state"] != "working":
        return False
    tool = entry["tool"]
    if tool is None:
        last_seen = entry["last_seen"]
        return last_seen is None or now - last_seen > NO_SIGNAL_IDLE
    started = tool["started"]
    return started is None or now - started > NO_SIGNAL_TOOL


def _public_tool(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    tool = entry["tool"] if entry else None
    if tool is None:
        return None
    return {"name": tool["name"], "detail": tool["detail"], "started": fmt_ts(tool["started"])}


def _lead_card(leads: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    card: dict[str, Any] = {
        "name": "team-lead",
        "state": "offline",
        "since": None,
        "reason": None,
        "last_seen": None,
        "instances": 0,
        "working_instances": 0,
        "tool": None,
        "tool_calls": None,
        "task": None,
    }
    if not leads:
        return card
    lead = max(leads, key=lambda e: (_key(e["last_seen"]), _key(e["since"])))
    card["last_seen"] = fmt_ts(lead["last_seen"])
    last_seen = lead["last_seen"]
    if lead["state"] == "offline":
        card["since"] = fmt_ts(lead["since"])
        return card
    if last_seen is not None and now - last_seen > OFFLINE_AFTER:
        card["since"] = fmt_ts(last_seen)
        return card
    if is_silent(lead, now):
        state, since = "no_signal", last_seen
    elif lead["state"] in ("working", "waiting", "idle"):
        state, since = lead["state"], lead["since"]
    else:
        return card
    card.update(
        state=state,
        since=fmt_ts(since),
        instances=1,
        working_instances=1 if state == "working" else 0,
        tool=_public_tool(lead),
        tool_calls=lead["tool_calls"],
    )
    return card


def _pick_task(tasks: list[dict[str, Any]], statuses: tuple[str, ...]) -> dict[str, Any] | None:
    matching = [t for t in tasks if t["status"] in statuses]
    return max(matching, key=lambda t: _key(t["updated_at"])) if matching else None


def _subagent_card(
    name: str,
    instances: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    mine = [i for i in instances if i["agent_type"] == name]
    active = [i for i in mine if i["state"] != "finished"]
    finished = [i for i in mine if i["state"] == "finished"]
    my_tasks = [t for t in tasks if t["owner"] == name]

    working = [i for i in active if i["state"] == "working" and not is_silent(i, now)]
    waiting = [i for i in active if i["state"] == "waiting"]
    silent = [i for i in active if is_silent(i, now)]
    blocked = _pick_task(my_tasks, ("blocked",))
    reviewing = _pick_task(my_tasks, REVIEW_STATUSES)

    deciders: list[dict[str, Any]] = []
    reason: str | None = None
    if working:
        state, deciders = "working", working
        since = min((i["since"] for i in working if i["since"]), default=None)
    elif waiting:
        state, deciders = "waiting", waiting
        since = min((i["since"] for i in waiting if i["since"]), default=None)
    elif silent:
        state, deciders = "no_signal", silent
        since = max((i["last_seen"] for i in silent if i["last_seen"]), default=None)
    elif blocked:
        state, since, reason = "blocked", blocked["updated_at"], blocked["blocker"]
    elif reviewing:
        state, since, reason = "review", reviewing["updated_at"], reviewing["status"]
    else:
        state = "idle"
        since = max((i["ended_at"] for i in finished if i["ended_at"]), default=None)

    rep = max(deciders, key=lambda i: _key(i["last_seen"])) if deciders else None
    calls = [i["tool_calls"] for i in active if i["tool_calls"] is not None]
    task = _pick_task(my_tasks, ("in_progress",)) or blocked or reviewing
    seen = [i["last_seen"] for i in mine if i["last_seen"]]
    return {
        "name": name,
        "state": state,
        "since": fmt_ts(since),
        "reason": reason,
        "last_seen": fmt_ts(max(seen)) if seen else None,
        "instances": len(active),
        "working_instances": len(working),
        "tool": _public_tool(rep),
        "tool_calls": sum(calls) if calls else None,
        "task": (
            {"id": task["id"], "title": task["title"], "status": task["status"]} if task else None
        ),
    }


# --- feed and timeline -----------------------------------------------------------------------


def _feed_for(
    name: str, events: list[dict[str, Any]], activity: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    items: list[tuple[datetime, int, int, dict[str, Any]]] = []
    for idx, e in enumerate(events):
        if e["agent"] == name:
            item = {
                "ts": fmt_ts(e["ts"]),
                "source": "task",
                "agent": name,
                "task_id": e["task_id"],
                "kind": e["type"],
                "text": e["message"],
            }
            items.append((e["ts"], 0, idx, item))
    for idx, a in enumerate(activity):
        if a["agent"] == name:
            item = {
                "ts": fmt_ts(a["ts"]),
                "source": "activity",
                "agent": name,
                "task_id": None,
                "kind": a["state"],
                "text": a["detail"],
            }
            items.append((a["ts"], 1, idx, item))
    items.sort(key=lambda x: x[:3], reverse=True)
    return [x[3] for x in items[:MAX_RECENT]]


def _timeline(
    activity: list[dict[str, Any]],
    leads: list[dict[str, Any]],
    instances: list[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    groups: dict[tuple[str | None, str | None], list[dict[str, Any]]] = {}
    for line in activity:
        key = (line["agent_id"], None if line["agent_id"] else line["agent"])
        groups.setdefault(key, []).append(line)
    live = {e["id"]: e for e in leads + instances}

    segments: list[dict[str, Any]] = []
    for (agent_id, _), lines in groups.items():
        lines = sorted(lines, key=lambda x: x["ts"])
        current: dict[str, Any] | None = None
        closed: list[dict[str, Any]] = []
        for line in lines:
            if current is not None and current["state"] == line["state"]:
                continue
            if current is not None:
                current["end"] = line["ts"]
                closed.append(current)
                current = None
            if line["state"] in ("working", "waiting"):
                current = {
                    "agent": line["agent"],
                    "agent_id": agent_id,
                    "state": line["state"],
                    "start": line["ts"],
                    "end": None,
                }
        if current is not None:
            entry = live.get(agent_id) if agent_id else None
            if entry and entry["state"] in ("working", "waiting") and not is_silent(entry, now):
                current["end"] = None
            else:
                stop = entry["last_seen"] if entry else None
                current["end"] = max(stop, current["start"]) if stop else current["start"]
            closed.append(current)
        segments.extend(closed)
    segments.sort(key=lambda s: (s["start"], s["agent_id"] or "", s["agent"]))
    return [{**s, "start": fmt_ts(s["start"]), "end": fmt_ts(s["end"])} for s in segments]


# --- public API ------------------------------------------------------------------------------


def _project_name(team_dir: Path) -> str:
    team_dir = team_dir.resolve()
    if team_dir.name == "team" and team_dir.parent.name == ".claude":
        return team_dir.parent.parent.name
    return team_dir.name


def build_state(team_dir: Path, now: datetime | None = None) -> dict[str, Any]:
    """Compute the /api/state document. Deterministic for a given `now`."""
    now = datetime.now(UTC) if now is None else now
    now = (now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)).replace(
        microsecond=0
    )
    team_dir = Path(team_dir)
    warnings: list[dict[str, str]] = []

    leads, instances = read_live(team_dir, warnings)
    activity = read_activity(team_dir, warnings)
    tasks = read_tasks(team_dir, warnings)
    events = read_events(team_dir, warnings)
    meta = read_meta(team_dir, warnings)

    empty = not (tasks or events or activity or leads or instances)

    agents = [_lead_card(leads, now)]
    agents += [_subagent_card(n, instances, tasks, now) for n in SUBAGENTS]
    for card in agents:
        card["recent_events"] = _feed_for(card["name"], events, activity)

    timeline = _timeline(activity, leads, instances, now)

    if len(events) > MAX_EVENTS:
        warnings.append(
            {
                "source": EVENTS_FILE,
                "message": f"only the last {MAX_EVENTS} of {len(events)} events are returned",
            }
        )
        events = events[-MAX_EVENTS:]
    if len(activity) > MAX_ACTIVITY:
        warnings.append(
            {
                "source": ACTIVITY_FILE,
                "message": f"only the last {MAX_ACTIVITY} of {len(activity)} lines are returned",
            }
        )
        activity = activity[-MAX_ACTIVITY:]

    return {
        "schema_version": SCHEMA_VERSION,
        "server_now": fmt_ts(now),
        "project": _project_name(team_dir),
        "meta": meta,
        "empty": empty,
        "warnings": warnings,
        "agents": agents,
        "tasks": [
            {k: (fmt_ts(v) if isinstance(v, datetime) else v) for k, v in t.items()} for t in tasks
        ],
        "events": [{**e, "ts": fmt_ts(e["ts"])} for e in events],
        "activity": [{**a, "ts": fmt_ts(a["ts"])} for a in activity],
        "timeline": timeline,
    }
