"""Exercise spaced review against disposable profiles and real CLI writes."""

from datetime import date, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts"
AUTO = ("--auto", "--skill", "异步", "--context", "上传", "--target", "B")


def ago(days):
    return (date.today() - timedelta(days=days)).isoformat()


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "data"
        self.path = self.root / "learner.json"
        self.facts = {}

    def add(self, key, days, kind="independent", skill="异步", action="modify",
            context="上传", knowledge="procedure", challenge="routine", **links):
        self.facts[key] = dict(
            date=ago(days), kind=kind, event=f"project:{key}", topic="练习", text=f"观察 {key}",
            performance=dict(skill=skill, action=action, context=context, type=knowledge,
                             challenge=challenge, **links))
        self.root.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(dict(revision=1, facts=self.facts, views={})), encoding="utf-8")

    def cli(self, *args, patch=None, ok=True):
        script = "learner_profile.py" if patch is not None or args[:1] == ("progress",) else "review.py"
        proc = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / script), *args], capture_output=True, encoding="utf-8",
            input=json.dumps(patch), env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root)))
        if not ok:
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
            return
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def items(self, *args):
        return self.cli(*args)["items"]

    def test_empty_and_unverified_are_not_scheduled(self):
        self.assertEqual(self.items(), [])
        self.assertFalse(self.root.exists())
        self.add("m", 20, "miss")
        self.add("h", 15, "assisted")
        self.assertEqual(self.items("--all"), [])

    def test_four_types_due_boundary_and_read_only(self):
        for kind, days in [("memory", 1), ("concept", 3), ("procedure", 3), ("design", 14)]:
            self.add(kind, days, skill=kind, knowledge=kind)
        self.add("soon", 2, skill="other")
        original = self.path.read_bytes()
        got = {i["skill"]: i["mode"] for i in self.items("--limit", "8")}
        self.assertEqual(got, dict(memory="recall", concept="predict",
                                   procedure="practice", design="redesign"))
        later = next(i for i in self.items("--all") if i["skill"] == "other")
        self.assertEqual((later["state"], later["due"]), ("upcoming", ago(-1)))
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_spacing_and_same_day_repeats(self):
        self.add("start", 15)
        self.add("first", 12, retest="start")
        self.add("same", 12, retest="start")
        self.assertEqual(self.items()[0]["interval_days"], 7)
        self.add("early", 10, retest="first")
        self.assertEqual(self.items()[0]["interval_days"], 7)
        self.add("later", 3, retest="early")
        row = self.items("--all")[0]
        self.assertEqual((row["due"], row["interval_days"]), (ago(-11), 14))
        self.assertEqual(self.items(), [])

    def test_unlinked_practice_refreshes_without_promotion(self):
        self.add("base", 12)
        self.add("natural", 1)
        self.assertFalse(self.items())
        self.assertEqual(self.items("--all")[0]["due"], ago(-2))

    def test_failures_pause_and_independent_recovery(self):
        self.add("base", 18)
        self.add("a", 10, "assisted", retest="base")
        self.add("b", 10, "miss", retest="base")
        self.add("retry", 10)
        first = self.items()[0]
        self.assertEqual((first["failures"], first["due"]), (1, ago(9)))
        self.add("c", 6, "miss", retest="retry")
        self.assertFalse(self.items())
        held = self.items("--all")[0]
        self.assertEqual((held["state"], held["mode"]), ("paused", "diagnose"))
        self.add("success", 4, retest="retry")
        self.assertEqual(self.items()[0]["failures"], 0)
        self.assertEqual(self.items()[0]["interval_days"], 3)

    def test_easier_exercise_cannot_hide_challenging_gap(self):
        self.add("hard", 10, challenge="complex")
        self.add("gap", 5, "miss", challenge="complex", retest="hard")
        self.add("easy", 1, challenge="basic")
        row = self.items()[0]
        self.assertEqual((row["anchor"], row["error"]), ("hard", "gap"))

    def test_retention_report_prioritizes_an_unresolved_retest(self):
        self.add("hard", 20, challenge="complex")
        self.add("easy", 19, challenge="basic")
        self.add("other", 18, context="下载", challenge="complex")
        self.add("gap", 14, "miss", challenge="complex", retest="hard")
        self.add("easy_pass", 12, challenge="basic", retest="easy")
        self.add("other_pass", 10, context="下载", challenge="complex", retest="other")
        report = self.cli("progress", "异步")["actions"]["modify"]
        self.assertEqual(report["retention"], "review")
        self.assertEqual(report["review_evidence"], ["hard", "gap"])
        self.add("repair", 5, challenge="complex")
        self.assertEqual(self.cli("progress", "异步")["actions"]["modify"]["retention"], "review")
        self.add("verified", 1, challenge="complex", retest="repair")
        report = self.cli("progress", "异步")["actions"]["modify"]
        self.assertEqual(report["retention"], "verified")
        self.assertEqual(report["review_evidence"], ["repair", "verified"])

    def test_new_context_gets_probe_not_credit_or_failure(self):
        self.add("base", 20, context="搜索")
        probe = self.items(*AUTO)[0]
        self.assertEqual((probe["mode"], probe["target_context"]), ("transfer", "上传"))
        self.add("new", 5, "miss")
        self.assertFalse(self.items(*AUTO))
        self.assertEqual(self.items("--context", "搜索", "--skill", "异步")[0]["failures"], 0)
        self.add("transfer", 1, transfer="base")
        self.assertFalse(self.items(*AUTO))
        self.assertEqual(len(self.items("--all")), 2)

    def test_legacy_mixed_retests_remain_readable_without_retention_credit(self):
        self.add("origin", 20, challenge="complex")
        self.add("other", 15, context="搜索", challenge="complex",
                 transfer="origin", retest="origin")
        self.add("easier", 10, retest="origin")
        original = self.path.read_bytes()
        report = self.cli("progress", "异步")["actions"]["modify"]
        self.assertEqual(report["retention"], "untested")
        self.assertEqual(report["transfer"], ["origin", "other"])
        self.assertEqual(self.items(*AUTO)[0]["anchor"], "origin")
        self.assertEqual(self.path.read_bytes(), original)

    def test_mixed_assisted_retests_cannot_pause_practice_or_block_an_accepted_goal(self):
        self.add("other", 21, context="搜索")
        self.add("hard", 20, context="预览", challenge="complex")
        self.add("base", 12)
        self.add("first", 9, "assisted", retest="other")
        self.add("second", 6, "assisted", retest="hard")
        row = self.items(*AUTO)[0]
        self.assertEqual((row["failures"], row["due"]), (0, ago(9)))
        report = self.cli("progress", "异步", "--context", "上传", "--require", "modify")
        self.assertTrue(report["goal"]["covered"])
        self.assertEqual(report["actions"]["modify"]["retention"], "untested")
        self.add("real_miss", 3, "miss", retest="other")
        self.assertEqual(self.items(*AUTO)[0]["failures"], 1)
        self.assertEqual(self.cli("progress", "异步")["actions"]["modify"]["recheck"], ["real_miss"])

    def test_unequal_difficulty_does_not_consume_daily_retest_slot(self):
        self.add("base", 10)
        self.add("other", 9, skill="设计", challenge="basic")
        self.add("harder", 0, skill="设计", challenge="complex", retest="other")
        self.assertEqual(self.items(*AUTO)[0]["anchor"], "base")

    def test_real_retest_advances_both_reports_without_separate_review_queue(self):
        self.add("first", 5)
        new = dict(self.facts["first"], event="quiz:again", text="独立修改了另一个重试判断。",
                   performance=dict(self.facts["first"]["performance"], retest="first"))
        del new["date"]
        self.cli("apply", patch=dict(revision=1, facts={"again": new}))
        self.assertEqual(self.cli("progress", "异步")["actions"]["modify"]["retention"], "verified")
        self.assertEqual(self.items("--all")[0]["due"], ago(-7))
        self.assertEqual({p.name for p in self.root.iterdir()},
                         {"learner.json", "profile-meta.json", "backups"})
        self.assertEqual({p.name for p in (self.root / "backups").iterdir()}, {"history.sqlite3"})

    def test_scope_priority_exclusions_and_limits(self):
        self.add("old", 99, action="verify")
        self.add("fix", 20)
        self.add("failed", 3, "miss", retest="fix")
        for i in range(5):
            self.add(f"k{i}", 5 + i, skill=f"s{i}")
        self.assertEqual(self.items(*AUTO)[0]["anchor"], "fix")
        self.assertEqual(self.items(*AUTO[:-1], "A")[0]["anchor"], "old")
        self.assertEqual([i["skill"] for i in self.items()], ["异步", "s4", "s3"])
        self.assertEqual([i["skill"] for i in self.items(
            "--exclude", "异步", "--exclude", "s4", "--limit", "1")], ["s3"])

    def test_today_suppresses_siblings_and_further_automatic_prompts(self):
        self.add("base", 10)
        self.add("a", 8, skill="设计")
        self.add("b", 5, skill="设计", action="build")
        self.add("c", 0, skill="设计", retest="a")
        self.assertFalse(self.items(*AUTO))
        self.assertEqual([i["skill"] for i in self.items()], ["异步"])

    def test_forgetting_and_correction_replay_without_cached_state(self):
        self.add("base", 18)
        self.add("pass", 8, retest="base")
        self.assertEqual(self.items()[0]["interval_days"], 7)
        revised = dict(self.facts["base"], kind="assisted")
        del revised["date"]
        result = self.cli("apply", patch=dict(revision=1, facts={"base": revised}))
        self.assertEqual(result["unlinked"], ["pass"])
        self.assertEqual(self.items()[0]["interval_days"], 3)
        self.cli("apply", patch=dict(revision=2, remove=["pass"]))
        self.assertEqual(self.items("--all"), [])

    def test_guardrails(self):
        self.cli("--auto", ok=False)
        self.cli("--context", "上传", ok=False)
        self.cli("--limit", "0", ok=False)
        self.add("future", -1)
        self.assertFalse(self.items("--all"))
        self.path.write_text("{", encoding="utf-8")
        self.cli(ok=False)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{")
