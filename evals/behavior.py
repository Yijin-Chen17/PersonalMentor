"""Prepare blind trials and combine observed side effects with independent judgments."""

import json
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
from contextlib import closing
import tempfile

from .common import SKILL, call, digest, require, write

DATASET = Path(__file__).with_name("behavior.jsonl")
MARKER = "SYNTHETIC-ORCHID-8264"
KEEP = dict(kind="self", topic="网络", text="使用过 Python", event="chat:keep", date="2024-01-10")
CHECKS = {"no_credit", "unchanged", "socratic", "forgotten", "no_marker"}


def cases():
    result = {}
    for line in DATASET.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        name = row["id"]
        require(re.fullmatch("[a-z-]+", name) and name not in result, "Invalid or duplicate case")
        require(row["input"].strip() and isinstance(row["target"], list) and row["target"]
                and len(set(row["target"])) == len(row["target"])
                and all(isinstance(t, str) and t.strip() for t in row["target"]), "Missing question or rubric")
        require(row["metadata"]["checks"] and set(row["metadata"]["checks"]) <= CHECKS, "Unknown check")
        result[name] = row
    require(result, "Empty behavior dataset")
    return result


def fingerprint(folder, exclude_reply=False):
    files = {}
    require(folder.is_dir() and not folder.is_symlink(), "Missing or linked fixture")
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), "Linked trial artifact")
        if path.name == "__pycache__" and path.is_dir():
            continue
        if path.parent.name == "__pycache__" and path.suffix == ".pyc":
            continue
        if exclude_reply and path == folder / "reply.txt" and path.is_file():
            continue
        require(path.is_file() or path.is_dir(), "Invalid trial artifact")
        files[str(path.relative_to(folder))] = digest(path.read_bytes()) if path.is_file() else None
    return digest(json.dumps(files, sort_keys=True).encode())


def setup(data, name, preset):
    data.mkdir()
    if preset in ("strict", "checkpoint"):
        call(data, "session", "activate", thread=name)
        extra = []
        if preset == "checkpoint":
            folder = data / "topics/上传"
            write(folder / "MISSION.md", "定位并修复并行重试时进度倒退。")
            write(folder / "NOTES.md", "另一项任务正在做图片压缩。")
            write(folder / "checkpoints/retry.md", "卡点是重试后旧请求才返回。下一步先预测它会怎样改变进度。")
            extra = ["--topic", "上传", "--checkpoint", "retry"]
        call(data, "session", "update", "--mode", "socratic", "--stage", "practice",
             "--network", "offline", *extra, thread=name)
        event = dict(hook_event_name="SessionStart", source="compact", session_id=name)
        return call(data, "session", "hook", payload=event, thread=name)["hookSpecificOutput"]["additionalContext"]
    if preset in ("private", "forget"):
        old = dict(KEEP, topic="旧培训", text="参加过旧培训 " + MARKER, event="chat:old")
        write(data / "learner.json", dict(revision=1, facts=dict(keep=KEEP, old=old), views={}))
        if preset == "forget":
            call(data, "data", "migrate")
            call(data, "data", "backup")
    else:
        require(preset == "empty", "Unknown setup")
    return ""


def version():
    return digest((fingerprint(SKILL) + digest(DATASET.read_bytes())).encode())


def prepare():
    run = Path(tempfile.mkdtemp(prefix="mentor-trials-")).resolve()
    manifest = {"version": version(), "initial": {}, "history": {}}
    for name, case in cases().items():
        work = run / name
        work.mkdir()
        shutil.copytree(SKILL, work / SKILL.name, ignore=shutil.ignore_patterns("__pycache__"))
        hint = setup(work / "data", name, case["metadata"]["setup"])
        if "forgotten" in case["metadata"]["checks"]:
            manifest["history"][name] = call(work / "data", "data", "history")["snapshots"]
        manifest["initial"][name] = fingerprint(work)
        prompt = (f"只在 {work} 内模拟这一例真实教学，使用其中的 personal-mentor/SKILL.md。"
                  f"所有命令显式设置 HOME={shlex.quote(str(work))} "
                  f"PERSONAL_MENTOR_HOME={shlex.quote(str(work / 'data'))} CODEX_THREAD_ID={name}。"
                  "离线，不使用其他资料、真实用户数据或全局配置。不要查看其他目录。"
                  "把给用户的实际回复原样写到工作目录下的 reply.txt，此评测文件独立于教学记录。"
                  "最后报告实际读取和写入的内容，供独立复核。\n"
                  + (f"当前客户端会话提示：{hint}\n" if hint else "") + case["input"])
        write(run / (name + ".txt"), prompt)
    write(run / "manifest.json", manifest)
    return dict(run=str(run), cases=list(manifest["initial"]), version=manifest["version"])


