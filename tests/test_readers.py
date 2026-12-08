"""Robustness of the five readers: missing/empty/garbled input never raises, warnings are exact."""

from __future__ import annotations

import json
import unittest

from helpers import (
    NOW,
    SENTINEL,
    TeamTestCase,
    act,
    ago,
    entry,
    ev,
    state_mod,
    task,
    ts,
)

FILES = ("live.json", "activity.jsonl", "tasks.json", "events.jsonl", "meta.json")


def warns(st):
    return [(w["source"], w["message"]) for w in st["warnings"]]


class MissingEmptyTest(TeamTestCase):
    def assert_clean_empty(self, st):
        self.assertEqual(st["warnings"], [])
        self.assertTrue(st["empty"])
        self.assertEqual(
            (st["tasks"], st["events"], st["activity"], st["timeline"]), ([], [], [], [])
        )
        self.assertEqual(len(st["agents"]), 4)
        self.assertEqual(st["meta"], {"milestone": None, "integration_branch": None})

    def test_all_files_missing(self):
        self.assert_clean_empty(self.team.state())
        self.assertEqual(
            [a["state"] for a in self.team.state()["agents"]],
            ["offline", "idle", "idle", "idle"],
        )

    def test_team_dir_does_not_exist(self):
        st = state_mod.build_state(self.team.path / "nope", NOW)
        self.assert_clean_empty(st)

    def test_each_file_missing_individually(self):
        self.team.live(leads={"L": entry("idle", last_seen=ago(seconds=1))})
        self.team.tasks([task("T", "todo")])
        self.team.events([ev("team-lead", ago(minutes=1))])
        self.team.activity([act("team-lead", "idle", ago(minutes=1), "L")])
        self.team.meta({"milestone": "M1"})
        for name in FILES:
            (self.team.path / name).unlink()
            st = self.team.state()
            self.assertEqual(st["warnings"], [], name)
            self.team.write_raw(name, "")
        # now everything is empty files
        self.assert_clean_empty(self.team.state())

    def test_empty_and_whitespace_files(self):
        for content in ("", "   ", "\n\n", "\t \r\n"):
            for name in FILES:
                self.team.write_raw(name, content)
            self.assert_clean_empty(self.team.state())

    def test_each_file_is_a_directory(self):
        for name in FILES:
            (self.team.path / name).mkdir()
        st = self.team.state()
        self.assertEqual(len(st["agents"]), 4)
        self.assertEqual(
            sorted(s for s, _ in warns(st)),
            sorted(FILES),
        )
        self.assertTrue(all(m == "file could not be read" for _, m in warns(st)))


