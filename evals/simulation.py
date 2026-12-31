"""Deterministic calendar replay and multi-device lifecycle exercises."""

from datetime import date, timedelta
import sys
from pathlib import Path
import tempfile

from .common import SCRIPTS, call, require, write

sys.path.insert(0, str(SCRIPTS))
import review
import sync_model
import teaching


def event(key, kind="independent", **extra):
    return dict(kind=kind, topic="上传", text=f"模拟任务 {key}", event=f"project:{key}", **extra)


def replay():
    learner = dict(facts={}, views={}, revision=1)
    anchor = None
    pauses, completed = 0, 0
    for i in range(60):
        day = date(2020 + i // 12, i % 12 + 1, 1)
        key = f"month-{i}"
        miss = i % 12 in (5, 6)
        perf = dict(skill="请求顺序", action="diagnose", type="procedure", context="上传", challenge="routine")
        if anchor:
            perf["retest"] = anchor
        learner["facts"][key] = event(key, "miss" if miss else "independent",
                                      date=day.isoformat(), performance=perf)
        if not miss:
            anchor = key
            completed += 1
        if i in (0, 1, 58, 59):
            positive = i < 2
            signal = dict(method="类比", domain="网络", experience="positive" if positive else "negative",
                          efficiency="better" if positive else "worse")
            learner["facts"]["feedback-" + key] = event("teaching-" + key, "feedback",
                                                        date=day.isoformat(), teaching=signal)
        if i in (1, 59):
            advice = teaching.reflect(learner, domain="网络")
            field, status = ("reuse", "reuse") if i == 1 else ("caution", "retire")
            require(advice[field] and advice[field]["status"] == status, f"Feedback drift in {day}")
        current = review.select(learner, day, overview=True)["items"]
        require(len(current) == 1 and current[0]["anchor"] == anchor, f"Anchor drift in {day}")
        paused = i % 12 == 6
        require((current[0]["state"] == "paused") == paused, f"Review state drift in {day}")
        pauses += int(paused)
        due = review.select(learner, day + timedelta(days=20), auto=True)["items"]
        require(len(due) == int(not paused), f"Incorrect automatic review in {day}")
    return learner, dict(months=60, first="2020-01", last="2024-12", independent=completed,
                         pauses=pauses, strategy=["reuse", "retire"])


def pair(left, right):
    # Use the same two-sided merge/commit as the SSH transport, entirely in process.
    a, b = sync_model.Replica(left), sync_model.Replica(right)
    plan = sync_model.reconcile(a.header, b.header, {})
    require(not plan["conflicts"], "Unexpected offline conflict")
    for local, peer in ((a, b), (b, a)):
        local.prepare(plan, {name: peer.items[name] for name in sync_model.delta(local.header, plan)})
    require(a.proof == b.proof, "Replica verification mismatch")
    a.reserve()
    b.commit()
    a.commit()


def profile(root):
    return call(root, "learner_profile", "read", "--all")


def simulate():
    learner, summary = replay()
    with tempfile.TemporaryDirectory() as temp:
        a, b, c = [Path(temp) / name for name in "abc"]
        learner["facts"]["private"] = event("private", "self", date="2020-01-01")
        write(a / "learner.json", learner)
        write(a / "learning-records/0001-old.md", "旧结论\nStatus: superseded by LR-0002")
        write(a / "learning-records/0002-new.md", "新结论")
        write(a / "topics/上传/NOTES.md", "核对迟到的请求")
        require(call(a, "data", "check")["version"] == 0, "Expected a legacy fixture")
        for _ in range(3):
            call(a, "data", "migrate")
        require(profile(a) == learner, "Migration changed the observations")
        require(call(a, "memory", "archive", "旧结论")["total"] == 1, "Archive lost")
        hits = call(a, "memory", "search", "旧结论")["items"]
        require(all(hit["source"] != "learning-records/0001-old.md" for hit in hits),
                "Stale conclusion resurfaced")
        growth = call(a, "memory", "growth", "请求顺序")["items"][0]
        require(growth["independent"] == summary["independent"], "Misattributed attempts")
        pair(a, b)
        pair(b, c)
        point = call(b, "data", "backup")["snapshot"]
        rev = profile(a)["revision"]
        for root, key in ((a, "east"), (b, "west")):
            call(root, "learner_profile", "apply",
                 payload=dict(revision=profile(root)["revision"], facts={key: event(key)}))
        stale = dict(revision=rev, facts={"parallel": event("parallel")})
        call(a, "learner_profile", "apply", payload=stale, reject="Revision conflict")
        call(a, "learner_profile", "apply", "--append", payload=stale)
        pair(a, b)
        call(a, "learner_profile", "apply",
             payload=dict(revision=profile(a)["revision"], remove=["private"]))
        pair(a, b)
        pair(b, c)
        pair(c, a)
        expected = (set(learner["facts"]) - {"private"}) | {"east", "west", "parallel"}
        for root in (a, b, c):
            require(set(profile(root)["facts"]) == expected, "Offline updates or erasures diverged")
            call(root, "data", "check", "--history")
        # Restoring a pre-erasure snapshot must not bring the private event back.
        restore = ("data", "restore", point, "--file", "learner.json")
        token = call(b, *restore)["token"]
        call(b, *restore, "--apply", token)
        restored = profile(b)
        require(set(restored["facts"]) == set(learner["facts"]) - {"private"}, "Unsafe recovery")
        call(b, "learner_profile", "apply",
             payload=dict(revision=restored["revision"], facts={"copy": event("private", "self")}),
             reject="forgotten")
        call(b, "data", "check", "--history")
        return dict(status="passed", calendar=summary, devices=3, pairings=6,
                    converged_facts=len(expected), stale_write_rejected=True, replay_rejected=True)
