"""Exercise selective context, archives and optional retrieval on synthetic local data."""

from datetime import date, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.link_fixture import make_link

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/personal-mentor/scripts"


def fact(name, kind="independent", topic="网络", **extra):
    return dict(event=f"project:{name}", kind=kind, topic=topic, text="证据 " + name, **extra)


def performance(context):
    return dict(skill="重试", action="explain", type="concept", context=context, challenge="routine")


class MemoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "data"
        self.env = dict(os.environ, PERSONAL_MENTOR_HOME=str(self.root))

    def cli(self, *args, script="memory", payload="", ok=True):
        p = subprocess.run([sys.executable, "-B", str(SCRIPTS / (script + ".py")), *args],
                           input=payload, encoding="utf-8", capture_output=True, env=self.env, timeout=10)
        if not ok:
            self.assertNotEqual(p.returncode, 0, p.stdout)
            self.assertNotIn("Traceback", p.stderr)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def patch(self, revision, **fields):
        return self.cli("apply", script="learner_profile", payload=json.dumps(dict(revision=revision, **fields)))

    def write(self, path, text):
        dest = self.root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(text.encode("utf-8"))
        return dest

    def test_read_only_empty_root(self):
        for args in [("core",), ("task", "网络"), ("search", "重试"), ("archive",), ("growth", "重试")]:
            self.assertEqual(self.cli(*args)["total"], 0)
        self.assertFalse(self.root.exists())

    def test_core_and_task_scope(self):
        self.patch(0, facts=dict(bio=fact("bio", "self"), unrelated=fact("private", topic="其他"),
                                 own=fact("own", performance=performance("上传"))))
        self.write("NOTES.md", "一次一个问题")
        self.write("topics/网络/MISSION.md", "目标")
        self.write("topics/网络/NOTES.md", "断点")
        self.write("topics/网络/checkpoints/a.md", "任务 A")
        self.write("topics/网络/checkpoints/b.md", "任务 B")
        self.write("topics/其他/NOTES.md", "其他内容")
        self.write("learning-records/0001-test.md", "其他记录")
        (self.root / "topics/其他/NOTES.md").write_bytes(b"\xff")
        (self.root / "learning-records/0001-test.md").write_bytes(b"\xff")
        core = self.cli("core")
        self.assertEqual([r["source"] for r in core["items"]], ["NOTES.md", "fact/bio"])
        task = self.cli("task", "网络", "--checkpoint", "a")
        self.assertIn("任务 A", str(task))
        for secret in ("private", "任务 B", "一次一个问题"):
            self.assertNotIn(secret, str(task))
        self.assertIn("performance", str(task))

    def test_route_and_feedback_update_after_withdrawal(self):
        step = dict(id="one", task="演示", check="讲清楚", skill="重试", context="上传", require=["explain"])
        self.write("topics/新项目/PATH.json", json.dumps(dict(revision=1, steps=[step], focus=None, accepted={})))
        t = dict(method="图解", domain="接口", experience="positive", efficiency="better")
        self.patch(0, facts=dict(a=fact("a", "feedback", teaching=t), b=fact("b", "feedback", teaching=t),
                                 c=fact("c", performance=performance("上传"))))
        task = ("task", "新项目", "--domain", "接口")
        current = self.cli(*task)
        self.assertIn("图解", str(current))
        self.assertIn("performance", str(current))
        self.assertEqual(current["items"][0]["state"], "review")
        self.patch(1, withdraw=["a", "b"])
        self.assertNotIn("图解", str(self.cli(*task, "--since", current["tag"])))

    def test_completed_goals_and_replaced_records_are_logical_archives(self):
        old = self.write("learning-records/0001-old.md", "旧理解\nStatus: superseded by LR-0002")
        self.write("learning-records/0002-new.md", "新理解")
        self.write("learning-records/0003-copy.md", "新理解")
        mission = self.write("topics/网络/MISSION.md", "完成协议\nStatus: completed")
        self.write("topics/网络/NOTES.md", "协议断点")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(self.cli("search", "理解")["total"], 1)
        self.assertEqual(self.cli("search", "协议")["total"], 0)
        self.assertEqual(self.cli("archive")["total"], 3)
        self.assertEqual(self.cli("source", "learning-records/0001-old.md")["text"], old.read_text(encoding="utf-8"))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})
        mission.write_text("重新学习协议", encoding="utf-8")
        self.assertEqual(self.cli("search", "协议")["total"], 2)

    def test_resolved_issue_does_not_remain_a_current_mistake(self):
        active = dict(kind="active", topic="网络", text="等待超时", refs=["a", "b"])
        resolved = dict(active, kind="resolved", refs=["a", "b", "c"])
        self.patch(0, facts=dict(a=fact("timeout1", "miss"), b=fact("timeout2", "miss"), c=fact("fixed")),
                   views=dict(problem=active, solution=resolved))
        self.assertEqual(self.cli("search", "timeout1")["total"], 0)
        self.assertNotIn("timeout1", str(self.cli("task", "网络")))
        self.assertIn("timeout1", str(self.cli("archive")))
        self.write("learning-records/0001-extra.md", "额外说明 project:timeout1")
        self.assertNotIn("related", self.cli("search", "额外说明")["items"][0])
        self.patch(1, remove=["c"])
        self.assertEqual(self.cli("search", "额外说明")["items"][0]["related"], "fact/a")
        self.assertIn("timeout1", str(self.cli("search", "timeout1")))

    def test_growth_consolidates_actions_by_scope_and_recomputes_after_forgetting(self):
        self.patch(0, facts=dict(a=fact("alpha", performance=performance("文件")),
                                 b=fact("beta", topic="移动端", performance=performance("界面")),
                                 c=fact("gamma", "assisted", performance=performance("界面"))))
        overview = self.cli("growth", "重试")
        self.assertEqual(overview["total"], 4)
        self.assertEqual(overview["items"][0]["independent"], 2)
        self.assertEqual(overview["items"][0]["contexts"], 2)
        self.assertEqual(self.cli("search", "alpha")["items"][0]["source"], "fact/a")
        self.patch(1, remove=["a"])
        new = self.cli("growth", "重试", "--since", overview["tag"])
        self.assertEqual(new["items"][0]["independent"], 1)
        self.assertEqual(self.cli("search", "alpha")["total"], 0)
        self.cli("source", "fact/a", ok=False)

    def test_decay_uses_evidence_date_without_erasing_old_material(self):
        today = date.today()
        old = self.write("learning-records/0001-a.md", "排序\nDate: " + str(today - timedelta(days=720)))
        new = self.write("learning-records/0002-b.md", f"排序\n日期：{today}")
        os.utime(new, (10, 10))
        result = self.cli("search", "排序")
        self.assertEqual(result["items"][0]["source"], "learning-records/0002-b.md")
        self.assertEqual(result["total"], 2)
        self.assertTrue(old.exists())

    def test_record_and_fact_for_same_event_share_one_search_result(self):
        self.patch(0, facts=dict(first=fact("upload", performance=performance("上传"))))
        path = "learning-records/0001-upload.md"
        self.write(path, "重试上传 project:upload\n案例注释")
        result = self.cli("search", "上传")
        self.assertEqual(result["total"], 1)
        self.assertIn("fact/first", str(result))
        self.assertIn(path, str(result))
        self.assertEqual(self.cli("search", "案例注释")["items"][0]["source"], path)
        self.assertEqual(self.cli("growth", "重试")["items"][0]["independent"], 1)

    def test_record_links_to_actual_event_not_latest_in_skill(self):
        self.patch(0, facts=dict(old=fact("old", performance=performance("上传")),
                                 new=fact("new", performance=performance("页面"))))
        self.write("learning-records/0001-a.md", "独有短语 project:old")
        result = self.cli("search", "独有短语")["items"][0]
        self.assertEqual(result["related"], "fact/old")
        self.assertNotIn("fact/new", str(result))

    def test_search_prefers_full_phrase_and_dates_the_matching_observation(self):
        self.patch(0, facts=dict(
            old=dict(fact("old", performance=performance("上传")), text="回调顺序"),
            new=dict(fact("new", performance=performance("页面")), text="回调、调顺、顺序")))
        learner = json.loads((self.root / "learner.json").read_bytes())
        learner["facts"]["old"]["date"] = "2020-01-01"
        self.write("learner.json", json.dumps(learner))
        hit = self.cli("search", "回调顺序")["items"][0]
        self.assertEqual(hit["source"], "fact/old")
        self.assertEqual(hit["date"], "2020-01-01")
        self.assertEqual(hit["latest_date"], learner["facts"]["new"]["date"])
        self.assertEqual(hit["attempts"], 2)

    def test_semantic_match_preserves_exact_source_within_one_action(self):
        self.patch(0, facts=dict(
            old=dict(fact("old", performance=performance("上传")), text="图像"),
            new=dict(fact("new", performance=performance("页面")), text="考试")))
        model = self.root.parent / "terms.vec"
        model.write_text("3 2\n图片 1 0\n图像 1 0.1\n考试 0 1\n", encoding="utf-8")
        self.cli("index", str(model))
        result = self.cli("search", "图片", "--semantic")["items"]
        self.assertEqual([r["source"] for r in result], ["fact/old"])

    def test_code_identifier_boundaries(self):
        self.write("learning-records/0001-a.md", "Django email")
        self.write("learning-records/0002-b.md", "学 Go 和 AI")
        for term in ("Go", "ai"):
            rows = self.cli("search", term)["items"]
            self.assertEqual([row["source"] for row in rows], ["learning-records/0002-b.md"])

    def test_source_document_is_independent_of_profile_validation(self):
        self.write("NOTES.md", "只查看笔记")
        self.write("learner.json", "broken")
        self.assertEqual(self.cli("source", "NOTES.md")["text"], "只查看笔记")
        self.cli("source", "fact/does-not-exist", ok=False)
        self.cli("core", ok=False)

    def test_modified_preference_beyond_excerpt_invalidates_tag(self):
        text = "偏好" * 150
        self.write("NOTES.md", text)
        old = self.cli("core")
        self.assertTrue(old["items"][0]["truncated"])
        self.write("NOTES.md", text + "别自动开始下一课")
        self.assertNotIn("unchanged", self.cli("core", "--since", old["tag"]))

    def test_serialized_budget_pagination_and_repeat_suppression(self):
        for i in range(15):
            self.write(f"learning-records/{i:04}-a.md", "网络 " + str(i) + " 结果" * 200)
        args = ("search", "网络", "--budget", "768")
        first = self.cli(*args)
        self.assertTrue(self.cli(*args, "--since", first["tag"])["unchanged"])
        cursor, seen = 0, []
        while cursor is not None:
            response = self.cli(*args, "--offset", str(cursor))
            self.assertLessEqual(len(json.dumps(response, ensure_ascii=False, separators=(",", ":"))), 768)
            seen.extend(r["source"] for r in response["items"])
            cursor = response["next"]
        self.assertEqual(len(set(seen)), 15)
        self.write("learning-records/0000-a.md", "网络答案")
        self.assertNotIn("unchanged", self.cli(*args, "--since", first["tag"]))
        body = '⚡"\\\n' * 240
        self.write("NOTES.md", body)
        cursor, pieces = 0, []
        while cursor is not None:
            response = self.cli("source", "NOTES.md", "--budget", "768", "--offset", str(cursor))
            pieces.append(response["text"])
            cursor = response["next"]
        self.assertEqual("".join(pieces), body)

    def test_semantic_only_hit_local_rebuild_and_fallback(self):
        name = "learning-records/0001-example.md"
        self.write(name, "网络 private-learning-data")
        self.assertEqual(self.cli("search", "连接", "--semantic")["retrieval"], "fallback")
        model = self.root.parent / "test.vec"
        model.write_text("3 2\n连接 1 0\n网络 1 0.1\n考试 0 1\n", encoding="utf-8")
        self.assertEqual(self.cli("index", str(model))["words"], 3)
        self.assertEqual(self.cli("search", "连接")["total"], 0)
        self.assertEqual(self.cli("search", "连接", "--semantic")["items"][0]["match"], "semantic")
        self.assertEqual(self.cli("search", "考试", "--semantic")["total"], 0)
        index = self.root / "system/vocabulary.sqlite3"
        self.assertNotIn(b"private-learning-data", index.read_bytes())
        if os.name != "nt":
            self.assertEqual(index.stat().st_mode & 0o777, 0o600)
        old = index.read_bytes()
        model.write_text("2 2\n网络 1 nan\n", encoding="utf-8")
        self.cli("index", str(model), ok=False)
        self.assertEqual(index.read_bytes(), old)
        index.write_bytes(b"corrupt")
        result = self.cli("search", "网络", "--semantic")
        self.assertEqual(result["retrieval"], "fallback")
        self.assertEqual(result["total"], 1)
        model.write_text("1 2\n网络 1 0\n", encoding="utf-8")
        self.assertEqual(self.cli("index", str(model))["words"], 1)
        self.assertEqual(self.cli("search", "连接", "--semantic")["retrieval"], "fallback")

    def test_reject_unmanaged_sources_and_symlink_escape(self):
        for source in ("../x.md", "system/update-state.json", "backups/history.sqlite3", "topics/../x.md"):
            self.cli("source", source, ok=False)
        self.cli("task", "../other", ok=False)
        self.root.mkdir(exist_ok=True)
        make_link(self.root / "learning-records", self.root.parent)
        self.cli("search", "隐私", ok=False)
        self.cli("source", "learning-records/x.md", ok=False)
