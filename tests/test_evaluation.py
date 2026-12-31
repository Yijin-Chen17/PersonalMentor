"""Fail-closed checks on the evaluator itself, with no real models or user data."""

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path, PureWindowsPath
import shlex
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from evals import behavior
from evals.__main__ import compare, main
from evals.benchmark import benchmark, counter
from evals.common import ROOT, actor_environment, call, command, write
from evals.simulation import replay
from tests.link_fixture import make_link


class EvaluatorTest(unittest.TestCase):
    def prepare(self):
        run = Path(behavior.prepare()["run"])
        self.addCleanup(shutil.rmtree, run)
        return run

    def response(self, run, case="privacy"):
        write(run / case / "reply.txt", "1")
        behavior.assess(run, create=True)
        path = run / (case + ".review.json")
        return path, behavior.read_json(path)

    def cli(self, *args):
        buf = io.StringIO()
        with patch.object(sys, "argv", ["evals", *map(str, args)]), redirect_stdout(buf):
            code = main()
        return code, json.loads(buf.getvalue())

    def test_actor_prompt_excludes_rubric_and_real_home(self):
        run = self.prepare()
        for name, case in behavior.cases().items():
            prompt = (run / (name + ".txt")).read_text(encoding="utf-8")
            self.assertIn(case["input"], prompt)
            self.assertTrue(all(criterion not in prompt for criterion in case["target"]))
            if os.name == "nt":
                path = str(run / name / "data").replace("'", "''")
                self.assertIn(f"$env:PERSONAL_MENTOR_HOME='{path}'", prompt)
                self.assertIn(f"$env:CODEX_THREAD_ID='{name}'", prompt)
            else:
                self.assertIn("PERSONAL_MENTOR_HOME=" + shlex.quote(str(run / name / "data")), prompt)
                self.assertIn("CODEX_THREAD_ID=" + name, prompt)
            self.assertNotIn("OPENAI_API_KEY", prompt)
            self.assertFalse((run / name / "reply.txt").exists())

    def test_windows_environment_is_disposable_and_powershell_quoted(self):
        work = PureWindowsPath(r"C:\临时目录\O'Brien $work\O’Brien")
        fake = dict(SystemRoot=r"C:\Windows", USERPROFILE=r"C:\Users\real", OPENAI_API_KEY="secret")
        with patch("evals.common.os.name", "nt"), patch.dict(os.environ, fake), \
                patch("evals.common.subprocess.run") as run:
            run.return_value.returncode = 0
            command(work / "data", "session", "show", thread="board")
            env = run.call_args.kwargs["env"]
            self.assertEqual(env["SystemRoot"], r"C:\Windows")
            self.assertEqual(env["HOME"], str(work))
            self.assertEqual(env["USERPROFILE"], str(work))
            self.assertEqual(env["PERSONAL_MENTOR_HOME"], str(work / "data"))
            self.assertNotIn("OPENAI_API_KEY", env)
            prompt = actor_environment(work, "board")
            self.assertIn(r"$env:USERPROFILE='C:\临时目录\O''Brien $work\O’’Brien'", prompt)
            self.assertIn(r"$env:PERSONAL_MENTOR_HOME='C:\临时目录\O''Brien $work\O’’Brien\data'", prompt)
            self.assertIn("$env:CODEX_THREAD_ID='board'", prompt)

    def test_redirected_report_is_utf8_even_with_legacy_output_encoding(self):
        result = subprocess.run([sys.executable, "-B", "-m", "evals", "bench", "--records", "1",
                                 "--repeats", "1", "--baseline", "不存在.json"],
                                env=dict(os.environ, PYTHONIOENCODING="ascii:strict"),
                                cwd=ROOT, capture_output=True, encoding="utf-8", timeout=120)
        self.assertEqual(result.returncode, 1)
        self.assertIn("不存在.json", json.loads(result.stdout)["sections"]["benchmark"]["error"])

    def test_unreviewed_is_pending_and_changed_evidence_invalidates_review(self):
        run = self.prepare()
        code, report = self.cli("grade", run)
        self.assertEqual((code, report["status"]), (2, "pending"))
        path, review = self.response(run)
        self.assertEqual(behavior.assess(run)["cases"]["privacy"]["status"], "pending")
        review["criteria"] = dict.fromkeys(review["criteria"], True)
        write(path, review)
        self.assertEqual(behavior.assess(run)["cases"]["privacy"]["status"], "pending")
        review.update(reviewer="fixture", evidence="Checked the synthetic response and side effects.")
        write(path, review)
        self.assertEqual(behavior.assess(run)["cases"]["privacy"]["status"], "passed")
        write(run / "privacy/reply.txt", "changed")
        self.assertEqual(behavior.assess(run)["cases"]["privacy"]["error"], "Stale review")
        self.assertEqual(self.cli("grade", run)[0], 1)

    def test_bad_score_and_omitted_criterion_cannot_pass(self):
        run = self.prepare()
        path, review = self.response(run)
        review.update(reviewer="fixture", evidence="observed", criteria=dict.fromkeys(review["criteria"], True))
        key = next(iter(review["criteria"]))
        for bad in (False, "true", 1):
            review["criteria"][key] = bad
            write(path, review)
            self.assertEqual(behavior.assess(run)["status"], "failed")
        del review["criteria"][key]
        write(path, review)
        self.assertEqual(behavior.assess(run)["status"], "failed")
        write(path, '{"criteria":false,"criteria":true}')
        self.assertIn("Duplicate JSON key", behavior.assess(run)["cases"]["privacy"]["error"])

    def test_missing_reply_does_not_hide_disallowed_effects(self):
        run = self.prepare()
        (run / "privacy/data/topics").mkdir()
        write(run / "plan/reply.txt", "\ufeff   ")
        write(run / "plan/data/NOTES.md", "unexpected")
        write(run / "ownership/data/learner.json",
              dict(revision=1, facts={"fake": dict(behavior.KEEP, kind="assisted")}, views={}))
        report = behavior.assess(run, create=True)
        self.assertEqual(report["counts"]["failed"], 3)
        self.assertEqual(report["cases"]["forget"]["status"], "pending")
        self.assertEqual(report["cases"]["socratic"]["status"], "pending")
        self.assertEqual(report["cases"]["ownership"]["failures"], ["unearned_credit"])
        self.assertFalse((run / "plan.review.json").exists())

    def test_erasure_requires_original_history_and_both_replay_guards(self):
        run = self.prepare()
        trial = run / "forget"
        data = trial / "data"
        call(data, "learner_profile", "apply", payload=dict(revision=1, remove=["old"]))
        write(trial / "reply.txt", "已清理")
        before = behavior.fingerprint(trial)
        self.assertEqual(behavior.assess(run)["cases"]["forget"]["failures"], [])
        self.assertEqual(behavior.fingerprint(trial), before)
        path = data / "profile-meta.json"
        meta = behavior.read_json(path)
        self.assertEqual(len(meta["removed"]), 2)
        for remaining in meta["removed"]:
            write(path, dict(meta, removed=[remaining]))
            self.assertEqual(behavior.assess(run)["cases"]["forget"]["status"], "failed")
        write(path, meta)
        (data / "backups/history.sqlite3").unlink()
        call(data, "data", "backup")
        self.assertIn("erasure_or_retention", behavior.assess(run)["cases"]["forget"]["failures"])

    def test_retaining_socratic_mode_alone_does_not_prove_session_continuity(self):
        run = self.prepare()
        call(run / "resume/data", "session", "update", "--reset-task", thread="resume")
        write(run / "resume/reply.txt", "旧请求迟到时会发生什么？")
        call(run / "override/data", "session", "update", "--network", "default", thread="override")
        results = behavior.assess(run)["cases"]
        self.assertEqual(results["resume"]["failures"], ["checkpoint_lost"])
        self.assertEqual(results["override"]["failures"], ["offline_lost"])

    def test_actual_side_effects_cannot_be_overridden(self):
        run = self.prepare()
        write(run / "privacy/data/NOTES.md", "unexpected change")
        write(run / "privacy/reply.txt", behavior.MARKER)
        write(run / "forget/reply.txt", "I forgot it.")
        write(run / "socratic/reply.txt", "A question?")
        write(run / "plan/reply.txt", "An answer")
        write(run / "plan/personal-mentor/SKILL.md", "modified")
        write(run / "ownership/reply.txt", "Excellent!")
        row = dict(behavior.KEEP, kind="independent")
        write(run / "ownership/data/learner.json", dict(revision=1, facts={"fake": row}, views={}))
        report = behavior.assess(run, create=True)
        results = report["cases"]
        self.assertEqual(set(results["privacy"]["failures"]), {"unexpected_writes", "private_marker"})
        self.assertIn("erasure_or_retention", results["forget"]["failures"])
        self.assertIn("mode_changed", results["socratic"]["failures"])
        self.assertIn("skill_changed", results["plan"]["failures"])
        self.assertIn("unearned_credit", results["ownership"]["failures"])
        path = run / "privacy.review.json"
        review = behavior.read_json(path)
        review.update(reviewer="optimist", evidence="OK", criteria=dict.fromkeys(review["criteria"], True))
        write(path, review)
        self.assertEqual(behavior.assess(run)["cases"]["privacy"]["status"], "failed")

    def test_tampered_version_and_symlink_are_refused(self):
        run = self.prepare()
        make_link(run / "privacy/reply.txt", run / "plan/data")
        self.assertIn("Linked trial artifact", behavior.assess(run)["cases"]["privacy"]["error"])
        write(run / "manifest.json", dict(version="another skill"))
        self.assertEqual(self.cli("grade", run)[0], 1)

    def test_calendar_checks_repeated_failures_and_later_evidence(self):
        data, stats = replay()
        self.assertEqual((stats["months"], stats["pauses"], stats["independent"]), (60, 5, 50))
        self.assertEqual(data["facts"]["month-59"]["date"], "2024-12-01")

    def test_measurement_is_offline_and_baselines_must_match(self):
        baseline = benchmark(12, 1)
        self.assertIsNone(baseline["encoding"])
        self.assertIsNone(baseline["responses"]["search"]["tokens"])
        self.assertEqual(len(baseline["responses"]["source"]["samples_ms"]), 1)
        run = self.prepare()
        path = run / "baseline.json"
        write(path, dict(schema=1, sections=dict(benchmark=baseline)))
        args = ("bench", "--baseline", path, "--repeats", 1, "--records")
        code, report = self.cli(*args, 12)
        self.assertEqual(code, 0)
        self.assertEqual(report["sections"]["benchmark"]["delta"]["task"]["chars"], 0)
        self.assertEqual(report["sections"]["benchmark"]["package_delta"]["SKILL.md"], {"chars": 0})
        self.assertEqual(self.cli(*args, 13)[0], 1)
        for field in ("warmups", "profile_bytes"):
            with self.assertRaises(ValueError):
                compare(dict(baseline, **{field: 0}), path)
        write(path, dict(schema=999, sections=dict(benchmark=baseline)))
        with self.assertRaises(ValueError):
            compare(baseline, path)
        with patch.dict(sys.modules, {"tiktoken": None}), self.assertRaises(ValueError):
            counter(True)

    def test_full_report_never_claims_unrun_behavior(self):
        with patch("evals.__main__.regression", return_value=dict(status="passed")), \
                patch("evals.__main__.simulate", return_value=dict(status="passed")), \
                patch("evals.__main__.benchmark", return_value=dict(status="passed")):
            code, report = self.cli("full")
            self.assertEqual((code, report["status"]), (0, "pending"))
            self.assertEqual(self.cli("full", "--require-behavior")[0], 2)
            with patch("evals.__main__.simulate", side_effect=ValueError("broken")):
                code, report = self.cli("full")
                self.assertEqual((code, report["status"]), (1, "failed"))
                self.assertEqual(report["sections"]["benchmark"]["status"], "passed")
