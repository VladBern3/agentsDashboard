"""Local read-only HTTP + SSE server for the agent dashboard. Stdlib only, never writes files."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import state  # noqa: E402

HOST = "127.0.0.1"
DEFAULT_PORT = 8095
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"

CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
_DISCONNECT = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)


# --- team directory discovery ----------------------------------------------------------------


def _read_line(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def default_team_dir(start: Path | None = None) -> Path:
    """`<git root>/.claude/team`; worktrees resolve to the primary checkout. No git process."""
    here = (start or Path.cwd()).resolve()
    for directory in (here, *here.parents):
        marker = directory / ".git"
        if marker.is_dir():
            return directory / ".claude" / "team"
        if marker.is_file():
            root = directory
            text = _read_line(marker) or ""
            if text.startswith("gitdir:"):
                gitdir = (directory / text[len("gitdir:") :].strip()).resolve()
                common = _read_line(gitdir / "commondir")
                common_dir = (gitdir / common).resolve() if common else gitdir
                if common_dir.name == ".git":
                    root = common_dir.parent
                elif gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    root = gitdir.parent.parent.parent
            return root / ".claude" / "team"
    return here / ".claude" / "team"


# --- server ----------------------------------------------------------------------------------


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows SO_REUSEADDR would allow two servers on one port

    team_dir: Path
    poll_interval: float
    keepalive: float

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.stopping = threading.Event()  # before bind: server_close() may run on failure
        super().__init__(*args, **kwargs)

    def shutdown(self) -> None:
        self.stopping.set()
        super().shutdown()

    def server_close(self) -> None:
        self.stopping.set()
        super().server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (*_DISCONNECT, OSError)):
            return
        super().handle_error(request, client_address)


def make_server(
    team_dir: Path,
    port: int = DEFAULT_PORT,
    *,
    poll_interval: float = 1.0,
    keepalive: float = 15.0,
) -> ThreadingHTTPServer:
    server = DashboardServer((HOST, port), Handler)
    server.team_dir = Path(team_dir).resolve()
    server.poll_interval = poll_interval
    server.keepalive = keepalive
    return server


def _signature(team_dir: Path) -> tuple[tuple[int, int] | None, ...]:
    result: list[tuple[int, int] | None] = []
    for name in state.INPUT_FILES:
        try:
            st = (team_dir / name).stat()
            result.append((st.st_mtime_ns, st.st_size))
        except OSError:
            result.append(None)
    return tuple(result)


def _agent_states(doc: dict[str, Any]) -> list[tuple[str, str]]:
    return [(a["name"], a["state"]) for a in doc["agents"]]


def _encode(doc: dict[str, Any]) -> str:
    return json.dumps(doc, ensure_ascii=True, separators=(",", ":"))


class Handler(BaseHTTPRequestHandler):
    server: DashboardServer
    server_version = "AgentDashboard"
    sys_version = ""

    # -- plumbing

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def _text(self, code: int, message: str, extra: dict[str, str] | None = None) -> None:
        body = (message + "\n").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        self._text(code, message or self.responses.get(code, ("error",))[0])

    def _host_allowed(self) -> bool:
        port = self.server.server_address[1]
        host = (self.headers.get("Host") or "").strip().lower()
        return host in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _method_not_allowed(self) -> None:
        if not self._host_allowed():
            self._text(403, "Forbidden")
            return
        self._text(405, "Method Not Allowed", {"Allow": "GET"})

    def __getattr__(self, name: str) -> Any:
        # Any HTTP method other than GET (HEAD, POST, OPTIONS, even unknown ones) -> 405.
        if name.startswith("do_") and name != "do_GET":
            return self._method_not_allowed
        raise AttributeError(name)

    # -- routing

    def do_GET(self) -> None:
        try:
            if not self._host_allowed():
                self._text(403, "Forbidden")
                return
            path = self.path.split("?", 1)[0].split("#", 1)[0]
            if path == "/api/state":
                self._send_state()
            elif path == "/api/stream":
                self._stream()
            elif path == "/api/" or path.startswith("/api/"):
                self._text(404, "Not Found")
            else:
                self._static(path)
        except _DISCONNECT:
            return

    def _send_state(self) -> None:
        body = _encode(state.build_state(self.server.team_dir)).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -- static files

    def _static(self, raw_path: str) -> None:
        target = self._resolve_static(raw_path)
        if target is None:
            self._text(404, "Not Found")
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._text(404, "Not Found")
            return
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES[target.suffix.lower()])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @staticmethod
    def _resolve_static(raw_path: str) -> Path | None:
        try:
            decoded = unquote(raw_path, errors="strict")
        except UnicodeDecodeError:
            return None
        if not decoded.startswith("/") or "\x00" in decoded or "\\" in decoded:
            return None
        parts = decoded.split("/")[1:]
        if parts == [""]:
            parts = ["index.html"]
        if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
            return None
        try:
            root = WEB_ROOT.resolve()
            candidate = root.joinpath(*parts).resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                return None
        except (OSError, ValueError):
            return None
        return candidate if candidate.suffix.lower() in CONTENT_TYPES else None

    # -- SSE

    def _send_raw(self, text: str) -> None:
        self.wfile.write(text.encode("utf-8"))
        self.wfile.flush()

    def _stream(self) -> None:
        srv = self.server
        team_dir = srv.team_dir
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self._send_raw("retry: 3000\n\n")
            signature = _signature(team_dir)
            doc = state.build_state(team_dir)
            self._send_raw(f"event: state\ndata: {_encode(doc)}\n\n")
            last_states = _agent_states(doc)
            last_sent = last_built = time.monotonic()
            while not srv.stopping.wait(srv.poll_interval):
                now = time.monotonic()
                current = _signature(team_dir)
                changed = current != signature
                if changed or now - last_built >= srv.keepalive:
                    signature = current
                    doc = state.build_state(team_dir)
                    last_built = now
                    agent_states = _agent_states(doc)
                    if changed or agent_states != last_states:
                        last_states = agent_states
                        self._send_raw(f"event: state\ndata: {_encode(doc)}\n\n")
                        last_sent = now
                        continue
                if now - last_sent >= srv.keepalive:
                    self._send_raw(": keep-alive\n\n")
                    last_sent = now
        except (*_DISCONNECT, OSError):
            return


# --- CLI -------------------------------------------------------------------------------------


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be an integer") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be 0-65535")
    return port


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Local read-only dashboard for a Claude agent team"
    )
    parser.add_argument(
        "--team-dir", type=Path, default=None, help="default: <git root>/.claude/team"
    )
    parser.add_argument("--port", type=_port, default=DEFAULT_PORT)
    args = parser.parse_args(argv)

    team_dir = (args.team_dir or default_team_dir()).resolve()
    try:
        server = make_server(team_dir, args.port)
    except OSError as exc:
        print(f"cannot listen on {HOST}:{args.port}: {exc}", file=sys.stderr)
        return 1
    print(f"Agent dashboard: http://{HOST}:{server.server_address[1]}/  (team dir: {team_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
