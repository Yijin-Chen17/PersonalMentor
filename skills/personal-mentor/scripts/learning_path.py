"""Plan one topic and recommend the next project step from current evidence."""

import argparse
import hashlib
import json
import re
import sys

sys.dont_write_bytecode = True

import learner_profile as profile
from learner_profile import check
import mastery
import storage


def label(value):
    return isinstance(value, str) and value.strip() and value.isprintable() and len(value) <= 240


def strings(values):
    return isinstance(values, list) and all(map(label, values)) and len(set(values)) == len(values)


def validate(steps, focus):
    check(isinstance(steps, list), "Expected steps array")
    index = {}
    for step in steps:
        fields = {"id", "task", "check", "skill", "context"}
        check(isinstance(step, dict) and fields <= step.keys() <= fields.union(
            {"needs", "on_demand", "target", "require"}), "Invalid step fields")
        check(all(label(step[k]) for k in fields), "Expected short, single-line step values")
        key = step["id"]
        check(key not in index and all(re.fullmatch(r"[\w-]{1,64}", step[k])
                                      for k in ("id", "skill", "context")), "Invalid or duplicate ID")
        check(strings(step.get("needs", [])) and strings(step.get("on_demand", [])),
              f"{key}: expected unique prerequisites and on-demand topics")
        check(("target" in step) != ("require" in step), f"{key}: choose target or require")
        if "target" in step:
            check(step["target"] in mastery.TARGETS, f"{key}: invalid target")
        else:
            actions = step["require"]
            check(strings(actions) and actions and set(actions) <= set(mastery.ACTIONS),
                  f"{key}: invalid required actions")
        index[key] = step
    check(focus is None or focus in index, "Unknown focus")
    return index


def read(path):
    if not path.exists():
        return dict(revision=0, steps=[], focus=None, accepted={})
    return parse(path.read_bytes())


def parse(raw):
    plan = storage.decode(raw)
    check(isinstance(plan, dict) and set(plan) == {"revision", "steps", "focus", "accepted"}
          and type(plan["revision"]) is int and plan["revision"] > 0
          and isinstance(plan["accepted"], dict), "Unexpected path file format")
    index = validate(plan["steps"], plan["focus"])
    check(plan["accepted"].keys() <= index.keys() and all(
        isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in plan["accepted"].values()
    ), "Invalid acceptance record")
    return plan


def evaluate(step, learner, reports):
    progress = mastery.progress(learner, step["skill"], step["context"],
                                step.get("target"), step.get("require"), reports=reports)
    goal = progress["goal"]
    result = {k: goal[k] for k in ("pending", "recheck", "evidence")}
    # Other contexts suggest a short transfer check, never automatic credit.
    result["probe"] = [action for action in goal["pending"]
                       if progress["actions"].get(action, {}).get("independent")]
    if not goal["covered"]:
        return result, None
    # Bind the tutor's judgment to this task and the evidence actually available.
    # No copy of the learner's work or fact IDs is persisted in the topic.
    criterion = {k: v for k, v in step.items() if k not in ("needs", "on_demand")}
    facts = {k: learner["facts"][k] for ids in goal["evidence"].values() for k in ids}
    snapshot = json.dumps([criterion, facts], sort_keys=True, ensure_ascii=False)
    return result, hashlib.sha256(snapshot.encode()).hexdigest()


def recommend(plan, learner, accept=()):
    index = validate(plan["steps"], plan["focus"])
    check(set(accept) <= index.keys(), "Unknown step to accept")
    status, signatures, visiting = {}, {}, set()
    reports = mastery.action_reports(learner, {step["skill"] for step in index.values()}) if index else {}

    def visit(key):
        check(key in index, f"Unknown prerequisite: {key}")
        check(key not in visiting, f"Prerequisite cycle at {key}")
        if key in status:
            return status[key]["state"]
        visiting.add(key)
        step = index[key]
        blocked = [k for k in step.get("needs", []) if visit(k) != "done"]
        visiting.remove(key)
        row, signature = evaluate(step, learner, reports)
        if key in accept:
            check(signature and not blocked, f"{key}: missing evidence, recheck or prerequisite")
        if signature and (key in accept or signature == plan["accepted"].get(key)):
            signatures[key] = signature
        if blocked:
            state = "blocked"
        elif key in signatures:
            state = "done"
        elif row["recheck"]:
            state = "recheck"
        elif signature:
            state = "review"
        else:
            state = "ready"
        status[key] = dict(row, state=state, blocked_by=blocked)
        return state

    for key in index:
        visit(key)
    # Keep the intended task as focus during a detour, even across restarts.
    focus = plan["focus"]
    if not focus or status[focus]["state"] == "done":
        focus = next((k for k in index if status[k]["state"] != "done"), None)
    trail = []
    while focus:
        trail.append(focus)
        focus = next(iter(status[focus]["blocked_by"]), None)
    return dict(learner_revision=learner["revision"], status=status, trail=trail,
                next=trail[-1] if trail else None), signatures


