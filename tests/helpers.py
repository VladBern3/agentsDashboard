"""Shared helpers for the agent dashboard tests. Stdlib only; temp dirs only."""

from __future__ import annotations

import http.client
import json
import socket
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = TOOL_DIR / "server"
WEB_DIR = TOOL_DIR / "web"
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import state as state_mod  # noqa: E402

import server as server_mod  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)
SENTINEL = "SENTINEL-LEAD-TOKEN-9f3a7c"


def iso(dt: datetime | None) -> str | None:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def ago(**kw: float) -> datetime:
    """A moment `kw` before NOW (e.g. ago(minutes=5))."""
    return NOW - timedelta(**kw)


def ts(**kw: float) -> str:
    return iso(ago(**kw))  # type: ignore[return-value]


def entry(state: str, **kw) -> dict:
    """Build a live entry. Datetime values are turned into ISO strings."""
    out: dict = {"state": state}
    for k, v in kw.items():
        out[k] = iso(v) if isinstance(v, datetime) else v
    return out


def tool(started: datetime | None, name: str = "Edit", detail: str = "Editing x") -> dict:
    return {"name": name, "detail": detail, "started": iso(started)}


def task(id: str, status: str = "in_progress", owner: str | None = None, **kw) -> dict:
    out = {"id": id, "title": f"Title {id}", "status": status, "owner": owner}
    for k, v in kw.items():
        out[k] = iso(v) if isinstance(v, datetime) else v
    return out


def act(
    agent: str, state: str, when: datetime, agent_id: str | None = None, detail: str = ""
) -> dict:
    return {"ts": iso(when), "agent": agent, "agent_id": agent_id, "state": state, "detail": detail}


def ev(agent: str, when: datetime, type_: str = "note", message: str = "m", task_id=None) -> dict:
    return {"ts": iso(when), "agent": agent, "task_id": task_id, "type": type_, "message": message}


class TeamDir:
    """A temporary team directory with writers for the five input files."""

    def __init__(self, root: Path) -> None:
        self.path = root

    def write_raw(self, name: str, data: bytes | str) -> None:
        if isinstance(data, str):
            data = data.encode("utf-8")
        (self.path / name).write_bytes(data)

    def live(self, leads: dict | None = None, instances: dict | None = None) -> None:
        doc = {"version": 1, "updated_at": ts(), "leads": leads or {}, "instances": instances or {}}
        self.write_raw("live.json", json.dumps(doc))

    def tasks(self, items: list) -> None:
        self.write_raw("tasks.json", json.dumps(items))

    def jsonl(self, name: str, rows: list) -> None:
        lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
        self.write_raw(name, "\n".join(lines) + "\n")

    def events(self, rows: list) -> None:
        self.jsonl("events.jsonl", rows)

    def activity(self, rows: list) -> None:
        self.jsonl("activity.jsonl", rows)

    def meta(self, doc: object) -> None:
        self.write_raw("meta.json", json.dumps(doc))

    def state(self, now: datetime = NOW) -> dict:
        return state_mod.build_state(self.path, now)

    def agent(self, name: str, now: datetime = NOW) -> dict:
        return next(a for a in self.state(now)["agents"] if a["name"] == name)


class TeamTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dash-test-")
        self.addCleanup(self._tmp.cleanup)
        self.team = TeamDir(Path(self._tmp.name))


# --- running server ----------------------------------------------------------------------------

DEFAULT_HOST = object()


class RunningServer:
    def __init__(self, team_dir: Path, poll_interval: float = 0.05, keepalive: float = 0.3) -> None:
        self.httpd = server_mod.make_server(
            team_dir, port=0, poll_interval=poll_interval, keepalive=keepalive
        )
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(self, method: str, path: str, host=DEFAULT_HOST, timeout: float = 5.0):
        """Tiny HTTP client. host=None sends no Host header; default is 127.0.0.1:<port>."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host is DEFAULT_HOST:
                host = f"127.0.0.1:{self.port}"
            if host is not None:
                conn.putheader("Host", host)
            conn.endheaders()
            resp = conn.getresponse()
            body = resp.read() if method != "HEAD" else b""
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, body
        finally:
            conn.close()

    def get_json(self, path: str = "/api/state") -> dict:
        status, _, body = self.request("GET", path)
        assert status == 200, status
        return json.loads(body)

    def stream(self, timeout: float = 5.0, host: str | None = None) -> SSEClient:
        return SSEClient(self.port, timeout, host)


class SSEClient:
    def __init__(self, port: int, timeout: float = 5.0, host: str | None = None) -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        host = host or f"127.0.0.1:{port}"
        self.sock.sendall(f"GET /api/stream HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        self.f = self.sock.makefile("rb")
        self.status_line = self.f.readline().decode().strip()
        self.headers: dict[str, str] = {}
        while True:
            line = self.f.readline().decode("utf-8").rstrip("\r\n")
            if not line:
                break
            k, _, v = line.partition(":")
            self.headers[k.strip().lower()] = v.strip()
        self.raw = b""

    def block(self) -> str | None:
        """Read one block (up to a blank line). None on EOF; TimeoutError on timeout."""
        lines: list[bytes] = []
        while True:
            try:
                line = self.f.readline()
            except TimeoutError as exc:
                raise TimeoutError("no SSE data") from exc
            if not line:
                return None
            self.raw += line
            if line in (b"\n", b"\r\n"):
                return b"".join(lines).decode("utf-8")
            lines.append(line)

    def next_block(self, kinds: tuple[str, ...]) -> tuple[str, str] | None:
        """Next (kind, payload) block where kind is an event name, 'comment' or 'retry'."""
        while True:
            blk = self.block()
            if blk is None:
                return None
            fields = [ln for ln in blk.split("\n") if ln]
            if fields and fields[0].startswith(":"):
                kind, payload = "comment", fields[0]
            elif fields and fields[0].startswith("retry:"):
                kind, payload = "retry", fields[0]
            else:
                kind = next((x[6:].strip() for x in fields if x.startswith("event:")), "message")
                payload = "\n".join(x[5:].lstrip(" ") for x in fields if x.startswith("data:"))
            if kind in kinds:
                return kind, payload

    def state(self) -> dict:
        got = self.next_block(("state",))
        assert got is not None, "stream ended"
        return json.loads(got[1])

    def close(self) -> None:
        try:
            self.f.close()
        finally:
            self.sock.close()


class ServerTestCase(TeamTestCase):
    keepalive = 0.3

    def start(self) -> RunningServer:
        srv = RunningServer(self.team.path, keepalive=self.keepalive)
        self.addCleanup(srv.stop)
        return srv

    def open_stream(self, srv: RunningServer, **kw) -> SSEClient:
        client = srv.stream(**kw)
        self.addCleanup(client.close)
        return client
