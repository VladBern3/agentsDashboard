# Agent Dashboard

A local, read-only dashboard for a Claude Code agent team (Team Lead + subagents). It shows
what each agent is doing right now, the task board, a timeline and an event feed.

It is a developer tool and is **not part of any product it watches** (here: prnt.cz). It imports
nothing from `backend/`, `frontend/` or `.claude/team/*.py`, talks to no database or service,
and its only interface is the files in the team directory. It can be moved to its own
repository and pointed at any project that uses the same team-directory format.

## Quick start

```
# watch this repository's team (default team dir: <git root>/.claude/team)
python tools/agent-dashboard/server/server.py
# then open http://127.0.0.1:8095/

# watch another project's team
python tools/agent-dashboard/server/server.py --team-dir D:/other-project/.claude/team --port 8096

# try it on demo data (writes only to a new temp dir and prints the run command)
python tools/agent-dashboard/tests/make_demo.py                 # lead + frontend working, backend blocked, qa in review
python tools/agent-dashboard/tests/make_demo.py --scenario stale   # idle / no_signal / offline / waiting
python tools/agent-dashboard/tests/make_demo.py --scenario crashed
```

Stop the server with Ctrl+C. Requirements: Python 3.13, a modern browser. No packages, no build.
`/?mock=1` shows a static example without any team directory.

## Using it in another project

The dashboard needs only a team directory with these files (all optional, all read-only):
`live.json`, `activity.jsonl` (written by the activity hook), `tasks.json`, `events.jsonl`,
`meta.json` (written by the task tool). Copy `tools/agent-dashboard/` anywhere and point
`--team-dir` at that directory. Agent names are the four fixed roles listed below. A team
with other role names needs a change to `AGENT_NAMES` in `server/state.py`.

## Tests

```
python -m unittest discover -s tools/agent-dashboard/tests
cd backend; uv run ruff check --config pyproject.toml ../tools/agent-dashboard; uv run ruff format --check --config pyproject.toml ../tools/agent-dashboard
```

Tests build their fixtures in temp dirs and start servers on free ports. They never read the
real team directory.

## Limitations

- Local only: binds `127.0.0.1` and has no authentication. Do not expose or proxy it.
- Read-only: it shows the team, it cannot start, stop or approve anything.
- States are derived from hook data. A crashed session stays `working` in `live.json` and is
  shown as `no_signal` after 10 min, or `offline` (lead) after 12 h. Approval waits are only
  seen when Claude Code sends a permission `Notification`.
- Subagents are only seen through the Team Lead's tool hooks. Activity of other Claude sessions
  is ignored.
- `events` are capped at the last 2000 and `activity` at the last 5000 lines. The feed shows the
  newest 300 matching items.
- Change detection polls file mtimes once a second, and threshold-only changes are noticed within
  15 s.
- Layout is designed for screens 1280 px and wider.

## Layout

| Path | Owner | Contents |
|---|---|---|
| `server/` | backend-dev | `server.py` (HTTP + SSE), `state.py` (reading files, agent states) — stdlib only |
| `web/` | frontend-dev | `index.html`, `app.css`, `app.js`, `mock-state.json` — vanilla, no build, no CDN |
| `tests/` | qa-engineer | `unittest` suites, `make_demo.py` |
| `README.md` | team-lead | this file, the contract |

## Running

```
python tools/agent-dashboard/server/server.py [--team-dir PATH] [--port 8095]
```

- Listens on `127.0.0.1` only (never `0.0.0.0`), no authentication.
- `--team-dir` defaults to `<git root>/.claude/team`. The git root is found by walking up from
  the current directory to a `.git` entry. If `.git` is a file (a worktree), its `gitdir` and
  `commondir` are followed to the primary checkout. No `git` process is started.
- Port 8095 by default. 5173, 8000, 8080 and 8090 belong to the project.
- The server never writes files and never runs commands.

## Input files (team directory, read-only)

Every file may be missing, empty, half-written, contain malformed lines or unknown fields.
Missing files count as empty. Malformed JSON lines and records failing the checks below are
skipped and counted in `warnings`. Unknown fields are dropped. Nothing is invented.

