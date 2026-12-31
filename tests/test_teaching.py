"""End-to-end checks of teaching reflection, scoped reuse and safe revocation."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.link_fixture import make_link


PACKAGE = Path(__file__).resolve().parents[1] / "skills/personal-mentor"
SCOPE = ("--domain", "编程", "--situation", "调试", "--type", "concept")


def feedback(task, topic="上传", method="先画时间线", experience="positive",
             efficiency="unknown", **fields):
    return dict(kind="feedback", topic=topic, event="feedback:" + task, text="观察 " + task,
                teaching=dict(method=method, experience=experience, efficiency=efficiency, **fields))


def result(task, kind="independent"):
    return dict(kind=kind, event="project:" + task, text="结果 " + task, topic="上传")


class TeachingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "records"
        self.path = self.home / "learner.json"
        self.script = PACKAGE / "scripts/learner_profile.py"

    def cli(self, *args, patch=None, ok=True):
        p = subprocess.run([sys.executable, str(self.script), *args], encoding="utf-8",
                           input=json.dumps(patch), capture_output=True,
                           env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.home)))
        if not ok:
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn("Traceback", p.stderr)
            return
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def add(self, revision=0, **facts):
        return self.cli("apply", patch=dict(revision=revision, facts=facts))

    def test_empty_stage_is_read_only(self):
        report = self.cli("reflect", "--stage", "new")
        self.assertEqual(report["stage"], {})
        self.assertIsNone(report["reuse"])
        self.assertFalse(self.home.exists())

    def test_real_guide_example_is_not_mastery(self):
        guide = (PACKAGE / "references/teaching-reflection.md").read_text(encoding="utf-8")
        patch = json.loads(guide.split("```json\n")[1].split("```")[0])
        self.cli("apply", patch=patch)
        before = self.path.read_bytes()
        report = self.cli("reflect", *SCOPE, "--stage", "retry-1")
        self.assertEqual(report["stage"], {"feedback": ["retry-teaching"], "independent": ["retry-cause"]})
        self.assertIsNone(report["reuse"])
        self.assertFalse(self.cli("progress", "上传")["actions"])
        self.assertEqual(self.cli("reflect", "--all")["strategies"][0]["status"], "trial")
        self.assertEqual(self.path.read_bytes(), before)

    def test_matching_scopes_and_cross_window_reuse(self):
        self.add(a=feedback("a"), b=feedback("b", topic="搜索"),
                 c=feedback("c", "上传", "先给反例", domain="编程"),
                 d=feedback("d", "上传", "先给反例", domain="编程"),
                 e=feedback("e", "上传", "比较回调", situation="调试", type="concept"),
                 f=feedback("f", "上传", "比较回调", situation="调试", type="concept"))
        self.assertEqual(self.cli("reflect")["reuse"]["method"], "先画时间线")
        self.assertEqual(self.cli("reflect", *SCOPE)["reuse"]["method"], "比较回调")
        self.assertEqual(self.cli("reflect", *SCOPE[:-1], "design")["reuse"]["method"], "先给反例")
        self.assertEqual(set(self.cli("read", "比较回调")["facts"]), {"e", "f"})

    def test_never_promote_a_single_topic_to_global_or_merge_scopes(self):
        self.add(a=feedback("a"), b=feedback("b"), c=feedback("c", domain="编程"),
                 d=feedback("d", domain="数学"))
        self.assertIsNone(self.cli("reflect", *SCOPE)["reuse"])
        self.assertEqual(len(self.cli("reflect", "--all")["strategies"]), 3)

    def test_known_scope_overrides_general_and_can_recover(self):
        self.add(a=feedback("a"), b=feedback("b", topic="其他"),
                 c=feedback("c", experience="negative", situation="调试"))
        report = self.cli("reflect", *SCOPE)
        self.assertIsNone(report["reuse"])
        self.assertEqual(report["caution"]["status"], "adjust")
        self.assertIsNotNone(self.cli("reflect", "--situation", "读论文")["reuse"])
        self.add(1, d=feedback("d", efficiency="worse", experience="unknown", situation="调试"))
        self.assertEqual(self.cli("reflect", *SCOPE)["caution"]["status"], "retire")
        self.add(2, e=feedback("e", situation="调试"))
        self.assertIsNone(self.cli("reflect", *SCOPE)["reuse"])
        self.add(3, f=feedback("f", situation="调试"))
        self.assertEqual(self.cli("reflect", *SCOPE)["reuse"]["refs"], ["f", "e"])

    def test_efficiency_needs_corroboration_and_conflicting_signals_pause(self):
        def faster(task, **kw):
            return feedback(task, experience="unknown", efficiency="better", domain="编程", **kw)
        self.add(a=faster("a"), b=faster("b"))
        self.assertIsNone(self.cli("reflect", *SCOPE)["reuse"])
        self.add(1, c=faster("c", result="task"), task=result("c"))
        self.assertIn("task", self.cli("reflect", *SCOPE)["reuse"]["refs"])
        self.add(2, d=feedback("d", domain="编程", efficiency="worse"))
        self.assertEqual(self.cli("reflect", *SCOPE)["caution"]["status"], "check")
        self.add(3, e=feedback("e", domain="编程", result="miss"), miss=result("e", "miss"))
        self.assertEqual(self.cli("reflect", *SCOPE)["caution"]["status"], "check")

    def test_unknown_feedback_does_not_refresh_an_older_strategy(self):
        self.home.mkdir()
        methods = ("旧方法", "旧方法", "新方法", "新方法", "旧方法")
        facts = {str(i): dict(feedback(str(i), method=method, domain="编程",
                                      experience="unknown" if i == 5 else "positive"),
                              date=f"2024-10-0{i}")
                 for i, method in enumerate(methods, 1)}
        self.path.write_text(json.dumps(dict(revision=1, facts=facts, views={})), encoding="utf-8")
        advice = self.cli("reflect", *SCOPE)["reuse"]
        self.assertEqual((advice["method"], advice["refs"]), ("新方法", ["4", "3"]))

    def test_invalid_feedback_and_unrelated_result_never_written(self):
        base = feedback("x")
        invalid = [dict(base, kind="independent", event="chat:x"),
                   feedback("y", result="answer"), feedback("x", topic="其他", result="answer"),
                   feedback("x", experience="silent"), feedback("x", type="weird"),
                   feedback("x", method=""), feedback("x", file="SKILL.md")]
        for bad in invalid:
            self.cli("apply", patch=dict(revision=0, facts=dict(answer=result("x"), f=bad)), ok=False)
        duplicate = dict(base, event="chat:x", text="换渠道复述")
        self.cli("apply", patch=dict(revision=0, facts=dict(f=base, g=duplicate)), ok=False)
        self.assertFalse(self.path.exists())

    def test_correction_and_forgetting_drop_derived_guidance(self):
        self.add(a=feedback("a", situation="调试"), b=feedback("b", situation="调试", result="r"),
                 r=result("b"))
        self.assertIsNotNone(self.cli("reflect", *SCOPE)["reuse"])
        change = self.add(1, r=result("b", "assisted"))
        self.assertEqual(change["unlinked"], ["b"])
        self.assertNotIn("teaching", self.cli("read", "--all")["facts"]["b"])
        self.assertIsNone(self.cli("reflect", *SCOPE)["reuse"])
        self.cli("apply", patch=dict(revision=2, remove=["a"]))
        self.assertFalse(self.cli("reflect", "--all")["strategies"])

    def test_legacy_feedback_and_unrelated_judgments_survive(self):
        legacy = dict(kind="feedback", topic="旧主题", text="需要简洁的解释", event="feedback:old")
        other = dict(legacy, event="feedback:another")
        manual = dict(kind="strategy", topic="旧主题", text="先展示简短例子", refs=["l", "m"])
        self.cli("apply", patch=dict(revision=0, facts=dict(l=legacy, m=other), views=dict(old=manual)))
        self.add(1, a=feedback("a", domain="编程"), b=feedback("b", domain="编程"))
        before = self.path.read_bytes()
        self.cli("apply", patch=dict(revision=1, remove=["l"]), ok=False)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.cli("read", "--all")["views"]["old"]["text"], manual["text"])
        self.assertEqual(self.cli("reflect", *SCOPE)["reuse"]["refs"], ["b", "a"])

    def test_withdraw_strategy_preserves_feedback_and_unrelated_observations(self):
        self.add(a=feedback("a", domain="编程"), b=feedback("b", domain="编程"),
                 c=feedback("c", method="改用反例"))
        self.assertIsNotNone(self.cli("reflect", *SCOPE)["reuse"])
        before = self.path.read_bytes()
        for keys in (["a", "missing"], ["b", "b"]):
            self.cli("apply", patch=dict(revision=1, withdraw=keys), ok=False)
        self.assertEqual(before, self.path.read_bytes())
        self.cli("apply", patch=dict(revision=1, withdraw=["a", "b"]))
        self.assertIsNone(self.cli("reflect", *SCOPE)["reuse"])
        facts = self.cli("read", "--all")["facts"]
        self.assertNotIn("teaching", facts["a"])
        self.assertEqual(facts["b"]["text"], "观察 b")
        self.assertIn("teaching", facts["c"])

    def test_skill_tree_unchanged_including_bytecode_and_symlinked_data(self):
        copy = self.base / "sample"
        shutil.copytree(PACKAGE, copy, ignore=shutil.ignore_patterns("__pycache__"))
        snapshot = {p: p.read_bytes() for p in copy.rglob("*") if p.is_file()}
        self.script = copy / "scripts/learner_profile.py"
        self.add(a=feedback("a"))
        self.cli("reflect", *SCOPE)
        self.home = self.base / "alias"
        make_link(self.home, copy / "scripts")
        self.cli("apply", patch=dict(revision=0, facts={"a": feedback("a")}), ok=False)
        self.assertEqual(snapshot, {p: p.read_bytes() for p in copy.rglob("*") if p.is_file()})


if __name__ == "__main__":
    unittest.main()
