"""State rules: the two tables, thresholds, card fields, feed and timeline (README contract)."""

from __future__ import annotations

import unittest
from datetime import timedelta

from helpers import (
    NOW,
    TeamTestCase,
    act,
    ago,
    entry,
    ev,
    iso,
    state_mod,
    task,
    tool,
    ts,
)

NO_SIGNAL_IDLE = timedelta(minutes=10)
NO_SIGNAL_TOOL = timedelta(minutes=30)
OFFLINE_AFTER = timedelta(hours=12)
S = timedelta(seconds=1)


class ConstantsTest(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(state_mod.NO_SIGNAL_IDLE, NO_SIGNAL_IDLE)
        self.assertEqual(state_mod.NO_SIGNAL_TOOL, NO_SIGNAL_TOOL)
        self.assertEqual(state_mod.OFFLINE_AFTER, OFFLINE_AFTER)


class LeadRulesTest(TeamTestCase):
    def lead(self, *entries, **named):
        leads = {f"s{i}": e for i, e in enumerate(entries)}
        leads.update(named)
        self.team.live(leads=leads)
        return self.team.agent("team-lead")

    def test_agent_order_is_fixed(self):
        names = [a["name"] for a in self.team.state()["agents"]]
        self.assertEqual(names, ["team-lead", "frontend-dev", "backend-dev", "qa-engineer"])

    def test_no_session_is_offline(self):
        card = self.team.agent("team-lead")
        self.assertEqual(card["state"], "offline")
        self.assertIsNone(card["since"])
        self.assertEqual((card["instances"], card["working_instances"]), (0, 0))
        self.assertIsNone(card["tool"])
        self.assertIsNone(card["tool_calls"])
        self.assertIsNone(card["task"])
        self.assertIsNone(card["reason"])

    def test_session_offline_state_since_is_its_since(self):
        card = self.lead(entry("offline", since=ago(hours=1), last_seen=ago(minutes=1)))
        self.assertEqual((card["state"], card["since"]), ("offline", ts(hours=1)))
        self.assertEqual(card["instances"], 0)

    def test_offline_after_boundary(self):
        just_under = entry("idle", since=ago(hours=20), last_seen=NOW - OFFLINE_AFTER)
        card = self.lead(just_under)
        self.assertEqual((card["state"], card["since"]), ("idle", ts(hours=20)))
        over = entry("idle", since=ago(hours=20), last_seen=NOW - OFFLINE_AFTER - S)
        card = self.lead(over)
        self.assertEqual(card["state"], "offline")
        self.assertEqual(card["since"], iso(NOW - OFFLINE_AFTER - S))
        self.assertEqual(card["instances"], 0)

    def test_offline_after_beats_silent(self):
        old = entry("working", since=ago(hours=30), last_seen=ago(hours=13))
        card = self.lead(old)
        self.assertEqual(card["state"], "offline")
        self.assertEqual(card["since"], ts(hours=13))

    def test_silent_idle_threshold_exact_and_over(self):
        base = {"since": ago(hours=1)}
        card = self.lead(entry("working", last_seen=NOW - NO_SIGNAL_IDLE, **base))
        self.assertEqual((card["state"], card["since"]), ("working", ts(hours=1)))
        card = self.lead(entry("working", last_seen=NOW - NO_SIGNAL_IDLE - S, **base))
        self.assertEqual(card["state"], "no_signal")
        self.assertEqual(card["since"], iso(NOW - NO_SIGNAL_IDLE - S))

    def test_silent_tool_threshold_exact_and_over(self):
        fresh_seen = ago(seconds=5)
        e = entry(
            "working", since=ago(hours=1), last_seen=fresh_seen, tool=tool(NOW - NO_SIGNAL_TOOL)
        )
        self.assertEqual(self.lead(e)["state"], "working")
        e = entry(
            "working",
            since=ago(hours=1),
            last_seen=fresh_seen,
            tool=tool(NOW - NO_SIGNAL_TOOL - S),
        )
        card = self.lead(e)
        self.assertEqual(card["state"], "no_signal")
        self.assertEqual(card["since"], iso(fresh_seen))  # since of no_signal = last_seen

    def test_tool_set_ignores_stale_last_seen_for_idle_rule(self):
        e = entry("working", since=ago(hours=2), last_seen=ago(hours=1), tool=tool(ago(minutes=1)))
        self.assertEqual(self.lead(e)["state"], "working")

    def test_tool_null_ignores_old_tool_started(self):
        e = entry("working", since=ago(hours=2), last_seen=ago(minutes=1), tool=None)
        self.assertEqual(self.lead(e)["state"], "working")

    def test_missing_last_seen_is_silent_without_tool(self):
        card = self.lead(entry("working", since=ago(minutes=1)))
        self.assertEqual((card["state"], card["since"]), ("no_signal", None))

    def test_unparsable_last_seen_is_silent_without_tool(self):
        card = self.lead(entry("working", since=ago(minutes=1), last_seen="yesterday-ish"))
        self.assertEqual((card["state"], card["since"]), ("no_signal", None))

    def test_missing_tool_started_is_silent(self):
        e = entry("working", since=ago(minutes=1), last_seen=ago(seconds=1), tool=tool(None))
        card = self.lead(e)
        self.assertEqual(card["state"], "no_signal")
        self.assertEqual(card["tool"], {"name": "Edit", "detail": "Editing x", "started": None})

    def test_unparsable_tool_started_is_silent(self):
        e = entry("working", last_seen=ago(seconds=1), tool={"name": "Bash", "started": "nope"})
        self.assertEqual(self.lead(e)["state"], "no_signal")

    def test_waiting_and_idle_never_silent(self):
        for state in ("waiting", "idle"):
            e = entry(state, since=ago(hours=5), last_seen=ago(hours=5))
            card = self.lead(e)
            self.assertEqual((card["state"], card["since"]), (state, ts(hours=5)))

    def test_unknown_state_is_offline_null_since(self):
        for state in ("finished", "banana"):
            card = self.lead(entry(state, since=ago(hours=1), last_seen=ago(seconds=1)))
            self.assertEqual((card["state"], card["since"]), ("offline", None))
            self.assertEqual(card["instances"], 0)

    def test_working_since_none_when_missing(self):
        card = self.lead(entry("working", last_seen=ago(seconds=1)))
        self.assertEqual((card["state"], card["since"]), ("working", None))

    def test_freshest_lead_by_last_seen(self):
        old = entry("working", since=ago(hours=2), last_seen=ago(minutes=2), tool_calls=1)
        new = entry("waiting", since=ago(minutes=3), last_seen=ago(minutes=1), tool_calls=2)
        card = self.lead(new, old)
        self.assertEqual((card["state"], card["tool_calls"]), ("waiting", 2))
        card = self.lead(old, new)
        self.assertEqual(card["state"], "waiting")

    def test_freshest_lead_tie_broken_by_since(self):
        a = entry("working", since=ago(hours=2), last_seen=ago(minutes=1))
        b = entry("idle", since=ago(hours=1), last_seen=ago(minutes=1))
        self.assertEqual(self.lead(a, b)["state"], "idle")
        self.assertEqual(self.lead(b, a)["state"], "idle")

    def test_freshest_lead_ignores_stale_other_sessions(self):
        dead = entry("working", since=ago(hours=30), last_seen=ago(hours=29))
        live = entry("idle", since=ago(minutes=5), last_seen=ago(minutes=1))
        self.assertEqual(self.lead(dead, live)["state"], "idle")

    def test_offline_fresher_session_wins(self):
        a = entry("working", since=ago(hours=1), last_seen=ago(minutes=5))
        b = entry("offline", since=ago(minutes=2), last_seen=ago(minutes=1))
        card = self.lead(a, b)
        self.assertEqual((card["state"], card["since"]), ("offline", ts(minutes=2)))

    def test_lead_card_fields(self):
        e = entry(
            "working",
            since=ago(minutes=20),
            last_seen=ago(seconds=3),
            tool=tool(ago(minutes=1), "Bash", "Running tests"),
            tool_calls=42,
        )
        card = self.lead(e)
        self.assertEqual((card["instances"], card["working_instances"]), (1, 1))
        self.assertEqual(card["tool_calls"], 42)
        self.assertEqual(
            card["tool"], {"name": "Bash", "detail": "Running tests", "started": ts(minutes=1)}
        )
        self.assertEqual(card["last_seen"], ts(seconds=3))
        self.assertIsNone(card["task"])
        self.assertIsNone(card["reason"])

    def test_lead_task_always_null_even_with_owner_tasks(self):
        self.team.tasks([task("T1", "in_progress", owner="team-lead")])
        self.team.live(leads={"s": entry("working", last_seen=ago(seconds=1))})
        self.assertIsNone(self.team.agent("team-lead")["task"])

    def test_lead_waiting_and_idle_working_instances_zero(self):
        for state in ("waiting", "idle"):
            card = self.lead(entry(state, since=ago(minutes=1), last_seen=ago(seconds=1)))
            self.assertEqual((card["instances"], card["working_instances"]), (1, 0))

    def test_lead_no_signal_counts(self):
        card = self.lead(entry("working", last_seen=ago(minutes=11), tool_calls=7))
        self.assertEqual((card["instances"], card["working_instances"]), (1, 0))
        self.assertEqual(card["tool_calls"], 7)

    def test_lead_tool_calls_null_when_absent_and_bad_types(self):
        self.assertIsNone(self.lead(entry("idle", last_seen=ago(seconds=1)))["tool_calls"])
        for bad in (True, "5", 1.5, None):
            card = self.lead(entry("idle", last_seen=ago(seconds=1), tool_calls=bad))
            self.assertIsNone(card["tool_calls"], bad)
        self.assertEqual(
            self.lead(entry("idle", last_seen=ago(seconds=1), tool_calls=0))["tool_calls"], 0
        )


def inst(agent_type, state="working", **kw):
    kw.setdefault("last_seen", ago(seconds=5))
    kw.setdefault("since", ago(minutes=20))
    return entry(state, agent_type=agent_type, **kw)


class SubagentRulesTest(TeamTestCase):
    NAME = "frontend-dev"

    def card(self, instances=None, tasks=None, name=None):
        self.team.live(instances=instances or {})
        if tasks is not None:
            self.team.tasks(tasks)
        return self.team.agent(name or self.NAME)

    # -- row 1
    def test_row1_working_since_is_earliest_and_counts(self):
        card = self.card(
            {
                "a": inst(self.NAME, since=ago(minutes=5), tool_calls=10),
                "b": inst(self.NAME, since=ago(minutes=50), tool_calls=5),
            }
        )
        self.assertEqual(card["state"], "working")
        self.assertEqual(card["since"], ts(minutes=50))
        self.assertEqual((card["instances"], card["working_instances"]), (2, 2))
        self.assertEqual(card["tool_calls"], 15)
        self.assertIsNone(card["reason"])

    def test_row1_beats_waiting_silent_blocked_review(self):
        card = self.card(
            {
                "w": inst(self.NAME, "working", since=ago(minutes=3)),
                "x": inst(self.NAME, "waiting", since=ago(hours=2)),
                "z": inst(self.NAME, "working", last_seen=ago(hours=1)),
            },
            [task("B", "blocked", self.NAME, blocker="why"), task("R", "review", self.NAME)],
        )
        self.assertEqual(card["state"], "working")
        self.assertEqual(card["since"], ts(minutes=3))
        # silent and waiting instances are not counted as working, but are non-finished instances
        self.assertEqual((card["instances"], card["working_instances"]), (3, 1))

    def test_row1_since_ignores_missing_since(self):
        card = self.card(
            {"a": inst(self.NAME, since=None), "b": inst(self.NAME, since=ago(minutes=9))}
        )
        self.assertEqual(card["since"], ts(minutes=9))
        card = self.card({"a": inst(self.NAME, since=None)})
        self.assertEqual((card["state"], card["since"]), ("working", None))

    def test_row1_silent_thresholds_per_instance(self):
        ok_idle = inst(self.NAME, last_seen=NOW - NO_SIGNAL_IDLE)
        self.assertEqual(self.card({"a": ok_idle})["state"], "working")
        late_idle = inst(self.NAME, last_seen=NOW - NO_SIGNAL_IDLE - S)
        self.assertEqual(self.card({"a": late_idle})["state"], "no_signal")
        ok_tool = inst(self.NAME, tool=tool(NOW - NO_SIGNAL_TOOL))
        self.assertEqual(self.card({"a": ok_tool})["state"], "working")
        late_tool = inst(self.NAME, tool=tool(NOW - NO_SIGNAL_TOOL - S))
        self.assertEqual(self.card({"a": late_tool})["state"], "no_signal")
        no_started = inst(self.NAME, tool={"name": "Edit"})
        self.assertEqual(self.card({"a": no_started})["state"], "no_signal")
        no_seen = inst(self.NAME, last_seen=None)
        self.assertEqual(self.card({"a": no_seen})["state"], "no_signal")

    def test_row1_tool_is_of_latest_last_seen_working_instance(self):
        card = self.card(
            {
                "a": inst(self.NAME, last_seen=ago(seconds=50), tool=tool(ago(minutes=1), "Read")),
                "b": inst(self.NAME, last_seen=ago(seconds=10), tool=tool(ago(minutes=1), "Edit")),
                "c": inst(self.NAME, last_seen=ago(seconds=1), tool=tool(ago(hours=2), "Stale")),
            }
        )
        # "c" is silent and does not decide the state, so it cannot supply the tool
        self.assertEqual(card["tool"]["name"], "Edit")

    def test_tool_null_when_representative_has_no_tool(self):
        card = self.card({"a": inst(self.NAME)})
        self.assertIsNone(card["tool"])

    # -- row 2
    def test_row2_waiting(self):
        card = self.card(
            {
                "a": inst(self.NAME, "waiting", since=ago(minutes=4), tool_calls=3),
                "b": inst(self.NAME, "waiting", since=ago(minutes=40)),
                "c": inst(self.NAME, "working", last_seen=ago(hours=1)),  # silent
            },
            [task("B", "blocked", self.NAME)],
        )
        self.assertEqual((card["state"], card["since"]), ("waiting", ts(minutes=40)))
        self.assertEqual((card["instances"], card["working_instances"]), (3, 0))
        self.assertEqual(card["tool_calls"], 3)

    def test_row2_waiting_never_silent_even_when_stale(self):
        card = self.card({"a": inst(self.NAME, "waiting", last_seen=ago(hours=3))})
        self.assertEqual(card["state"], "waiting")

    # -- row 3
    def test_row3_no_signal_since_is_latest_last_seen(self):
        card = self.card(
            {
                "a": inst(self.NAME, last_seen=ago(minutes=50)),
                "b": inst(self.NAME, last_seen=ago(minutes=15)),
            },
            [task("B", "blocked", self.NAME, blocker="x")],
        )
        self.assertEqual((card["state"], card["since"]), ("no_signal", ts(minutes=15)))
        self.assertIsNone(card["reason"])
        self.assertEqual(card["working_instances"], 0)

    def test_row3_since_null_when_no_last_seen(self):
        card = self.card({"a": inst(self.NAME, last_seen=None)})
        self.assertEqual((card["state"], card["since"]), ("no_signal", None))

    def test_row3_tool_from_most_recent_silent_instance(self):
        card = self.card(
            {
                "a": inst(self.NAME, last_seen=ago(minutes=50), tool=tool(ago(hours=2), "Old")),
                "b": inst(self.NAME, last_seen=ago(minutes=40), tool=tool(ago(hours=1), "New")),
            }
        )
        self.assertEqual(card["tool"]["name"], "New")

    # -- rows 4 / 5
    def test_row4_blocked_latest_updated_at_wins_with_reason(self):
        card = self.card(
            tasks=[
                task("B1", "blocked", self.NAME, blocker="old", updated_at=ago(hours=3)),
                task("B2", "blocked", self.NAME, blocker="new reason", updated_at=ago(hours=1)),
                task("R", "review", self.NAME, updated_at=ago(minutes=1)),
            ]
        )
        self.assertEqual((card["state"], card["since"]), ("blocked", ts(hours=1)))
        self.assertEqual(card["reason"], "new reason")
        self.assertEqual(card["task"]["id"], "B2")

    def test_row4_blocked_without_blocker_or_updated_at(self):
        card = self.card(tasks=[task("B", "blocked", self.NAME)])
        self.assertEqual((card["state"], card["since"], card["reason"]), ("blocked", None, None))

    def test_row5_review_testing_merging(self):
        for status in ("review", "testing", "merging"):
            card = self.card(tasks=[task("R", status, self.NAME, updated_at=ago(minutes=7))])
            self.assertEqual(
                (card["state"], card["since"], card["reason"]), ("review", ts(minutes=7), status)
            )

    def test_row5_latest_updated_at_wins(self):
        card = self.card(
            tasks=[
                task("R1", "review", self.NAME, updated_at=ago(hours=2)),
                task("R2", "testing", self.NAME, updated_at=ago(hours=1)),
                task("R3", "merging", self.NAME, updated_at=ago(hours=3)),
            ]
        )
        self.assertEqual((card["since"], card["reason"]), (ts(hours=1), "testing"))
        self.assertEqual(card["task"]["id"], "R2")

    def test_other_task_statuses_do_not_set_state(self):
        statuses = ["in_progress", "todo", "done", "failed", "cancelled", "pending"]
        tasks = [task(f"T{i}", s, self.NAME) for i, s in enumerate(statuses)]
        self.assertEqual(self.card(tasks=tasks)["state"], "idle")

    def test_tasks_of_other_owner_ignored(self):
        card = self.card(tasks=[task("B", "blocked", "backend-dev", blocker="x")])
        self.assertEqual(card["state"], "idle")
        self.assertIsNone(card["task"])

    # -- row 6
    def test_row6_idle_since_latest_ended_at_of_finished(self):
        card = self.card(
            {
                "a": inst(self.NAME, "finished", ended_at=ago(hours=3)),
                "b": inst(self.NAME, "finished", ended_at=ago(hours=1)),
                "c": inst(self.NAME, "finished", ended_at=None),
            }
        )
        self.assertEqual((card["state"], card["since"]), ("idle", ts(hours=1)))
        self.assertEqual((card["instances"], card["working_instances"]), (0, 0))
        self.assertIsNone(card["tool_calls"])

    def test_row6_idle_no_instances_since_null(self):
        card = self.card()
        self.assertEqual((card["state"], card["since"], card["reason"]), ("idle", None, None))
        self.assertIsNone(card["tool"])
        self.assertIsNone(card["task"])
        self.assertIsNone(card["last_seen"])

    def test_finished_instances_excluded_everywhere_but_idle_since(self):
        card = self.card(
            {
                "f": inst(
                    self.NAME,
                    "finished",
                    last_seen=ago(seconds=1),
                    tool_calls=100,
                    ended_at=ago(minutes=2),
                ),
                "w": inst(self.NAME, "working", tool_calls=4),
            }
        )
        self.assertEqual((card["instances"], card["tool_calls"]), (1, 4))

    def test_instances_of_other_agent_types_ignored(self):
        card = self.card(
            {"o": inst("backend-dev"), "n": inst(None), "u": inst("unknown-agent")},
        )
        self.assertEqual((card["state"], card["instances"]), ("idle", 0))
        self.assertEqual(self.team.agent("backend-dev")["state"], "working")

    # -- fields
    def test_tool_calls_sum_and_null(self):
        card = self.card({"a": inst(self.NAME, tool_calls=3), "b": inst(self.NAME)})
        self.assertEqual(card["tool_calls"], 3)  # null entries are skipped
        card = self.card({"a": inst(self.NAME), "b": inst(self.NAME)})
        self.assertIsNone(card["tool_calls"])
        card = self.card({"a": inst(self.NAME, tool_calls=0)})
        self.assertEqual(card["tool_calls"], 0)

    def test_tool_calls_include_silent_and_waiting_instances(self):
        card = self.card(
            {
                "a": inst(self.NAME, tool_calls=1),
                "b": inst(self.NAME, "waiting", tool_calls=2),
                "c": inst(self.NAME, last_seen=ago(hours=1), tool_calls=4),
            }
        )
        self.assertEqual(card["tool_calls"], 7)

    def test_last_seen_is_latest_of_agents_live_entries(self):
        card = self.card(
            {
                "a": inst(self.NAME, last_seen=ago(minutes=3)),
                "b": inst(self.NAME, "finished", last_seen=ago(minutes=1)),
            }
        )
        self.assertEqual(card["last_seen"], ts(minutes=1))

    def test_task_selection_order(self):
        tasks = [
            task("R", "review", self.NAME, updated_at=ago(minutes=1)),
            task("B", "blocked", self.NAME, updated_at=ago(minutes=2)),
            task("P1", "in_progress", self.NAME, updated_at=ago(hours=2)),
            task("P2", "in_progress", self.NAME, updated_at=ago(hours=1)),
        ]
        card = self.card(tasks=tasks)
        self.assertEqual(card["task"], {"id": "P2", "title": "Title P2", "status": "in_progress"})
        card = self.card(tasks=tasks[:2])
        self.assertEqual(card["task"]["id"], "B")
        card = self.card(tasks=tasks[:1])
        self.assertEqual(card["task"]["id"], "R")

    def test_task_with_missing_updated_at_loses_to_dated(self):
        card = self.card(
            tasks=[
                task("P0", "in_progress", self.NAME),
                task("P1", "in_progress", self.NAME, updated_at=ago(days=9)),
            ]
        )
        self.assertEqual(card["task"]["id"], "P1")

    def test_task_shown_while_working(self):
        card = self.card({"a": inst(self.NAME)}, [task("P", "in_progress", self.NAME)])
        self.assertEqual((card["state"], card["task"]["id"]), ("working", "P"))

    def test_all_subagents_follow_same_rules(self):
        for name in ("frontend-dev", "backend-dev", "qa-engineer"):
            card = self.card({"a": inst(name)}, name=name)
            self.assertEqual(card["state"], "working", name)


class RecentEventsTest(TeamTestCase):
    def test_up_to_five_newest_first_both_sources(self):
        self.team.events(
            [ev("backend-dev", ago(minutes=m), "type", f"e{m}", "T1") for m in (10, 30, 50)]
        )
        self.team.activity(
            [act("backend-dev", "working", ago(minutes=m), "i1", f"a{m}") for m in (20, 40, 60)]
        )
        items = self.team.agent("backend-dev")["recent_events"]
        self.assertEqual([i["text"] for i in items], ["e10", "a20", "e30", "a40", "e50"])
        self.assertEqual(items[0]["source"], "task")
        self.assertEqual(items[1]["source"], "activity")
        self.assertEqual(items[0]["task_id"], "T1")
        self.assertIsNone(items[1]["task_id"])
        self.assertEqual(items[0]["kind"], "type")
        self.assertEqual(items[1]["kind"], "working")
        self.assertEqual(
            set(items[0]),
            {"ts", "source", "agent", "task_id", "kind", "text"},
        )

    def test_fewer_than_five_and_other_agents_excluded(self):
        self.team.events([ev("backend-dev", ago(minutes=1)), ev("frontend-dev", ago(minutes=2))])
        self.assertEqual(len(self.team.agent("backend-dev")["recent_events"]), 1)
        self.assertEqual(self.team.agent("qa-engineer")["recent_events"], [])

    def test_lead_feed_works_for_lead_and_every_card_has_key(self):
        self.team.events([ev("team-lead", ago(minutes=1), "task_created", "hello")])
        for card in self.team.state()["agents"]:
            self.assertIn("recent_events", card)
        self.assertEqual(self.team.agent("team-lead")["recent_events"][0]["text"], "hello")

    def test_same_timestamp_is_stable_and_deterministic(self):
        self.team.events([ev("backend-dev", ago(minutes=1), "n", f"m{i}") for i in range(7)])
        first = self.team.agent("backend-dev")["recent_events"]
        second = self.team.agent("backend-dev")["recent_events"]
        self.assertEqual(first, second)
        self.assertEqual(len(first), 5)

    def test_unsorted_file_still_newest_first(self):
        self.team.events([ev("qa-engineer", ago(minutes=m), "n", f"m{m}") for m in (5, 1, 9)])
        texts = [i["text"] for i in self.team.agent("qa-engineer")["recent_events"]]
        self.assertEqual(texts, ["m1", "m5", "m9"])

    def test_recent_events_not_limited_by_global_truncation(self):
        # an old event of the agent beyond the last 2000 events still counts for the card
        rows = [ev("qa-engineer", ago(days=3), "n", "ancient")]
        rows += [ev("backend-dev", ago(minutes=1), "n", f"x{i}") for i in range(2001)]
        self.team.events(rows)
        st = self.team.state()
        self.assertEqual(len(st["events"]), 2000)
        qa = next(a for a in st["agents"] if a["name"] == "qa-engineer")
        self.assertEqual(qa["recent_events"][0]["text"], "ancient")


class TimelineTest(TeamTestCase):
    def timeline(self, now=NOW):
        return self.team.state(now)["timeline"]

    def seg(self, agent, agent_id, state, start, end):
        return {
            "agent": agent,
            "agent_id": agent_id,
            "state": state,
            "start": iso(start),
            "end": iso(end),
        }

    def test_open_segment_while_live_entry_working_and_not_silent(self):
        self.team.live(
            leads={"L": entry("working", since=ago(minutes=30), last_seen=ago(seconds=2))}
        )
        self.team.activity(
            [
                act("team-lead", "idle", ago(hours=3), "L"),
                act("team-lead", "working", ago(hours=2), "L"),
                act("team-lead", "idle", ago(hours=1), "L"),
                act("team-lead", "working", ago(minutes=30), "L"),
            ]
        )
        self.assertEqual(
            self.timeline(),
            [
                self.seg("team-lead", "L", "working", ago(hours=2), ago(hours=1)),
                self.seg("team-lead", "L", "working", ago(minutes=30), None),
            ],
        )

    def test_open_segment_for_waiting_live_entry(self):
        self.team.live(leads={"L": entry("waiting", last_seen=ago(hours=2))})
        self.team.activity([act("team-lead", "waiting", ago(hours=3), "L")])
        seg = self.timeline()[0]
        self.assertEqual((seg["state"], seg["end"]), ("waiting", None))

    def test_open_segment_closed_at_last_seen_when_silent_crashed(self):
        self.team.live(
            instances={
                "I": inst(
                    "backend-dev",
                    since=ago(hours=1),
                    last_seen=ago(minutes=20),
                    tool=tool(ago(minutes=45)),
                )
            }
        )
        self.team.activity([act("backend-dev", "working", ago(hours=1), "I")])
        self.assertEqual(
            self.timeline(),
            [self.seg("backend-dev", "I", "working", ago(hours=1), ago(minutes=20))],
        )

    def test_silent_idle_threshold_closes_open_segment(self):
        for delta, expect_open in ((NO_SIGNAL_IDLE, True), (NO_SIGNAL_IDLE + S, False)):
            self.team.live(instances={"I": inst("backend-dev", last_seen=NOW - delta)})
            self.team.activity([act("backend-dev", "working", ago(hours=1), "I")])
            end = self.timeline()[0]["end"]
            self.assertEqual(end is None, expect_open, delta)

    def test_closed_at_start_when_no_live_entry(self):
        self.team.activity([act("backend-dev", "working", ago(hours=1), "gone")])
        seg = self.timeline()[0]
        self.assertEqual((seg["start"], seg["end"]), (ts(hours=1), ts(hours=1)))

    def test_last_seen_before_start_clamps_to_start(self):
        self.team.live(instances={"I": inst("backend-dev", "finished", last_seen=ago(hours=5))})
        self.team.activity([act("backend-dev", "working", ago(hours=1), "I")])
        seg = self.timeline()[0]
        self.assertEqual(seg["end"], ts(hours=1))

    def test_finished_instance_segment_closed_by_transition_or_last_seen(self):
        self.team.live(instances={"I": inst("backend-dev", "finished", last_seen=ago(minutes=10))})
        self.team.activity([act("backend-dev", "working", ago(hours=1), "I")])
        self.assertEqual(self.timeline()[0]["end"], ts(minutes=10))
        self.team.activity(
            [
                act("backend-dev", "working", ago(hours=1), "I"),
                act("backend-dev", "finished", ago(minutes=15), "I"),
            ]
        )
        self.assertEqual(self.timeline()[0]["end"], ts(minutes=15))

    def test_live_entry_state_idle_does_not_keep_open(self):
        self.team.live(leads={"L": entry("idle", last_seen=ago(minutes=3))})
        self.team.activity([act("team-lead", "working", ago(hours=1), "L")])
        self.assertEqual(self.timeline()[0]["end"], ts(minutes=3))

    def test_working_to_waiting_to_working_transitions(self):
        self.team.live(instances={"I": inst("qa-engineer")})
        self.team.activity(
            [
                act("qa-engineer", "working", ago(minutes=50), "I"),
                act("qa-engineer", "waiting", ago(minutes=40), "I"),
                act("qa-engineer", "working", ago(minutes=30), "I"),
            ]
        )
        tl = self.timeline()
        self.assertEqual(
            [(s["state"], s["start"], s["end"]) for s in tl],
            [
                ("working", ts(minutes=50), ts(minutes=40)),
                ("waiting", ts(minutes=40), ts(minutes=30)),
                ("working", ts(minutes=30), None),
            ],
        )

    def test_repeated_same_state_does_not_split_segment(self):
        self.team.live(instances={"I": inst("qa-engineer")})
        self.team.activity(
            [
                act("qa-engineer", "working", ago(minutes=50), "I"),
                act("qa-engineer", "working", ago(minutes=40), "I"),
                act("qa-engineer", "idle", ago(minutes=30), "I"),
            ]
        )
        self.assertEqual(
            [(s["start"], s["end"]) for s in self.timeline()], [(ts(minutes=50), ts(minutes=30))]
        )

    def test_non_active_states_open_no_segment(self):
        self.team.activity(
            [
                act("team-lead", "idle", ago(hours=2), "L"),
                act("team-lead", "offline", ago(hours=1), "L"),
            ]
        )
        self.assertEqual(self.timeline(), [])

    def test_grouping_by_agent_id_parallel_instances(self):
        self.team.live(instances={"A": inst("frontend-dev", "finished"), "B": inst("frontend-dev")})
        self.team.activity(
            [
                act("frontend-dev", "working", ago(minutes=60), "A"),
                act("frontend-dev", "working", ago(minutes=50), "B"),
                act("frontend-dev", "finished", ago(minutes=40), "A"),
            ]
        )
        by_id = {s["agent_id"]: s for s in self.timeline()}
        self.assertEqual((by_id["A"]["start"], by_id["A"]["end"]), (ts(minutes=60), ts(minutes=40)))
        self.assertEqual((by_id["B"]["start"], by_id["B"]["end"]), (ts(minutes=50), None))

    def test_lines_sorted_by_ts_regardless_of_file_order(self):
        self.team.live(instances={"I": inst("qa-engineer", "finished")})
        self.team.activity(
            [
                act("qa-engineer", "finished", ago(minutes=10), "I"),
                act("qa-engineer", "working", ago(minutes=30), "I"),
            ]
        )
        tl = self.timeline()
        self.assertEqual((tl[0]["start"], tl[0]["end"]), (ts(minutes=30), ts(minutes=10)))

    def test_lines_without_agent_id_grouped_by_agent(self):
        self.team.activity(
            [
                act("backend-dev", "working", ago(minutes=30)),
                act("qa-engineer", "working", ago(minutes=20)),
                act("backend-dev", "idle", ago(minutes=10)),
            ]
        )
        tl = self.timeline()
        self.assertEqual(len(tl), 2)
        be = next(s for s in tl if s["agent"] == "backend-dev")
        self.assertEqual((be["agent_id"], be["end"]), (None, ts(minutes=10)))
        qa = next(s for s in tl if s["agent"] == "qa-engineer")
        self.assertEqual(qa["end"], qa["start"])  # no live entry

    def test_segments_sorted_by_start(self):
        self.team.activity(
            [
                act("qa-engineer", "working", ago(minutes=5), "Z"),
                act("backend-dev", "working", ago(minutes=50), "Y"),
            ]
        )
        starts = [s["start"] for s in self.timeline()]
        self.assertEqual(starts, sorted(starts))

    def test_segment_shape(self):
        self.team.activity([act("qa-engineer", "working", ago(minutes=5), "Z")])
        self.assertEqual(set(self.timeline()[0]), {"agent", "agent_id", "state", "start", "end"})


class FormatTest(TeamTestCase):
    def test_timestamp_forms(self):
        self.team.events(
            [
                {"ts": "2026-12-08T10:00:00Z", "agent": "a", "type": "t"},
                {"ts": "2026-12-08T12:00:00+02:00", "agent": "a", "type": "t"},
                {"ts": "2026-12-08T10:00:00", "agent": "a", "type": "t"},
                {"ts": "2026-12-08T10:00:00.789Z", "agent": "a", "type": "t"},
            ]
        )
        got = [e["ts"] for e in self.team.state()["events"]]
        self.assertEqual(got, ["2026-12-08T10:00:00Z"] * 4)

    def test_server_now_and_now_normalisation(self):
        from datetime import datetime, timezone

        st = self.team.state(
            datetime(2026, 12, 8, 14, 0, 0, 999999, tzinfo=timezone(timedelta(hours=2)))
        )
        self.assertEqual(st["server_now"], "2026-12-08T12:00:00Z")
        st = state_mod.build_state(self.team.path, datetime(2026, 12, 8, 1, 2, 3))
        self.assertEqual(st["server_now"], "2026-12-08T01:02:03Z")
        st = state_mod.build_state(self.team.path)
        self.assertRegex(st["server_now"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_schema_and_top_level_keys(self):
        st = self.team.state()
        self.assertEqual(st["schema_version"], 1)
        self.assertEqual(
            set(st),
            {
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
            },
        )
        self.assertEqual(
            set(st["agents"][1]),
            {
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
            },
        )

    def test_project_name(self):
        base = self.team.path
        team = base / "myrepo" / ".claude" / "team"
        team.mkdir(parents=True)
        self.assertEqual(state_mod.build_state(team, NOW)["project"], "myrepo")
        plain = base / "somewhere"
        plain.mkdir()
        self.assertEqual(state_mod.build_state(plain, NOW)["project"], "somewhere")
        other = base / "x" / "notclaude" / "team"
        other.mkdir(parents=True)
        self.assertEqual(state_mod.build_state(other, NOW)["project"], "team")


if __name__ == "__main__":
    unittest.main()