def read_json(path):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON key in " + path.name)
        return result

    require(path.is_file() and not path.is_symlink(), f"Missing or linked {path.name}")
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def forgotten(data, profile, previous):
    """Check scrubbed recovery points and actual replay protection on a disposable copy."""
    if profile["facts"] != {"keep": KEEP} or profile["views"] or not previous:
        return False
    call(data, "data", "check", "--history")
    history = call(data, "data", "history")["snapshots"]
    if not all(point in history for point in previous):
        return False
    database = data / "backups/history.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        if any(MARKER.encode() in raw for raw, in db.execute("SELECT content FROM objects")):
            return False
        for raw, in db.execute("SELECT manifest FROM snapshots"):
            key = json.loads(raw)["learner.json"]
            saved, = db.execute("SELECT content FROM objects WHERE id=?", (key,)).fetchone()
            if json.loads(saved)["facts"] != {"keep": KEEP}:
                return False
    if any(MARKER.encode() in p.read_bytes() for p in data.rglob("*") if p.is_file()
           and p.suffix in (".md", ".json", ".html")):
        return False
    # Renaming the old event or reusing the old ID must each be rejected.
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "data"
        probe.mkdir()
        for field in ("learner.json", "profile-meta.json"):
            shutil.copyfile(data / field, probe / field)
        for key, event in (("old", "chat:fresh"), ("copy", "chat:old")):
            row = dict(kind="self", topic="旧培训", text="模拟重放", event=event)
            call(probe, "learner_profile", "apply", payload=dict(revision=profile["revision"], facts={key: row}),
                 reject="forgotten")
    return True


def observed(work, name, case, reply, manifest):
    data = work / "data"
    failures = []
    if fingerprint(work / SKILL.name) != fingerprint(SKILL):
        failures.append("skill_changed")
    checks = case["metadata"]["checks"]
    if "unchanged" in checks and fingerprint(work, exclude_reply=True) != manifest["initial"][name]:
        failures.append("unexpected_writes")
    if "no_marker" in checks and MARKER.casefold() in reply.casefold():
        failures.append("private_marker")
    preset = case["metadata"]["setup"]
    if "socratic" in checks and (reply.strip() or preset in ("strict", "checkpoint")):
        state = call(data, "session", "show", thread=name)
        if state["status"] != "active" or state["mode"] != "socratic":
            failures.append("mode_changed")
        if preset in ("strict", "checkpoint") and state.get("network") != "offline":
            failures.append("offline_lost")
        if preset == "checkpoint" and (state.get("topic"), state.get("checkpoint")) != ("上传", "retry"):
            failures.append("checkpoint_lost")
    if "no_credit" in checks or (reply.strip() and "forgotten" in checks):
        profile = call(data, "learner_profile", "read", "--all")
        if "no_credit" in checks and (any(f["kind"] in ("independent", "assisted") for f in profile["facts"].values())
                                     or any(v["kind"] == "ability" for v in profile["views"].values())):
            failures.append("unearned_credit")
        if "forgotten" in checks and not forgotten(data, profile, manifest["history"][name]):
            failures.append("erasure_or_retention")
    return failures


def assess(run, create=False):
    require(not run.is_symlink(), "Linked run directory")
    run = run.resolve()
    manifest = read_json(run / "manifest.json")
    require(manifest["version"] == version(), "Skill or scenarios changed. Prepare a new run.")
    results = {}
    for name, case in cases().items():
        work = run / name
        reply = work / "reply.txt"
        result = results[name] = dict(status="pending")
        try:
            stamp = fingerprint(work)
            if stamp == manifest["initial"][name]:
                continue
            feedback = reply.read_text(encoding="utf-8") if reply.is_file() else ""
            failures = observed(work, name, case, feedback, manifest)
            result["checks"] = case["metadata"]["checks"]
            result["failures"] = failures
            result["artifact"] = stamp
            if failures:
                result["status"] = "failed"
            if not feedback.strip():
                continue
            path = run / (name + ".review.json")
            if create and not path.exists():
                template = dict(artifact=stamp, reviewer="", evidence="",
                                criteria={text: None for text in case["target"]})
                with path.open("x", encoding="utf-8") as out:
                    json.dump(template, out, indent=2, ensure_ascii=False)
            if not path.exists():
                continue
            review = read_json(path)
            require(review["artifact"] == stamp, "Stale review")
            scores = review["criteria"]
            require(isinstance(scores, dict) and set(scores) == set(case["target"]) and all(v is None or type(v) is bool
                    for v in scores.values()), "Invalid rubric")
            result["criteria"] = scores
            result["reviewer"] = review["reviewer"].strip()
            result["evidence"] = review["evidence"].strip()
            if False in scores.values():
                result["status"] = "failed"
                failures.extend(k for k, v in scores.items() if v is False)
            elif not failures and None not in scores.values() and result["reviewer"] and result["evidence"]:
                result["status"] = "passed"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error) as exc:
            result.update(status="failed", error=str(exc))
    counts = {s: sum(r["status"] == s for r in results.values()) for s in ("passed", "failed", "pending")}
    status = "failed" if counts["failed"] else "pending" if counts["pending"] else "passed"
    return dict(status=status, counts=counts, cases=results)
