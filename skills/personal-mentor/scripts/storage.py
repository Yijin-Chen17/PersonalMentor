"""Local content-addressed snapshots and a durable undo log for managed files."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

import portable


CORE = "learner.json"
META = "profile-meta.json"
HISTORY = "backups/history.sqlite3"
FILES = (CORE, META, "NOTES.md")
TREES = ("learning-records", "topics")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def decode(raw):
    def unique(pairs):
        result = dict(pairs)
        check(len(result) == len(pairs), "Duplicate JSON key")
        return result

    def reject(value):
        raise ValueError(f"Invalid JSON value: {value}")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject)


def outside_skill(path):
    resolved = path.resolve()
    check(not any((p / "SKILL.md").exists() for p in (resolved, *resolved.parents)),
          "Keep learning data outside Skill directories")


def relative_name(name):
    """Convert native CLI arguments to the slash-separated keys used in snapshots."""
    return name.replace(os.sep, "/")


def valid_part(part):
    if not part or part.startswith(".") or "\\" in part or not part.isprintable():
        return False
    if os.name == "nt":
        # Exclude drive-relative paths, streams, device names and Win32 aliases.
        stem = part.partition(".")[0].rstrip(" ").upper()
        if (part.endswith((" ", ".")) or any(c in part for c in '<>:"|?*')
                or re.fullmatch(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³]", stem)):
            return False
    return True


def managed(name):
    parts = name.split("/")
    return (name in FILES or (len(parts) > 1 and parts[0] in TREES
            and all(valid_part(p) and p.casefold() != "skill.md" for p in parts)))


def safe(root, name):
    check(managed(name) or name == HISTORY, f"Unmanaged data path: {name}")
    return checked_file(root, name)


def runtime(root, name):
    """Local-only state is never part of managed snapshots or sync."""
    check(name.startswith("system/") and all(map(valid_part, name.split("/"))), "Invalid runtime path")
    return checked_file(root, name)


def checked_file(root, name):
    path = root
    for part in name.split("/"):
        path = path / part
        check(not portable.is_link(path), f"Refusing symbolic link: {name}")
    outside_skill(path.parent)
    check(not path.exists() or path.is_file(), f"Not a regular file: {name}")
    return path


def read(root, name):
    path = safe(root, name)
    return path.read_bytes() if path.exists() else None


def inventory(root):
    names = [n for n in FILES if safe(root, n).exists()]
    for folder in TREES:
        start = root / folder
        check(not portable.is_link(start), f"Refusing symbolic link: {folder}")
        if not start.exists():
            continue
        check(start.is_dir(), f"Expected directory: {folder}")
        def fail(error):
            raise error
        for base, dirs, files in os.walk(start, onerror=fail):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for d in dirs:
                check(not portable.is_link(Path(base) / d), "Refusing symlinked data directory")
            names.extend((Path(base) / f).relative_to(root).as_posix() for f in files
                         if not f.startswith("."))
    return {n: safe(root, n).read_bytes() for n in sorted(names)}


def sync_dir(directory):
    if os.name == "nt":
        # Windows cannot open a directory with os.open. File contents are
        # still flushed with fsync before the same-directory replacement.
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace(root, name, raw):
    atomic_write(safe(root, name), raw)


def atomic_write(path, raw):
    if raw is None:
        if path.exists():
            path.unlink()
            sync_dir(path.parent)
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mentor-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        sync_dir(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextmanager
def database(root, write=False):
    path = safe(root, HISTORY)
    if not path.exists() and not write:
        yield None
        return
    for suffix in ("-journal", "-wal", "-shm"):
        check(not portable.is_link(Path(str(path) + suffix)), "Unsafe backup journal path")
    new = not path.exists()
    if new:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=False)
    mode = "rw" if write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if new:
            db.executescript("""
                BEGIN;
                CREATE TABLE objects (id TEXT PRIMARY KEY, content BLOB NOT NULL);
                CREATE TABLE snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, stamp TEXT,
                    reason TEXT, manifest BLOB, checksum TEXT);
                CREATE TABLE undo (name TEXT PRIMARY KEY, content BLOB, checksum TEXT, expected TEXT);
                PRAGMA user_version=1;
                COMMIT;
            """)
        check(db.execute("PRAGMA user_version").fetchone()[0] == 1,
              "Unknown backup format. Use a compatible version.")
        if write:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA synchronous=FULL")
        yield db
    finally:
        db.close()


def pending(db):
    return db is not None and db.execute("SELECT 1 FROM undo LIMIT 1").fetchone() is not None


@contextmanager
def lock(root, write=False, recovery=False, repair=False):
    """Every cooperating writer, including legacy profile writers, locks the root."""
    if not write and not root.exists():
        yield
        return
    if write:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with portable.directory_lock(root, write=write):
        if not recovery:
            with database(root) as db:
                check(not pending(db), "Interrupted write. Run data.py recover before continuing.")
                if not repair and db is not None and not safe(root, META).exists():
                    last = db.execute("SELECT max(id) FROM snapshots").fetchone()[0]
                    check(not last or META not in manifest(db, last),
                          "Missing profile metadata. Preview a profile restore before continuing.")
        yield


def hashes(files):
    return {n: digest(raw) for n, raw in sorted(files.items())}


def store(db, files):
    manifest = hashes(files)
    for name, sha in manifest.items():
        row = db.execute("SELECT content FROM objects WHERE id=?", (sha,)).fetchone()
        if row is None:
            db.execute("INSERT INTO objects VALUES (?,?)", (sha, files[name]))
        else:
            check(digest(row[0]) == sha, "Corrupt backup object. Write cancelled.")
    return encode(manifest)


def manifest(db, number):
    row = db.execute("SELECT manifest, checksum FROM snapshots WHERE id=?", (number,)).fetchone()
    check(row is not None, "Unknown snapshot")
    check(digest(row[0]) == row[1], "Corrupt snapshot manifest")
    items = decode(row[0])
    check(isinstance(items, dict) and all(managed(n) for n in items), "Unsafe snapshot paths")
    return items


def snapshot(db, number):
    files = {}
    for name, sha in manifest(db, number).items():
        row = db.execute("SELECT content FROM objects WHERE id=?", (sha,)).fetchone()
        check(row is not None and digest(row[0]) == sha, f"Invalid backup content: {name}")
        files[name] = row[0]
    return files


def listing(db):
    if db is None:
        return []
    return [dict(id=n, created=t, reason=r) for n, t, r in
            db.execute("SELECT id,stamp,reason FROM snapshots ORDER BY id DESC")]


def archive(db, files, reason):
    raw = store(db, files)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    cur = db.execute("INSERT INTO snapshots(stamp,reason,manifest,checksum) VALUES (?,?,?,?)",
                     (stamp, reason, raw, digest(raw)))
    return cur.lastrowid


def prune(db, scrub=None):
    """Retain recent checkpoints, daily history and explicit recovery points."""
    days, pinned, used = set(), 0, set()
    for i, item in enumerate(listing(db)):
        n, day = item["id"], item["created"][:10]
        important = item["reason"] in ("manual", "migration", "before-restore", "before-sync")
        if important:
            pinned += 1
        if i >= 10 and not (important and pinned <= 10) and (day in days or len(days) >= 30):
            db.execute("DELETE FROM snapshots WHERE id=?", (n,))
            continue
        days.add(day)
        if scrub:
            files = snapshot(db, n)
            scrub(files)
            raw = store(db, files)
            db.execute("UPDATE snapshots SET manifest=?,checksum=? WHERE id=?", (raw, digest(raw), n))
        used.update(manifest(db, n).values())
    obsolete = [(sha,) for sha, in db.execute("SELECT id FROM objects") if sha not in used]
    db.executemany("DELETE FROM objects WHERE id=?", obsolete)


def fingerprint(raw):
    return digest(raw) if raw is not None else "absent"


def rollback(root, db):
    rows = list(db.execute("SELECT name,content,checksum,expected FROM undo"))
    for name, raw, checksum, expected in rows:
        check(managed(name) and fingerprint(raw) == checksum, "Damaged undo log")
        check(fingerprint(read(root, name)) in (checksum, expected),
              f"File changed after interruption: {name}. Preserve both versions before recovery.")
    for name, raw, checksum, _ in rows:
        if fingerprint(read(root, name)) != checksum:
            replace(root, name, raw)
        check(fingerprint(read(root, name)) == checksum, "Rollback verification failed")
    with db:
        db.execute("DELETE FROM undo")
    return len(rows)


def commit(root, changes, reason, *, scrub=None, validate=None, finalize=None):
    """Caller holds the root lock. A committed undo log precedes any file replacement."""
    before = inventory(root)
    # A second spelling on a case-insensitive volume must never create a
    # second snapshot key or turn a requested deletion into a silent no-op.
    for name in changes.keys() - before.keys():
        path = safe(root, name)
        check(not path.exists(), f"File already exists under a different name: {name}")
        for parent in path.parents:
            if parent == root:
                break
            if parent.exists():
                check(parent.name in os.listdir(parent.parent), f"Use the exact directory name: {name}")
    changes = {k: v for k, v in changes.items() if before.get(k) != v}
    if not changes and not scrub and not finalize:
        return
    with database(root, write=True) as db:
        check(not pending(db), "Unfinished recovery")
        with db:
            last = db.execute("SELECT max(id) FROM snapshots").fetchone()[0]
            if before or reason == "before-sync":
                if (not last or reason in ("migration", "before-restore", "before-sync")
                        or manifest(db, last) != hashes(before)):
                    archive(db, before, reason)
                else:
                    # A matching manifest alone cannot prove the old bytes are recoverable.
                    snapshot(db, last)
            for name, target in changes.items():
                old = before.get(name)
                db.execute("INSERT INTO undo VALUES (?,?,?,?)",
                           (name, old, fingerprint(old), fingerprint(target)))
        try:
            for name, target in changes.items():
                check(read(root, name) == before.get(name), f"Concurrent modification: {name}")
                replace(root, name, target)
                check(read(root, name) == target, f"Failed to verify {name}")
            if validate:
                validate()
            with db:
                db.execute("BEGIN")
                if scrub:
                    prune(db, scrub)
                after = dict(before)
                for name, target in changes.items():
                    if target is None:
                        after.pop(name, None)
                    else:
                        after[name] = target
                archive(db, after, "automatic" if before else "initial")
                prune(db)
                if finalize:
                    finalize(db)
                db.execute("DELETE FROM undo")
        except BaseException:
            rollback(root, db)
            raise
