"""SSE stream: framing, change detection, keep-alive, time-driven flips, disconnects, shutdown."""

from __future__ import annotations

import contextlib
import io
import json
import socket
import struct
import threading
import time
import unittest
from datetime import UTC, datetime

from helpers import (
    SENTINEL,
    RunningServer,
    ServerTestCase,
    ago,
    entry,
    ev,
    state_mod,
    task,
)
from test_http import CSP, assert_security_headers


class StreamBasicsTest(ServerTestCase):
    def test_headers_and_framing(self):
        self.team.tasks([task("T1", "todo")])
        srv = self.start()
        c = self.open_stream(srv)
        self.assertIn("200", c.status_line)
        self.assertTrue(c.headers["content-type"].startswith("text/event-stream"))
        assert_security_headers(self, c.headers)
        self.assertEqual(c.headers["content-security-policy"], CSP)
        first = c.block()
        self.assertEqual(first, "retry: 3000\n")
        second = c.block()
        lines = second.split("\n")
        self.assertEqual(lines[0], "event: state")
        self.assertTrue(lines[1].startswith("data: "))
        self.assertEqual(len([ln for ln in lines if ln]), 2)  # a single data line
        doc = json.loads(lines[1][len("data: ") :])
        self.assertEqual(doc["tasks"][0]["id"], "T1")

    def test_first_state_equals_api_state_shape(self):
        self.team.tasks([task("T1", "todo", "backend-dev")])
        self.team.events([ev("backend-dev", ago(minutes=1))])
        srv = self.start()
        c = self.open_stream(srv)
        sse = c.state()
        api = srv.get_json()
        for doc in (sse, api):
            doc.pop("server_now")
        self.assertEqual(sse, api)

    def test_no_secrets_in_stream_bytes(self):
        self.team.meta({"milestone": "M", "lead_token": SENTINEL, "k": SENTINEL})
        srv = self.start()
        c = self.open_stream(srv)
        c.state()
        self.assertNotIn(SENTINEL.encode(), c.raw)
        self.assertNotIn(b"lead_token", c.raw)

    def test_bad_host_gets_403_not_a_stream(self):
        srv = self.start()
        c = srv.stream(host="evil.example")
        self.addCleanup(c.close)
        self.assertIn("403", c.status_line)
        assert_security_headers(self, c.headers)
        self.assertFalse(c.headers["content-type"].startswith("text/event-stream"))

    def test_post_to_stream_is_405(self):
        srv = self.start()
        self.assertEqual(srv.request("POST", "/api/stream")[0], 405)

    def test_works_with_localhost_host(self):
        srv = self.start()
        c = self.open_stream(srv, host=f"localhost:{srv.port}")
        self.assertIn("200", c.status_line)


class StreamUpdatesTest(ServerTestCase):
    def test_file_change_sends_new_state_event(self):
        srv = self.start()
        c = self.open_stream(srv)
        self.assertEqual(c.state()["tasks"], [])
        self.team.tasks([task("NEW", "todo")])
        self.assertEqual(c.state()["tasks"][0]["id"], "NEW")
        self.team.events([ev("backend-dev", ago(minutes=1), "x", "hello")])
        self.assertEqual(c.state()["events"][0]["message"], "hello")

    def test_each_input_file_triggers_update(self):
        srv = self.start()
        c = self.open_stream(srv)
        c.state()
        steps = {
            "tasks.json": lambda: self.team.tasks([task("A", "todo")]),
            "events.jsonl": lambda: self.team.events([ev("a", ago(minutes=1))]),
            "activity.jsonl": lambda: self.team.activity(
                [{"ts": "2026-12-08T10:00:00Z", "agent": "a", "state": "x"}]
            ),
            "live.json": lambda: self.team.live(
                leads={"L": entry("idle", last_seen=ago(seconds=1))}
            ),
            "meta.json": lambda: self.team.meta({"milestone": "MS"}),
        }
        for name, change in steps.items():
            change()
            doc = c.state()
            self.assertTrue(doc, name)
        self.assertEqual(doc["meta"]["milestone"], "MS")

    def test_file_deleted_triggers_update(self):
        self.team.tasks([task("A", "todo")])
        srv = self.start()
        c = self.open_stream(srv)
        self.assertEqual(len(c.state()["tasks"]), 1)
        (self.team.path / "tasks.json").unlink()
        self.assertEqual(c.state()["tasks"], [])

    def test_keep_alive_comment_when_idle_and_no_spurious_state(self):
        srv = self.start()
        c = self.open_stream(srv, timeout=5)
        c.block()  # retry
        c.block()  # first state
        seen = []
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            blk = c.block()
            seen.append(blk)
            if blk.startswith(": keep-alive"):
                break
        self.assertTrue(seen and seen[-1].startswith(": keep-alive"), seen)
        self.assertTrue(all(b.startswith(": keep-alive") for b in seen), seen)
        # and it keeps coming
        self.assertTrue(c.block().startswith(": keep-alive"))

    def test_time_only_threshold_flip_sends_state_event(self):
        # no file changes: the lead's last_seen ages past NO_SIGNAL_IDLE while the stream is open
        now = datetime.now(UTC).replace(microsecond=0)
        last_seen = now - state_mod.NO_SIGNAL_IDLE + (state_mod.timedelta(seconds=3))
        self.team.live(leads={"L": entry("working", since=now, last_seen=last_seen)})
        srv = self.start()
        c = self.open_stream(srv, timeout=10)
        first = c.state()
        self.assertEqual(first["agents"][0]["state"], "working")
        started = time.monotonic()
        second = c.state()  # next state event, comes only from the time-based recompute
        self.assertEqual(second["agents"][0]["state"], "no_signal")
        self.assertLess(time.monotonic() - started, 9)

    def test_unchanged_recompute_without_state_change_sends_no_event(self):
        self.team.live(leads={"L": entry("idle", since=ago(minutes=1), last_seen=ago(seconds=1))})
        srv = self.start()
        c = self.open_stream(srv, timeout=3)
        c.state()
        got = c.next_block(("state", "comment"))
        self.assertEqual(got[0], "comment")

    def test_second_client_gets_its_own_initial_state_and_updates(self):
        srv = self.start()
        a = self.open_stream(srv)
        a.state()
        self.team.tasks([task("X", "todo")])
        a.state()
        b = self.open_stream(srv)
        self.assertEqual(b.state()["tasks"][0]["id"], "X")
        self.team.tasks([task("Y", "todo")])
        self.assertEqual(a.state()["tasks"][0]["id"], "Y")
        self.assertEqual(b.state()["tasks"][0]["id"], "Y")