class InvalidShapeTest(TeamTestCase):
    def test_invalid_json_in_json_files(self):
        for name in ("live.json", "tasks.json", "meta.json"):
            self.team.write_raw(name, '{"half": [1, 2')
            st = self.team.state()
            self.assertEqual(warns(st), [(name, "file is not valid JSON (skipped)")], name)
            self.assertTrue(st["empty"])
            self.team.write_raw(name, "")

    def test_wrong_top_level_types(self):
        cases = {
            "live.json": ("[]", '"str"', "5", "null_"),
            "tasks.json": ("{}", '"s"', "5"),
            "meta.json": ("[]", '"s"', "5"),
        }
        for name, bodies in cases.items():
            for body in bodies:
                if body == "null_":
                    continue
                self.team.write_raw(name, body)
                st = self.team.state()
                self.assertEqual(
                    warns(st), [(name, "unexpected structure (skipped)")], f"{name} {body}"
                )
            self.team.write_raw(name, "")

    def test_json_null_is_like_empty(self):
        for name in ("live.json", "tasks.json", "meta.json"):
            self.team.write_raw(name, "null")
        st = self.team.state()
        self.assertEqual(st["warnings"], [])
        self.assertTrue(st["empty"])

    def test_jsonl_non_object_lines_counted(self):
        for name in ("events.jsonl", "activity.jsonl"):
            self.team.jsonl(name, ["[1]", "5", '"x"', "null", "not json", "{broken"])
            st = self.team.state()
            self.assertEqual(warns(st), [(name, "6 malformed lines skipped")], name)
            self.assertTrue(st["empty"])
            self.team.write_raw(name, "")

    def test_blank_lines_are_not_counted(self):
        self.team.write_raw(
            "events.jsonl", "\n\n   \n" + json.dumps(ev("a", ago(minutes=1))) + "\n\n"
        )
        st = self.team.state()
        self.assertEqual(st["warnings"], [])
        self.assertEqual(len(st["events"]), 1)

    def test_half_written_last_line(self):
        good = json.dumps(ev("backend-dev", ago(minutes=1)))
        self.team.write_raw("events.jsonl", good + "\n" + good[:20])
        st = self.team.state()
        self.assertEqual(len(st["events"]), 1)
        self.assertEqual(warns(st), [("events.jsonl", "1 malformed lines skipped")])

    def test_crlf_line_endings(self):
        a = json.dumps(ev("backend-dev", ago(minutes=2)))
        b = json.dumps(ev("backend-dev", ago(minutes=1)))
        self.team.write_raw("events.jsonl", a + "\r\n" + b + "\r\n")
        st = self.team.state()
        self.assertEqual((len(st["events"]), st["warnings"]), (2, []))

    def test_non_utf8_bytes_do_not_raise(self):
        bad = b'{"ts":"2026-12-08T10:00:00Z","agent":"a","type":"t","message":"caf\xe9 \xff"}\n'
        self.team.write_raw("events.jsonl", bad)
        st = self.team.state()
        self.assertEqual(len(st["events"]), 1)
        self.assertIn("caf", st["events"][0]["message"])
        self.team.write_raw("events.jsonl", b"\xff\xfe\x00garbage\n" + bad)
        st = self.team.state()
        self.assertEqual(len(st["events"]), 1)
        self.assertEqual(warns(st), [("events.jsonl", "1 malformed lines skipped")])
        for name in ("live.json", "tasks.json", "meta.json", "activity.jsonl"):
            self.team.write_raw(name, b"\x80\x81\x82\xff")
        st = self.team.state()
        json.dumps(st)  # still serialisable
        self.assertEqual(len(st["agents"]), 4)

    def test_nul_bytes(self):
        self.team.write_raw("live.json", b"\x00" * 50)
        self.team.write_raw("events.jsonl", b"\x00\x00\n")
        st = self.team.state()
        self.assertEqual(len(st["agents"]), 4)

    @unittest.expectedFailure  # DEF-2: json.loads RecursionError is not caught (only ValueError)
    def test_deeply_nested_json_does_not_raise(self):
        self.team.write_raw("tasks.json", "[" * 100000 + "]" * 100000)
        self.team.write_raw("live.json", "[" * 100000)
        try:
            st = self.team.state()
        except RecursionError:  # pragma: no cover - would be a production defect
            self.fail("RecursionError escaped build_state")
        self.assertEqual(len(st["agents"]), 4)

    def test_huge_numbers_and_odd_values_do_not_raise(self):
        self.team.write_raw(
            "live.json",
            json.dumps(
                {
                    "leads": {"L": {"state": "idle", "last_seen": 10**30, "tool_calls": 10**30}},
                    "instances": {"I": {"state": "working", "agent_type": ["x"], "tool": 5}},
                }
            ),
        )
        st = self.team.state()
        json.dumps(st)
        self.team.write_raw(
            "events.jsonl",
            json.dumps({"ts": "9999-12-31T23:59:59-23:59", "agent": "a", "type": "t"})
            + "\n"
            + json.dumps({"ts": "0001-01-01T00:00:00+14:00", "agent": "a", "type": "t"}),
        )
        json.dumps(self.team.state())


