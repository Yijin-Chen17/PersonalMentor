"""Run the update commands offline, with disposable homes and releases."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1] / "skills" / "personal-mentor"
SPEC = importlib.util.spec_from_file_location("updater", PACKAGE / "scripts/updater.py")
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


def release(tag="v1.10.0", **changes):
    return dict({"tag_name": tag, "draft": False, "prerelease": False,
                 "body": "新增练习"}, **changes)


class UpdateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.data = self.home / "records"
        self.state = self.data / "system/update-state.json"
        self.skill = self.home / ".agents/skills/personal-mentor"
        self.skill.parent.mkdir(parents=True)
        shutil.copytree(PACKAGE, self.skill, ignore=shutil.ignore_patterns("__pycache__"))
        self.set_version("1.9.0")
        self.start(patch.dict(os.environ, HOME=str(self.home), PERSONAL_MENTOR_HOME=str(self.data),
                              GIT_CONFIG_GLOBAL=os.devnull))
        self.start(patch.object(updater, "SKILL", self.skill))
        self.api = self.start(patch.object(updater, "github", return_value=release()))

    def start(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def set_version(self, number):
        (self.skill / "VERSION").write_text(number + "\n", encoding="utf-8")

    def cli(self, *args):
        buf = io.StringIO()
        with patch.object(sys, "argv", ["updater.py", *args]), contextlib.redirect_stdout(buf):
            updater.main()
        return json.loads(buf.getvalue()) if buf.getvalue() else None

    def test_version_is_local_and_packaged_changelog_matches(self):
        self.assertEqual(self.cli("version"), {"current_version": "v1.9.0"})
        self.api.assert_not_called()
        self.assertFalse(self.data.exists())
        with patch.object(updater, "SKILL", PACKAGE):
            self.assertIn("## " + updater.installed(), (PACKAGE / "CHANGELOG.md").read_text())

    def test_interval_ignore_and_explicit_recheck(self):
        clock = self.start(patch.object(updater.time, "time", return_value=100))
        info = self.cli("check", "--auto")
        self.assertTrue(info["available"])
        self.assertEqual(info["notes"], "新增练习")
        self.api.assert_called_once_with("releases/latest", timeout=2)
        clock.return_value += 86399
        self.assertIsNone(self.cli("check", "--auto"))
        self.assertEqual(self.api.call_count, 1)
        with self.assertRaises(SystemExit):
            self.cli("ignore", "v3.0.0")
        self.cli("ignore", "v1.10.0")
        clock.return_value += 1
        self.assertIsNone(self.cli("check", "--auto"))
        self.assertEqual(self.api.call_count, 2)
        self.assertTrue(self.cli("check")["ignored"])
        clock.return_value += 86400
        self.api.return_value = release("v2.0.0")
        self.assertEqual(self.cli("check", "--auto")["latest_version"], "v2.0.0")
        self.assertNotIn("新增练习", self.state.read_text())

    def test_offline_auto_is_quiet_and_manual_reports_errors(self):
        self.api.side_effect = OSError("offline")
        self.assertIsNone(self.cli("check", "--auto"))
        self.assertIsNone(self.cli("check", "--auto"))
        self.assertEqual(self.api.call_count, 1)
        with self.assertRaisesRegex(SystemExit, "offline"):
            self.cli("check")
        self.api.side_effect = None
        self.api.return_value = release("v1.9.0")
        self.assertFalse(self.cli("check")["available"])

    def test_overlapping_checks_only_query_once(self):
        def during_request(*args, **kwargs):
            # The second activation arrives while the first is still fetching.
            self.assertIsNone(self.cli("check", "--auto"))
            return release()

        self.api.side_effect = during_request
        self.assertTrue(self.cli("check", "--auto")["available"])
        self.api.assert_called_once()

    def test_malformed_or_unstable_release(self):
        for invalid in [release("v1.10.0-beta"), release("v01.2.3"), release("v1.2.3; echo"),
                        release(prerelease=True), release(draft=True), {}]:
            self.api.return_value = invalid
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.cli("check")
        self.api.return_value = release("v1.0.0")
        self.assertFalse(self.cli("check")["available"])

    def test_rejects_unsafe_state(self):
        with patch.dict(os.environ, PERSONAL_MENTOR_HOME="relative"):
            self.assertIsNone(self.cli("check", "--auto"))
        self.state.parent.mkdir(parents=True)
        target = self.data / "learner.json"
        target.write_text("untouched")
        self.state.symlink_to(target)
        with self.assertRaises(SystemExit):
            self.cli("check")
        self.api.assert_not_called()
        self.assertEqual(target.read_text(), "untouched")

    def test_upgrade_requires_exact_confirmed_latest(self):
        with patch.object(updater, "install_copy") as installer:
            for tag in ["v1.9.0", "v1.8.0", "v1.9.1", "v1.10.0-beta", "v1.10.0;exit"]:
                with self.subTest(tag=tag), self.assertRaises(SystemExit):
                    self.cli("update", "--confirm", tag)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli("update")
            installer.assert_not_called()

    def test_cannot_update_another_installation(self):
        with patch.dict(os.environ, HOME=str(self.home / "other")):
            with self.assertRaisesRegex(SystemExit, "安装路径"):
                self.cli("update", "--confirm", "v1.10.0")
        self.api.assert_not_called()

    def mock_trees(self):
        def tree(number):
            self.set_version(number)
            return {"truncated": False, "tree": [
                {"path": f"skills/personal-mentor/{p}", "mode": "100644", "type": "blob", "sha": sha}
                for p, sha in updater.local_files().items()
            ]}
        mapping = {"releases/latest": release(),
                   "git/trees/v1.10.0?recursive=1": tree("1.10.0"),
                   "git/trees/v1.9.0?recursive=1": tree("1.9.0")}
        self.api.side_effect = lambda path, **kwargs: mapping[path]
        self.start(patch.object(updater.shutil, "which", return_value="/bin/npx"))

    def test_copy_checks_local_changes_before_calling_cli(self):
        self.mock_trees()
        original = self.skill / "SKILL.md"
        original.write_text("custom")
        with patch.object(updater, "run_cli") as run, self.assertRaisesRegex(SystemExit, "本地文件"):
            self.cli("update", "--confirm", "v1.10.0")
        run.assert_not_called()
        self.assertEqual(original.read_text(), "custom")

    def test_copy_upgrade_pins_tag_and_preserves_learning_data(self):
        self.mock_trees()
        self.data.mkdir()
        profile = self.data / "learner.json"
        profile.write_text("untouched")

        def install(cmd, folder):
            self.assertEqual(cmd, ["npx", "--yes", "skills@1.13.1", "add",
                                   "Yijin-Chen17/PersonalMentor@v1.10.0", "--global",
                                   "--agent", "codex", "--skill", "personal-mentor", "--yes"])
            self.set_version("1.10.0")

        with patch.object(updater, "run_cli", side_effect=install):
            self.assertTrue(self.cli("update", "--confirm", "v1.10.0")["updated"])
        self.assertEqual(self.cli("version")["current_version"], "v1.10.0")
        self.assertEqual(profile.read_text(), "untouched")

    def test_partial_install_and_bad_verification_restore_previous_files(self):
        self.mock_trees()
        before = updater.local_files()

        def partial(*args, **opts):
            shutil.rmtree(self.skill)
            raise OSError("interrupted")

        def incomplete(*args, **opts):
            self.set_version("1.10.0")
            (self.skill / "SKILL.md").unlink()

        for callback in [partial, incomplete]:
            with patch.object(updater, "run_cli", side_effect=callback), self.assertRaises(SystemExit):
                self.cli("update", "--confirm", "v1.10.0")
            self.assertEqual(updater.local_files(), before)

    def linked_install(self):
        source = self.home / "upstream"
        source.mkdir()
        (source / "skills").mkdir()
        self.skill.rename(source / "skills" / self.skill.name)

        def git(repo, *args):
            return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                           stderr=subprocess.PIPE).strip()

        git(source, "init", "-b", "main")
        git(source, "config", "user.email", "test@example.org")
        git(source, "config", "user.name", "Test")
        git(source, "add", ".")
        git(source, "commit", "-m", "base")
        checkout = self.home / "checkout"
        git(self.home, "clone", str(source), str(checkout))
        (source / "skills/personal-mentor/VERSION").write_text("1.10.0\n")
        git(source, "commit", "-am", "new")
        git(source, "tag", "v1.10.0")
        self.skill.symlink_to(checkout / "skills/personal-mentor")
        updater.SKILL = self.skill.resolve()
        with self.assertRaisesRegex(SystemExit, "官方仓库"):
            self.cli("update", "--confirm", "v1.10.0")
        # Only the identity probe is simulated. Fetch and merge use the local origin.
        real_run = subprocess.run

        def local_git(cmd, **kw):
            if cmd[3:] == ["remote", "get-url", "origin"]:
                return subprocess.CompletedProcess(cmd, 0, f"https://github.com/{updater.REPO}.git")
            return real_run(cmd, **kw)

        self.start(patch.object(updater.subprocess, "run", side_effect=local_git))
        return checkout, source, git

    def test_linked_git_install_fast_forwards_only_clean_main(self):
        checkout, source, git = self.linked_install()
        extra = checkout / "local.md"
        extra.touch()
        with self.assertRaisesRegex(SystemExit, "本地修改"):
            self.cli("update", "--confirm", "v1.10.0")
        extra.unlink()
        self.assertTrue(self.cli("update", "--confirm", "v1.10.0")["updated"])
        self.assertTrue(self.skill.is_symlink())
        self.assertEqual(git(checkout, "rev-parse", "HEAD"), git(source, "rev-parse", "HEAD"))

    def test_divergent_checkout_preserves_local_commit(self):
        checkout, _, git = self.linked_install()
        git(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.org",
            "commit", "--allow-empty", "-m", "only here")
        before = git(checkout, "rev-parse", "HEAD")
        with self.assertRaisesRegex(SystemExit, "无法快进"):
            self.cli("update", "--confirm", "v1.10.0")
        self.assertEqual(git(checkout, "rev-parse", "HEAD"), before)
        self.assertEqual(self.cli("version")["current_version"], "v1.9.0")
