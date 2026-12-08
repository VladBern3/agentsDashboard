"""HTTP behaviour: routing, static files, traversal, methods, Host guard, headers, escaping."""

from __future__ import annotations

import contextlib
import io
import json
import socket
import unittest

from helpers import (
    SENTINEL,
    WEB_DIR,
    ServerTestCase,
    act,
    ago,
    entry,
    ev,
    server_mod,
    task,
    tool,
)

CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def assert_security_headers(tc: unittest.TestCase, headers: dict, label: str = "") -> None:
    tc.assertEqual(headers.get("content-security-policy"), CSP, label)
    tc.assertEqual(headers.get("cache-control"), "no-store", label)
    tc.assertEqual(headers.get("x-content-type-options"), "nosniff", label)


class RoutingTest(ServerTestCase):
    def test_binds_loopback_only(self):
        srv = self.start()
        self.assertEqual(srv.httpd.server_address[0], "127.0.0.1")
        self.assertEqual(server_mod.HOST, "127.0.0.1")

    def test_root_serves_index_html(self):
        srv = self.start()
        status, headers, body = srv.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(body, (WEB_DIR / "index.html").read_bytes())
        self.assertEqual(headers["content-length"], str(len(body)))
        assert_security_headers(self, headers)
        status, _, body2 = srv.request("GET", "/index.html")
        self.assertEqual((status, body2), (200, body))

    def test_static_files_and_content_types(self):
        srv = self.start()
        expected = {
            "/app.css": "text/css; charset=utf-8",
            "/app.js": "text/javascript; charset=utf-8",
            "/mock-state.json": "application/json; charset=utf-8",
            "/index.html": "text/html; charset=utf-8",
        }
        for path, ctype in expected.items():
            status, headers, body = srv.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertEqual(headers["content-type"], ctype, path)
            self.assertEqual(body, (WEB_DIR / path[1:]).read_bytes(), path)
            assert_security_headers(self, headers, path)

    def test_mock_state_is_valid_json(self):
        srv = self.start()
        _, _, body = srv.request("GET", "/mock-state.json")
        self.assertEqual(json.loads(body)["schema_version"], 1)

    def test_content_type_table_matches_contract(self):
        types = {k: v.split(";")[0] for k, v in server_mod.CONTENT_TYPES.items()}
        self.assertEqual(set(types), {".html", ".css", ".js", ".json", ".svg", ".png", ".ico"})
        self.assertEqual(types[".svg"], "image/svg+xml")
        self.assertEqual(types[".png"], "image/png")
        self.assertIn(types[".ico"], ("image/x-icon", "image/vnd.microsoft.icon"))

    def test_query_strings_ignored(self):
        srv = self.start()
        for path in ("/?x=1", "/?", "/index.html?a=b&c=d", "/app.css?v=3", "/?/../../x"):
            status, _, _ = srv.request("GET", path)
            self.assertEqual(status, 200, path)
        status, headers, body = srv.request("GET", "/api/state?pretty=1&x=../..")
        self.assertEqual(
            (status, headers["content-type"]), (200, "application/json; charset=utf-8")
        )
        json.loads(body)
        # query on an unknown path stays 404
        self.assertEqual(srv.request("GET", "/nope?index.html")[0], 404)

    def test_api_state(self):
        self.team.tasks([task("T1", "todo")])
        srv = self.start()
        status, headers, body = srv.request("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json; charset=utf-8")
        self.assertEqual(headers["content-length"], str(len(body)))
        assert_security_headers(self, headers)
        doc = json.loads(body.decode("utf-8"))
        self.assertEqual(doc["tasks"][0]["id"], "T1")
        self.assertEqual([a["name"] for a in doc["agents"]][0], "team-lead")
        self.assertNotIn(b"\n", body)  # compact encoding

    def test_api_state_reflects_changes_on_each_request(self):
        srv = self.start()
        self.assertEqual(srv.get_json()["tasks"], [])
        self.team.tasks([task("T9", "todo")])
        self.assertEqual(srv.get_json()["tasks"][0]["id"], "T9")

    def test_traversal_and_odd_paths_are_404(self):
        srv = self.start()
        paths = [
            "/../server/state.py",
            "/..",
            "/../",
            "/..%2fserver/state.py",
            "/%2e%2e/server/state.py",
            "/%2e%2e%2fserver%2fstate.py",
            "/%2E%2E/README.md",
            "/.%2e/README.md",
            "/%252e%252e/README.md",
            "/....//README.md",
            "/sub/../../README.md",
            "/..%5cREADME.md",
            "/%5c..%5cREADME.md",
            "/%5cwindows%5cwin.ini",
            "/a%5cb",
            "/C:/Windows/win.ini",
            "/C%3A/Windows/win.ini",
            "/c:\\windows\\win.ini",
            "/index.html:x",
            "/app.css::$DATA",
            "//etc/passwd",
            "/index.html%00.png",
            "/index.html%00",
            "/%00",
            "/app.css/",
            "/index.html/",
            "/./index.html",
            "/sub/./index.html",
            "/%c0%ae%c0%ae/README.md",
            "/%ff",
            "/%",
            "/%zz",
            "/README.md",
            "/../README.md",
            "/web",
            "/web/",
            "/nope",
            "/nope.css",
            "/.git/config",
            "/.hidden",
            "/app",
            "/server.py",
            "/state.py",
            "/?",
            "/api",
            "/Api/state",
            "http://127.0.0.1/../../x",
            "*",
            "x",
        ]
        for path in paths:
            if path in ("/?",):
                continue
            with self.subTest(path=path):
                try:
                    status, headers, body = srv.request("GET", path)
                except Exception as exc:  # a dropped connection is also a failure here
                    self.fail(f"{path!r}: {exc!r}")
                self.assertIn(status, (404, 400), path)
                if status == 404:
                    self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
                    self.assertLess(len(body), 100)
                assert_security_headers(self, headers, path)

    def test_traversal_never_leaks_python_source(self):
        srv = self.start()
        for path in ("/..%2fserver%2fstate.py", "/%2e%2e/server/state.py", "/../server/state.py"):
            _, _, body = srv.request("GET", path)
            self.assertNotIn(b"def build_state", body, path)

    def test_unknown_api_paths_404(self):
        srv = self.start()
        for path in (
            "/api/",
            "/api/x",
            "/api/state/",
            "/api/state/x",
            "/api/stream/",
            "/api/../api/x",
            "/api/state.json",
            "/api/STATE",
        ):
            status, headers, _ = srv.request("GET", path)
            self.assertEqual(status, 404, path)
            assert_security_headers(self, headers, path)

    def test_methods_other_than_get_are_405_with_allow(self):
        srv = self.start()
        for method in (
            "POST",
            "HEAD",
            "OPTIONS",
            "PUT",
            "DELETE",
            "PATCH",
            "TRACE",
            "CONNECT",
            "FOO",
        ):
            for path in ("/", "/api/state", "/api/stream", "/nope", "/api/x"):
                status, headers, body = srv.request(method, path)
                self.assertEqual(status, 405, f"{method} {path}")
                self.assertEqual(headers.get("allow"), "GET", f"{method} {path}")
                assert_security_headers(self, headers, f"{method} {path}")
                if method != "HEAD":
                    self.assertLess(len(body), 100)

    def test_post_with_body_still_405_and_connection_survives_server(self):
        srv = self.start()
        sock = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        self.addCleanup(sock.close)
        payload = b"x" * 1000
        sock.sendall(
            f"POST /api/state HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n"
            f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
            + payload
        )
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
        self.assertTrue(
            data.startswith(b"HTTP/1.0 405") or data.startswith(b"HTTP/1.1 405"), data[:30]
        )
        self.assertEqual(srv.request("GET", "/api/state")[0], 200)

    def test_host_header_guard(self):
        srv = self.start()
        p = srv.port
        for host in (f"127.0.0.1:{p}", f"localhost:{p}", f"LOCALHOST:{p}"):
            self.assertEqual(srv.request("GET", "/api/state", host=host)[0], 200, host)
        bad = [
            None,
            "",
            "evil.example",
            f"evil.example:{p}",
            "127.0.0.1",
            "localhost",
            f"127.0.0.1:{p + 1}",
            f"localhost:{p + 1}",
            f"127.0.0.1.evil.com:{p}",
            f"evil.com:{p}@127.0.0.1:{p}",
            f"[::1]:{p}",
            f"0.0.0.0:{p}",
            f"127.0.0.1:{p}.evil.com",
            f"127.0.0.2:{p}",
        ]
        for host in bad:
            for path in ("/", "/api/state", "/api/stream", "/app.js", "/nope"):
                status, headers, _ = srv.request("GET", path, host=host)
                self.assertEqual(status, 403, f"{host!r} {path}")
                assert_security_headers(self, headers, f"{host!r} {path}")

    def test_bad_host_on_non_get_is_403(self):
        srv = self.start()
        status, headers, _ = srv.request("POST", "/api/state", host="evil.example")
        self.assertEqual(status, 403)
        assert_security_headers(self, headers)

    def test_malformed_requests_do_not_kill_server(self):
        srv = self.start()
        for raw in (
            b"GARBAGE\r\n\r\n",
            b"GET\r\n\r\n",
            b"\x00\x01\x02\r\n\r\n",
            b"GET / HTTP/9.9\r\n\r\n",
            b"GET /" + b"a" * 100000 + b" HTTP/1.1\r\n\r\n",
            b"GET / HTTP/1.1\r\n" + b"X: y\r\n" * 5000 + b"\r\n",
        ):
            sock = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
            try:
                sock.sendall(raw)
                with contextlib.suppress(OSError):
                    sock.recv(65536)
            finally:
                sock.close()
        self.assertEqual(srv.request("GET", "/api/state")[0], 200)

    def test_error_responses_carry_headers_for_server_generated_errors(self):
        srv = self.start()
        sock = socket.create_connection(("127.0.0.1", srv.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(b"GARBAGE\r\n\r\n")
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
        lowered = data.lower()
        self.assertIn(b"x-content-type-options: nosniff", lowered)
        self.assertIn(b"content-security-policy:", lowered)

    def test_no_server_version_disclosure(self):
        srv = self.start()
        _, headers, _ = srv.request("GET", "/api/state")
        self.assertNotIn("python", headers.get("server", "").lower())


class EscapingTest(ServerTestCase):
    HOSTILE = [
        "<script>alert(1)</script>",
        "</script><img src=x onerror=alert(1)>",
        "\"double\" 'single' `back` \\ backslash \\u0041",
        "line separators \u2028 \u2029 \u0085 end",
        "new\nline\r\nand\ttab\x00nul\x1f",
        "emoji \U0001f600 \U0001f1e8\U0001f1ff \u00e9\u4e2d\u6587",
        "x" * 300000,
        "{{7*7}} ${7*7} %s %d",
        "data: injected\n\nevent: state\ndata: {}",
        ": comment\r\nretry: 1",
    ]

    def setup_hostile(self):
        t = []
        evs = []
        acts = []
        for i, s in enumerate(self.HOSTILE):
            t.append(dict(task(f"T{i}", "todo", "backend-dev", description=s), title=s, blocker=s))
            evs.append(ev("backend-dev", ago(minutes=100 - i), s, s, f"T{i}"))
            acts.append(act("backend-dev", "working", ago(minutes=100 - i), f"I{i}", s))
        self.team.tasks(t)
        self.team.events(evs)
        self.team.activity(acts)
        self.team.live(
            leads={
                "L": entry(
                    "working",
                    last_seen=ago(seconds=1),
                    tool=tool(ago(seconds=2), self.HOSTILE[0], self.HOSTILE[3]),
                )
            },
            instances={
                "I": entry(
                    "working",
                    agent_type="backend-dev",
                    last_seen=ago(seconds=1),
                    tool=tool(ago(seconds=1), self.HOSTILE[1], self.HOSTILE[4]),
                )
            },
        )

    def check_doc(self, doc: dict) -> None:
        for i, s in enumerate(self.HOSTILE):
            self.assertEqual(doc["tasks"][i]["title"], s)
            self.assertEqual(doc["tasks"][i]["description"], s)
            self.assertEqual(doc["events"][i]["message"], s)
            self.assertEqual(doc["events"][i]["type"], s)
            self.assertEqual(doc["activity"][i]["detail"], s)
        lead = doc["agents"][0]["tool"]
        self.assertEqual((lead["name"], lead["detail"]), (self.HOSTILE[0], self.HOSTILE[3]))
        be = next(a for a in doc["agents"] if a["name"] == "backend-dev")
        self.assertEqual(
            (be["tool"]["name"], be["tool"]["detail"]), (self.HOSTILE[1], self.HOSTILE[4])
        )
        self.assertEqual(len(be["recent_events"]), 5)

    def test_state_endpoint_round_trips_exact_strings(self):
        self.setup_hostile()
        srv = self.start()
        status, _, body = srv.request("GET", "/api/state")
        self.assertEqual(status, 200)
        body.decode("utf-8")  # valid UTF-8
        self.check_doc(json.loads(body))

    def test_sse_data_is_one_line_and_exact(self):
        self.setup_hostile()
        srv = self.start()
        client = self.open_stream(srv, timeout=10)
        got = client.next_block(("state",))
        self.assertIsNotNone(got)
        self.assertNotIn(b"\r", client.raw)
        self.assertNotIn("\n", got[1])
        self.assertNotIn("\r", got[1])
        # exactly: retry block + one state block (event line + one data line)
        lines = [ln for ln in client.raw.decode("utf-8").split("\n") if ln]
        self.assertEqual([ln.split(":")[0] for ln in lines], ["retry", "event", "data"])
        self.check_doc(json.loads(got[1]))

    def test_invalid_utf8_surrogate_in_input_is_handled(self):
        # DEF-3: a lone surrogate (valid JSON escape) makes .encode("utf-8") raise
        self.team.write_raw(
            "events.jsonl",
            '{"ts":"2026-12-08T10:00:00Z","agent":"a","type":"t","message":"x\\ud83dy"}\n',
        )
        srv = self.start()
        with contextlib.redirect_stderr(io.StringIO()):
            status, _, body = srv.request("GET", "/api/state")
        self.assertEqual(status, 200)
        json.loads(body)

    test_invalid_utf8_surrogate_in_input_is_handled = unittest.expectedFailure(  # DEF-3
        test_invalid_utf8_surrogate_in_input_is_handled
    )


class SecretTest(ServerTestCase):
    def test_meta_secrets_absent_from_state_bytes(self):
        self.team.meta(
            {"milestone": "M1", "integration_branch": "b", "lead_token": SENTINEL, "x": SENTINEL}
        )
        self.team.tasks([task("T", "todo")])
        srv = self.start()
        _, _, body = srv.request("GET", "/api/state")
        self.assertNotIn(SENTINEL.encode(), body)
        self.assertNotIn(b"lead_token", body)
        self.assertEqual(json.loads(body)["meta"], {"milestone": "M1", "integration_branch": "b"})


if __name__ == "__main__":
    unittest.main()
