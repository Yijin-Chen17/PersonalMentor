"""Logical learning records, device clocks and manual two-way reconciliation."""

import json
from pathlib import PurePosixPath
import re
import socket
import unicodedata
import uuid

import data
import learner_profile as profile
import learning_path
import mastery
import profile_format as fmt
import storage
from storage import CORE, META, check, decode, digest, encode


# Wire v2 distinguishes feedback from observations sharing one task. Neither
# the local version vectors nor their device identity need migration.
PROTOCOL = 2
INDEX_VERSION = 1
ASSETS = {".md", ".html", ".css", ".js", ".svg", ".png", ".jpg", ".jpeg",
          ".webp", ".gif", ".pdf", ".woff", ".woff2", ".avif", ".mp3", ".mp4", ".webm"}
ENTRY = re.compile(r"(fact|view|teaching)/([\w-]{1,64})")


def document(name):
    path = PurePosixPath(name)
    return (storage.managed(name) and path.name.casefold() != "agents.md" and
            (name == "NOTES.md" or data.route(name)
             or (name.startswith("learning-records/") and name.endswith(".md"))
             or (name.startswith("topics/") and path.suffix.lower() in ASSETS)))


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def split(files):
    report = data.inspect(files)
    check(not report["detached"], "Resolve detached teaching feedback before syncing")
    learner, meta, _ = fmt.unpack(files)
    items, sources = {}, {}
    facts = learner["facts"]
    for key, fact in facts.items():
        perf = fact.get("performance", {})
        links = {k: fmt.token(facts[perf[k]]) for k in mastery.LINKS if k in perf}
        name = "fact/" + key
        sources[name] = fmt.sources(fact)
        items[name] = canonical([dict_without(fact, "teaching"), links])
        if "teaching" in fact:
            t = fact["teaching"]
            items["teaching/" + key] = canonical([t, fmt.binding(facts, key, t)])
    for key, view in learner["views"].items():
        items["view/" + key] = canonical([view, [fmt.token(facts[k]) for k in view["refs"]]])
    if meta.get("extensions"):
        items["extensions"] = canonical(meta["extensions"])
    for name, raw in files.items():
        if document(name):
            items[name] = canonical(dict(learning_path.parse(raw), revision=1)) if data.route(name) else raw
    return items, sources, sorted(set(meta.get("removed", [])))


def dict_without(row, *keys):
    return {k: v for k, v in row.items() if k not in keys}


def identity(name):
    return digest(name.encode())


def uid():
    return uuid.uuid4().hex


def hexid(value, size=64):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{%d}" % size, value)


def load_index(db):
    if db is None or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_state'").fetchone():
        return None
    row = db.execute("SELECT body,checksum FROM sync_state WHERE id=1").fetchone()
    check(row and digest(row[0]) == row[1], "Corrupt sync index")
    index = decode(row[0])
    check(index["version"] == INDEX_VERSION and hexid(index["node"], 32), "Unknown sync index")
    return index


def save_index(db, index):
    raw = canonical(index)
    db.execute("CREATE TABLE IF NOT EXISTS sync_state (id INTEGER PRIMARY KEY, body BLOB, checksum TEXT)")
    db.execute("INSERT OR REPLACE INTO sync_state VALUES (1,?,?)", (raw, digest(raw)))


def advance(clock, node):
    result = dict(clock)
    result[node] = result.get(node, 0) + 1
    return result


def mark_erased(changes):
    """Record explicit history erasure even before the first pairing."""
    def finalize(db):
        index = load_index(db) or dict(version=INDEX_VERSION, node=uid(), rows={})
        for name, raw in changes.items():
            key = identity(name)
            old = index["rows"].get(key, {})
            index["rows"][key] = dict(sha=digest(raw) if raw is not None else None,
                                      clock=advance(old.get("clock", {}), index["node"]),
                                      erased=sorted(old.get("erased", []) + [uid()]))
        save_index(db, index)
    return finalize


def read_state(root):
    # Must be called under the root lock. A preview on a new device writes nothing.
    files = storage.inventory(root)
    with storage.database(root) as db:
        saved = load_index(db)
    stamp = fmt.token([socket.gethostname(), str(root.resolve()), storage.hashes(files), saved])
    return files, saved, stamp


