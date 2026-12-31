"""Replay topic changes through both installed CLIs using disposable data."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.link_fixture import make_link


SKILL = Path(__file__).resolve().parents[1] / "skills/personal-mentor"
GUIDE = (SKILL / "references/learning-paths.md").read_text(encoding="utf-8")


def observation(key, action="explain", kind="independent", context="上传重试"):
    return dict(kind=kind, topic="异步", text=f"观察 {key} 的时序判断", event=f"quiz:{key}",
                performance=dict(skill="异步回写", type="procedure", action=action,
                                 challenge="routine", context=context))


class PathTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "data"
        self.path = self.home / "topics/上传/PATH.json"
        self.example = json.loads(GUIDE.split("```json\n")[1].split("```")[0])
        self.order, self.retry = self.example["steps"]

    def cli(self, patch=None, *, learner=False, topic="上传", ok=True, cwd=None):
        script = "learner_profile.py" if learner else "learning_path.py"
        args = ["apply"] if patch is not None else ["show"]
        if not learner:
            args.append(topic)
        proc = subprocess.run(
            [sys.executable, "-B", str(SKILL / "scripts" / script), *args],
            cwd=cwd, encoding="utf-8", capture_output=True, input=json.dumps(patch),
            env=dict(os.environ, PERSONAL_MENTOR_HOME=str(self.home)))
        if ok is None:
            return proc.returncode
        if not ok:
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)
            return proc.stderr
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def accept_order(self):
        self.cli(self.example)
        self.cli(dict(revision=0, facts={"obs": observation("obs")}), learner=True)
        return self.cli(dict(revision=1, learner_revision=1, accept=["order"]))

    def test_read_old_topic_is_non_creating(self):
        self.assertIsNone(self.cli()["next"])
        self.assertFalse(self.home.exists())
        self.path.parent.mkdir(parents=True)
        (self.path.parent / "MISSION.md").write_text("原目标", encoding="utf-8")
        self.assertEqual(self.cli()["steps"], [])
        self.assertFalse(self.path.exists())

    def test_guide_example_across_projects_and_complete(self):
        first, second = self.base / "A", self.base / "B"
        first.mkdir()
        second.mkdir()
        plan = self.cli(self.example, cwd=first)
        self.assertEqual(plan["trail"], ["retry", "order"])
        self.assertEqual(plan["status"]["retry"]["state"], "blocked")
        self.assertEqual(self.cli(cwd=second), plan)
        self.assertIsNone(self.cli(topic="另一个主题")["next"])
        facts = {a: observation(a, a, context="多文件重试") for a in
                 ("define", "verify", "diagnose", "modify")}
        facts["obs"] = observation("obs")
        self.cli(dict(revision=0, facts=facts), learner=True)
        self.assertEqual(self.cli()["status"]["order"]["state"], "review")
        self.cli(dict(revision=1, learner_revision=1, accept=["retry"]), ok=False)
        result = self.cli(dict(revision=1, learner_revision=1, accept=["order"]), cwd=second)
        self.assertEqual(result["next"], "retry")
        self.assertEqual(result["status"]["retry"]["state"], "review")
        done = self.cli(dict(revision=2, learner_revision=1, accept=["retry"]))
        self.assertIsNone(done["next"])
        self.assertEqual(done, self.cli())
        self.assertNotIn("观察", self.path.read_text(encoding="utf-8"))
        self.assertEqual(list(first.iterdir()) + list(second.iterdir()), [])

    def test_new_blocker_and_priority(self):
        extra = dict(self.order, id="trace", require=["verify"])
        self.cli(self.example)
        plan = self.cli(dict(revision=1, steps=[self.retry, dict(self.order, needs=["trace"]), extra]))
        self.assertEqual(plan["trail"], ["retry", "order", "trace"])
        self.assertEqual(self.cli(dict(revision=2, focus="trace"))["trail"], ["trace"])
        self.assertEqual(self.cli(dict(revision=3, focus=None))["trail"], plan["trail"])

    def test_other_context_probe_and_help_do_not_pass(self):
        self.cli(self.example)
        self.cli(dict(revision=0, facts={"elsewhere": observation("x", context="搜索框"),
                                         "help": observation("y", kind="assisted")}), learner=True)
        row = self.cli()["status"]["order"]
        self.assertEqual(row["state"], "ready")
        self.assertEqual(row["probe"], ["explain"])
        self.cli(dict(revision=1, learner_revision=1, accept=["order"]), ok=False)

    def test_recheck_and_recovery_require_fresh_review(self):
        self.accept_order()
        self.cli(dict(revision=1, facts={"oops": observation("oops", kind="miss")}), learner=True)
        result = self.cli()
        self.assertEqual(result["next"], "order")
        self.assertEqual(result["status"]["order"]["state"], "recheck")
        self.cli(dict(revision=2, learner_revision=2, accept=["order"]), ok=False)
        self.cli(dict(revision=2, facts={"new": observation("new")}), learner=True)
        self.assertEqual(self.cli()["status"]["order"]["state"], "review")

    def test_shared_action_reports_keep_each_step_scoped(self):
        search = dict(self.order, id="search", context="搜索")
        other = dict(self.order, id="other", skill="任务取消")
        unknown = dict(self.order, id="unknown", skill="未练习")
        self.cli(dict(revision=0, steps=[search, other, self.order, unknown]))
        first = observation("a")
        second = observation("b", kind="miss", context="搜索")
        third = observation("c")
        third["performance"]["skill"] = "任务取消"
        self.cli(dict(revision=0, facts=dict(a=first, b=second, c=third)), learner=True)
        status = self.cli()["status"]
        self.assertEqual(status["order"]["evidence"], {"explain": ["a"]})
        self.assertEqual(status["other"]["evidence"], {"explain": ["c"]})
        self.assertEqual(status["search"]["recheck"], {"explain": ["b"]})
        self.assertEqual(status["unknown"]["probe"], [])

    def test_same_id_correction_and_forgetting(self):
        self.accept_order()
        before = self.path.read_bytes()
        revised = dict(observation("obs"), text="只解释了发起顺序。")
        self.cli(dict(revision=1, facts={"obs": revised}), learner=True)
        self.assertEqual(self.cli()["status"]["order"]["state"], "review")
        self.cli(dict(revision=2, remove=["obs"]), learner=True)
        self.assertEqual(self.cli()["status"]["order"]["state"], "ready")
        self.assertEqual(self.path.read_bytes(), before)

    def test_reorder_preserves_acceptance_new_criterion_does_not(self):
        self.accept_order()
        self.cli(dict(revision=1, facts={"extra": observation("other", context="搜索框")}), learner=True)
        result = self.cli(dict(revision=2, steps=[self.retry, self.order]))
        self.assertEqual(result["next"], "retry")
        result = self.cli(dict(revision=3, steps=[self.retry, dict(self.order, check="能分析三次重试")]))
        self.assertEqual(result["status"]["order"]["state"], "review")
        self.assertEqual(result["next"], "order")

    def test_reopen_and_conflicting_writes(self):
        self.accept_order()
        self.cli(dict(revision=2, reopen=["order"]))
        self.assertEqual(self.cli()["status"]["order"]["state"], "review")
        self.cli(dict(revision=3, learner_revision=0, accept=["order"]), ok=False)
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(lambda f: self.cli(dict(revision=3, focus=f), ok=None),
                                  ["order", None]))
        self.assertEqual(sorted(codes), [0, 1])
        self.assertEqual(self.cli()["revision"], 4)

    def test_invalid_updates_leave_original_intact(self):
        self.cli(self.example)
        original = self.path.read_bytes()
        for change in (dict(needs=["retry"]), dict(needs=["order"]), dict(needs=["unknown"]),
                       dict(target="A"), dict(require=["guess"]), dict(require=[]),
                       dict(id="retry"), dict(on_demand=["x", "x"]), dict(done=True)):
            with self.subTest(change=change):
                self.cli(dict(revision=1, steps=[dict(self.order, **change), self.retry]), ok=False)
        self.cli(dict(revision=1, focus="removed"), ok=False)
        self.assertEqual(original, self.path.read_bytes())

    def test_refuse_path_escape_and_symlinks(self):
        for topic in ("..", "../oops", "/tmp", "a/b"):
            self.cli(self.example, topic=topic, ok=False)
        external = self.base / "outside"
        if os.name == "nt":
            external.mkdir()
            self.path.parent.parent.mkdir(parents=True)
            make_link(self.path.parent, external)
        else:
            self.path.parent.mkdir(parents=True)
            make_link(self.path, external)
        self.cli(self.example, ok=False)
        self.assertFalse((external / "PATH.json" if os.name == "nt" else external).exists())
