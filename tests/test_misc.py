"""Independence scan, default_team_dir, demo data, and test hygiene."""

from __future__ import annotations

import ast
import contextlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from helpers import SERVER_DIR, WEB_DIR, TeamTestCase, server_mod, state_mod
from make_demo import LEAD_TOKEN, SCENARIOS, make_demo

FORBIDDEN_CALL_ATTRS = {
    "write_text",
    "write_bytes",
    "mkdir",
    "makedirs",
    "touch",
    "unlink",
    "rmdir",
    "rmtree",
    "rename",
    "renames",
    "symlink_to",
    "hardlink_to",
    "chmod",
    "truncate",
    "remove",
    "removedirs",
    "system",
    "popen",
    "Popen",
    "run",
    "call",
    "check_call",
    "check_output",
    "spawn",
    "execv",
    "execl",
    "copy",
    "copyfile",
    "copy2",
    "move",
    "writelines",
    "mkstemp",
    "mkdtemp",
}
FORBIDDEN_MODULES = {"subprocess", "shutil", "ctypes", "pty", "multiprocessing"}


class IndependenceTest(unittest.TestCase):
    def sources(self):
        files = sorted(SERVER_DIR.glob("*.py"))
        self.assertTrue(files)
        return files

    def test_imports_are_stdlib_or_state_only(self):
        for path in self.sources():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 0, f"{path.name}: relative import")
                    mods = [node.module or ""]
                else:
                    continue
                for mod in mods:
                    top = mod.split(".")[0]
                    ok = top in sys.stdlib_module_names or top in {"state", "__future__"}
                    self.assertTrue(ok, f"{path.name}: import {mod!r} is not stdlib/state")
                    self.assertNotIn(top, FORBIDDEN_MODULES, f"{path.name}: {mod}")

    def test_no_subprocess_or_file_writing_calls(self):
        for path in self.sources():
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("subprocess", text, path.name)
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if isinstance(func, ast.Attribute):
                    self.assertNotIn(func.attr, FORBIDDEN_CALL_ATTRS, f"{path.name}:{node.lineno}")
                    if func.attr == "open":
                        self.fail(f"{path.name}:{node.lineno}: open() call: review the mode")
                elif isinstance(func, ast.Name):
                    self.assertNotIn(func.id, {"exec", "eval", "compile", "__import__"}, path.name)
                    if func.id == "open":
                        mode = ""
                        if len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                            mode = str(node.args[1].value)
                        for kw in node.keywords:
                            if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                                mode = str(kw.value.value)
                        self.assertFalse(set(mode) & set("wax+"), f"{path.name}:{node.lineno}")

    def test_no_references_to_the_host_project(self):
        pattern = re.compile(r"\b(backend|frontend|teamctl|activity\.py)\b", re.IGNORECASE)
        for path in self.sources():
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                hits = [h for h in pattern.findall(code)]
                # agent names such as "frontend-dev" are data, not imports
                hits = [h for h in hits if f"{h}-dev" not in code]
                self.assertEqual(hits, [], f"{path.name}:{lineno}: {line.strip()}")

    def test_web_has_no_external_urls_or_innerhtml(self):
        for path in sorted(WEB_DIR.iterdir()):
            if path.suffix not in {".html", ".css", ".js"}:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(?i)\b(?:src|href)\s*=\s*[\"']https?://", path.name)
            self.assertNotRegex(text, r"(?i)url\(\s*[\"']?https?://", path.name)
            self.assertNotIn("innerHTML", text, path.name)
            self.assertNotIn("insertAdjacentHTML", text, path.name)
            self.assertNotIn("document.write", text, path.name)
            self.assertNotRegex(text, r"\beval\(", path.name)


class DefaultTeamDirTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dash-dtd-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def test_normal_repo(self):
        repo = self.root / "repo"
        (repo / ".git").mkdir(parents=True)
        deep = repo / "a" / "b"
        deep.mkdir(parents=True)
        want = repo / ".claude" / "team"
        self.assertEqual(server_mod.default_team_dir(repo), want)
        self.assertEqual(server_mod.default_team_dir(deep), want)

    def test_nested_repo_uses_nearest_git(self):
        outer = self.root / "outer"
        inner = outer / "inner"
        (outer / ".git").mkdir(parents=True)
        (inner / ".git").mkdir(parents=True)
        self.assertEqual(server_mod.default_team_dir(inner), inner / ".claude" / "team")

    def make_worktree(self, with_commondir=True, relative=False):
        main = self.root / "main"
        gitdir = main / ".git" / "worktrees" / "agent-x"
        gitdir.mkdir(parents=True)
        if with_commondir:
            (gitdir / "commondir").write_text("../..\n", encoding="utf-8")
        wt = main / ".claude" / "worktrees" / "agent-x"
        (wt / "sub").mkdir(parents=True)
        target = "../../../.git/worktrees/agent-x" if relative else gitdir.as_posix()
        (wt / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
        return main, wt

    def test_worktree_resolves_to_primary_checkout(self):
        for with_commondir in (True, False):
            for relative in (False, True):
                with self.subTest(commondir=with_commondir, relative=relative):
                    main, wt = self.make_worktree(with_commondir, relative)
                    expected = main / ".claude" / "team"
                    self.assertEqual(server_mod.default_team_dir(wt), expected)
                    self.assertEqual(server_mod.default_team_dir(wt / "sub"), expected)
                    # reset
                    shutil.rmtree(self.root / "main")

    def test_worktree_commondir_points_at_dot_git(self):
        main, wt = self.make_worktree()
        self.assertEqual(
            server_mod.default_team_dir(wt).resolve(), (main / ".claude" / "team").resolve()
        )

    def test_garbage_git_file_falls_back_to_its_directory(self):
        d = self.root / "weird"
        d.mkdir()
        (d / ".git").write_text("not a gitdir line", encoding="utf-8")
        self.assertEqual(server_mod.default_team_dir(d), d / ".claude" / "team")

    def test_git_file_with_missing_gitdir_does_not_raise(self):
        d = self.root / "gone"
        d.mkdir()
        (d / ".git").write_text("gitdir: ../nowhere/.git/worktrees/x\n", encoding="utf-8")
        result = server_mod.default_team_dir(d)
        self.assertEqual(result.name, "team")

    def test_no_repo(self):
        for parent in (self.root, *self.root.parents):
            if (parent / ".git").exists():
                self.skipTest("temp dir is inside a git checkout")
        d = self.root / "plain" / "x"
        d.mkdir(parents=True)
        self.assertEqual(server_mod.default_team_dir(d), d / ".claude" / "team")

    def test_default_start_is_cwd(self):
        self.assertEqual(server_mod.default_team_dir().name, "team")


class CliTest(unittest.TestCase):
    def test_bad_port_values_rejected(self):
        for bad in ("abc", "-1", "70000", ""):
            with self.subTest(port=bad), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    server_mod.main(["--port", bad])
                self.assertEqual(cm.exception.code, 2)

    def test_defaults(self):
        self.assertEqual(server_mod.DEFAULT_PORT, 8095)


class DemoDataTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="dash-demo-")
        self.addCleanup(self._tmp.cleanup)

    def test_scenarios_show_the_intended_states(self):
        for scenario, expected in SCENARIOS.items():
            with self.subTest(scenario=scenario):
                out = make_demo(Path(self._tmp.name) / scenario, scenario)
                st = state_mod.build_state(out)
                got = {a["name"]: a["state"] for a in st["agents"]}
                self.assertEqual(got, expected)
                self.assertEqual(st["warnings"], [])
                self.assertFalse(st["empty"])

    def test_main_scenario_details(self):
        out = make_demo(Path(self._tmp.name) / "m", "main")
        st = state_mod.build_state(out)
        agents = {a["name"]: a for a in st["agents"]}
        fe = agents["frontend-dev"]
        self.assertEqual((fe["instances"], fe["working_instances"]), (2, 2))
        self.assertIsNotNone(fe["tool"])
        self.assertEqual(fe["tool_calls"], 37 + 12)
        self.assertEqual(agents["backend-dev"]["state"], "blocked")
        self.assertTrue(agents["backend-dev"]["reason"])
        self.assertEqual(agents["qa-engineer"]["reason"], "testing")
        self.assertEqual(agents["team-lead"]["tool"]["name"], "Bash")
        self.assertEqual(
            agents["team-lead"]["tool_calls"], 212
        )  # freshest session, not the old one
        self.assertEqual(len(st["tasks"]), 8)
        self.assertEqual(
            {t["status"] for t in st["tasks"]},
            {"done", "in_progress", "blocked", "testing", "failed", "cancelled", "todo"},
        )
        self.assertGreaterEqual(len(st["events"]), 60)
        self.assertTrue(st["timeline"])
        self.assertTrue(any(s["end"] is None for s in st["timeline"]))  # open segments
        self.assertTrue(any(s["end"] is not None for s in st["timeline"]))
        self.assertTrue(any(s["state"] == "waiting" for s in st["timeline"]))
        self.assertEqual(st["meta"]["integration_branch"], "team/integration/agent-dashboard")
        self.assertTrue(st["meta"]["milestone"].startswith("M14"))

    def test_timeline_spans_most_of_a_day(self):
        out = make_demo(Path(self._tmp.name) / "m", "main")
        st = state_mod.build_state(out)
        first = min(s["start"] for s in st["timeline"])
        span = datetime.fromisoformat(st["server_now"]) - datetime.fromisoformat(first)
        self.assertGreater(span.total_seconds(), 12 * 3600)

    def test_lead_token_hidden(self):
        out = make_demo(Path(self._tmp.name) / "m", "main")
        self.assertIn(LEAD_TOKEN, (out / "meta.json").read_text(encoding="utf-8"))
        blob = json.dumps(state_mod.build_state(out))
        self.assertNotIn(LEAD_TOKEN, blob)
        self.assertNotIn("lead_token", blob)

    def test_default_out_is_a_new_temp_dir_and_cli_output(self):
        buf = io.StringIO()
        import make_demo as md

        with contextlib.redirect_stdout(buf):
            self.assertEqual(md.main(["--out", str(Path(self._tmp.name) / "cli")]), 0)
        text = buf.getvalue()
        out = Path(self._tmp.name) / "cli"
        server = (Path(md.__file__).resolve().parent.parent / "server" / "server.py").as_posix()
        self.assertIn(f"python {server} --team-dir {out} --port 8095", text)
        for name, state in SCENARIOS["main"].items():
            self.assertRegex(text, rf"{name}\s+{state}")
        auto = make_demo()
        self.addCleanup(shutil.rmtree, auto, True)
        self.assertTrue(auto.is_dir())
        self.assertTrue((auto / "tasks.json").is_file())

    def test_unknown_scenario(self):
        with self.assertRaises(ValueError):
            make_demo(Path(self._tmp.name) / "x", "nope")


class HygieneTest(TeamTestCase):
    def test_team_dirs_live_under_the_system_temp_dir(self):
        tmp = Path(tempfile.gettempdir()).resolve()
        self.assertTrue(self.team.path.resolve().is_relative_to(tmp))

    def test_no_test_file_mentions_the_real_checkout(self):
        here = Path(__file__).resolve().parent
        needles = ("G:/" + "prntcz", "G:\\" + "prntcz", "prntcz/" + ".claude")
        for path in here.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                self.assertNotIn(needle, text, path.name)


if __name__ == "__main__":
    unittest.main()