| File | Format | A record is kept when |
|---|---|---|
| `live.json` | `{"version", "updated_at", "leads": {session_id: entry}, "instances": {agent_id: entry}}` (see `.claude/team/README.md`, "Live activity") | entry is an object with a string `state`; timestamps that do not parse become `null` |
| `activity.jsonl` | `{"ts","agent","agent_id","state","detail"}` per line | `ts` parses, `agent` and `state` are strings |
| `tasks.json` | JSON array of tasks (fields in `.claude/team/README.md`, "Tasks") | object with string `id`, `title`, `status` |
| `events.jsonl` | `{"ts","agent","task_id","type","message"}` per line | `ts` parses, `agent` and `type` are strings |
| `meta.json` | object | only `milestone` and `integration_branch` are read; **`lead_token` and every other key are never copied into a response** |

Timestamps are UTC ISO 8601 (`2026-12-08T00:27:51Z`). The API returns them in that form; the UI
shows local time.

## Agent states (computed on the server)

Agents, always in this order: `team-lead`, `frontend-dev`, `backend-dev`, `qa-engineer`.
States: `working`, `waiting`, `idle`, `no_signal`, `offline` (lead only), `blocked`, `review`
(subagents only).

Thresholds (constants in `state.py`): `NO_SIGNAL_IDLE = 10 min`, `NO_SIGNAL_TOOL = 30 min`,
`OFFLINE_AFTER = 12 h`.

A live entry is **silent** when its `state` is `working` and either
- `tool` is `null` and `now - last_seen > NO_SIGNAL_IDLE`, or
- `tool` is set and `now - tool.started > NO_SIGNAL_TOOL`.

A missing or unparsable `last_seen` (or `tool.started`) counts as silent.

**team-lead** uses the freshest lead session, the one with the greatest `last_seen` (ties broken by `since`):

| Condition, checked in order | state | since |
|---|---|---|
| no session, session `state` is `offline`, or `now - last_seen > OFFLINE_AFTER` | `offline` | session `since` if offline, `last_seen` if silent for 12 h, else `null` |
| entry is silent | `no_signal` | `last_seen` |
| `state` is `working`, `waiting` or `idle` | the same | `since` |
| anything else | `offline` | `null` |

**frontend-dev / backend-dev / qa-engineer** use the instances with this `agent_type` whose
`state` is not `finished`, and the tasks with this `owner`:

| Priority | Condition | state | since | reason |
|---|---|---|---|---|
| 1 | at least one instance `working` and not silent | `working` | earliest `since` of those | `null` |
| 2 | at least one instance `waiting` | `waiting` | earliest `since` of those | `null` |
| 3 | at least one instance silent | `no_signal` | latest `last_seen` of those (or `null`) | `null` |
| 4 | a task with status `blocked` | `blocked` | that task's `updated_at` | its `blocker` |
| 5 | a task with status `review`, `testing` or `merging` | `review` | that task's `updated_at` | the task status, e.g. `"testing"` |
| 6 | otherwise | `idle` | latest `ended_at` of the agent's finished instances, or `null` | `null` |

If several tasks match rows 4 or 5, the one with the latest `updated_at` is used. `since: null`
means "unknown", and the UI shows no duration.

Fields of an agent card:
- `instances`: the number of non-finished instances (subagents), or 0/1 for a live non-offline
  lead session.
- `working_instances`: the number of instances counted in row 1 (subagents), or 0/1 for the lead.
- `tool`: the current tool of the representative entry, or `null`. The representative entry is
  the lead session, or the instance with the latest `last_seen` among those that decided the
  state.
- `tool_calls`: the sum of `tool_calls` over the non-finished instances (subagent), or of the
  lead session. It is `null` when no such entry has the field.
- `task`: the current task, `{"id","title","status"}` or `null`. For subagents it is their task
  with status `in_progress`, then `blocked`, then `review|testing|merging`, latest `updated_at`
  first. It is always `null` for the lead.
- `recent_events`: up to 5 feed items for this agent from `events.jsonl` and `activity.jsonl`,
  newest first.

## HTTP API

All responses carry `Content-Security-Policy: default-src 'self'; frame-ancestors 'none';
base-uri 'none'; form-action 'none'`, `Cache-Control: no-store`,
`X-Content-Type-Options: nosniff`.

| Request | Response |
|---|---|
| `GET /` | `web/index.html` |
| `GET /<path>` | the file under `web/` (subfolders allowed; `..`, absolute paths, symlinks out of `web/` → 404). Types: html, css, js, json, svg, png, ico |
| `GET /api/state` | `200 application/json; charset=utf-8`, the state below |
| `GET /api/stream` | `200 text/event-stream`, see SSE |
| any other path | `404` |
| any method other than GET (incl. HEAD, POST, OPTIONS) | `405` with `Allow: GET` |
| `Host` header other than `127.0.0.1:<port>` or `localhost:<port>` | `403` (DNS-rebinding guard) |