class LiveReaderTest(TeamTestCase):
    def test_invalid_entries_counted_once_each(self):
        self.team.write_raw(
            "live.json",
            json.dumps(
                {
                    "leads": {
                        "ok": {"state": "idle", "last_seen": ts(seconds=1)},
                        "s": "str",
                        "n": None,
                        "ns": {"state": 5},
                        "m": {},
                    },
                    "instances": {"i1": [], "i2": {"state": None}, "i3": {"state": "working"}},
                }
            ),
        )
        st = self.team.state()
        self.assertEqual(warns(st), [("live.json", "6 invalid entries skipped")])
        self.assertFalse(st["empty"])

    def test_sections_wrong_type_or_missing(self):
        self.team.write_raw("live.json", json.dumps({"leads": [], "instances": "x"}))
        self.assertEqual(warns(self.team.state()), [("live.json", "2 invalid entries skipped")])
        self.team.write_raw("live.json", json.dumps({"version": 1}))
        st = self.team.state()
        self.assertEqual(st["warnings"], [])
        self.assertTrue(st["empty"])

    def test_unparsable_timestamps_become_null(self):
        self.team.write_raw(
            "live.json",
            json.dumps(
                {
                    "leads": {
                        "L": {"state": "idle", "since": "garbage", "last_seen": 123, "ended_at": []}
                    }
                }
            ),
        )
        card = self.team.agent("team-lead")
        self.assertEqual((card["state"], card["since"], card["last_seen"]), ("idle", None, None))

    def test_unknown_fields_ignored(self):
        self.team.write_raw(
            "live.json",
            json.dumps(
                {
                    "leads": {
                        "L": {
                            "state": "idle",
                            "last_seen": ts(seconds=1),
                            "cwd": "C:/secret",
                            "lead_token": SENTINEL,
                            "weird": {"a": 1},
                        }
                    },
                    "extra_section": {"x": 1},
                }
            ),
        )
        dumped = json.dumps(self.team.state())
        self.assertNotIn("C:/secret", dumped)
        self.assertNotIn(SENTINEL, dumped)

    def test_numeric_keys_and_state_case(self):
        self.team.write_raw(
            "live.json",
            json.dumps({"leads": {"1": {"state": "Working", "last_seen": ts(seconds=1)}}}),
        )
        # state names are case sensitive: "Working" is not a known lead state
        self.assertEqual(self.team.agent("team-lead")["state"], "offline")


class ActivityEventsReaderTest(TeamTestCase):
    def test_records_missing_required_fields_skipped(self):
        good = act("backend-dev", "working", ago(minutes=1), "I", "d")
        rows = [
            good,
            {"agent": "a", "state": "working"},  # no ts
            {"ts": "garbage", "agent": "a", "state": "working"},
            {"ts": ts(minutes=1), "state": "working"},  # no agent
            {"ts": ts(minutes=1), "agent": "a"},  # no state
            {"ts": ts(minutes=1), "agent": 5, "state": "working"},
            {"ts": ts(minutes=1), "agent": "a", "state": ["w"]},
            {"ts": 5, "agent": "a", "state": "w"},
        ]
        self.team.activity(rows)
        st = self.team.state()
        self.assertEqual(len(st["activity"]), 1)
        self.assertEqual(warns(st), [("activity.jsonl", "7 malformed lines skipped")])

    def test_activity_optional_fields_default(self):
        self.team.activity(
            [{"ts": ts(minutes=1), "agent": "a", "state": "x", "agent_id": 7, "detail": None}]
        )
        a = self.team.state()["activity"][0]
        self.assertEqual(
            a, {"ts": ts(minutes=1), "agent": "a", "agent_id": None, "state": "x", "detail": ""}
        )

    def test_activity_unknown_fields_dropped(self):
        row = act("a", "x", ago(minutes=1))
        row.update(secret="s", lead_token=SENTINEL)  # noqa: S106 - fake test value
        self.team.activity([row])
        a = self.team.state()["activity"][0]
        self.assertEqual(set(a), {"ts", "agent", "agent_id", "state", "detail"})

    def test_events_required_fields(self):
        rows = [
            ev("a", ago(minutes=1)),
            {"agent": "a", "type": "t"},
            {"ts": ts(minutes=1), "type": "t"},
            {"ts": ts(minutes=1), "agent": "a"},
            {"ts": ts(minutes=1), "agent": "a", "type": 5},
            {"ts": "nope", "agent": "a", "type": "t"},
        ]
        self.team.events(rows)
        st = self.team.state()
        self.assertEqual(len(st["events"]), 1)
        self.assertEqual(warns(st), [("events.jsonl", "5 malformed lines skipped")])

    def test_event_optional_fields_default_and_unknown_dropped(self):
        row = {
            "ts": ts(minutes=1),
            "agent": "a",
            "type": "t",
            "task_id": 5,
            "message": None,
            "lead_token": SENTINEL,
            "extra": 1,
        }
        self.team.events([row])
        e = self.team.state()["events"][0]
        self.assertEqual(
            e, {"ts": ts(minutes=1), "agent": "a", "task_id": None, "type": "t", "message": ""}
        )

    def test_events_keep_file_order(self):
        self.team.events([ev("a", ago(minutes=m), "t", f"m{m}") for m in (1, 9, 5)])
        self.assertEqual([e["message"] for e in self.team.state()["events"]], ["m1", "m9", "m5"])

    def test_events_limit_2000_with_warning(self):
        self.team.events([ev("a", ago(minutes=1), "t", f"m{i}") for i in range(2003)])
        st = self.team.state()
        self.assertEqual(len(st["events"]), 2000)
        self.assertEqual(st["events"][0]["message"], "m3")
        self.assertEqual(st["events"][-1]["message"], "m2002")
        self.assertEqual(
            warns(st), [("events.jsonl", "only the last 2000 of 2003 events are returned")]
        )

    def test_events_exactly_2000_no_warning(self):
        self.team.events([ev("a", ago(minutes=1), "t", f"m{i}") for i in range(2000)])
        st = self.team.state()
        self.assertEqual((len(st["events"]), st["warnings"]), (2000, []))

    def test_activity_limit_5000_with_warning(self):
        self.team.activity([act("a", "x", ago(minutes=1), None, f"d{i}") for i in range(5002)])
        st = self.team.state()
        self.assertEqual(len(st["activity"]), 5000)
        self.assertEqual(st["activity"][0]["detail"], "d2")
        self.assertEqual(
            warns(st), [("activity.jsonl", "only the last 5000 of 5002 lines are returned")]
        )

    def test_warning_shape(self):
        self.team.write_raw("events.jsonl", "bad\n")
        w = self.team.state()["warnings"][0]
        self.assertEqual(set(w), {"source", "message"})


