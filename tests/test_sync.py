"""Exercise the actual sync CLI and peer over pipes with disposable device roots."""

import json
import os
from pathlib import Path
import runpy
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts"


def run_client():
    """Replace ssh with a local peer, without requiring /bin/sh or PATH tricks."""
    popen = subprocess.Popen
    base = Path(os.environ["TEST_ROOT"])

    def ssh(command, **kwargs):
        assert command[0] == "ssh"
        (base / "args").write_text("\n".join(command), encoding="utf-8")
        if "--remote-windows" in sys.argv:
            assert command[-1] == os.environ["WINDOWS_COMMAND"], command[-1]
            root = base / "b"
        else:
            env, home, python, flag, script, serve = shlex.split(command[-1])
            assert (env, python, flag, script, serve) == (
                "env", "python3", "-B", "/Skill directory/scripts/sync.py", "--serve")
            assert home.startswith("PERSONAL_MENTOR_HOME=/")
            root = base / home.split("=/", 1)[1]
        stub = base / "peer.py"
        peer = stub if stub.exists() else SCRIPTS / "sync.py"
        return popen([sys.executable, "-B", str(peer), "--serve"], **kwargs,
                     env=dict(os.environ, PERSONAL_MENTOR_HOME=str(root)))

    sys.argv = [str(SCRIPTS / "sync.py"), *sys.argv[2:]]
    with patch.object(subprocess, "Popen", ssh):
        runpy.run_path(sys.argv[0], run_name="__main__")


def fact(key, **extra):
    return dict(kind="independent", topic="网络", text="解释 " + key, event="project:" + key, **extra)


class SyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.a, self.b, self.c = [self.base / name for name in "abc"]
        self.stub = self.base / "peer.py"
        self.env = dict(os.environ, TEST_ROOT=str(self.base), PYTHONPATH=str(SCRIPTS),
                        HOME=str(self.base), USERPROFILE=str(self.base))

    def cli(self, root, script, *args, payload="", ok=True):
        entry = [__file__, "--client"] if script == "sync.py" else [str(SCRIPTS / script)]
        r = subprocess.run([sys.executable, "-B", *entry, *args],
                           input=payload, encoding="utf-8", capture_output=True, timeout=15,
                           env=dict(self.env, PERSONAL_MENTOR_HOME=str(root)))
        if not ok:
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertNotIn("Traceback", r.stderr)
            return r.stderr
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def sync(self, *args, pair=None, ok=True, host="test-peer"):
        left, right = pair or (self.a, self.b)
        if "--remote-windows" in args:
            return self.cli(left, "sync.py", host, *args, ok=ok)
        return self.cli(left, "sync.py", host, "--remote-skill", "/Skill directory",
                        "--remote-home", "/" + right.name, *args, ok=ok)

    def apply(self, *args, pair=None):
        preview = self.sync(*args, pair=pair)
        self.assertEqual(preview["conflicts"], [])
        success = self.sync(*args, "--apply", preview["token"], pair=pair)
        self.assertTrue(success["applied"])
        return success

    def write(self, root, name, raw):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw if isinstance(raw, bytes) else raw.encode())

    def patch(self, root, revision, **values):
        return self.cli(root, "learner_profile.py", "apply",
                        payload=json.dumps(dict(revision=revision, **values)))

    def profile(self, root):
        return self.cli(root, "learner_profile.py", "read", "--all")

    def test_preview_no_writes_and_scoped_two_way_idempotence(self):
        asset = b"\0\xff\r\n\n\x1a" * 50000
        self.write(self.a, "NOTES.md", "local")
        self.write(self.a, "topics/网络/assets/a.png", asset)
        self.write(self.a, "learning-records/0001-test.md", "record")
        self.write(self.b, "topics/网络/lessons/0001-a.html", "remote")
        for name in ("system/update-state.json", ".ssh/config", "topics/x/private.key",
                     "topics/x/.env", "scripts/updater.py", "topics/x/password.pem"):
            self.write(self.a, name, "private")
        preview = self.sync()
        self.assertEqual(len(preview["remote"]["write"]), 3)
        self.assertEqual(len(preview["local"]["write"]), 1)
        for root in (self.a, self.b):
            self.assertFalse((root / "backups").exists())
        self.apply()
        self.assertEqual((self.a / "topics/网络/lessons/0001-a.html").read_text(), "remote")
        self.assertEqual((self.b / "topics/网络/assets/a.png").read_bytes(), asset)
        self.assertFalse((self.b / "topics/x").exists())
        self.assertFalse((self.b / "system").exists())
        self.assertFalse((self.b / ".ssh").exists())
        snapshots = [self.cli(r, "data.py", "history") for r in (self.a, self.b)]
        for h in snapshots:
            self.assertIn("before-sync", {s["reason"] for s in h["snapshots"]})
        result = self.apply(pair=(self.b, self.a))
        self.assertEqual(result["local"]["write"] + result["remote"]["write"], [])
        self.assertEqual(snapshots, [self.cli(r, "data.py", "history") for r in (self.a, self.b)])

    def test_empty_peer_and_remote_shell_quoting(self):
        peer = self.base / "other user's $(false); 学习"
        self.write(self.a, "NOTES.md", "ok")
        self.sync(pair=(self.a, peer))
        self.assertFalse(peer.exists())
        self.apply(pair=(self.a, peer))
        self.assertEqual((peer / "NOTES.md").read_text(), "ok")
        flags = (self.base / "args").read_text(encoding="utf-8")
        for flag in ("-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oForwardAgent=no"):
            self.assertIn(flag, flags)
        for host in ("x;whoami", "user@-x", "x y", "-oProxyCommand=true"):
            self.sync(host=host, ok=False)
        for option in ("--remote-home", "--remote-skill"):
            self.assertIn("absolute POSIX", self.sync(option, r"C:\local", ok=False))

    def test_windows_peer_default_and_custom_paths(self):
        asset = b"\0\xff\r\n\n\x1a" * 10000
        self.write(self.a, "topics/网络/asset.png", asset)
        self.write(self.b, "NOTES.md", "复习")
        self.env["WINDOWS_COMMAND"] = (
            r'py -3 -B "%USERPROFILE%\.agents\skills\personal-mentor\scripts\sync.py" --serve')
        token = self.sync("--remote-windows")["token"]
        self.assertFalse((self.a / "NOTES.md").exists())
        self.env["WINDOWS_COMMAND"] = (
            r'set "PERSONAL_MENTOR_HOME=D:\学习 记录" && '
            r'py -3 -B "C:\Skill directory\personal-mentor\scripts\sync.py" --serve')
        opts = ("--remote-windows", "--remote-home", r"D:\学习 记录",
                "--remote-skill", "C:/Skill directory/personal-mentor")
        self.assertIn("expired", self.sync(*opts, "--apply", token, ok=False))
        self.apply(*opts)
        self.assertEqual((self.a / "NOTES.md").read_text(encoding="utf-8"), "复习")
        self.assertEqual((self.b / "topics/网络/asset.png").read_bytes(), asset)
        args = (self.base / "args").read_text(encoding="utf-8").splitlines()
        self.assertIn("-T", args)
        self.assertIn("-oStrictHostKeyChecking=yes", args)

    def test_windows_peer_rejects_shell_syntax_before_connecting(self):
        for name in (r"C:relative", "/tmp/posix", r"\\share\dir", r"C:\..\dir", r"D:\bad.",
                     r"C:\%VAR%", r"C:\!VAR!", r'C:\x" & echo "y', "C:\\x\ny", r"C:\x|y",
                     r"C:\x^y", r"C:\x:y", r"C:\x&y"):
            with self.subTest(name=name):
                error = self.sync("--remote-windows", "--remote-home", name, ok=False)
                self.assertIn("absolute Windows drive", error)
        self.sync("--remote-windows", "--remote-skill", r"D:\%TEMP%", ok=False)
        self.assertFalse((self.base / "args").exists())

    def test_server_timeout_before_commit(self):
        code = "import sync; sync.TIMEOUT = 0.1; sync.main()"
        with subprocess.Popen([sys.executable, "-B", "-c", code, "--serve"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=dict(self.env, PERSONAL_MENTOR_HOME=str(self.b))) as peer:
            try:
                self.assertEqual(peer.wait(timeout=5), 124)
                self.assertIn("rows", json.loads(peer.stdout.readline()))
            finally:
                if peer.poll() is None:
                    peer.kill()
        self.assertFalse(self.b.exists())

    def test_timeout_interrupts_blocked_pipe(self):
        with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            import sync

        def wait_for_peer(args, command, replica, peer):
            peer.stdout.read()

        command = [sys.executable, "-B", "-c", "import time; time.sleep(5)"]
        with patch.object(sync, "TIMEOUT", 0.05), patch.object(sync, "exchange", wait_for_peer):
            with self.assertRaisesRegex(TimeoutError, "timed out"):
                sync.connect(None, command, None)

    def test_expired_token_and_conflicting_text(self):
        self.write(self.a, "NOTES.md", "a")
        token = self.sync()["token"]
        self.write(self.b, "topics/x/NOTES.md", "new")
        self.assertIn("expired", self.sync("--apply", token, ok=False))
        self.assertFalse((self.b / "NOTES.md").exists())
        self.apply()
        self.write(self.a, "NOTES.md", "left")
        self.write(self.b, "NOTES.md", "right")
        report = self.sync("--diff", "NOTES.md")
        self.assertNotIn("token", report)
        self.assertIn("+right", report["diff"])
        self.assertEqual(report["conflicts"][0]["name"], "NOTES.md")
        choice = ("--choose", "remote", "NOTES.md")
        token = self.sync(*choice)["token"]
        self.sync("--choose", "local", "NOTES.md", "--apply", token, ok=False)
        self.assertEqual((self.a / "NOTES.md").read_text(), "left")
        self.apply(*choice)
        self.assertEqual((self.a / "NOTES.md").read_text(), "right")

    def test_three_devices_and_ordinary_deletion_conflict(self):
        self.write(self.a, "NOTES.md", "initial")
        self.apply()
        self.apply(pair=(self.b, self.c))
        self.write(self.c, "NOTES.md", "third")
        self.apply(pair=(self.c, self.a))
        self.apply()
        self.assertEqual((self.b / "NOTES.md").read_text(), "third")
        (self.b / "NOTES.md").unlink()
        self.write(self.c, "NOTES.md", "new")
        self.apply()
        self.assertFalse((self.a / "NOTES.md").exists())
        pair = self.c, self.b
        self.assertIsNone(self.sync(pair=pair)["conflicts"][0]["remote"])
        self.apply("--choose", "local", "NOTES.md", pair=pair)
        self.apply()
        self.assertEqual((self.a / "NOTES.md").read_text(), "new")

    def test_independent_facts_teaching_and_corrected_bindings(self):
        t = dict(method="时序图", experience="positive", efficiency="unknown", result="first")
        feedback = dict(kind="feedback", topic="网络", text="更清楚", event="feedback:a", teaching=t)
        self.patch(self.a, 0, facts=dict(first=fact("a"), feedback=feedback))
        self.patch(self.b, 0, facts=dict(second=fact("b")))
        self.apply()
        for root in (self.a, self.b):
            learner = self.profile(root)
            self.assertEqual(len(learner["facts"]), 3)
            self.assertEqual(learner["facts"]["feedback"]["teaching"], t)
            self.assertEqual(learner["revision"], 2)
        self.apply(pair=(self.b, self.a))
        self.assertEqual(self.profile(self.b)["revision"], 2)
        self.patch(self.a, 2, facts={"first": dict(fact("a"), text="更正")})
        self.patch(self.b, 2, views=dict(summary=dict(kind="strategy", text="两次解释",
                   topic="网络", refs=["first", "second"])))
        self.assertIn("view/summary", self.sync()["remote"]["delete"])
        self.apply()
        for root in (self.a, self.b):
            learner = self.profile(root)
            self.assertEqual(learner["views"], {})
            self.assertNotIn("teaching", learner["facts"]["feedback"])
            self.cli(root, "data.py", "check", "--history")
        self.assertEqual(self.sync()["remote"]["write"], [])

    def test_explicit_forgetting_before_pair_and_history_scrub(self):
        self.patch(self.a, 0, facts={"first": fact("erase")})
        self.patch(self.a, 1, remove=["first"])
        self.patch(self.b, 0, facts={"other": fact("erase"), "keep": fact("stay")})
        for root in (self.a, self.b, self.c):
            self.cli(root, "data.py", "put", "NOTES.md", "--expected", "absent", payload="old-secret")
        tag = self.cli(self.a, "data.py", "get", "NOTES.md")["expected"]
        self.cli(self.a, "data.py", "forget", "NOTES.md", "--expected", tag)
        self.apply()
        self.apply(pair=(self.b, self.c))
        for root in (self.a, self.b, self.c):
            self.assertFalse((root / "NOTES.md").exists())
            self.assertEqual(set(self.profile(root)["facts"]), {"keep"})
            self.cli(root, "data.py", "check", "--history")
            db = sqlite3.connect(root / "backups/history.sqlite3")
            try:
                for raw, in db.execute("SELECT content FROM objects"):
                    self.assertNotIn(b"old-secret", raw)
                    self.assertNotIn(b"project:erase", raw)
            finally:
                db.close()

    def test_first_sync_empty_snapshot_retains_received_erasure(self):
        self.patch(self.a, 0, facts={"secret": fact("erase")})
        self.patch(self.a, 1, remove=["secret"])
        self.apply()
        snapshot = next(s for s in self.cli(self.b, "data.py", "history")["snapshots"]
                        if s["reason"] == "before-sync")
        restore = ("restore", str(snapshot["id"]))
        token = self.cli(self.b, "data.py", *restore)["token"]
        self.cli(self.b, "data.py", *restore, "--apply", token)
        revision = self.profile(self.b)["revision"]
        replay = json.dumps(dict(revision=revision, facts={"other": fact("erase")}))
        self.assertIn("forgotten", self.cli(self.b, "learner_profile.py", "apply", payload=replay, ok=False))

    def test_forgetting_result_and_feedback_have_separate_scopes(self):
        note = dict(kind="feedback", topic="网络", text="演示更好", event="feedback:task",
                    teaching=dict(method="演示", experience="positive", efficiency="unknown", result="obs"))
        self.patch(self.a, 0, facts={"obs": fact("task"), "note": note})
        self.apply()
        self.patch(self.a, 1, remove=["obs"])
        result = self.apply()
        self.assertNotIn("fact/note", result["remote"]["delete"])
        for root in (self.a, self.b):
            facts = self.profile(root)["facts"]
            self.assertEqual(set(facts), {"note"})
            self.assertNotIn("teaching", facts["note"])
            self.cli(root, "data.py", "check", "--history")

    def test_old_index_is_reused_while_protocol_1_is_refused(self):
        import hashlib
        self.write(self.a, "NOTES.md", "existing")
        self.apply()
        db = sqlite3.connect(self.a / "backups/history.sqlite3")
        try:
            row = json.loads(db.execute("SELECT body FROM sync_state").fetchone()[0])
            self.assertEqual(row["version"], 1)
            self.assertTrue(row["rows"][hashlib.sha256(b"NOTES.md").hexdigest()]["clock"])
            self.write(self.b, "NOTES.md", "fresh")
            self.apply()
            new = json.loads(db.execute("SELECT body FROM sync_state").fetchone()[0])
            self.assertEqual((new["node"], new["version"]), (row["node"], 1))
        finally:
            db.close()
        self.stub.write_text('print(\'{"version":1}\')\n', encoding="utf-8")
        self.assertIn("Update both peers", self.sync(ok=False))

    def test_erasure_does_not_spread_to_other_skills_on_same_task(self):
        perf = dict(skill="ip", type="concept", action="explain", context="http", challenge="basic")
        a = fact("task", performance=perf)
        b = dict(fact("task", performance=dict(perf, skill="tcp")), text="独立解释 TCP")
        self.patch(self.a, 0, facts={"ip": a, "tcp": b})
        self.apply()
        self.patch(self.a, 1, remove=["ip"])
        self.apply()
        for root in (self.a, self.b):
            self.assertEqual(set(self.profile(root)["facts"]), {"tcp"})

    def test_withdraw_and_partial_erasure_override_stale_offline_copies(self):
        feedback = dict(kind="feedback", topic="网络", text="更清楚", event="feedback:a",
                        teaching=dict(method="图", experience="positive", efficiency="unknown"))
        self.patch(self.a, 0, facts=dict(feedback=feedback))
        self.write(self.a, "NOTES.md", "sensitive")
        self.apply()
        self.patch(self.a, 1, withdraw=["feedback"])
        tag = self.cli(self.a, "data.py", "get", "NOTES.md")["expected"]
        self.cli(self.a, "data.py", "put", "NOTES.md", "--expected", tag,
                 "--erase-history", payload="clean")
        self.write(self.b, "NOTES.md", "sensitive modified")
        self.apply(pair=(self.b, self.a))
        self.assertEqual((self.b / "NOTES.md").read_text(), "clean")
        self.assertNotIn("teaching", self.profile(self.b)["facts"]["feedback"])
        self.cli(self.b, "data.py", "check", "--history")

    def test_route_keeps_local_revision_and_rejects_invalid_data(self):
        path = "topics/网络/PATH.json"
        plan = dict(revision=8, focus=None, accepted={}, steps=[])
        self.write(self.a, path, json.dumps(plan))
        self.apply()
        self.assertEqual(json.loads((self.b / path).read_bytes())["revision"], 1)
        self.assertFalse(self.sync()["local"]["write"])
        self.write(self.b, path, json.dumps(dict(plan, focus="missing")))
        self.sync(ok=False)
        self.assertEqual(json.loads((self.a / path).read_bytes()), plan)

    def test_colliding_names_and_unsafe_paths(self):
        from tests.link_fixture import make_link

        self.write(self.a, "topics/X/Notes.md", "a")
        self.write(self.b, "topics/x/notes.md", "b")
        self.assertIn("collision", self.sync(ok=False))
        make_link(self.a / "topics/X/link", self.b / "topics/x")
        self.assertIn("symlinked data directory", self.sync(ok=False))

    def test_interrupted_ack_and_safe_retry(self):
        self.write(self.a, "NOTES.md", "a")
        self.apply()
        self.write(self.a, "NOTES.md", "b")
        self.write(self.b, "topics/x/MISSION.md", "c")
        token = self.sync()["token"]
        self.drop_receipt()
        self.assertIn("may have committed", self.sync("--apply", token, ok=False))
        self.assertEqual((self.b / "NOTES.md").read_text(), "b")
        self.assertFalse((self.a / "topics/x/MISSION.md").exists())
        self.stub.unlink()
        self.apply()
        self.assertEqual((self.a / "topics/x/MISSION.md").read_text(), "c")

    def drop_receipt(self):
        self.stub.write_text("""import os
import sync
orig = sync.send
def drop(out, value):
    if 'committed' in value:
        os._exit(1)
    orig(out, value)
sync.send = drop
sync.main()
""", encoding="utf-8")

    def test_edit_after_lost_receipt_is_never_superseded_by_previous_choice(self):
        self.write(self.a, "NOTES.md", "start")
        self.apply()
        self.write(self.a, "NOTES.md", "A")
        self.write(self.b, "NOTES.md", "B")
        choice = ("--choose", "remote", "NOTES.md")
        token = self.sync(*choice)["token"]
        self.drop_receipt()
        self.assertIn("may have committed", self.sync(*choice, "--apply", token, ok=False))
        self.stub.unlink()
        self.write(self.a, "NOTES.md", "newer offline work")
        preview = self.sync()
        self.assertEqual(preview["conflicts"][0]["name"], "NOTES.md")
        self.assertNotIn("token", preview)
        self.assertEqual((self.a / "NOTES.md").read_text(), "newer offline work")

    def test_diff_truncation_and_first_pair_conflicting_facts(self):
        name = Path("topics/网络/NOTES.md")
        self.write(self.a, name, "first")
        self.write(self.b, name, "second\n" * 180)
        self.patch(self.a, 0, facts={"same": fact("one")})
        self.patch(self.b, 0, facts={"same": fact("two")})
        preview = self.sync("--diff", str(name))
        self.assertTrue(preview["truncated"])
        self.assertEqual(len(preview["diff"]), 120)
        self.assertEqual(len(preview["conflicts"]), 2)
        self.apply("--choose", "remote", "fact/same", "--choose", "local", str(name))
        self.assertEqual(self.profile(self.a)["facts"]["same"]["event"], "project:two")
        self.assertEqual((self.b / name).read_text(encoding="utf-8"), "first")

    def test_bad_protocol_unsafe_header_and_damaged_bytes(self):
        import hashlib
        self.write(self.a, "NOTES.md", "untouched")
        self.stub.write_text('print(\'{"version":999}\')\n', encoding="utf-8")
        self.assertIn("Incompatible", self.sync(ok=False))
        name = "topics/../NOTES.md"
        node = "1" * 32
        key = hashlib.sha256(name.encode()).hexdigest()
        row = dict(name=name, sha="2"*64, refs={}, source=None, clock={node: 1}, erased=[])
        header = dict(version=2, stamp="0"*64, rows={key: row}, order=[], removed=[], node=node)

        def send(payload):
            response = (json.dumps(header) + "\n" + payload).encode()
            self.stub.write_text(f"import sys\nsys.stdout.buffer.write({response!r})\n"
                                 "sys.stdout.flush()\nsys.stdin.buffer.read()\n", encoding="utf-8")
        send("")
        self.assertIn("Invalid sync entry", self.sync(ok=False))
        header["rows"] = {hashlib.sha256(path.encode()).hexdigest(): dict(row, name=path)
                          for path in ("topics/a/MISSION.md", "topics/a/mission.md")}
        send("")
        self.assertIn("collision", self.sync(ok=False))
        row["name"] = "topics/a/MISSION.md"
        header["rows"] = {hashlib.sha256(row["name"].encode()).hexdigest(): row}
        send(json.dumps(dict(name=row["name"], size=3)) + "\nbad")
        token = self.sync()["token"]
        self.assertIn("Damaged", self.sync("--apply", token, ok=False))
        self.assertEqual((self.a / "NOTES.md").read_text(), "untouched")
        self.assertFalse((self.a / "backups").exists())

    def test_conflicting_action_is_rejected_before_commit(self):
        perf = dict(skill="network", action="explain", type="concept", challenge="basic", context="http")
        self.patch(self.a, 0, facts={"first": fact("shared", performance=perf)})
        self.patch(self.b, 0, facts={"other": dict(fact("shared", performance=perf), text="改写")})
        token = self.sync()["token"]
        self.assertIn("duplicate task", self.sync("--apply", token, ok=False))
        self.assertEqual(set(self.profile(self.a)["facts"]), {"first"})
        self.assertEqual(set(self.profile(self.b)["facts"]), {"other"})

    def test_transfer_retains_order_and_drops_stale_link(self):
        perf = dict(skill="network", action="explain", type="concept", challenge="basic", context="http")
        self.patch(self.a, 0, facts={"z": fact("first", performance=perf)})
        self.apply()
        changed = dict(fact("first", performance=perf), text="纠正")
        self.patch(self.a, 1, facts={"z": changed})
        transfer = fact("second", performance=dict(perf, transfer="z", context="ftp"))
        self.patch(self.b, 1, facts={"a": transfer})
        self.assertEqual(self.sync()["recheck"], ["fact/a"])
        self.apply()
        for root in (self.a, self.b):
            facts = self.profile(root)["facts"]
            self.assertEqual(list(facts), ["z", "a"])
            self.assertNotIn("transfer", facts["a"]["performance"])
        self.assertEqual(self.sync()["recheck"], [])

    def test_refuse_cloned_database_and_damaged_index(self):
        import shutil
        self.write(self.a, "NOTES.md", "one")
        self.apply()
        shutil.copytree(self.a, self.c)
        self.assertIn("cloned", self.sync(pair=(self.a, self.c), ok=False))
        db = sqlite3.connect(self.b / "backups/history.sqlite3")
        try:
            with db:
                db.execute("UPDATE sync_state SET checksum='bad'")
        finally:
            db.close()
        self.assertIn("Corrupt sync index", self.sync(ok=False))


if __name__ == "__main__" and sys.argv[1:2] == ["--client"]:
    run_client()
