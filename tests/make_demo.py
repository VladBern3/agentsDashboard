"""Create a realistic demo team directory for the agent dashboard (timestamps relative to now).

    python tests/make_demo.py [--out DIR] [--scenario main|stale|crashed]

Scenarios (the four cards can show four states at once, so there are three data sets):
    main     team-lead working, frontend-dev working (2 instances), backend-dev blocked,
             qa-engineer review
    stale    team-lead offline, frontend-dev idle, backend-dev no_signal (stale instance),
             qa-engineer waiting
    crashed  team-lead no_signal (silent), frontend-dev no_signal (stuck tool), backend-dev idle,
             qa-engineer review

Stdlib only. Only writes into the chosen (or a fresh temporary) directory.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

LEAD_TOKEN = "demo-fake-lead-token-do-not-show"  # noqa: S105 - fake demo value
SCENARIOS = {
    "main": {
        "team-lead": "working",
        "frontend-dev": "working",
        "backend-dev": "blocked",
        "qa-engineer": "review",
    },
    "stale": {
        "team-lead": "offline",
        "frontend-dev": "idle",
        "backend-dev": "no_signal",
        "qa-engineer": "waiting",
    },
    "crashed": {
        "team-lead": "no_signal",
        "frontend-dev": "no_signal",
        "backend-dev": "idle",
        "qa-engineer": "review",
    },
}


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json(path: Path, doc: object) -> None:
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )


def _tasks(now: datetime, scenario: str) -> list[dict]:
    def m(minutes: float) -> str:
        return _iso(now - timedelta(minutes=minutes))

    def base(i: int, title: str, owner: str, status: str, **kw) -> dict:
        task = {
            "id": f"TASK-{100 + i}",
            "title": title,
            "description": f"Demo task {i}: {title.lower()}.",
            "owner": owner,
            "priority": ["high", "medium", "low"][i % 3],
            "status": status,
            "branch": f"team/{owner}/TASK-{100 + i}",
            "worktree": f".claude/worktrees/agent-{i:04d}",
            "base_commit": f"{i:07d}abc",
            "commit_sha": None,
            "blocker": None,
            "depends_on": [] if i < 2 else [f"TASK-{100 + i - 1}"],
            "files": [f"src/module_{i}.py", f"tests/test_module_{i}.py"],
            "acceptance_criteria": ["Works as specified", "Has tests"],
            "verification": ["pytest -q"],
            "created_at": m(800),
            "started_at": m(700),
            "updated_at": m(60),
            "completed_at": None,
            "attempts": 1,
        }
        task.update(kw)
        return task

    blocked = scenario == "main"
    reviewing = scenario in ("main", "crashed")
    return [
        base(
            1,
            "Project skeleton",
            "backend-dev",
            "done",
            commit_sha="a1b2c3d",
            updated_at=m(600),
            completed_at=m(600),
        ),
        base(
            2,
            "Landing page layout",
            "frontend-dev",
            "done",
            commit_sha="d4e5f6a",
            updated_at=m(420),
            completed_at=m(420),
        ),
        base(
            3,
            "Order form wizard",
            "frontend-dev",
            "in_progress",
            updated_at=m(25),
            started_at=m(240),
        ),
        base(
            4,
            "Pricing API",
            "backend-dev",
            "blocked" if blocked else "todo",
            blocker="Needs a decision on the VAT rules (waiting for the owner)"
            if blocked
            else None,
            updated_at=m(90),
        ),
        base(
            5,
            "Checkout acceptance run",
            "qa-engineer",
            "testing" if reviewing else "todo",
            updated_at=m(35),
        ),
        base(
            6,
            "Payment webhook",
            "backend-dev",
            "failed",
            attempts=3,
            updated_at=m(300),
            blocker="Provider sandbox is down",
        ),
        base(7, "Dark theme", "frontend-dev", "cancelled", updated_at=m(500), completed_at=m(500)),
        base(8, "Load test plan", "qa-engineer", "todo", started_at=None, updated_at=m(700)),
    ]


class _Instance:
    def __init__(self, agent_id: str, agent_type: str, steps: list[tuple[float, str, str]]) -> None:
        self.agent_id, self.agent_type, self.steps = agent_id, agent_type, steps


def _build(now: datetime, scenario: str) -> tuple[dict, list[dict]]:
    """Return (live.json document, activity lines)."""

    def m(minutes: float) -> datetime:
        return now - timedelta(minutes=minutes)

    activity: list[dict] = []

    def log(agent: str, agent_id: str, state: str, minutes: float, detail: str = "") -> None:
        activity.append(
            {
                "ts": _iso(m(minutes)),
                "agent": agent,
                "agent_id": agent_id,
                "state": state,
                "detail": detail,
            }
        )

    leads: dict[str, dict] = {}
    instances: dict[str, dict] = {}

    # An old, dead lead session (offline a day ago): the dashboard must use the freshest one.
    log("team-lead", "lead-old", "working", 1560, "UserPromptSubmit")
    log("team-lead", "lead-old", "offline", 1440, "SessionEnd")
    leads["lead-old"] = {
        "state": "offline",
        "since": _iso(m(1440)),
        "last_seen": _iso(m(1440)),
        "started_at": _iso(m(1600)),
        "tool": None,
        "tool_calls": 90,
    }

    lead_steps = [
        (780, "idle"),
        (770, "working"),
        (700, "waiting"),
        (695, "working"),
        (600, "idle"),
        (500, "working"),
        (430, "idle"),
        (300, "working"),
        (240, "waiting"),
        (236, "working"),
        (120, "idle"),
    ]
    if scenario == "main":
        lead_steps.append((35, "working"))
    elif scenario == "stale":
        lead_steps += [(110, "working"), (50, "offline")]
    else:
        lead_steps.append((55, "working"))
    for minutes, state in lead_steps:
        log("team-lead", "lead-1", state, minutes, f"lead {state}")
    last_minutes, last_state = lead_steps[-1]
    lead = {
        "state": last_state,
        "since": _iso(m(last_minutes)),
        "started_at": _iso(m(790)),
        "cwd": "demo/repo",
        "tool_calls": 212,
        "tool": None,
        "last_seen": _iso(m(last_minutes)),
    }
    if scenario == "main":
        lead.update(
            last_seen=_iso(now - timedelta(seconds=4)),
            tool={
                "name": "Bash",
                "detail": "Running pytest (backend)",
                "started": _iso(now - timedelta(seconds=20)),
            },
        )
    elif scenario == "crashed":
        lead.update(last_seen=_iso(m(25)))  # working, no tool, silent for 25 min
    leads["lead-1"] = lead

    def add_instance(spec: _Instance, live_extra: dict) -> None:
        for minutes, state, detail in spec.steps:
            log(spec.agent_type, spec.agent_id, state, minutes, detail)
        minutes, state, _ = spec.steps[-1]
        entry = {
            "state": state,
            "since": _iso(m(minutes)),
            "last_seen": _iso(m(minutes)),
            "started_at": _iso(m(spec.steps[0][0])),
            "agent_type": spec.agent_type,
            "ended_at": _iso(m(minutes)) if state == "finished" else None,
            "tool": None,
            "tool_calls": 20,
        }
        entry.update(live_extra)
        instances[spec.agent_id] = entry

    # frontend-dev
    add_instance(
        _Instance(
            "fe-1",
            "frontend-dev",
            [
                (240, "working", "start"),
                (200, "waiting", "permission"),
                (196, "working", "approved"),
                (150, "finished", "stop"),
            ],
        ),
        {"tool_calls": 55},
    )
    if scenario == "main":
        add_instance(
            _Instance("fe-2", "frontend-dev", [(25, "working", "TASK-103 wizard")]),
            {
                "last_seen": _iso(now - timedelta(seconds=3)),
                "tool_calls": 37,
                "tool": {
                    "name": "Edit",
                    "detail": "Editing web/app.js",
                    "started": _iso(now - timedelta(seconds=40)),
                },
            },
        )
        add_instance(
            _Instance("fe-3", "frontend-dev", [(18, "working", "TASK-103 styles")]),
            {
                "last_seen": _iso(now - timedelta(seconds=7)),
                "tool_calls": 12,
                "tool": {
                    "name": "Read",
                    "detail": "Reading web/app.css",
                    "started": _iso(now - timedelta(seconds=15)),
                },
            },
        )
    elif scenario == "crashed":
        add_instance(
            _Instance("fe-2", "frontend-dev", [(70, "working", "TASK-103 wizard")]),
            {
                "last_seen": _iso(m(2)),
                "tool_calls": 31,
                "tool": {
                    "name": "Bash",
                    "detail": "Waiting on a stuck command",
                    "started": _iso(m(50)),
                },
            },
        )

    # backend-dev
    add_instance(
        _Instance("be-1", "backend-dev", [(300, "working", "skeleton"), (120, "finished", "stop")]),
        {"tool_calls": 140},
    )
    add_instance(
        _Instance("be-2", "backend-dev", [(200, "working", "pricing"), (90, "finished", "stop")]),
        {"tool_calls": 66},
    )
    if scenario == "stale":
        add_instance(
            _Instance("be-3", "backend-dev", [(120, "working", "TASK-104")]),
            {"last_seen": _iso(m(45)), "tool_calls": 9},
        )

    # qa-engineer
    add_instance(
        _Instance(
            "qa-1",
            "qa-engineer",
            [
                (100, "working", "tests"),
                (60, "waiting", "permission"),
                (55, "working", "again"),
                (30, "finished", "stop"),
            ],
        ),
        {"tool_calls": 48},
    )
    if scenario == "stale":
        add_instance(
            _Instance(
                "qa-2", "qa-engineer", [(30, "working", "review"), (12, "waiting", "permission")]
            ),
            {"tool_calls": 14},
        )

    activity.sort(key=lambda a: a["ts"])
    return {"version": 1, "updated_at": _iso(now), "leads": leads, "instances": instances}, activity


def _events(now: datetime, scenario: str) -> list[dict]:
    rng = random.Random(42)  # noqa: S311 - deterministic demo data, not security
    owners = ["backend-dev", "frontend-dev", "qa-engineer"]
    templates = [
        ("task_assigned", "Assigned {t} to {o}"),
        ("status_changed", "{t}: todo -> in_progress"),
        ("commit", "{o} committed progress on {t}"),
        ("testing_started", "Tests started for {t}"),
        ("testing_completed", "Tests passed for {t}"),
        ("review_completed", "Review for {t}: approve"),
        ("note", "Note on {t}: keep the diff small — no refactors"),
        ("blocked", "{t} is blocked, owner decision needed"),
    ]
    rows: list[dict] = []
    for i in range(60):
        minutes = 790 - i * 13 + rng.randint(-4, 4)
        etype, text = templates[rng.randrange(len(templates))]
        owner = rng.choice(owners)
        task_id = f"TASK-{100 + rng.randint(1, 8)}"
        agent = "team-lead" if etype in ("task_assigned", "status_changed", "note") else owner
        rows.append(
            {
                "ts": _iso(now - timedelta(minutes=max(minutes, 1))),
                "agent": agent,
                "task_id": task_id,
                "type": etype,
                "message": text.format(t=task_id, o=owner),
            }
        )
    rows.sort(key=lambda r: r["ts"])
    return rows


def make_demo(out: Path | None = None, scenario: str = "main", now: datetime | None = None) -> Path:
    """Write the demo team dir and return its path."""
    if scenario not in SCENARIOS:
        raise ValueError(f"unknown scenario {scenario!r}")
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    out = Path(out) if out else Path(tempfile.mkdtemp(prefix="agent-dashboard-demo-"))
    out.mkdir(parents=True, exist_ok=True)
    live, activity = _build(now, scenario)
    _write_json(out / "live.json", live)
    _write_jsonl(out / "activity.jsonl", activity)
    _write_json(out / "tasks.json", _tasks(now, scenario))
    _write_jsonl(out / "events.jsonl", _events(now, scenario))
    _write_json(
        out / "meta.json",
        {
            "milestone": "M14 — agent dashboard demo",
            "integration_branch": "team/integration/agent-dashboard",
            "lead_token": LEAD_TOKEN,
            "other_secret": LEAD_TOKEN,
        },
    )
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create a demo team dir for the agent dashboard")
    parser.add_argument("--out", type=Path, default=None, help="default: a new temp dir")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="main")
    args = parser.parse_args(argv)
    out = make_demo(args.out, args.scenario)
    print(f"Demo team dir ({args.scenario}): {out}")
    print("Cards shown:")
    for name, state in SCENARIOS[args.scenario].items():
        print(f"  {name:13} {state}")
    others = ", ".join(s for s in sorted(SCENARIOS) if s != args.scenario)
    print(f"(other scenarios: {others}; --scenario shows idle / no_signal / offline / waiting)")
    print("Run:")
    server = (Path(__file__).resolve().parent.parent / "server" / "server.py").as_posix()
    print(f"python {server} --team-dir {out} --port 8095")
    return 0


if __name__ == "__main__":
    sys.exit(main())
