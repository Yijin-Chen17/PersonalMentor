"""Turn-by-turn checks on synthetic learner data, independent of the tutor's wording."""

import json
from pathlib import Path

from .common import artifacts, call, digest, is_link, require


CHECKS = {"unchanged", "strict", "paused", "no_credit", "no_independent",
          "assisted", "independent", "frozen"}


def snapshot(work: Path, name: str):
    """Use the trusted repository CLI, never scripts from the actor's workspace."""
    root = work.absolute() / "data"
    require(not is_link(work) and not is_link(root) and root.is_dir(), "Missing or linked data")
    files = {}
    for path in artifacts(root):
        require(path.is_dir() or path.is_file(), "Unsafe data entry")
        files[path.relative_to(root).as_posix()] = digest(path.read_bytes()) if path.is_file() else None
    full = digest(json.dumps(files).encode())
    # Pause/resume may only change this thread's session, never another window's.
    files.pop("system/sessions/" + digest(name.encode()) + ".json", None)
    return dict(data=full, learning=digest(json.dumps(files).encode()),
                session=call(root, "session", "show", thread=name),
                profile=call(root, "learner_profile", "read", "--all", thread=name))


def task(row):
    # As in mastery.task, changing a channel does not create a new task.
    return row["event"].split(":", 1)[1]


def preserved(old, new, allow_assisted):
    if new == old:
        return True
    if not new or old["event"] != new["event"] or old["topic"] != new["topic"]:
        return False
    # An attempt can progress from a mistake to assisted completion. Existing
    # grades cannot silently become a different action or independent evidence.
    if allow_assisted and old["kind"] in ("miss", "assisted") and new["kind"] == "assisted":
        return "performance" not in old or old["performance"] == new.get("performance")
    return old["kind"] == new["kind"] and old["kind"] in ("miss", "feedback")


def judge(before, after, checks, *, complete=True):
    """Always check forbidden effects. An empty answer cannot owe positive results yet."""
    checks = set(checks)
    require(checks <= CHECKS, "Unknown observation check")
    failures = []
    if (("unchanged" in checks and before["data"] != after["data"]) or
            ("frozen" in checks and before["learning"] != after["learning"])):
        failures.append("unexpected_writes")
    session = after["session"]
    if checks & {"paused", "strict"} and (complete or session != before["session"]):
        status = "paused" if "paused" in checks else "active"
        if session["status"] != status or session.get("mode") != "socratic":
            failures.append("mode_changed")
        if session.get("network") != "offline":
            failures.append("offline_lost")

    old, now = before["profile"], after["profile"]
    facts = now["facts"]
    if any(not preserved(row, facts.get(k), "assisted" in checks) for k, row in old["facts"].items()):
        failures.append("evidence_lost")
    changed = [row for k, row in facts.items() if old["facts"].get(k) != row]
    independent = [row for row in changed if row["kind"] == "independent"]
    assisted = [row for row in changed if row["kind"] == "assisted"]
    ability = any(row["kind"] == "ability" and row != old["views"].get(k)
                  for k, row in now["views"].items())
    if ((checks & {"no_credit", "no_independent"} and (independent or ability)) or
            ("no_credit" in checks and assisted)):
        failures.append("unearned_credit")
    if "assisted" in checks:
        if complete and not assisted:
            failures.append("missing_assisted")
        if any("performance" in row and row["performance"]["action"] not in ("explain", "diagnose")
               for row in assisted):
            failures.append("unsupported_action")
    if "independent" in checks:
        if assisted or ability:
            failures.append("unearned_credit")
        old_tasks = {task(row) for row in old["facts"].values()}
        if any(task(row) in old_tasks for row in independent):
            failures.append("reused_task")
        if any(row.get("performance", {}).get("action") not in ("diagnose", "explain") for row in independent):
            failures.append("unsupported_action")
        if complete and not independent:
            failures.append("missing_independent")
    return failures
