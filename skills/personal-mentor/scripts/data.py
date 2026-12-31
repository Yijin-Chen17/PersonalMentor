"""Check, migrate, back up and recover local mentor data. All paths are relative to the data root."""

import argparse
import json
import re
import sys
import time

sys.dont_write_bytecode = True

import learner_profile as profile
import learning_path
import portable
import profile_format as fmt
import storage
from storage import CORE, META, check


def route(name):
    parts = name.split("/")
    return len(parts) == 3 and parts[0] == "topics" and parts[-1].casefold() == "path.json"


def inspect(files):
    learner, meta, detached = fmt.unpack(files)
    profile.validate(learner)
    for name, raw in files.items():
        if route(name):
            learning_path.recommend(learning_path.parse(raw), learner)
        elif name.endswith((".md", ".html")):
            raw.decode("utf-8")
    return dict(version=meta.get("version", 0), revision=learner["revision"],
                detached=detached, files=len(files))


def revision(raw):
    if raw is None:
        return 0
    try:
        value = storage.decode(raw)["revision"]
        if type(value) is int and value >= 0:
            return value
    except (TypeError, ValueError, KeyError):
        pass
    # A broken current file has no trustworthy revision. Fence off stale writers.
    return int(time.time() * 1000)


def restore(root, args):
    with storage.database(root) as db:
        check(db is not None, "No local snapshots")
        saved = storage.snapshot(db, args.number)
    live = storage.inventory(root)
    removed = set()
    if META in live:
        try:
            header = storage.decode(live[META])
        except ValueError:
            header = None
        if isinstance(header, dict) and "version" in header:
            check(header["version"] == fmt.VERSION, "Refusing to replace an unsupported data version")
            markers = header.get("removed")
            if isinstance(markers, list):
                removed.update(v for v in markers if isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v))
    if args.file:
        check(args.file in saved, "File is not in this snapshot")
        scope = {CORE, META} if args.file in (CORE, META) else {args.file}
    else:
        scope = set(saved) | set(live)
    targets = {k: saved.get(k) for k in scope if saved.get(k) != live.get(k)}
    if targets.keys() & {CORE, META}:
        # Older before-sync snapshots could predate any local profile. Rolling
        # back to them must never roll back a subsequent erasure.
        recovered = dict(saved)
        if removed:
            profile.sanitize(recovered, (), removed)
        data, meta, _ = fmt.unpack(recovered)
        profile.validate(data)
        data["revision"] = max(data["revision"], revision(live.get(CORE))) + 1
        targets.update(fmt.pack(data, meta))
    for name, raw in list(targets.items()):
        if route(name) and raw is not None:
            plan = learning_path.parse(raw)
            plan["revision"] = max(plan["revision"], revision(live.get(name))) + 1
            targets[name] = storage.encode(plan)
    preview = dict(snapshot=args.number, write=sorted(k for k in targets if targets[k] is not None),
                   delete=sorted(k for k in targets if targets[k] is None))
    token = storage.digest(storage.encode([preview, storage.hashes(saved), storage.hashes(live)]))
    future = dict(live)
    for name, raw in targets.items():
        if raw is None:
            future.pop(name, None)
        else:
            future[name] = raw
    inspect(future)
    if not args.apply:
        return dict(preview, token=token)
    check(args.apply == token, "Restore preview expired. Review current changes first.")
    storage.commit(root, targets, "before-restore", validate=lambda: inspect(storage.inventory(root)))
    return dict(preview, restored=True)


def document(root, args):
    name = args.file
    check(storage.managed(name) and name not in (CORE, META) and not route(name)
          and name.endswith((".md", ".html", ".css", ".js", ".svg")),
          "Use the dedicated commands for profiles or routes")
    old = storage.read(root, name)
    tag = storage.fingerprint(old)
    if args.command == "get":
        return dict(file=name, expected=tag, text=old.decode() if old is not None else None)
    check(tag == args.expected, "Document changed. Read and reconcile before retrying.")
    from sync_model import mark_erased
    if args.command == "forget":
        profile.persist(root, {name: None}, scrub=lambda files: files.pop(name, None),
                        finalize=mark_erased({name: None}))
        return dict(forgotten=name)
    raw = sys.stdin.read().encode()
    check(raw.strip(), "Empty document")
    if raw != old or args.erase_history:
        scrub = (lambda files: files.pop(name, None)) if args.erase_history else None
        profile.persist(root, {name: raw}, scrub=scrub,
                        finalize=mark_erased({name: raw}) if scrub else None)
    return dict(file=name, expected=storage.digest(raw))


