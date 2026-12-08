"""Static checks of the web UI (web/) and its agreement with the server contract. Stdlib only."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import NOW, WEB_DIR, ServerTestCase  # noqa: E402
from make_demo import SCENARIOS, make_demo  # noqa: E402

CSP_PARTS = (
    "default-src 'self'",
    "frame-ancestors 'none'",
    "base-uri 'none'",
    "form-action 'none'",
)
ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
SVG_NS = "http://www.w3.org/2000/svg"

TOP_KEYS = [
    "schema_version",
    "server_now",
    "project",
    "meta",
    "empty",
    "warnings",
    "agents",
    "tasks",
    "events",
    "activity",
    "timeline",
]
AGENT_NAMES = ["team-lead", "frontend-dev", "backend-dev", "qa-engineer"]
AGENT_KEYS = {
    "name",
    "state",
    "since",
    "reason",
    "last_seen",
    "instances",
    "working_instances",
    "tool",
    "tool_calls",
    "task",
    "recent_events",
}
STATES = {"working", "waiting", "idle", "no_signal", "offline", "blocked", "review"}
TASK_STATUSES = {"todo", "in_progress", "blocked", "review", "testing", "merging", "done"} | {
    "failed",
    "cancelled",
}
TASK_KEYS = {
    "id",
    "title",
    "description",
    "owner",
    "priority",
    "status",
    "depends_on",
    "files",
    "branch",
    "worktree",
    "base_commit",
    "commit_sha",
    "acceptance_criteria",
    "verification",
    "blocker",
    "attempts",
    "created_at",
    "started_at",
    "updated_at",
    "completed_at",
}
TOOL_KEYS = {"name", "detail", "started"}
AGENT_TASK_KEYS = {"id", "title", "status"}
EVENT_KEYS = {"ts", "agent", "task_id", "type", "message"}
ACTIVITY_KEYS = {"ts", "agent", "agent_id", "state", "detail"}
FEED_KEYS = {"ts", "source", "agent", "task_id", "kind", "text"}
SEGMENT_KEYS = {"agent", "agent_id", "state", "start", "end"}
META_KEYS = {"milestone", "integration_branch"}
WARNING_KEYS = {"source", "message"}

# Fields the server produces that the UI deliberately does not read.
UI_IGNORED_AGENT = {"last_seen"}
UI_IGNORED_TOOL = {"started"}


def read(name: str) -> str:
    return (WEB_DIR / name).read_text(encoding="utf-8")


def strip_js_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return re.sub(r"(^|\s)//[^\n]*", r"\1", src)


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.script_bodies: list[str] = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        self._in_script = tag == "script"

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.script_bodies.append(data)


class ServedAssetsTest(ServerTestCase):
    def check(self, srv, path: str, ctype: str) -> bytes:
        status, headers, body = srv.request("GET", path)
        self.assertEqual(status, 200, path)
        self.assertEqual(headers["content-type"], ctype, path)
        self.assertEqual(headers["x-content-type-options"], "nosniff", path)
        self.assertEqual(headers["cache-control"], "no-store", path)
        for part in CSP_PARTS:
            self.assertIn(part, headers["content-security-policy"], path)
        self.assertTrue(body, path)
        return body

    def test_static_files_types_and_security_headers(self):
        srv = self.start()
        index = self.check(srv, "/", "text/html; charset=utf-8")
        self.assertEqual(index, (WEB_DIR / "index.html").read_bytes())
        self.check(srv, "/index.html", "text/html; charset=utf-8")
        self.assertEqual(
            self.check(srv, "/app.js", "text/javascript; charset=utf-8"),
            (WEB_DIR / "app.js").read_bytes(),
        )
        self.check(srv, "/app.css", "text/css; charset=utf-8")
        json.loads(self.check(srv, "/mock-state.json", "application/json; charset=utf-8"))

    def test_query_string_ignored_for_assets(self):
        srv = self.start()
        self.check(srv, "/app.js?v=1", "text/javascript; charset=utf-8")

    def test_every_web_file_is_reachable(self):
        srv = self.start()
        for f in WEB_DIR.iterdir():
            if f.is_file():
                status, _, body = srv.request("GET", "/" + f.name)
                self.assertEqual(status, 200, f.name)
                self.assertEqual(body, f.read_bytes(), f.name)


class IndexHtmlTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read("index.html")
        cls.p = _Collector()
        cls.p.feed(cls.html)

    def test_only_local_assets(self):
        refs = []
        for tag, attrs in self.p.tags:
            for k in ("src", "href", "action", "poster", "srcset", "data"):
                if attrs.get(k):
                    refs.append((tag, k, attrs[k]))
        self.assertTrue(refs)
        for tag, k, v in refs:
            self.assertNotRegex(v, r"^(?:[a-z][a-z0-9+.-]*:)?//", (tag, k, v))
            self.assertNotRegex(v, r"^[a-z][a-z0-9+.-]*:", (tag, k, v))
        self.assertNotRegex(self.html, r"https?://")
        self.assertNotIn("@import", self.html)
        self.assertEqual(
            sorted(v for t, k, v in refs if t in ("script", "link")), ["app.css", "app.js"]
        )

    def test_no_inline_script_style_or_handlers(self):
        scripts = [a for t, a in self.p.tags if t == "script"]
        self.assertEqual(len(scripts), 1)
        self.assertEqual(scripts[0].get("src"), "app.js")
        self.assertEqual("".join(self.p.script_bodies).strip(), "")
        self.assertEqual([t for t, _ in self.p.tags if t == "style"], [], "<style> block")
        for tag, attrs in self.p.tags:
            self.assertNotIn("style", attrs, f"style= on <{tag}>")
            for k in attrs:
                self.assertFalse(k.startswith("on"), f"{k}= on <{tag}>")
            for v in attrs.values():
                self.assertFalse((v or "").lower().startswith("javascript:"), tag)

    def test_required_landmarks_present(self):
        ids = [a["id"] for _, a in self.p.tags if "id" in a]
        self.assertEqual(len(ids), len(set(ids)), "duplicate ids")
        for needed in (
            "agents",
            "board",
            "timeline",
            "feed",
            "f-agent",
            "f-task",
            "f-kind",
            "panel",
            "panel-close",
            "empty",
            "warnings",
            "conn",
            "milestone",
            "branch",
            "updated",
            "project",
            "mock-banner",
        ):
            self.assertIn(needed, ids)
        self.assertIn("claude --agent team-lead", self.html)
        self.assertIn('lang="en"', self.html)
        for sc in ("hour", "day", "all"):
            self.assertIn(f'data-scale="{sc}"', self.html)

    def test_aria_references_resolve(self):
        ids = {a["id"] for _, a in self.p.tags if "id" in a}
        for tag, a in self.p.tags:
            for k in ("aria-labelledby", "aria-controls"):
                if a.get(k):
                    for ref in a[k].split():
                        self.assertIn(ref, ids, f"<{tag}> {k}={ref}")


class StaticScanTest(unittest.TestCase):
    def test_no_dangerous_sinks_in_js(self):
        files = sorted(WEB_DIR.glob("*.js"))
        self.assertTrue(files)
        for f in files:
            src = strip_js_comments(f.read_text(encoding="utf-8"))
            for pat in (
                r"\.innerHTML\b",
                r"\.outerHTML\b",
                r"insertAdjacentHTML",
                r"document\.write",
                r"\beval\s*\(",
                r"new\s+Function\b",
                r"\bFunction\s*\(",
                r"set(?:Timeout|Interval)\s*\(\s*['\"`]",
                r"\bsrcdoc\b",
                r"createContextualFragment",
                r"DOMParser",
                r"\.setAttribute\(\s*['\"]on",
                r"\bimportScripts\b",
                r"\bXMLHttpRequest\b",
            ):
                self.assertIsNone(re.search(pat, src), f"{f.name}: {pat}")

    def test_timers_get_functions(self):
        src = strip_js_comments(read("app.js"))
        calls = list(re.finditer(r"set(?:Timeout|Interval)\(\s*([^,)]+)", src))
        self.assertTrue(calls)
        for m in calls:
            arg = m.group(1).strip()
            self.assertTrue(arg.startswith("(") or arg in {"run", "openStream"}, arg)

    def test_no_external_urls_except_svg_namespace(self):
        for f in sorted(WEB_DIR.glob("*")):
            if f.suffix == ".json":
                continue
            src = f.read_text(encoding="utf-8")
            urls = re.findall(r"(?:https?:)?//[A-Za-z0-9][^\s'\"<>)]*", src)
            self.assertEqual([u for u in urls if u != SVG_NS], [], f.name)
        css = read("app.css")
        self.assertNotIn("@import", css)
        for m in re.finditer(r"url\(([^)]*)\)", css):
            self.assertTrue(m.group(1).strip("'\" ").startswith("#"), m.group(0))

    def test_network_calls_are_same_origin(self):
        src = read("app.js")
        for m in re.finditer(r"(?:fetch|EventSource)\(\s*'([^']*)'", src):
            self.assertNotRegex(m.group(1), r"^(?:[a-z]+:)?//")
        self.assertIn("new EventSource('/api/stream')", src)
        self.assertIn("'/api/state'", src)
        self.assertIn("POLL_MS = 5000", src)

    def test_css_honours_user_preferences(self):
        css = read("app.css")
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn(":focus-visible", css)
        self.assertIn("min-width: 1280px", css)
        self.assertNotRegex(css, r"outline:\s*(?:none|0)\b")


class MockStateContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = json.loads(read("mock-state.json"))

    def test_top_level_keys_exact(self):
        self.assertEqual(list(self.d), TOP_KEYS)
        self.assertEqual(self.d["schema_version"], 1)
        self.assertIsInstance(self.d["empty"], bool)
        self.assertEqual(set(self.d["meta"]), META_KEYS)
        self.assertIsInstance(self.d["project"], str)

    def test_agents(self):
        agents = self.d["agents"]
        self.assertEqual([a["name"] for a in agents], AGENT_NAMES)
        for a in agents:
            self.assertEqual(set(a), AGENT_KEYS, a["name"])
            self.assertIn(a["state"], STATES)
            self.assertIsInstance(a["instances"], int)
            self.assertIsInstance(a["working_instances"], int)
            self.assertIn(type(a["tool_calls"]), (int, type(None)))
            if a["tool"] is not None:
                self.assertEqual(set(a["tool"]), TOOL_KEYS)
            if a["task"] is not None:
                self.assertEqual(set(a["task"]), AGENT_TASK_KEYS)
            self.assertLessEqual(len(a["recent_events"]), 5)
            for f in a["recent_events"]:
                self.assertEqual(set(f), FEED_KEYS)
                self.assertIn(f["source"], ("task", "activity"))
            stamps = [f["ts"] for f in a["recent_events"]]
            self.assertEqual(stamps, sorted(stamps, reverse=True), "newest first")
        self.assertIsNone(agents[0]["task"], "lead has no task")

    def test_mock_shows_several_states(self):
        self.assertGreaterEqual(len({a["state"] for a in self.d["agents"]}), 3)

    def test_tasks(self):
        self.assertTrue(self.d["tasks"])
        statuses = set()
        for t in self.d["tasks"]:
            self.assertEqual(set(t), TASK_KEYS, t["id"])
            self.assertIn(t["status"], TASK_STATUSES)
            statuses.add(t["status"])
            for k in ("depends_on", "files", "acceptance_criteria", "verification"):
                self.assertIsInstance(t[k], list)
            self.assertIsInstance(t["attempts"], int)
        self.assertGreaterEqual(len(statuses), 4)

    def test_events_activity_segments_warnings(self):
        self.assertTrue(self.d["events"] and self.d["activity"] and self.d["timeline"])
        for e in self.d["events"]:
            self.assertEqual(set(e), EVENT_KEYS)
        for a in self.d["activity"]:
            self.assertEqual(set(a), ACTIVITY_KEYS)
        for g in self.d["timeline"]:
            self.assertEqual(set(g), SEGMENT_KEYS)
            self.assertIn(g["state"], ("working", "waiting"))
            self.assertIn(g["agent"], AGENT_NAMES)
        for w in self.d["warnings"]:
            self.assertEqual(set(w), WARNING_KEYS)

    def test_iso_z_timestamps(self):
        times = [self.d["server_now"]]
        for a in self.d["agents"]:
            times += [a["since"], a["last_seen"]]
            if a["tool"]:
                times.append(a["tool"]["started"])
            times += [f["ts"] for f in a["recent_events"]]
        for t in self.d["tasks"]:
            times += [t[k] for k in ("created_at", "started_at", "updated_at", "completed_at")]
        times += [e["ts"] for e in self.d["events"]] + [a["ts"] for a in self.d["activity"]]
        for g in self.d["timeline"]:
            times += [g["start"], g["end"]]
        self.assertTrue([t for t in times if t is not None])
        for t in times:
            if t is not None:
                self.assertRegex(t, ISO_Z)

    def test_events_and_activity_chronological(self):
        for key in ("events", "activity"):
            stamps = [e["ts"] for e in self.d[key]]
            self.assertEqual(stamps, sorted(stamps), key)


def _shapes(doc: dict) -> dict:
    return {
        "top": set(doc),
        "agent": set(doc["agents"][0]),
        "task": set(doc["tasks"][0]),
        "event": set(doc["events"][0]),
        "activity": set(doc["activity"][0]),
        "segment": set(doc["timeline"][0]),
    }


class UiServerContractTest(unittest.TestCase):
    """Every property app.js reads exists in a real build_state() output, and vice versa."""

    DOM = {
        "className",
        "textContent",
        "setAttribute",
        "appendChild",
        "key",
        "classList",
        "dataset",
        "title",
        "type",
        "hidden",
        "value",
        "firstChild",
        "target",
        "preventDefault",
        "data",
    }

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="dash-web-")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.js = strip_js_comments(read("app.js"))

    def real(self, scenario: str = "main") -> dict:
        from helpers import state_mod

        out = Path(self._tmp.name) / scenario
        if not out.exists():
            make_demo(out, scenario, NOW)
        return state_mod.build_state(out, NOW)

    def reads(self, var: str) -> set[str]:
        found = set(re.findall(rf"(?<![\w.$]){var}\.([A-Za-z_]\w*)", self.js))
        return found - self.DOM

    def test_real_state_shapes_match_spec(self):
        st = self.real()
        self.assertEqual(list(st), TOP_KEYS)
        self.assertEqual([a["name"] for a in st["agents"]], AGENT_NAMES)
        sh = _shapes(st)
        self.assertEqual(sh["agent"], AGENT_KEYS)
        self.assertEqual(sh["task"], TASK_KEYS)
        self.assertEqual(sh["event"], EVENT_KEYS)
        self.assertEqual(sh["activity"], ACTIVITY_KEYS)
        self.assertEqual(sh["segment"], SEGMENT_KEYS)
        self.assertEqual(set(st["meta"]), META_KEYS)

    def test_mock_and_real_have_identical_shapes(self):
        mock = json.loads(read("mock-state.json"))
        real = self.real()
        self.assertEqual(_shapes(mock), _shapes(real))
        feeds_m = [f for a in mock["agents"] for f in a["recent_events"]]
        feeds_r = [f for a in real["agents"] for f in a["recent_events"]]
        self.assertEqual({frozenset(f) for f in feeds_m}, {frozenset(f) for f in feeds_r})

    def test_every_field_the_ui_reads_is_produced(self):
        sh = _shapes(self.real())
        checks = {
            "top-level (s.)": (self.reads("s"), sh["top"]),
            "agent or activity (a.)": (self.reads("a"), sh["agent"] | sh["activity"]),
            "agent.tool (tool.)": (self.reads("tool"), TOOL_KEYS),
            "agent.task (a.task.)": (set(re.findall(r"a\.task\.(\w+)", self.js)), AGENT_TASK_KEYS),
            "task (t.)": (self.reads("t") - {"a", "b"}, sh["task"]),
            "event (e.)": (self.reads("e") - {"t"}, sh["event"]),
            "event via x.e.": (set(re.findall(r"x\.e\.(\w+)", self.js)), sh["event"]),
            "segment (g.)": (self.reads("g"), sh["segment"]),
            "segment via sg.g.": (set(re.findall(r"sg\.g\.(\w+)", self.js)), sh["segment"]),
            "feed item (it.)": (self.reads("it") - {"t"}, FEED_KEYS),
            "meta": (set(re.findall(r"(?<![\w.])meta\.(\w+)", self.js)) - self.DOM, META_KEYS),
        }
        for label, (used, produced) in checks.items():
            self.assertTrue(used, f"{label}: nothing found, is the regex out of date?")
            self.assertEqual(used - produced, set(), f"UI reads fields the server lacks: {label}")

    def test_ui_reads_every_required_card_field(self):
        agent_fields = self.reads("a") | set(re.findall(r"a\.task\.(\w+)", self.js))
        self.assertEqual(
            AGENT_KEYS - agent_fields - UI_IGNORED_AGENT, set(), "card fields the UI never reads"
        )
        self.assertTrue({"detail", "name"} <= self.reads("tool"))
        panel = self.js[self.js.index("function renderPanel") : self.js.index("const TL =")]
        for k in sorted(TASK_KEYS):
            self.assertRegex(panel, rf"\bt\.{k}\b|'{k}'", f"detail panel never shows task.{k}")

    def test_documented_ui_ignored_fields(self):
        # informational: produced by the server, not read by the UI (spec shows no such field)
        for k in UI_IGNORED_AGENT:
            self.assertNotIn(k, self.reads("a"))
        for k in UI_IGNORED_TOOL:
            self.assertNotIn(k, self.reads("tool"))

    def test_ui_handles_every_state_status_and_event_type(self):
        st_block = self.js[self.js.index("const STATES") : self.js.index("const COLUMNS")]
        for s in STATES:
            self.assertRegex(st_block, rf"\b{s}:")
        cols = self.js[self.js.index("const COLUMNS") : self.js.index("const KIND_STATUS")]
        for s in sorted(TASK_STATUSES):
            self.assertIn(f"'{s}'", cols)
        icons = self.js[self.js.index("const KIND_ICON") : self.js.index("const CONN")]
        for t in ("task_created", "task_started", "blocked", "review_requested", "merged", "done"):
            self.assertRegex(icons, rf"\b{t}:")
        # event types are free-form (the demo uses status_changed): unknown ones need a fallback
        self.assertIn("KIND_ICON[kind] || ", self.js)

    def test_all_demo_scenarios_produce_ui_known_values(self):
        for sc in SCENARIOS:
            st = self.real(sc)
            for a in st["agents"]:
                self.assertIn(a["state"], STATES, (sc, a["name"]))
            for t in st["tasks"]:
                self.assertIn(t["status"], TASK_STATUSES)


if __name__ == "__main__":
    unittest.main()
