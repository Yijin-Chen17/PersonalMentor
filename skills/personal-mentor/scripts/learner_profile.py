import argparse
from contextlib import contextmanager
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile

sys.dont_write_bytecode = True

import mastery
import teaching


KINDS = {"self", "material", "miss", "assisted", "independent", "feedback"}
VIEWS = {"ability", "active", "resolved", "strategy"}
ABSOLUTES = re.compile(
    r"彻底掌握|完美掌握|完全理解|完全掌握|专家|总是|从来不|"
    r"\b(always|never|mastered|expert in|fully understands)\b", re.I
)


def check(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"revision": 0, "facts": {}, "views": {}}
    check(isinstance(data, dict) and set(data) == {"revision", "facts", "views"}
          and type(data["revision"]) is int
          and all(isinstance(data[k], dict) for k in ("facts", "views")),
          "Unexpected learner file format")
    for group in ("facts", "views"):
        for key, row in data[group].items():
            check(isinstance(row, dict) and isinstance(row.get("date"), str),
                  f"Malformed stored entry: {key}")
            date.fromisoformat(row["date"])
            item = {k: v for k, v in row.items() if k != "date"}
            if group == "facts":
                validate_fact(key, item)
            else:
                validate_view(key, item, data["facts"], stored=True)
    mastery.validate_observations(data["facts"])
    teaching.validate_links(data["facts"])
    return data


def save(path, data):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".learner-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def validate_entry(key, entry, kinds, field, optional=()):
    check(re.fullmatch(r"[\w-]{1,64}", key), "Invalid entry ID")
    fields = {"kind", "topic", "text", field}
    check(isinstance(entry, dict) and fields <= entry.keys() <= fields.union(optional),
          f"{key}: expected kind, topic, text, {field}")
    check(entry["kind"] in kinds, f"{key}: unknown kind")
    for name, limit in (("topic", 64), ("text", 240)):
        value = entry[name]
        check(isinstance(value, str) and value.strip() and len(value) <= limit
              and value.isprintable(), f"{key}: invalid {name}")
    if entry["kind"] not in {"self", "material"}:
        check(not ABSOLUTES.search(entry["text"]), f"{key}: use observable, scoped wording")


def validate_fact(key, item):
    validate_entry(key, item, KINDS, "event", ("performance", "teaching"))
    check(isinstance(item["event"], str) and
          re.fullmatch(r"(chat|quiz|project|material|feedback):[\w.-]{1,80}", item["event"]),
          f"{key}: invalid event")
    if item["event"].startswith("material:"):
        check(item["kind"] == "material", f"{key}: materials only document reported experience")
    if item["event"].startswith("feedback:"):
        check(item["kind"] == "feedback", f"{key}: feedback is not demonstrated performance")
    if "performance" in item:
        mastery.validate_performance(key, item)
    if "teaching" in item:
        teaching.validate(key, item)


def validate_view(key, view, facts, stored=False):
    validate_entry(key, view, VIEWS, "refs")
    refs = view["refs"]
    check(isinstance(refs, list) and refs and all(r in facts for r in refs),
          f"{key}: missing or unknown evidence")
    view["refs"] = sorted(set(refs))
    evidence = [facts[r] for r in view["refs"]]
    # Already stored notes may predate globally scoped task IDs.
    event_id = (lambda f: f["event"]) if stored else mastery.task
    events = {event_id(f) for f in evidence}
    check(len(events) >= 2, f"{key}: one event is insufficient")
    kind = view["kind"]
    if kind == "ability":
        check(all(f["kind"] == "independent" for f in evidence),
              f"{key}: need independent observations")
        if any("performance" in f for f in evidence):
            parts = [f.get("performance", {}) for f in evidence]
            check(len({(p.get("skill"), p.get("action")) for p in parts}) == 1
                  and len({p["context"] for p in parts}) >= 2
                  and len({mastery.task(f) for f in evidence}) >= 2,
                  f"{key}: need one action in different tasks and contexts")
        else:
            # Preserve ungraded legacy notes. They never feed the level calculation.
            check(len({f["event"].split(':')[0] for f in evidence}) >= 2,
                  f"{key}: corroborate legacy notes with separate tasks and sources")
    elif kind in {"active", "resolved"}:
        misses = [f for f in evidence if f["kind"] == "miss"]
        errors = {event_id(f) for f in misses}
        check(len(errors) >= 2, f"{key}: need repeated mistakes")
        if kind == "resolved":
            last_error = max(f["date"] for f in misses)
            check(any(f["kind"] == "independent" and event_id(f) not in errors
                      and f["date"] >= last_error for f in evidence),
                  f"{key}: need a new independent correction after the mistakes")
    else:
        check(all(f["kind"] not in {"self", "material"} for f in evidence),
              f"{key}: strategy needs observed outcomes or feedback")


