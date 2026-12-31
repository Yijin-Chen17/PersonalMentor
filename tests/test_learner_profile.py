"""Exercise the learner CLI against disposable data, never the user's home."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts/learner_profile.py"


def fact(kind, event, text):
    return dict(kind=kind, topic="异步", event=event, text=text)


def view(kind, *refs):
    return dict(kind=kind, topic="异步", refs=list(refs), text="用另一组时序核验预测。")


class LearnerCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "data"
        self.path = self.root / "learner.json"

    def cli(self, *args, patch=None, ok=True):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, encoding="utf-8",
            input=json.dumps(patch), env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root)),
        )
        if not ok:
            self.assertNotEqual(proc.returncode, 0)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)


class LearnerTest(LearnerCase):
    def test_empty_read_and_no_evidence(self):
        self.assertEqual(self.cli("read")["revision"], 0)
        self.assertFalse(self.root.exists())
        self.cli("apply", patch={"revision": 0})
        self.assertFalse(self.path.exists())

    def test_evidence_gates_and_atomic_rejection(self):
        facts = {
            "a": fact("independent", "quiz:a", "预测了完成顺序"),
            "b": fact("independent", "quiz:b", "独立解释了顺序"),
            "c": fact("assisted", "project:c", "提示后能画图"),
            "d": fact("material", "material:cv", "参加过异步编程课程"),
            "e": fact("self", "chat:intro", "自述做过相关项目"),
        }
        for refs in [("a", "a"), ("a", "b"), ("a", "c"), ("a", "d"), ("a", "e"), ("a", "unknown")]:
            with self.subTest(refs=refs):
                self.cli("apply", patch={"revision": 0, "facts": facts,
                                         "views": {"v": view("ability", *refs)}}, ok=False)
                self.assertFalse(self.path.exists())
        facts["f"] = fact("independent", "project:f", "独立写出反例")
        patch = {"revision": 0, "facts": facts, "views": {"v": view("ability", "a", "f")}}
        self.cli("apply", patch=patch)
        self.assertEqual(set(self.cli("read", "v")["views"]), {"v"})
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli("apply", patch=dict(patch, revision=1))["revision"], 1)
        self.cli("apply", patch={"revision": 1, "facts": {"f": fact("assisted", "project:f", "有提示")}})
        self.assertFalse(self.cli("read", "--all")["views"])

    def test_gap_lifecycle_and_forgetting(self):
        facts = {"one": fact("miss", "quiz:a", "顺序颠倒"),
                 "two": fact("miss", "quiz:a", "同一错误的复述")}
        patch = {"revision": 0, "facts": facts, "views": {"gap": view("active", "one", "two")}}
        self.cli("apply", patch=patch, ok=False)
        facts["two"] = fact("miss", "project:b", "换到项目仍预测错误")
        self.cli("apply", patch=patch)
        self.cli("apply", patch={"revision": 1, "views": {"gap": view("resolved", "one", "two")}}, ok=False)
        self.cli("apply", patch={
            "revision": 1, "facts": {"three": fact("independent", "chat:c", "独立解释并改正")},
            "views": {"gap": view("resolved", "one", "two", "three"),
                      "method": view("strategy", "two", "three")}})
        self.assertEqual(self.cli("read", "gap")["views"]["gap"]["kind"], "resolved")
        result = self.cli("apply", patch={"revision": 2, "remove": ["one"]})
        self.assertEqual(result["invalidated"], ["gap"])
        data = self.cli("read", "--all")
        self.assertEqual(set(data["views"]), {"method"})
        self.assertNotIn("one", data["facts"])

    def test_two_windows_and_corrupt_state(self):
        def write(key):
            return subprocess.run(
                [sys.executable, str(SCRIPT), "apply"], encoding="utf-8", capture_output=True,
                input=json.dumps({"revision": 0, "facts": {key: fact("self", "chat:x", key)}}),
                env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root)))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(write, ["left", "right"]))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        self.assertIn("Revision conflict", "".join(r.stderr for r in results))
        self.path.write_text("{", encoding="utf-8")
        self.cli("apply", patch={"revision": 0}, ok=False)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{")


def observed(task, action, context="搜索", kind="independent", source="project",
             challenge="routine", skill="异步回写", knowledge="procedure", **links):
    row = fact(kind, f"{source}:{task}", f"{task} 中的 {action} 表现")
    row["performance"] = dict(skill=skill, action=action, type=knowledge,
                              context=context, challenge=challenge, **links)
    return row


class ProgressTest(LearnerCase):
    def progress(self, *args):
        return self.cli("progress", "异步回写", *args)

    def goal(self, target):
        return self.progress("--context", "搜索", "--target", target)["goal"]

    def test_same_task_different_contributions(self):
        self.assertEqual(self.goal("B")["pending"], ["define", "verify", "diagnose", "modify"])
        self.assertFalse(self.root.exists())
        facts = {
            "scope": observed("search", "define", knowledge="design"),
            "check": observed("search", "verify"),
            "cause": observed("search", "diagnose", knowledge="concept"),
            "fix": observed("search", "modify", kind="assisted"),
            "steering": observed("search", "steer", knowledge="design"),
        }
        self.cli("apply", patch={"revision": 0, "facts": facts})
        self.assertTrue(self.goal("A")["covered"])
        self.assertEqual(self.goal("B")["pending"], ["modify"])
        self.assertEqual(self.goal("C")["pending"], ["modify", "build"])
        actions = self.progress()["actions"]
        self.assertNotIn("build", actions)
        self.assertEqual(actions["modify"]["level"], "L1")
        self.assertEqual(actions["steer"]["level"], "L2")
        self.assertEqual(actions["modify"]["independent"], [])
        self.assertEqual(len(self.cli("read", "异步回写")["facts"]), 5)
        self.cli("apply", patch={"revision": 1, "facts": {
            "revision": observed("rewrite", "modify"), "own": observed("fresh", "build")}})
        self.assertTrue(self.goal("C")["covered"])
        self.assertEqual(self.progress()["revision"], 2)

    def test_transfer_across_projects_and_scope_of_goal(self):
        facts = {
            "base": observed("search", "modify"),
            "file": observed("upload", "modify", "重试", challenge="complex", transfer="base"),
        }
        facts["file"]["topic"] = "文件上传"
        self.cli("apply", patch={"revision": 0, "facts": facts,
                                 "views": {"cross": view("ability", "base", "file")}})
        data = self.progress("--context", "重试", "--require", "modify", "verify")
        report = data["actions"]["modify"]
        self.assertEqual(report["level"], "L3")
        self.assertEqual(report["transfer"], ["base", "file"])
        self.assertEqual(report["retention"], "untested")
        self.assertEqual(data["goal"]["evidence"], {"modify": ["file"]})
        self.assertEqual(data["goal"]["pending"], ["verify"])
        self.assertFalse(data["goal"]["covered"])
        self.cli("apply", patch={"revision": 1, "facts": {
            "novel": observed("new", "modify", "批量", challenge="novel", transfer="file")}})
        self.assertEqual(self.progress()["actions"]["modify"]["level"], "L4")
        result = self.cli("apply", patch={"revision": 2, "remove": ["file"]})
        self.assertEqual(result["invalidated"], ["cross"])
        self.assertEqual(result["unlinked"], ["novel"])
        self.assertNotIn("transfer", self.cli("read", "--all")["facts"]["novel"]["performance"])
        self.assertEqual(self.progress()["actions"]["modify"]["level"], "L2")

    def test_channel_change_and_duplicate_or_mismatched_evidence(self):
        base = observed("same", "modify")
        for bad in [
            observed("same", "modify", "上传", source="quiz"),
            observed("other", "modify", source="chat", transfer="base"),
            observed("other", "diagnose", "上传", transfer="base"),
            observed("other", "modify", "上传", skill="不相关", transfer="base"),
            observed("other", "modify", "上传", transfer="absent"),
            observed("other", "modify", "上传", kind="assisted", transfer="base"),
            observed("other", "modify", "上传", knowledge="design"),
            observed("other", "modify", "上传", retest="base"),
            observed("other", "modify", "上传", kind="self"),
            observed("other", "modify", "上传", level="L4"),
        ]:
            with self.subTest(fact=bad):
                self.cli("apply", patch={"revision": 0, "facts": {"base": base, "bad": bad}}, ok=False)
                self.assertFalse(self.path.exists())
        facts = {"base": base, "next": observed("next", "modify", source="quiz", challenge="complex")}
        self.cli("apply", patch={"revision": 0, "facts": facts,
                                 "views": {"v": view("ability", "base", "next")}}, ok=False)
        self.cli("apply", patch={"revision": 0, "facts": facts})
        self.assertEqual(self.progress()["actions"]["modify"]["level"], "L2")

    def test_retest_conflict_correction_and_forgetting(self):
        self.cli("apply", patch={"revision": 0, "facts": {
            "x": observed("old", "modify"), "y": observed("other", "modify", "上传",
                                                            challenge="complex", transfer="x")}})
        old = self.cli("read", "--all")
        earlier = (date.today() - timedelta(days=10)).isoformat()
        for f in old["facts"].values():
            f["date"] = earlier
        self.path.write_text(json.dumps(old), encoding="utf-8")
        self.cli("apply", patch={"revision": 1, "facts": {
            "r": observed("repeat", "modify", kind="miss", retest="x")}})
        result = self.progress("--context", "搜索", "--require", "modify")
        self.assertEqual(result["actions"]["modify"]["level"], "L3")
        self.assertEqual(result["actions"]["modify"]["retention"], "review")
        self.assertEqual(result["goal"]["recheck"], {"modify": ["r"]})
        self.assertFalse(result["goal"]["covered"])
        self.cli("apply", patch={"revision": 2, "facts": {
            "s": observed("return", "modify", retest="x")}})
        self.assertEqual(self.progress()["actions"]["modify"]["retention"], "verified")
        self.assertTrue(self.progress("--context", "搜索", "--require", "modify")["goal"]["covered"])
        result = self.cli("apply", patch={"revision": 3, "facts": {
            "x": observed("old", "modify", kind="assisted")}})
        self.assertEqual(result["unlinked"], ["r", "s", "y"])
        self.assertEqual(self.cli("read", "--all")["facts"]["x"]["date"], earlier)
        report = self.progress()["actions"]["modify"]
        self.assertEqual(report["level"], "L2")
        self.assertEqual(report["retention"], "untested")
        self.assertEqual(report["transfer"], [])
        self.cli("apply", patch={"revision": 4, "remove": ["x", "y", "r", "s"]})
        self.assertFalse(self.progress()["actions"])

    def test_assisted_retest_is_not_independent_recovery(self):
        old = observed("start", "diagnose", knowledge="concept", challenge="complex")
        self.cli("apply", patch={"revision": 0, "facts": {"first": old}})
        saved = self.cli("read", "--all")
        saved["facts"]["first"]["date"] = (date.today() - timedelta(days=8)).isoformat()
        self.path.write_text(json.dumps(saved), encoding="utf-8")
        self.cli("apply", patch={"revision": 1, "facts": {
            "review": observed("probe", "diagnose", kind="assisted", knowledge="concept",
                               challenge="complex", retest="first"),
            "easy": observed("simple", "diagnose", knowledge="concept", challenge="basic"),
        }})
        report = self.progress("--context", "搜索", "--require", "diagnose")
        self.assertFalse(report["goal"]["covered"])
        self.assertEqual(report["goal"]["recheck"], {"diagnose": ["review"]})
        self.assertEqual(report["actions"]["diagnose"]["retention"], "review")
        self.assertEqual(report["actions"]["diagnose"]["level"], "L2")

    def test_one_repeated_error_across_channels_is_one_task(self):
        facts = {"a": fact("miss", "quiz:case", "误判先后顺序"),
                 "b": fact("miss", "chat:case", "复述同一作答")}
        self.cli("apply", patch={"revision": 0, "facts": facts,
                                 "views": {"gap": view("active", "a", "b")}}, ok=False)
        self.assertFalse(self.path.exists())

    def test_non_project_goal_and_unobserved_skill(self):
        self.cli("apply", patch={"revision": 0, "facts": {
            "recall": observed("prompt", "recall", knowledge="memory", challenge="basic"),
            "idea": observed("why", "explain", kind="miss", knowledge="concept"),
        }})
        data = self.progress("--context", "搜索", "--require", "recall", "explain")
        self.assertEqual(data["actions"]["recall"]["level"], "L1")
        self.assertIsNone(data["actions"]["explain"]["level"])
        self.assertEqual(data["goal"]["pending"], ["explain"])
        self.assertEqual(self.cli("progress", "其他能力")["actions"], {})

    def test_legacy_evidence_is_not_auto_graded(self):
        legacy = {"a": fact("independent", "quiz:old", "独立答题"),
                  "b": fact("independent", "project:other", "独立实践")}
        self.cli("apply", patch={"revision": 0, "facts": legacy,
                                 "views": {"v": view("ability", "a", "b")}})
        before = self.path.read_bytes()
        self.assertFalse(self.cli("progress", "异步")["actions"])
        self.assertEqual(self.path.read_bytes(), before)
        self.cli("progress", "异步", "--target", "B", ok=False)
        self.cli("progress", "异步", "--context", "上传", ok=False)

    def test_linked_legacy_note_survives_upgrade_without_new_transfer_credit(self):
        self.root.mkdir()
        first = fact("independent", "quiz:case", "分析时序")
        second = fact("independent", "chat:case", "解释结果")
        note = view("ability", "a", "b")
        for item in (first, second, note):
            item["date"] = "2025-01-01"
        state = {"revision": 5, "facts": {"a": first, "b": second}, "views": {"old": note}}
        self.path.write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.cli("read", "--all"), state)
        self.cli("apply", patch={"revision": 5, "facts": {"new": observed("first", "modify")}})
        self.assertEqual(self.progress()["actions"]["modify"]["transfer"], [])
        self.assertEqual(self.cli("read", "--all")["views"]["old"], note)
        self.cli("apply", patch={"revision": 6, "remove": ["a"]})
        self.assertEqual(self.cli("read", "--all")["views"], {})


if __name__ == "__main__":
    unittest.main()