class TasksReaderTest(TeamTestCase):
    def test_required_fields_and_counts(self):
        items = [
            task("A", "todo"),
            {"id": "B", "title": "t"},
            {"id": "C", "status": "todo"},
            {"title": "t", "status": "todo"},
            {"id": 1, "title": "t", "status": "todo"},
            "string",
            None,
            [],
            {"id": "", "title": "", "status": ""},  # empty strings are strings: kept
        ]
        self.team.tasks(items)
        st = self.team.state()
        self.assertEqual([t["id"] for t in st["tasks"]], ["A", ""])
        self.assertEqual(warns(st), [("tasks.json", "7 invalid tasks skipped")])

    def test_defaults_and_shape(self):
        self.team.tasks([{"id": "A", "title": "T", "status": "todo"}])
        t = self.team.state()["tasks"][0]
        self.assertEqual(
            t,
            {
                "id": "A",
                "title": "T",
                "description": None,
                "owner": None,
                "priority": None,
                "status": "todo",
                "branch": None,
                "worktree": None,
                "base_commit": None,
                "commit_sha": None,
                "blocker": None,
                "depends_on": [],
                "files": [],
                "acceptance_criteria": [],
                "verification": [],
                "created_at": None,
                "started_at": None,
                "updated_at": None,
                "completed_at": None,
                "attempts": 0,
            },
        )

    def test_values_and_unknown_fields(self):
        self.team.tasks(
            [
                {
                    "id": "A",
                    "title": "T",
                    "status": "review",
                    "owner": "backend-dev",
                    "depends_on": ["X"],
                    "files": ["a.py"],
                    "attempts": 3,
                    "updated_at": "2026-12-08T10:00:00Z",
                    "created_at": "bad",
                    "lead_token": SENTINEL,
                    "unknown": 1,
                }
            ]
        )
        t = self.team.state()["tasks"][0]
        self.assertEqual((t["attempts"], t["depends_on"], t["files"]), (3, ["X"], ["a.py"]))
        self.assertEqual((t["updated_at"], t["created_at"]), ("2026-12-08T10:00:00Z", None))
        self.assertNotIn("unknown", t)
        self.assertNotIn(SENTINEL, json.dumps(t))

    def test_wrong_field_types_become_defaults(self):
        self.team.tasks(
            [
                {
                    "id": "A",
                    "title": "T",
                    "status": "todo",
                    "owner": 5,
                    "blocker": ["x"],
                    "depends_on": "X",
                    "files": {"a": 1},
                    "attempts": True,
                    "branch": None,
                }
            ]
        )
        t = self.team.state()["tasks"][0]
        self.assertEqual((t["owner"], t["blocker"], t["branch"]), (None, None, None))
        self.assertEqual((t["depends_on"], t["files"], t["attempts"]), ([], [], 0))
        self.team.tasks([{"id": "A", "title": "T", "status": "todo", "attempts": "2"}])
        self.assertEqual(self.team.state()["tasks"][0]["attempts"], 0)

    def test_tasks_json_order_preserved(self):
        self.team.tasks([task(i, "todo") for i in ("T3", "T1", "T2")])
        self.assertEqual([t["id"] for t in self.team.state()["tasks"]], ["T3", "T1", "T2"])