class StreamLifecycleTest(ServerTestCase):
    def test_client_disconnect_does_not_break_server(self):
        srv = self.start()
        a = srv.stream()
        a.state()
        a.close()
        # abortive close (RST) client
        r = srv.stream()
        r.state()
        r.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        r.close()
        b = self.open_stream(srv)
        b.state()
        # changes while the dead streams are still registered force failing writes
        for i in range(5):
            self.team.tasks([task(f"T{i}", "todo")])
            self.assertEqual(b.state()["tasks"][0]["id"], f"T{i}")
        self.assertEqual(srv.request("GET", "/api/state")[0], 200)

    def test_disconnect_before_first_event(self):
        srv = self.start()
        for _ in range(10):
            sock = socket.create_connection(("127.0.0.1", srv.port), timeout=3)
            sock.sendall(f"GET /api/stream HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n\r\n".encode())
            sock.close()
        self.assertEqual(srv.request("GET", "/api/state")[0], 200)

    def test_many_parallel_streams(self):
        srv = self.start()
        clients = [self.open_stream(srv) for _ in range(8)]
        for c in clients:
            c.state()
        self.team.tasks([task("P", "todo")])
        for c in clients:
            self.assertEqual(c.state()["tasks"][0]["id"], "P")

    def test_server_shutdown_ends_streams(self):
        srv = RunningServer(self.team.path, keepalive=0.3)
        self.addCleanup(srv.stop)
        c = srv.stream(timeout=5)
        self.addCleanup(c.close)
        c.state()
        started = time.monotonic()
        srv.stop()
        deadline = time.monotonic() + 5
        ended = False
        while time.monotonic() < deadline:
            try:
                if c.block() is None:
                    ended = True
                    break
            except (TimeoutError, OSError):
                break
        self.assertTrue(ended, "stream did not end after shutdown")
        self.assertLess(time.monotonic() - started, 5)

    def test_no_lingering_threads_after_stop(self):
        baseline = {t.ident for t in threading.enumerate()}
        srv = RunningServer(self.team.path, keepalive=0.3)
        clients = [srv.stream() for _ in range(3)]
        for c in clients:
            c.state()
        srv.stop()
        for c in clients:
            c.close()
        deadline = time.monotonic() + 5
        extra = []
        while time.monotonic() < deadline:
            extra = [t for t in threading.enumerate() if t.ident not in baseline and t.is_alive()]
            if not extra:
                break
            time.sleep(0.05)
        self.assertEqual(extra, [])

    def test_port_is_released_after_stop(self):
        srv = RunningServer(self.team.path)
        port = srv.port
        srv.stop()
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", port))

    # DEF-4: a busy port raises AttributeError('stopping') instead of OSError (server_close runs
    # inside TCPServer.__init__ before self.stopping exists), and main() only catches OSError.
    @unittest.expectedFailure
    def test_second_server_on_busy_port_raises_oserror(self):
        from helpers import server_mod

        srv = self.start()
        with self.assertRaises(OSError):
            server_mod.make_server(self.team.path, port=srv.port)

    @unittest.expectedFailure
    def test_main_reports_busy_port_and_returns_1(self):
        from helpers import server_mod

        srv = self.start()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = server_mod.main(["--team-dir", str(self.team.path), "--port", str(srv.port)])
        self.assertEqual(code, 1)
        self.assertIn("cannot listen", err.getvalue())


class StreamErrorTest(ServerTestCase):
    # DEF-3: a lone surrogate makes encode("utf-8") raise and kills the stream
    @unittest.expectedFailure
    def test_stream_survives_lone_surrogate_in_data(self):
        self.team.write_raw(
            "events.jsonl",
            '{"ts":"2026-12-08T10:00:00Z","agent":"a","type":"t","message":"x\\ud83dy"}\n',
        )
        srv = self.start()
        with contextlib.redirect_stderr(io.StringIO()):
            c = self.open_stream(srv, timeout=3)
            doc = c.state()
        self.assertEqual(len(doc["events"]), 1)


if __name__ == "__main__":
    unittest.main()
