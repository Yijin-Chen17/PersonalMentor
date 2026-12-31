"""CLI contract for multi-turn trials, independent of the model and fixtures."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from evals.__main__ import main


class DialogueCliTest(unittest.TestCase):
    def setUp(self):
        def mock(name, **kwargs):
            item = patch(name, **kwargs)
            self.addCleanup(item.stop)
            return item.start()

        self.dialogue = mock("evals.dialogue", create=True)
        self.behavior = mock("evals.__main__.behavior")
        self.behavior.version.return_value = "fixture"
        self.behavior.assess.return_value = dict(status="passed")
        self.dialogue.assess.return_value = dict(status="passed")
        for job in ("regression", "simulate", "benchmark"):
            mock("evals.__main__." + job, return_value=dict(status="passed"))

    def cli(self, *args):
        out = io.StringIO()
        with patch.object(sys, "argv", ["evals", *args]), redirect_stdout(out):
            code = main()
        return code, json.loads(out.getvalue())

    def test_prepare_and_next_preserve_results_and_report_turn_failure(self):
        self.dialogue.prepare.return_value = dict(run="multi", cases=["retry"])
        self.assertEqual(self.cli("dialogue", "prepare"), (0, self.dialogue.prepare.return_value))
        self.dialogue.prepare.assert_called_once_with()
        self.behavior.prepare.assert_not_called()
        self.dialogue.advance.return_value = dict(failures=[], prompt="第二轮")
        args = ("dialogue", "next", "multi", "retry")
        self.assertEqual(self.cli(*args, "1"), (0, self.dialogue.advance.return_value))
        self.dialogue.advance.assert_called_once_with(Path("multi"), "retry", 1, None, None)
        self.dialogue.advance.return_value = dict(failures=["unexpected_writes"])
        self.assertEqual(self.cli(*args, "2", "--branch", "hint", "--reason", "已给出提示"),
                         (1, self.dialogue.advance.return_value))
        self.dialogue.advance.assert_called_with(Path("multi"), "retry", 2, "hint", "已给出提示")

    def test_review_creates_forms_and_grade_requires_completion(self):
        self.dialogue.assess.return_value = dict(status="pending")
        for action, expected in (("review", 0), ("grade", 2)):
            code, result = self.cli("dialogue", action, "multi")
            self.dialogue.assess.assert_called_with(Path("multi"), create=action == "review")
            self.assertEqual((code, result["status"]), (expected, "pending"))
            self.assertEqual(set(result["sections"]), {"dialogues"})
        self.dialogue.assess.return_value = dict(status="passed")
        self.assertEqual(self.cli("dialogue", "grade", "multi")[0], 0)
        self.dialogue.assess.return_value = dict(status="failed")
        self.assertEqual(self.cli("dialogue", "review", "multi")[0], 1)

    def test_full_omits_optional_dialogues_and_marks_missing_required_run(self):
        code, result = self.cli("full", "--run", "single")
        self.assertEqual((code, result["status"]), (0, "passed"))
        self.assertNotIn("dialogues", result["sections"])
        code, result = self.cli("full", "--run", "single", "--require-dialogues")
        self.assertEqual((code, result["sections"]["dialogues"]["status"]), (2, "pending"))
        self.dialogue.assess.assert_not_called()

    def test_strict_flags_are_independent_and_failures_take_priority(self):
        args = ("full", "--run", "single", "--dialogues", "multi")
        self.assertEqual(self.cli(*args, "--require-behavior", "--require-dialogues")[0], 0)
        self.dialogue.assess.assert_called_once_with(Path("multi"))
        self.behavior.assess.assert_called_once_with(Path("single"), False)
        for optional, strict in (("behavior", "dialogues"), ("dialogues", "behavior")):
            self.behavior.assess.return_value = dict(status="pending" if optional == "behavior" else "passed")
            self.dialogue.assess.return_value = dict(status="pending" if optional == "dialogues" else "passed")
            code, result = self.cli(*args, "--require-" + strict)
            self.assertEqual((code, result["status"]), (0, "pending"))
            self.assertEqual(self.cli(*args, "--require-" + optional)[0], 2)
        self.behavior.assess.return_value = dict(status="failed")
        self.assertEqual(self.cli(*args, "--require-dialogues")[0], 1)
        self.behavior.assess.return_value = dict(status="pending")
        self.dialogue.assess.side_effect = ValueError("invalid trial")
        code, result = self.cli(*args, "--require-behavior")
        self.assertEqual((code, result["status"]), (1, "failed"))
        self.assertIn("invalid trial", result["sections"]["dialogues"]["error"])