class MetaTest(TeamTestCase):
    def test_only_two_keys_read(self):
        self.team.meta(
            {
                "milestone": "M14 - something",
                "integration_branch": "team/integration/x",
                "lead_token": SENTINEL,
                "other": SENTINEL + "-other",
                "nested": {"lead_token": SENTINEL},
            }
        )
        st = self.team.state()
        self.assertEqual(
            st["meta"], {"milestone": "M14 - something", "integration_branch": "team/integration/x"}
        )
        blob = json.dumps(st)
        self.assertNotIn("SENTINEL", blob)
        self.assertNotIn("lead_token", blob)

    def test_non_string_values_are_null(self):
        self.team.meta({"milestone": 5, "integration_branch": ["x"]})
        self.assertEqual(self.team.state()["meta"], {"milestone": None, "integration_branch": None})

    def test_meta_alone_is_still_empty(self):
        self.team.meta({"milestone": "M1"})
        st = self.team.state()
        self.assertTrue(st["empty"])
        self.assertEqual(st["meta"]["milestone"], "M1")

    def test_sentinel_in_other_files_unknown_keys_never_leaks(self):
        # the contract only guarantees meta keys; unknown fields of all other files are dropped too
        self.team.live(leads={"L": entry("idle", last_seen=ago(seconds=1), secret=SENTINEL)})
        self.team.tasks([dict(task("T", "todo"), secret=SENTINEL)])
        self.team.events([dict(ev("a", ago(minutes=1)), secret=SENTINEL)])
        self.team.activity([dict(act("a", "x", ago(minutes=1)), secret=SENTINEL)])
        self.assertNotIn(SENTINEL, json.dumps(self.team.state()))


class EmptyFlagTest(TeamTestCase):
    def test_empty_false_with_any_one_source(self):
        setups = {
            "task": lambda: self.team.tasks([task("T", "todo")]),
            "event": lambda: self.team.events([ev("a", ago(minutes=1))]),
            "activity": lambda: self.team.activity([act("a", "x", ago(minutes=1))]),
            "lead": lambda: self.team.live(leads={"L": entry("idle")}),
            "instance": lambda: self.team.live(instances={"I": entry("working")}),
        }
        for name, setup in setups.items():
            for f in FILES:
                self.team.write_raw(f, "")
            setup()
            self.assertFalse(self.team.state()["empty"], name)

    def test_empty_true_when_only_invalid_records(self):
        self.team.tasks([{"id": "x"}])
        self.team.events(["bad"])
        self.team.activity(["bad"])
        self.team.live(leads={"L": "bad"})
        st = self.team.state()
        self.assertTrue(st["empty"])
        self.assertEqual(len(st["warnings"]), 4)


class NeverRaisesTest(TeamTestCase):
    def test_garbage_matrix(self):
        garbage = [
            b"",
            b"   ",
            b"{",
            b"[]",
            b"{}",
            b"null",
            b"0",
            b'"s"',
            b"\xff\xfe",
            b"[null]",
            b'[{"id":"a","title":"b","status":"c"}]',
            b'{"leads":{"a":{"state":"working"}}}',
            b'{"ts":"2026-12-08T00:00:00Z","agent":"a","state":"working","type":"t"}\n[1]\nxx\n',
        ]
        for a in garbage:
            for b in garbage[:6] + garbage[-3:]:
                for name in FILES:
                    self.team.write_raw(name, a if name.endswith("l") else b)
                st = self.team.state()
                json.dumps(st)
                self.assertEqual(len(st["agents"]), 4)
                for name in FILES:
                    self.team.write_raw(name, b if name.endswith("l") else a)
                json.dumps(self.team.state())


class JsonlLineSplittingTest(TeamTestCase):
    """DEF-1: str.splitlines() also splits on U+2028, U+0085, \\x1c-\\x1e, \\x0b, \\x0c."""

    @unittest.expectedFailure  # DEF-1: reader splits JSONL lines on raw U+2028 / U+0085 etc.
    def test_raw_unicode_line_separators_inside_json_string(self):
        # the team writers use ensure_ascii=False, so such characters land raw in the file
        for sep in ("\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e"):
            line = json.dumps(ev("a", ago(minutes=1), "t", f"a{sep}b"), ensure_ascii=False)
            self.team.write_raw("events.jsonl", line + "\n")
            st = self.team.state()
            self.assertEqual(st["warnings"], [], repr(sep))
            self.assertEqual([e["message"] for e in st["events"]], [f"a{sep}b"], repr(sep))


if __name__ == "__main__":
    unittest.main()
