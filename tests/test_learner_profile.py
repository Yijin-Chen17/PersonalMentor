"""Exercise the learner CLI against disposable data, never the user's home."""

from concurrent.futures import ThreadPoolExecutor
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
    return dict(kind=kind, topic="异步", refs=refs, text="用另一组时序核验预测。")


class LearnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "data"
        self.path = self.root / "learner.json"

    def cli(self, *args, patch=None, ok=True):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
            input=json.dumps(patch), env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root)),
        )
        if not ok:
            self.assertNotEqual(proc.returncode, 0)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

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
                [sys.executable, str(SCRIPT), "apply"], text=True, capture_output=True,
                input=json.dumps({"revision": 0, "facts": {key: fact("self", "chat:x", key)}}),
                env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root)))
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(write, ["left", "right"]))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        self.assertIn("Revision conflict", "".join(r.stderr for r in results))
        self.path.write_text("{", encoding="utf-8")
        self.cli("apply", patch={"revision": 0}, ok=False)
        self.assertEqual(self.path.read_text(), "{")


if __name__ == "__main__":
    unittest.main()