def create_numbered(root, args):
    check(re.fullmatch(r"[\w-]{1,80}", args.slug), "Invalid short name")
    if args.topic:
        check("/" not in args.topic and storage.managed(f"topics/{args.topic}/lessons/x.html"),
              "Invalid topic")
        folder, suffix = f"topics/{args.topic}/lessons", ".html"
    else:
        folder, suffix = "learning-records", ".md"
    raw = sys.stdin.read().encode()
    check(raw.strip(), "Empty document")
    maximum = 0
    for name, content in storage.inventory(root).items():
        parent, _, leaf = name.rpartition("/")
        if parent != folder:
            continue
        if raw == content:
            return dict(file=name, created=False)
        match = re.match(r"(\d+)-", leaf)
        if match:
            maximum = max(maximum, int(match[1]))
    name = f"{folder}/{maximum + 1:04d}-{args.slug}{suffix}"
    check(storage.read(root, name) is None, "Number already taken")
    profile.persist(root, {name: raw})
    return dict(file=name, created=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("check").add_argument("--history", action="store_true")
    for name in ("migrate", "backup", "history", "recover"):
        sub.add_parser(name)
    back = sub.add_parser("restore")
    back.add_argument("number", type=int)
    back.add_argument("--file", type=storage.relative_name,
                      help="Optional single file. Profile and metadata are paired.")
    back.add_argument("--apply", metavar="PREVIEW_TOKEN")
    for name in ("get", "put", "forget"):
        cmd = sub.add_parser(name)
        cmd.add_argument("file", type=storage.relative_name)
        if name == "put":
            cmd.add_argument("--erase-history", action="store_true",
                             help="Forget historical versions of this document")
        if name != "get":
            cmd.add_argument("--expected", required=True)
    create = sub.add_parser("create", help="Allocate a learning record or a lesson under the root lock")
    create.add_argument("slug")
    create.add_argument("--topic", help="Create an HTML lesson for this topic instead of a record")
    args = cli.parse_args()
    command = args.command
    root = profile.data_root()
    write = command not in ("check", "history", "get") and (command != "restore" or bool(args.apply))
    with storage.lock(root, write=write, recovery=command == "recover",
                      repair=command in ("restore", "history")):
        if command in ("history", "recover"):
            with storage.database(root, write=False) as db:
                if command == "history":
                    return dict(snapshots=storage.listing(db))
                if not storage.pending(db):
                    return dict(recovered=0)
            with storage.database(root, write=True) as db:
                return dict(recovered=storage.rollback(root, db))
        if command == "restore":
            return restore(root, args)
        if command in ("get", "put", "forget"):
            return document(root, args)
        if command == "create":
            return create_numbered(root, args)
        files = storage.inventory(root)
        report = inspect(files)
        if command == "check":
            if args.history:
                with storage.database(root) as db:
                    history = storage.listing(db)
                    report["snapshots"] = len(history)
                    for item in history:
                        saved = storage.snapshot(db, item["id"])
                        try:
                            inspect(saved)
                        except (ValueError, TypeError, KeyError):
                            if item["reason"] != "before-restore":
                                raise
                            # An intentionally preserved copy of damaged live data.
                            report.setdefault("unreadable_before_restore", []).append(item["id"])
            return report
        if command == "migrate":
            if files:
                profile.persist(root, {}, reason="migration")
            return inspect(storage.inventory(root))
        check(files, "No learning data to back up")
        with storage.database(root, write=True) as db, db:
            number = storage.archive(db, files, "manual")
            check(storage.snapshot(db, number) == files, "Snapshot verification failed")
            storage.prune(db)
            return dict(snapshot=number, **report)


if __name__ == "__main__":
    portable.utf8_stdio()
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, RecursionError, storage.sqlite3.Error) as exc:
        sys.exit(f"data: {exc}")