def apply(data, patch):
    check(isinstance(patch, dict) and set(patch) <= {"revision", "facts", "views", "remove", "withdraw"},
          "Invalid patch format")
    check(type(patch.get("revision")) is int and patch["revision"] == data["revision"],
          "Revision conflict. Read again and reconcile before retrying.")
    facts, views = dict(data["facts"]), dict(data["views"])
    updates, judgments = patch.get("facts", {}), patch.get("views", {})
    remove = patch.get("remove", [])
    withdraw = patch.get("withdraw", [])
    check(isinstance(updates, dict) and isinstance(judgments, dict)
          and isinstance(remove, list), "Expected facts/views objects and remove array")
    check(not (updates.keys() & judgments.keys() or updates.keys() & views.keys()
               or judgments.keys() & facts.keys()), "Fact and view IDs must be distinct")
    check(set(remove) <= (facts.keys() | views.keys())
          and not set(remove).intersection(updates.keys() | judgments.keys()),
          "Unknown or conflicting removal")
    check(isinstance(withdraw, list) and len(set(withdraw)) == len(withdraw)
          and all("teaching" in facts.get(k, {}) for k in withdraw)
          and not set(withdraw).intersection(set(remove) | updates.keys()),
          "Expected distinct, existing teaching feedback IDs to withdraw")
    for key in withdraw:
        facts[key] = {k: v for k, v in facts[key].items() if k != "teaching"}
    for key in remove:
        facts.pop(key, None)
        views.pop(key, None)

    today = date.today().isoformat()
    for key, item in updates.items():
        validate_fact(key, item)
        # A correction is not a fresh attempt or a delayed review.
        facts[key] = dict(item, date=facts.get(key, {}).get("date", today))
    unique = {(v["event"], v["kind"], v["topic"], v["text"]) for v in facts.values()}
    check(len(unique) == len(facts), "Duplicate observation. Reuse the existing ID.")

    # A corrected or forgotten observation invalidates all its old conclusions.
    changed = {key for key, old in data["facts"].items() if facts.get(key) != old}
    unlinked = mastery.unlink(facts, changed, updates)
    changed.update(unlinked)
    dropped = teaching.unlink(facts, changed, updates)
    changed.update(dropped)
    unlinked.extend(dropped)
    mastery.validate_observations(facts)
    teaching.validate_links(facts)
    stale = {key for key, v in views.items() if changed.intersection(v["refs"])}
    for key in stale:
        del views[key]
    for key, item in judgments.items():
        validate_view(key, item, facts)
        if key not in views or any(views[key][k] != v for k, v in item.items()):
            views[key] = dict(item, date=today)
    updated = {"revision": data["revision"], "facts": facts, "views": views}
    return updated, sorted(stale - judgments.keys()), unlinked


def select(data, terms, full):
    if full:
        return data

    def matches(key, row):
        p = row.get("performance", {})
        t = row.get("teaching", {})
        text = " ".join([key, row["topic"], row["text"], row.get("event", ""),
                         t.get("method", ""), t.get("domain", ""), t.get("situation", ""),
                         p.get("skill", ""), p.get("context", ""), p.get("action", "")]).casefold()
        return any(t.casefold() in text for t in terms)

    facts = data["facts"]
    relevant = {k for k, f in facts.items() if matches(k, f)}
    views = data["views"]
    if not terms:
        ordered = sorted(facts, key=lambda k: facts[k]["date"])
        relevant.update(ordered[-8:])
        relevant.update([k for k in ordered if facts[k]["kind"] == "self"][-8:])
        views = {k: views[k] for k in sorted(views, key=lambda k: views[k]["date"])[-12:]}
    else:
        views = {k: v for k, v in views.items() if matches(k, v) or relevant.intersection(v["refs"])}
        relevant.update(r for v in views.values() for r in v["refs"])
    return {"revision": data["revision"], "facts": {k: v for k, v in facts.items() if k in relevant},
            "views": views}


def check_data_dir(directory):
    resolved = directory.resolve()
    check(not any((p / "SKILL.md").exists() for p in (resolved, *resolved.parents)),
          "Keep learning data outside Skill directories")


def data_root():
    root = Path(os.environ.get("PERSONAL_MENTOR_HOME", Path.home() / ".personal-mentor"))
    check(root.is_absolute(), "PERSONAL_MENTOR_HOME must be absolute")
    check_data_dir(root)
    check(not (root / "learner.json").is_symlink(), "Refusing a symlinked learner file")
    return root


@contextmanager
def write_lock(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def run():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="command", required=True)
    read = commands.add_parser("read", help="Read a summary or look up topics and IDs")
    read.add_argument("terms", nargs="*")
    read.add_argument("--all", action="store_true")
    progress = commands.add_parser("progress", help="Summarize observed actions and goal coverage")
    progress.add_argument("skill", help="Exact stable learning skill ID")
    progress.add_argument("--context", help="Task context of this goal")
    goals = progress.add_mutually_exclusive_group()
    goals.add_argument("--target", choices=mastery.TARGETS, help="Project goal")
    goals.add_argument("--require", nargs="+", choices=mastery.ACTIONS, help="Custom goal actions")
    reflect = commands.add_parser("reflect", help="Inspect scoped teaching suggestions and stage evidence")
    reflect.add_argument("--domain")
    reflect.add_argument("--situation")
    reflect.add_argument("--type", choices=mastery.TYPES)
    reflect.add_argument("--stage", nargs="+", metavar="TASK", help="Task IDs without channel prefixes")
    reflect.add_argument("--all", action="store_true", help="Include tentative and shadowed methods")
    commands.add_parser("apply", help="Apply a revisioned JSON patch from stdin")
    args = cli.parse_args()
    root = data_root()
    path = root / "learner.json"
    if args.command == "read":
        return select(load(path), args.terms, args.all)
    if args.command == "progress":
        return mastery.progress(load(path), args.skill, args.context, args.target, args.require)
    if args.command == "reflect":
        return teaching.reflect(load(path), args.domain, args.situation, args.type,
                                args.stage or (), args.all)
    patch = json.load(sys.stdin)
    with write_lock(root):
        data = load(path)
        updated, invalidated, unlinked = apply(data, patch)
        if updated != data:
            updated["revision"] += 1
            save(path, updated)
        result = {"revision": updated["revision"], "invalidated": invalidated}
        if unlinked:
            result["unlinked"] = unlinked
        return result


if __name__ == "__main__":
    try:
        print(json.dumps(run(), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"learner: {exc}")