def bindings(items, name):
    """Expose only entry digests so preview can identify invalidated inferences."""
    if not name or not ENTRY.fullmatch(name):
        return {}
    value, _ = decode(items[name])
    if name.startswith("view/"):
        refs = [prefix + k for k in value["refs"] for prefix in ("fact/", "teaching/")]
    elif name.startswith("teaching/"):
        refs = ["fact/" + name.split("/")[1]]
        if "result" in value:
            refs.append("fact/" + value["result"])
    else:
        perf = value.get("performance", {})
        refs = ["fact/" + perf[k] for k in mastery.LINKS if k in perf]
    return {identity(r): digest(items[r]) if r in items else None for r in refs}


class Replica:
    def __init__(self, root):
        self.root = root
        with storage.lock(root):
            self.files, self.saved, stamp = read_state(root)
        self.items, sources, removed = split(self.files)
        node = self.saved["node"] if self.saved else uid()
        previous = self.saved["rows"] if self.saved else {}
        names = {identity(name): name for name in self.items}
        rows = {}
        for key in sorted(names.keys() | previous.keys()):
            name = names.get(key)
            sha = digest(self.items[name]) if name else None
            old = previous.get(key, {})
            clock = old.get("clock", {})
            if old.get("sha") != sha:
                clock = advance(clock, node)
            rows[key] = dict(name=name, sha=sha, clock=clock, erased=old.get("erased", []),
                             source=sources.get(name), refs=bindings(self.items, name))
        self.header = dict(version=PROTOCOL, node=node, rows=rows, removed=removed, stamp=stamp,
                           order=[n for n in self.items if n.startswith("fact/")])
        validate_header(self.header)

    def unchanged(self):
        check(read_state(self.root)[2] == self.header["stamp"],
              "Data changed during sync. Preview both devices again.")

    def reserve(self):
        # The remote may commit even if its acknowledgement never arrives. A later
        # offline edit must not reuse the counter sent for this particular content.
        observed = dict(version=INDEX_VERSION, node=self.header["node"],
                        rows={k: dict_without(r, "name", "source", "refs")
                              for k, r in self.header["rows"].items()})
        if observed == self.saved:
            return
        with storage.lock(self.root, write=True):
            self.unchanged()
            with storage.database(self.root, write=True) as db, db:
                db.execute("BEGIN")
                save_index(db, observed)
            live, saved, stamp = read_state(self.root)
            check(live == self.files and saved == observed, "Local data changed. Preview again.")
            self.header["stamp"] = stamp

    def prepare(self, plan, incoming):
        items = {}
        for key, row in plan["rows"].items():
            name = row["name"]
            if name:
                raw = incoming.get(name, self.items.get(name))
                check(raw is not None and digest(raw) == row["sha"], "Missing or altered sync data")
                items[name] = raw
        self.future = rebuild(self.files, self.items, items, plan)
        actual, sources, removed = split(self.future)
        self.removed = set(removed)
        rows = {}
        self.purged = set()
        for key, row in plan["rows"].items():
            name = row["name"]
            if name in sources:
                check(sources[name] == row["source"] and self.removed.isdisjoint(sources[name]),
                      "Unexpected or forgotten event")
            sha = digest(actual[name]) if name in actual else None
            clock = row["clock"]
            if sha != row["sha"]:
                check(name in plan["recheck"], "Unpreviewed change. Reconcile evidence first.")
                # A correction invalidated an old binding during reconstruction.
                clock = advance(clock, plan["writer"])
            rows[key] = dict(sha=sha, clock=clock, erased=row["erased"])
            old = self.header["rows"].get(key, {})
            if set(row["erased"]) - set(old.get("erased", ())):
                self.purged.add(key)
        self.index = dict(version=INDEX_VERSION, node=self.header["node"], rows=rows)
        order = [name for name in actual if name.startswith("fact/")]
        self.proof = fmt.token([storage.hashes(actual), order, removed, rows])
        with storage.lock(self.root):
            self.unchanged()
            for name in self.future.keys() - self.files.keys():
                check(storage.read(self.root, name) is None, "Unexpected destination file")

    def scrub(self, files):
        for name in list(files):
            if document(name) and identity(name) in self.purged:
                files.pop(name)
        # Even a pre-pairing snapshot with no profile needs the tombstones.
        if self.removed or CORE in files or META in files:
            facts = fmt.unpack(files)[0]["facts"] if self.purged else ()
            withdraw = [k for k in facts if identity("teaching/" + k) in self.purged]
            profile.sanitize(files, withdraw, self.removed)

    def commit(self):
        with storage.lock(self.root, write=True):
            self.unchanged()
            changes = {k: self.future.get(k) for k in self.files.keys() | self.future.keys()
                       if self.files.get(k) != self.future.get(k)}
            if not changes and self.saved == self.index:
                return
            scrub = self.purged or self.removed.difference(self.header["removed"])

            def verify():
                check(storage.inventory(self.root) == self.future, "Sync readback mismatch")

            storage.commit(self.root, changes, "before-sync", scrub=self.scrub if scrub else None,
                           validate=verify, finalize=lambda db: save_index(db, self.index))


