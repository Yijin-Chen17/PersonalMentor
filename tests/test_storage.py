"""Real command and crash tests confined to a fresh, disposable data directory."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests.link_fixture import make_link


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import storage


def fact(task):
    return dict(kind="independent", topic="上传", text=f"独立解释 {task}", event=f"project:{task}")


def step(name):
    return dict(id=name, task="解释" + name, check="说清时序", skill="异步",
                context="上传", require=["explain"])


class DataTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "data"
        self.core = self.root / "learner.json"
        self.meta = self.root / "profile-meta.json"
        self.db = self.root / "backups/history.sqlite3"
        self.env = dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root))

    def run_cli(self, *args, payload=None, script="data.py", ok=True):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        p = subprocess.run([sys.executable, "-B", str(SCRIPTS / script), *map(str, args)],
                           input=text, env=self.env, encoding="utf-8", capture_output=True)
        if not ok:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("Traceback", p.stderr)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def apply(self, revision=0, append=False, ok=True, **fields):
        return self.run_cli("apply", *(["--append"] if append else []), script="learner_profile.py",
                            payload=dict(revision=revision, **fields), ok=ok)

    def profile(self):
        return self.run_cli("read", "--all", script="learner_profile.py")

    def legacy(self):
        self.root.mkdir()
        first = dict(fact("a"), date="2026-01-02")
        second = dict(kind="feedback", topic="上传", event="feedback:a", text="画图更清楚",
                      date="2026-01-02", teaching=dict(method="时间线", experience="positive",
                                                    efficiency="unknown", result="first"))
        original = dict(revision=4, views={}, facts=dict(first=first, second=second))
        self.core.write_text(json.dumps(original), encoding="utf-8")
        return original

    def test_migration_is_lossless_automatic_and_idempotent(self):
        original = self.legacy()
        self.assertEqual(self.run_cli("check")["version"], 0)
        self.assertEqual(self.profile(), original)
        self.assertEqual(list(self.root.iterdir()), [self.core])
        self.apply(4, facts={"b": fact("b")})
        self.assertNotIn("teaching", json.loads(self.core.read_bytes())["facts"]["second"])
        self.assertEqual(self.profile()["facts"]["second"], original["facts"]["second"])
        history = self.run_cli("history")
        self.assertEqual(history["snapshots"][-1]["reason"], "migration")
        self.assertEqual(self.run_cli("migrate")["version"], 1)
        self.assertEqual(history, self.run_cli("history"))
        if os.name != "nt":
            self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_old_writer_cannot_attach_stale_feedback_to_replaced_result(self):
        self.legacy()
        self.run_cli("migrate")
        data = json.loads(self.core.read_bytes())
        data["revision"] += 1
        data["facts"]["first"]["text"] = "更正归因"
        self.core.write_text(json.dumps(data))
        self.assertNotIn("teaching", self.profile()["facts"]["second"])
        self.assertEqual(self.run_cli("check")["detached"], ["second"])

    def test_unknown_versions_missing_metadata_and_duplicate_keys_fail_closed(self):
        self.apply(facts={"a": fact("a")})
        old = json.loads(self.meta.read_bytes())
        old["version"] = 900
        self.meta.write_text(json.dumps(old))
        before = self.core.read_bytes()
        self.apply(1, facts={"b": fact("b")}, ok=False)
        self.run_cli("migrate", ok=False)
        self.assertEqual(self.core.read_bytes(), before)
        self.meta.unlink()
        self.assertIn("Missing profile metadata", self.run_cli("check", ok=False))
        self.run_cli("restore", 1)
        self.meta.write_text('{"version": 1,"version": 2}')
        self.assertIn("Duplicate", self.run_cli("check", ok=False))

    def test_extensions_survive_normal_write(self):
        self.apply(facts={"a": fact("a")})
        meta = json.loads(self.meta.read_bytes())
        meta["extensions"]["future"] = {"keep": True}
        self.meta.write_text(json.dumps(meta))
        self.apply(1, facts={"b": fact("b")})
        self.assertEqual(json.loads(self.meta.read_bytes())["extensions"], meta["extensions"])

    def test_disjoint_append_idempotence_and_replay_after_deletion(self):
        def append(k):
            return self.apply(append=True, facts={k: fact(k)})["revision"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(append, "abcd")), [1, 2, 3, 4])
        self.assertEqual(append("a"), 4)
        self.apply(append=True, facts={"b": fact("b-changed")}, ok=False)
        self.apply(4, remove=["b"])
        self.apply(append=True, facts={"b": fact("b")}, ok=False)
        self.apply(append=True, facts={"fresh": fact("b")}, ok=False)
        self.assertEqual(set(self.profile()["facts"]), set("acd"))

    def test_restore_and_forget_redacts_history(self):
        self.legacy()
        self.run_cli("migrate")
        self.apply(4, remove=["first"])
        self.apply(5, facts={"c": fact("c")})
        self.run_cli("check", "--history")
        restore = self.run_cli("restore", 1)
        self.run_cli("restore", 1, "--apply", restore["token"])
        restored = self.profile()
        self.assertEqual(set(restored["facts"]), {"second"})
        self.assertNotIn("teaching", restored["facts"]["second"])
        self.assertGreater(restored["revision"], 6)
        self.apply(6, facts={"new": fact("new")}, ok=False)
        self.assertNotIn("独立解释 a".encode(), self.db.read_bytes())

    def test_forgetting_blocks_replay_through_existing_id_and_same_patch(self):
        self.apply(facts={"old": fact("private"), "other": fact("keep")})
        self.assertIn("forgotten", self.apply(1, remove=["old"], facts={"other": fact("private")}, ok=False))
        self.apply(1, remove=["old"])
        error = self.apply(2, facts={"other": fact("private")}, ok=False)
        self.assertIn("forgotten", error)
        self.assertEqual(self.profile()["facts"]["other"]["event"], "project:keep")

    def test_legacy_unscoped_event_marker_retains_protection(self):
        import hashlib
        self.apply(facts={"keep": fact("public")})
        meta = json.loads(self.meta.read_bytes())
        meta["removed"] = [hashlib.sha256(json.dumps(["source", "secret", None]).encode()).hexdigest()]
        self.meta.write_text(json.dumps(meta))
        self.assertIn("forgotten", self.apply(1, facts={"alias": fact("secret")}, ok=False))
        feedback = dict(kind="feedback", topic="网络", text="示例", event="feedback:secret")
        self.assertIn("forgotten", self.apply(1, facts={"feedback": feedback}, ok=False))

    def test_old_snapshot_without_markers_cannot_reactivate_erased_event(self):
        self.run_cli("put", "NOTES.md", "--expected", "absent", payload="initial")
        old_id = self.run_cli("backup")["snapshot"]
        self.apply(0, facts={"private": fact("secret")})
        self.apply(1, remove=["private"])
        # Recreate the format of an older snapshot created without any profile.
        import hashlib
        with closing(sqlite3.connect(self.db)) as db, db:
            old = json.loads(db.execute("SELECT manifest FROM snapshots WHERE id=?", (old_id,)).fetchone()[0])
            raw = json.dumps({"NOTES.md": old["NOTES.md"]}).encode()
            db.execute("UPDATE snapshots SET manifest=?,checksum=? WHERE id=?",
                       (raw, hashlib.sha256(raw).hexdigest(), old_id))
        preview = self.run_cli("restore", old_id)
        self.run_cli("restore", old_id, "--apply", preview["token"])
        error = self.apply(self.profile()["revision"], facts={"alias": fact("secret")}, ok=False)
        self.assertIn("forgotten", error)

    def test_restore_token_is_bound_to_preview_and_files(self):
        self.apply(facts={"a": fact("a")})
        snap = self.run_cli("backup")["snapshot"]
        self.run_cli("put", "NOTES.md", "--expected", "absent", payload="note")
        preview = self.run_cli("restore", snap)
        self.assertEqual(preview["delete"], ["NOTES.md"])
        self.apply(1, facts={"next": fact("next")})
        self.run_cli("restore", snap, "--apply", preview["token"], ok=False)
        partial = self.run_cli("restore", snap, "--file", "learner.json")
        self.run_cli("restore", snap, "--file", "learner.json", "--apply", partial["token"])
        self.assertEqual((self.root / "NOTES.md").read_text(encoding="utf-8"), "note")
        self.assertEqual(set(self.profile()["facts"]), {"a"})

    def test_restore_corrupt_live_and_reject_corrupt_snapshot(self):
        self.apply(facts={"a": fact("a")})
        self.core.write_text("{")
        self.run_cli("check", ok=False)
        token = self.run_cli("restore", 1)["token"]
        self.run_cli("restore", 1, "--apply", token)
        self.assertEqual(set(self.profile()["facts"]), {"a"})
        self.assertEqual(len(self.run_cli("check", "--history")["unreadable_before_restore"]), 1)
        before = self.core.read_bytes()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE objects SET content=?", (b"corrupt",))
        self.run_cli("restore", 1, ok=False)
        self.assertEqual(before, self.core.read_bytes())

    def test_cas_numbering_and_deduplication(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            names = list(pool.map(lambda k: self.run_cli("create", k, payload=k)["file"], "abc"))
        self.assertEqual(sorted(s.split("/")[1][:4] for s in names), ["0001", "0002", "0003"])
        self.assertFalse(self.run_cli("create", "same", payload="a")["created"])
        name = "topics/上传/MISSION.md"
        self.run_cli("put", name, "--expected", "absent", payload="初始目标")
        token = self.run_cli("get", name)["expected"]
        self.run_cli("put", name, "--expected", token, payload="新目标")
        self.run_cli("put", name, "--expected", token, payload="错误覆盖", ok=False)
        self.assertEqual(self.run_cli("get", name)["text"], "新目标")

    def test_document_forget_and_retention(self):
        name = "NOTES.md"
        tag = "absent"
        for i in range(13):
            tag = self.run_cli("put", name, "--expected", tag, payload=f"private-phrase-{i}")["expected"]
        self.assertEqual(len(self.run_cli("history")["snapshots"]), 10)
        self.run_cli("forget", name, "--expected", tag)
        self.assertNotIn(b"private-phrase", self.db.read_bytes())
        self.assertFalse((self.root / name).exists())
        self.run_cli("check", "--history")

    def test_three_way_route_and_conflicts(self):
        def write(rev, steps, ok=True):
            return self.run_cli("apply", "test", "--merge", script="learning_path.py", ok=ok,
                                payload=dict(revision=rev, steps=steps))
        a, b = step("a"), step("b")
        write(0, [a, b])
        changed = dict(a, task="新任务")
        write(1, [changed, b])
        other = dict(b, check="新验收")
        self.assertEqual(write(1, [a, other])["steps"], [changed, other])
        self.assertIn("Conflicting", write(1, [dict(a, task="冲突"), b], ok=False))

    def test_backup_reuses_identical_files_and_excludes_system_state(self):
        self.run_cli("put", "NOTES.md", "--expected", "absent", payload="original")
        (self.root / "system").mkdir()
        (self.root / "system/update-state.json").write_text("private-system-state")
        self.run_cli("backup")
        self.apply(facts={"test": fact("test")})
        with closing(sqlite3.connect(self.db)) as db:
            count = db.execute("SELECT count(*) FROM objects WHERE content=?", (b"original",)).fetchone()
            self.assertEqual(count, (1,))
        self.assertNotIn(b"private-system-state", self.db.read_bytes())

    def test_purge_document_versions_preserves_current_other_preferences(self):
        tag = self.run_cli("put", "NOTES.md", "--expected", "absent",
                           payload="discard-old-preference and keep")["expected"]
        self.run_cli("put", "NOTES.md", "--expected", tag, "--erase-history", payload="keep")
        self.assertNotIn(b"discard-old-preference", self.db.read_bytes())
        self.assertEqual(self.run_cli("get", "NOTES.md")["text"], "keep")
        self.run_cli("restore", 1, "--file", "NOTES.md", ok=False)
        self.run_cli("check", "--history")

    def test_stale_restore_cannot_silently_replace_a_changed_route(self):
        def route(rev, task):
            self.run_cli("apply", "test", script="learning_path.py",
                         payload=dict(revision=rev, steps=[dict(step("s"), task=task)]))
        route(0, "before")
        route(1, "after")
        name = "topics/test/PATH.json"
        args = ("restore", 1, "--file", name)
        preview = self.run_cli(*args)
        self.run_cli(*args, "--apply", preview["token"])
        plan = self.run_cli("show", "test", script="learning_path.py")
        self.assertEqual(plan["steps"][0]["task"], "before")
        self.assertEqual(plan["revision"], 3)

    def test_paths_and_snapshot_scope(self):
        self.assertEqual(self.run_cli("history")["snapshots"], [])
        self.assertFalse(self.root.exists())
        for name in ("../x.md", "topics/../x.md", "topics/a/SKILL.md", "system/test.md", "/tmp/file.md"):
            self.run_cli("put", name, "--expected", "absent", payload="text", ok=False)
        self.root.mkdir(exist_ok=True)
        make_link(self.root / "topics", self.root.parent)
        self.run_cli("check", ok=False)

    def test_windows_name_rules_and_native_separators(self):
        with patch.object(storage, "os", SimpleNamespace(name="nt", sep="\\")):
            self.assertEqual(storage.relative_name(r"topics\示例\NOTES.md"), "topics/示例/NOTES.md")
            self.assertTrue(storage.managed("topics/示例/COM10.md"))
            for bad in ("D:alias", "x:stream", "con", "AUX.txt", "NUL .md", "COM¹", "lpt9",
                        "x.", "x ", "abc*", "a?", "a|b", "abc<def", "a\\b", ".."):
                self.assertFalse(storage.managed(f"topics/{bad}/NOTES.md"), bad)
                self.assertFalse(storage.valid_part(bad), bad)

    def test_utf8_pipes_native_paths_and_bom_json(self):
        self.env.update(PYTHONIOENCODING="cp1252:strict",
                        PERSONAL_MENTOR_HOME=str(self.root / "学习 资料 #1"))
        text = "重试与恢复 ⚡"
        path = Path("topics/示例/NOTES.md")
        self.run_cli("put", path, "--expected", "absent", payload=text)
        item = self.run_cli("get", path)
        self.assertEqual((item["file"], item["text"]), (path.as_posix(), text))
        self.assertEqual(self.run_cli("source", path, script="memory.py")["text"], text)
        payload = "\ufeff" + json.dumps(dict(revision=0, facts={"x": fact("示例")}), ensure_ascii=False)
        self.run_cli("apply", script="learner_profile.py", payload=payload)
        self.assertIn("示例", self.profile()["facts"]["x"]["text"])
        self.run_cli("apply", "示例", script="learning_path.py", payload='\ufeff{"revision":0,"steps":[]}')
        self.run_cli("check", "--history")

    def test_forget_cannot_succeed_through_a_case_alias(self):
        name = "topics/Upload/NOTES.md"
        tag = self.run_cli("put", name, "--expected", "absent", payload="original")["expected"]
        self.run_cli("forget", name.lower(), "--expected", tag, ok=False)
        self.assertEqual((self.root / name).read_bytes(), b"original")
        self.run_cli("forget", name, "--expected", tag)
        self.assertFalse((self.root / name).exists())
        self.assertNotIn(b"original", self.db.read_bytes())

    def test_rollback_after_failure_or_abrupt_exit(self):
        before = self.legacy()
        original = self.core.read_bytes()
        for failure in ('raise OSError("simulated")', "os._exit(42)"):
            proc = subprocess.run([sys.executable, "-B", "-c", f"""
import storage, os, learner_profile as profile
real = storage.replace
def fail(root, name, raw):
    real(root, name, raw)
    if name == 'profile-meta.json' and raw is not None:
        {failure}
storage.replace = fail
root = profile.data_root()
with storage.lock(root, write=True):
    profile.persist(root, {{}}, reason='migration')
"""], cwd=SCRIPTS, env=self.env, encoding="utf-8", capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            if proc.returncode == 42:
                self.assertIn("Interrupted", self.run_cli("check", ok=False))
                self.assertGreater(self.run_cli("recover")["recovered"], 0)
            else:
                self.assertIn("simulated", proc.stderr)
            self.assertEqual(self.core.read_bytes(), original)
            self.assertEqual(self.profile(), before)