def rebase(root, path, old, patch):
    """Merge independent edits against a saved common revision, never guess intent."""
    check(set(patch) <= {"revision", "steps", "focus"}
          and type(patch.get("revision")) is int and 0 < patch["revision"] < old["revision"],
          "Re-read the route before accepting, reopening or replacing it")
    name = str(path.relative_to(root))
    base = None
    with storage.database(root) as db:
        for entry in storage.listing(db):
            number = entry["id"]
            if name not in storage.manifest(db, number):
                continue
            candidate = parse(storage.snapshot(db, number)[name])
            if candidate["revision"] == patch["revision"]:
                base = candidate
                break
    check(base, "No common route revision. Show the current plan and reconcile.")
    def merge(start, current, proposed, label):
        if proposed == start:
            return current
        check(current == start or current == proposed, f"Conflicting route edit: {label}")
        return proposed

    focus = merge(base["focus"], old["focus"], patch.get("focus", base["focus"]), "focus")
    a = validate(base["steps"], base["focus"])
    b = validate(old["steps"], old["focus"])
    c = validate(patch.get("steps", base["steps"]), patch.get("focus", base["focus"]))
    order = merge(list(a), list(b), list(c), "step order")
    merged = {k: merge(a.get(k), b.get(k), c.get(k), k) for k in a.keys() | b.keys() | c.keys()}
    return dict(revision=old["revision"], focus=focus, steps=[merged[k] for k in order])


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("command", choices=("show", "apply"))
    cli.add_argument("topic", help="One topic directory name")
    cli.add_argument("--merge", action="store_true", help="Rebase non-overlapping route edits")
    args = cli.parse_args()
    root = profile.data_root()
    check(label(args.topic) and args.topic not in (".", "..") and "/" not in args.topic
          and "\\" not in args.topic, "Invalid topic name")
    path = root / "topics" / args.topic / "PATH.json"
    profile.check_data_dir(path.parent)
    check(not any(p.is_symlink() for p in (path.parent.parent, path.parent, path)),
          "Refusing a symlinked topic or path file")
    if args.command == "show":
        with storage.lock(root):
            plan = read(path)
            report, _ = recommend(plan, profile.load(root / "learner.json"))
    else:
        patch = storage.decode(sys.stdin.read())
        check(isinstance(patch, dict) and set(patch) <= {
            "revision", "steps", "focus", "accept", "reopen", "learner_revision"}, "Invalid patch fields")
        accept = patch.get("accept", [])
        reopen = patch.get("reopen", [])
        check(strings(accept) and strings(reopen) and not set(accept).intersection(reopen),
              "Expected separate, unique step IDs to accept or reopen")
        with storage.lock(root, write=True):
            old = read(path)
            if args.merge and old["revision"] != patch.get("revision"):
                patch = rebase(root, path, old, patch)
            check(type(patch.get("revision")) is int and patch["revision"] == old["revision"],
                  "Path revision conflict. Read again and reconcile.")
            learner = profile.load(root / "learner.json")
            if accept:
                check(type(patch.get("learner_revision")) is int
                      and learner["revision"] == patch["learner_revision"],
                      "Learner revision conflict. Check the evidence again.")
            check(set(reopen) <= old["accepted"].keys(), "Unknown acceptance to reopen")
            plan = dict(old, steps=patch.get("steps", old["steps"]),
                        focus=patch.get("focus", old["focus"]),
                        accepted={k: v for k, v in old["accepted"].items() if k not in reopen})
            report, plan["accepted"] = recommend(plan, learner, accept)
            if plan != old:
                plan["revision"] += 1
                profile.persist(root, {str(path.relative_to(root)): storage.encode(plan)})
    return dict(report, revision=plan["revision"], steps=plan["steps"], focus=plan["focus"])


if __name__ == "__main__":
    try:
        print(json.dumps(run(), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, storage.sqlite3.Error) as exc:
        sys.exit(f"learning path: {exc}")