def validate_header(header):
    check(header["version"] == PROTOCOL and hexid(header["node"], 32) and hexid(header["stamp"]),
          "Incompatible sync protocol. Update both peers to a version supporting protocol 2.")
    check(isinstance(header["removed"], list) and all(hexid(x) for x in header["removed"]),
          "Invalid removal markers")
    facts = set()
    for key, row in header["rows"].items():
        name = row["name"]
        check(hexid(key) and ((name is None and row["sha"] is None)
              or (isinstance(name, str) and identity(name) == key and hexid(row["sha"])
                  and (ENTRY.fullmatch(name) or name == "extensions" or document(name)))),
              "Invalid sync entry or path")
        if name and name.startswith("fact/"):
            check(isinstance(row["source"], list) and len(row["source"]) == 2
                  and all(hexid(v) for v in row["source"]), "Missing event marker")
            facts.add(name)
        else:
            check(row["source"] is None, "Invalid source")
        check(all(hexid(k) and (v is None or hexid(v)) for k, v in row["refs"].items()),
              "Invalid evidence bindings")
        check(row["clock"] and all(hexid(k, 32) and type(n) is int and n > 0
                                   for k, n in row["clock"].items()), "Invalid version vector")
        check(isinstance(row["erased"], list) and all(hexid(x, 32) for x in row["erased"]),
              "Invalid erasure markers")
    check(set(header["order"]) == facts and len(header["order"]) == len(facts), "Invalid fact order")


def compatible_paths(names):
    paths = {}
    for name in sorted(names):
        parts = name.split("/")
        for i in range(1, len(parts) + 1):
            path = "/".join(parts[:i])
            key = unicodedata.normalize("NFC", path.casefold())
            value = (path, i == len(parts))
            check(paths.setdefault(key, value) == value, f"Path collision: {path}")


def ahead(a, b):
    return a != b and all(a.get(k, 0) >= n for k, n in b.items())


def reconcile(left, right, choices):
    validate_header(left)
    validate_header(right)
    check(left["node"] != right["node"] and left["stamp"] != right["stamp"],
          "Identical device or cloned history. Do not copy backup databases between devices.")
    a, b = left["rows"], right["rows"]
    removed = set(left["removed"]) | set(right["removed"])
    names = {row["name"] for rows in (a, b) for row in rows.values() if row["name"]}
    compatible_paths(n for n in names if document(n))
    forgotten = {n.split("/")[1] for n in names if ENTRY.fullmatch(n)
                 and fmt.marker(n.split("/")[1]) in removed}
    for rows in (a, b):
        for r in rows.values():
            if r["source"] and not removed.isdisjoint(r["source"]):
                forgotten.add(r["name"].split("/")[1])
    result, conflicts, resolved = {}, [], {}
    for key in sorted(a.keys() | b.keys()):
        x, y = a.get(key), b.get(key)
        row = x or y
        name = row["name"] or (y and y["name"])
        clock = dict(row["clock"])
        erased = set(row["erased"])
        if x and y:
            clock.update({k: max(n, clock.get(k, 0)) for k, n in y["clock"].items()})
            erased.update(y["erased"])
        if name and ENTRY.fullmatch(name) and name.split("/")[1] in forgotten:
            row = dict(row, name=None, sha=None, source=None)
        elif x and y and x["sha"] != y["sha"]:
            ex, ey = set(x["erased"]), set(y["erased"])
            if ex > ey or (ex == ey and ahead(x["clock"], y["clock"])):
                row = x
            elif ey > ex or (ex == ey and ahead(y["clock"], x["clock"])):
                row = y
            elif name in choices:
                resolved[name] = choices[name]
                check(choices[name] in ("local", "remote"), "Invalid conflict choice")
                row = x if choices[name] == "local" else y
                clock = advance(clock, right["node"])
            else:
                conflicts.append(dict(name=name, local=x["sha"], remote=y["sha"]))
                continue
        result[key] = dict(row, clock=clock, erased=sorted(erased))
    check(resolved == choices, "Conflict changed or unknown choice. Preview again.")
    invalid = set()
    if not conflicts:
        while True:
            stale = {key for key, row in result.items() if row["name"] and key not in invalid
                     and any(ref in invalid or result.get(ref, {}).get("sha") != sha
                             for ref, sha in row["refs"].items())}
            if not stale:
                break
            invalid.update(stale)
        for key in invalid:
            row = result[key]
            if row["name"].startswith(("view/", "teaching/")):
                row.update(name=None, sha=None, clock=advance(row["clock"], right["node"]))
    order = list(dict.fromkeys(left["order"] + right["order"]))
    return dict(rows=result, conflicts=conflicts, removed=sorted(removed),
                order=order, writer=right["node"], recheck=sorted(
                    result[k]["name"] for k in invalid if result[k]["name"]))