Query strings are ignored. Error bodies are short plain text.

### `GET /api/state`

```jsonc
{
  "schema_version": 1,
  "server_now": "2026-12-08T01:30:00Z",
  "project": "prntcz",            // repo folder name: team_dir.parent.parent.name when team_dir is
                                  // <x>/.claude/team, else team_dir.name
  "meta": {"milestone": "M14 — …" | null, "integration_branch": "team/integration/…" | null},
  "empty": false,                 // true when there are no tasks, events, activity lines and live entries
  "warnings": [                   // [] when everything parsed
    {"source": "events.jsonl", "message": "2 malformed lines skipped"}
  ],
  "agents": [                     // always 4, fixed order
    {
      "name": "frontend-dev",
      "state": "working",         // working|waiting|idle|no_signal|offline|blocked|review
      "since": "2026-12-08T01:10:02Z" | null,
      "reason": null | "string",
      "last_seen": "…Z" | null,   // latest last_seen of the agent's live entries
      "instances": 2,
      "working_instances": 2,
      "tool": {"name": "Edit", "detail": "Editing web/app.js", "started": "…Z" | null} | null,
      "tool_calls": 37 | null,
      "task": {"id": "TASK-002", "title": "…", "status": "in_progress"} | null,
      "recent_events": [FeedItem]  // ≤ 5, newest first
    }
  ],
  "tasks": [Task],                // tasks.json order; only the known task fields
  "events": [Event],              // valid events, file order (oldest first), the last 2000
  "activity": [Activity],         // valid activity lines, file order, the last 5000
  "timeline": [Segment]           // derived, see below
}
```

- `Task`: the fields listed in `.claude/team/README.md`. Missing fields are `null` (lists are
  `[]`, `attempts` is `0`).
- `Event`: `{"ts","agent","task_id": str|null,"type","message": str}`.
- `Activity`: `{"ts","agent","agent_id": str|null,"state","detail": str}`.
- `FeedItem`: `{"ts","source": "task"|"activity","agent","task_id": str|null,"kind","text"}`.
  - For a task event: `kind` is `type` and `text` is `message`.
  - For an activity line: `kind` is `state`, `text` is `detail` and `task_id` is `null`.
- `Segment`: `{"agent","agent_id","state": "working"|"waiting","start","end": str|null}`.
  - Activity lines are grouped by `agent_id` and sorted by `ts`. Every transition into `working` or
    `waiting` opens a segment, which ends at the next transition of the same `agent_id`.
  - The last segment is open (`end: null`) only while the matching live entry (an instance by id, or a lead
    session by id) is still `working`/`waiting` and not silent. Otherwise it ends at that entry's
    `last_seen`, or at `start` when there is no entry.
- When a limit truncates `events` or `activity`, a warning says so.

### `GET /api/stream` (SSE)

```
retry: 3000

event: state
data: <the /api/state JSON on one line>

: keep-alive

```

- Sends one `state` event right after connecting.
- Every second it compares `(mtime_ns, size)` of the five input files. A change sends a new
  `state` event.
- When the files are unchanged, the state is recomputed at least every 15 seconds, and a
  `state` event is sent if any agent's `state` changed (thresholds crossed with no file change).
- Sends a `: keep-alive` comment when nothing was sent for 15 seconds.
- A client disconnect ends that stream quietly, and other clients are unaffected.

## Python interface (used by the tests)

```python
# server/state.py
NO_SIGNAL_IDLE: timedelta; NO_SIGNAL_TOOL: timedelta; OFFLINE_AFTER: timedelta
def build_state(team_dir: Path, now: datetime | None = None) -> dict  # now: aware UTC; default = current time

# server/server.py
def default_team_dir(start: Path | None = None) -> Path
def make_server(team_dir: Path, port: int = 8095, *, poll_interval: float = 1.0,
                keepalive: float = 15.0) -> ThreadingHTTPServer       # binds 127.0.0.1; port 0 = free port
def main(argv: list[str] | None = None) -> int
```

The tests put `server/` on `sys.path` and import `state` and `server`.

## UI notes

- Mock mode: `/?mock=1` loads `web/mock-state.json` (a contract-shaped example), shows a
  visible "MOCK DATA" banner and opens no stream. It is for development only.
- Live mode uses `EventSource('/api/stream')`. On error it reconnects, and while disconnected
  it polls `/api/state` every 5 s.
- Durations tick every second from `since` against `server_now`, corrected for the client
  clock offset.
- All data goes through `textContent` and attributes, never `innerHTML`.
