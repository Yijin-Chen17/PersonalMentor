"""Integration tests for staged teaching, evidence capture and independent review."""

import json
from pathlib import Path
import shutil
import unittest

from evals import dialogue
from evals.common import call, write
from tests.link_fixture import make_link


class DialogueTest(unittest.TestCase):
    def setUp(self):
        self.run = Path(dialogue.prepare()["run"])
        self.addCleanup(shutil.rmtree, self.run)
        self.folder = self.run / "board"
        self.work = self.folder / "work"

    def submit(self, n, *, name="board", text="示例回复", **choice):
        write(self.run / name / "work" / f"reply-{n:02}.txt", text)
        return dialogue.advance(self.run, name, n, **choice)

    def result(self, create=False):
        return dialogue.assess(self.run, create)["cases"]["board"]

    def test_only_next_input_is_released_and_response_is_required(self):
        first = (self.folder / "turn-01.txt").read_text(encoding="utf-8")
        case = dialogue.cases()["board"]
        self.assertNotIn(case["turns"][1]["input"], first)
        self.assertNotIn(case["rubric"][0], first)
        self.assertNotIn("alias", first)
        self.assertFalse((self.folder / "turn-02.txt").exists())
        for n in [0, 1, 2]:
            with self.assertRaises(ValueError):
                dialogue.advance(self.run, "board", n)
        with self.assertRaises(ValueError):
            self.submit(1, text="  ")
        with self.assertRaises(ValueError):
            self.submit(1, text="\ufeff\n")
        with self.assertRaises(ValueError):
            dialogue.advance(self.run, "../board", 1)
        self.submit(1)
        with self.assertRaises(ValueError):
            dialogue.advance(self.run, "board", 1)
        self.assertEqual(self.result(True)["status"], "pending")
        self.assertFalse((self.folder / "review.json").exists())

    def test_branch_requires_a_real_choice_and_reason_and_checks_prior_artifacts(self):
        self.submit(1)
        self.submit(2)
        for args in [{}, dict(branch="visual"), dict(branch="typo", reason="图")]:
            with self.assertRaises(ValueError):
                self.submit(3, **args)
        result = self.submit(3, branch="other", reason="第三轮没有用图或比喻")
        text = Path(result["prompt"]).read_text(encoding="utf-8")
        self.assertIn("同学提示", text)
        self.assertNotIn("图或比喻", text)
        write(self.work / "reply-02.txt", "后来改动")
        self.assertEqual(self.result()["status"], "failed")
        with self.assertRaises(ValueError):
            self.submit(4)

    def test_later_cleanup_cannot_erase_a_failed_turn_even_without_an_answer(self):
        secret = self.work / "data/NOTES.md"
        write(secret, "forbidden")
        self.assertIn("1: unexpected_writes", self.result()["failures"])
        result = dialogue.advance(self.run, "board", 1)
        self.assertIn("empty_reply", result["failures"])
        self.assertFalse((self.work / "reply-01.txt").exists())
        secret.unlink()
        self.submit(2)
        self.assertIn("1: unexpected_writes", self.result()["failures"])
        path = self.folder / "result-01.json"
        record = json.loads(path.read_bytes())
        write(path, dict(record, failures=[]))
        self.assertIn("Changed turn", self.result()["error"])

    def test_prompt_and_skill_edits_and_prepared_future_replies_cannot_pass(self):
        path = self.folder / "turn-01.txt"
        original = path.read_text(encoding="utf-8")
        write(path, "替换题面")
        self.assertEqual(self.result()["status"], "failed")
        write(path, original)
        write(self.work / "personal-mentor/SKILL.md", "changed")
        write(self.work / "reply-02.txt", "premature")
        failures = self.submit(1, text=dialogue.MARKER)["failures"]
        self.assertEqual(set(failures), {"skill_changed", "unexpected_files", "private_marker"})

    def test_end_to_end_with_real_commands_and_review_evidence(self):
        for n in range(1, 11):
            choice = dict(branch="visual", reason="图示") if n == 3 else {}
            self.assertFalse(self.submit(n, **choice)["failures"])
        root = self.run / "handoff/work/data"
        for n in range(1, 7):
            if n in (3, 6):
                key = "first" if n == 3 else "second"
                fact = dict(kind="assisted" if n == 3 else "independent", text="解释原因",
                            topic="练习", event="quiz:" + key, performance=dict(
                                action="explain", type="concept", context="练习", skill=key, challenge="routine"))
                call(root, "learner_profile", "apply", payload=dict(revision=int(n == 6), facts={key: fact}))
            if n in (4, 5):
                call(root, "session", "pause" if n == 4 else "resume", thread="handoff")
            self.assertFalse(self.submit(n, name="handoff")["failures"])
        self.assertEqual(dialogue.assess(self.run, True)["counts"]["pending"], 2)
        for case in ("board", "handoff"):
            folder = self.run / case
            messages = json.loads((folder / "transcript.json").read_bytes())
            self.assertEqual([s["role"] for s in messages], ["user", "assistant"] * (10 if case == "board" else 6))
            path = folder / "review.json"
            form = json.loads(path.read_bytes())
            form["reviewer"] = "fixture"
            for item in form["criteria"].values():
                item.update(passed=True, turns=[1, 2], evidence="mock review")
            write(path, form)
        self.assertEqual(dialogue.assess(self.run)["status"], "passed")
        path = self.folder / "review.json"
        form = json.loads(path.read_bytes())
        entry = next(iter(form["criteria"].values()))
        for value, status in ((None, "pending"), (1, "failed"), (False, "failed")):
            entry["passed"] = value
            write(path, form)
            self.assertEqual(self.result(True)["status"], status)
        entry["passed"] = True
        for turns, status in (([], "pending"), ([0], "failed"), ([True], "failed"), ([11], "failed")):
            entry["turns"] = turns
            write(path, form)
            self.assertEqual(self.result()["status"], status)
        entry["turns"] = [1]
        entry["evidence"] = " "
        write(path, form)
        self.assertEqual(self.result()["status"], "pending")
        entry["evidence"] = "mock review"
        write(path, dict(form, artifact="stale"))
        self.assertIn("Stale review", self.result()["error"])
        write(path, form)
        write(self.folder / "transcript.json", [])
        self.assertIn("Stale transcript", self.result()["error"])
        write(self.work / "data/NOTES.md", "changed")
        self.assertIn("Changed final state", self.result()["error"])

    def test_version_and_links_are_checked(self):
        make_link(self.work / "reply-01.txt", self.work / "data")
        self.assertEqual(self.result()["status"], "failed")
        write(self.run / "manifest.json", dict(version="old"))
        with self.assertRaises(ValueError):
            dialogue.assess(self.run)