def delta(header, plan):
    return {row["name"]: row["sha"] for key, row in plan["rows"].items()
            if row["name"] and header["rows"].get(key, {}).get("sha") != row["sha"]}


def preview(header, plan):
    deleted, erased = [], []
    for key, row in plan["rows"].items():
        old = header["rows"].get(key, {})
        if old.get("name") and not row["name"]:
            deleted.append(old["name"])
        if set(row["erased"]) - set(old.get("erased", [])):
            erased.append(old.get("name") or row["name"] or key)
    return dict(write=sorted(delta(header, plan)), delete=sorted(deleted),
                erase_history=sorted(erased),
                new_removal_markers=len(set(plan["removed"]) - set(header["removed"])))


def rebuild(files, original, items, plan):
    old, meta, _ = fmt.unpack(files)
    facts, views, links = {}, {}, {}
    for name in plan["order"]:
        if name in items:
            key = name.split("/")[1]
            facts[key], links[key] = decode(items[name])
    # Sort by date with a stable dependency order, including same-day transfers.
    ordered = {}
    pending = sorted(facts, key=lambda k: facts[k]["date"])
    pending.reverse()
    while pending:
        for i in range(len(pending) - 1, -1, -1):
            k = pending[i]
            perf = facts[k].get("performance", {})
            if all(perf.get(t) not in facts or perf[t] in ordered for t in mastery.LINKS):
                ordered[k] = facts[k]
                pending.pop(i)
                break
        else:
            raise ValueError("Cyclic performance links")
    facts = ordered
    for key, fact in facts.items():
        perf = fact.get("performance", {})
        stale = [t for t in mastery.LINKS if t in perf and
                 (perf[t] not in facts or links[key].get(t) != fmt.token(facts[perf[t]]))]
        if stale:
            fact["performance"] = dict_without(perf, *stale)
    for key in facts:
        name = "teaching/" + key
        if name in items:
            t, binding = decode(items[name])
            if binding == fmt.binding(facts, key, t):
                facts[key]["teaching"] = t
    for name, raw in items.items():
        if name.startswith("view/"):
            view, refs = decode(raw)
            if all(k in facts for k in view["refs"]) and refs == [fmt.token(facts[k]) for k in view["refs"]]:
                views[name.split("/")[1]] = view
    check(not facts.keys() & views.keys(), "Conflicting fact and view IDs")
    merged = dict(revision=old["revision"], facts=facts, views=views)
    profile.validate(merged)
    # Apply the normal uniqueness rule even for independently recorded events.
    profile.apply(merged, dict(revision=merged["revision"]))
    future = dict(files)
    extensions = decode(items.get("extensions", b"{}"))
    if (merged != old or list(facts) != list(old["facts"]) or extensions != meta.get("extensions", {})
            or plan["removed"] != meta.get("removed", [])):
        merged["revision"] += 1
        future.update(fmt.pack(merged, dict(extensions=extensions), plan["removed"]))
    for name in original.keys() | items.keys():
        if not document(name) or original.get(name) == items.get(name):
            continue
        if name not in items:
            del future[name]
        elif data.route(name):
            route = learning_path.parse(items[name])
            route["revision"] = data.revision(files.get(name)) + 1
            future[name] = encode(route)
        else:
            future[name] = items[name]
    return future
