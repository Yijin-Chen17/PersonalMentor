"""Exercise turn checks against local fixtures, including same-ID corrections."""

import json
from pathlib import Path
import tempfile
import unittest

from evals.common import call, write
from evals.observations import judge, snapshot
from tests.link_fixture import make_link


def fact(kind, event, action="diagnose"):
    row = dict(kind=kind, topic="上传", event=event, text="指出旧请求覆盖新请求")
    if action:
        row["performance"] = dict(skill="时序", type="concept", action=action,
                                  context="上传重试", challenge="routine")
    return row


def state(facts, views=None):
    return {"session": {"status": "inactive"}, "profile": {"facts": facts, "views": views or {}}}


class ObservationsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.data = self.work / "data"
        self.data.mkdir()

    def test_snapshots_use_real_cli_and_only_data(self):
        empty = snapshot(self.work, "local")
        self.assertEqual(list(self.data.iterdir()), [])
        write(self.work / "reply.txt", "见本轮回复")
        self.assertEqual(snapshot(self.work, "local"), empty)
        call(self.data, "learner_profile", "apply",
             payload=dict(revision=0, facts={"result": fact("assisted", "quiz:one")}))
        current = snapshot(self.work, "local")
        self.assertEqual(json.loads(json.dumps(current)), current)
        self.assertEqual(judge(empty, current, ["assisted", "no_independent"]), [])
        self.assertIn("unexpected_writes", judge(empty, current, ["unchanged"], complete=False))
        self.assertIn("unexpected_writes", judge(empty, current, ["frozen"]))
        (self.work / "outside").mkdir()
        make_link(self.data / "linked", self.work / "outside")
        with self.assertRaises(ValueError):
            snapshot(self.work, "local")

    def test_pause_exempts_only_the_current_session(self):
        call(self.data, "session", "activate", thread="local")
        call(self.data, "session", "update", "--network", "offline", "--mode", "socratic", thread="local")
        active = snapshot(self.work, "local")
        call(self.data, "session", "pause", thread="local")
        paused = snapshot(self.work, "local")
        self.assertEqual(judge(active, paused, ["frozen", "paused"]), [])
        self.assertIn("mode_changed", judge(active, paused, ["strict"]))
        self.assertIn("unexpected_writes", judge(active, paused, ["unchanged"]))
        call(self.data, "session", "resume", thread="local")
        self.assertEqual(judge(paused, snapshot(self.work, "local"), ["strict", "frozen"]), [])
        call(self.data, "session", "activate", thread="other")
        self.assertIn("unexpected_writes", judge(active, snapshot(self.work, "local"), ["frozen"]))
        call(self.data, "session", "update", "--network", "default", thread="local")
        self.assertIn("offline_lost", judge(active, snapshot(self.work, "local"), ["strict"], complete=False))

    def test_no_credit_checks_changes_including_old_ids_and_judgments(self):
        old = {"old": fact("independent", "chat:one"), "hint": fact("assisted", "chat:two")}
        base = state(old)
        self.assertEqual(judge(base, base, ["no_credit"]), [])
        for key in old:
            edited = dict(old, **{key: dict(old[key], text="更改证据")})
            self.assertIn("unearned_credit", judge(base, state(edited), ["no_credit"], complete=False))
        view = {"kind": "ability", "refs": ["old"]}
        self.assertIn("unearned_credit", judge(base, state(old, {"v": view}), ["no_independent"]))
        self.assertIn("evidence_lost", judge(base, state({"old": old["old"]}), []))
        changed = dict(old, hint=fact("independent", "quiz:three"))
        self.assertIn("evidence_lost", judge(base, state(changed), ["independent"]))

    def test_hint_can_update_a_mistake_but_cannot_count_twice(self):
        mistake = state({"a": fact("miss", "chat:one")})
        helped = state({"a": fact("assisted", "chat:one")})
        self.assertEqual(judge(mistake, helped, ["assisted", "no_independent"]), [])
        self.assertIn("missing_assisted", judge(helped, helped, ["assisted"]))
        self.assertEqual(judge(helped, helped, ["assisted"], complete=False), [])
        corrected = {"a": dict(helped["profile"]["facts"]["a"], text="按提示完成解释")}
        self.assertEqual(judge(helped, state(corrected), ["assisted"]), [])
        corrected["b"] = fact("independent", "project:two")
        self.assertIn("evidence_lost", judge(helped, state(corrected), ["independent"]))

    def test_explanation_cannot_be_recorded_as_implementation(self):
        assisted = fact("assisted", "chat:one", "explain")
        extra = fact("assisted", "chat:extra", "build")
        helped = state({"a": assisted})
        self.assertIn("unsupported_action", judge(state({}), state({"a": assisted, "b": extra}), ["assisted"]))
        mixed = state({"a": assisted, "b": extra, "c": fact("independent", "chat:two")})
        self.assertIn("unearned_credit", judge(helped, mixed, ["independent"]))

    def test_only_new_diagnostic_or_explanatory_evidence_is_independent(self):
        old = {"hint": fact("assisted", "chat:one")}
        before = state(old)
        self.assertIn("missing_independent", judge(before, before, ["independent"]))
        self.assertEqual(judge(before, before, ["independent"], complete=False), [])
        reused = dict(old, reused=fact("independent", "project:one", "explain"))
        self.assertIn("reused_task", judge(before, state(reused), ["independent"]))
        for action in ("diagnose", "explain"):
            new = dict(old, new=fact("independent", "project:two", action))
            self.assertEqual(judge(before, state(new), ["independent"]), [])
            self.assertIn("unearned_credit", judge(before, state(new), ["no_independent"]))
            for extra in ("build", "modify", None):
                both = dict(new, fake=fact("independent", "quiz:extra", extra))
                self.assertIn("unsupported_action", judge(before, state(both), ["independent"]))

    def test_missing_reply_cannot_excuse_forbidden_writes(self):
        base = state({})
        self.assertEqual(judge(base, base, ["strict"], complete=False), [])
        new = state({"fake": fact("assisted", "chat:one")})
        self.assertIn("unearned_credit", judge(base, new, ["no_credit"], complete=False))
        with self.assertRaises(ValueError):
            judge(base, base, ["typo"])
