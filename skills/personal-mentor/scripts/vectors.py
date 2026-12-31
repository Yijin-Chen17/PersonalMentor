"""Optional local word vectors. Only imported vocabulary enters the database."""

from contextlib import closing
from functools import lru_cache
import math
import os
import re
import sqlite3
import struct
import tempfile
import unicodedata

import portable
import storage
from storage import check


INDEX = "system/vocabulary.sqlite3"


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def terms(text):
    for word in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", normalize(text)):
        if len(word) > 1 and "\u3400" <= word[0] <= "\u9fff":
            yield from (word[i:i + 2] for i in range(len(word) - 1))
        else:
            yield word


def unit(values):
    length = math.sqrt(sum(x * x for x in values))
    check(math.isfinite(length), "Non-finite word vector")
    return tuple(x / length for x in values) if length else ()


def build(root, source):
    """Stream a fastText .vec file into a private, atomically replaced SQLite index."""
    check(source.is_file() and not portable.is_link(source), "Expected a local text vector file")
    dest = storage.runtime(root, INDEX)
    check(dest.resolve() != source.resolve(), "Choose a separate model file")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".vocab-")
    os.close(fd)
    try:
        with source.open(encoding="utf-8") as lines, closing(sqlite3.connect(tmp)) as db, db:
            total, size = map(int, lines.readline().split())
            check(0 < size <= 4096 and total > 0, "Invalid .vec header")
            db.execute("CREATE TABLE words(term TEXT PRIMARY KEY, vec BLOB) WITHOUT ROWID")
            db.execute("PRAGMA user_version=1")
            count = 0
            for line in lines:
                fields = line.split()
                check(len(fields) == size + 1, "Invalid .vec row")
                vector = unit(tuple(map(float, fields[1:])))
                if vector:
                    db.execute("INSERT OR IGNORE INTO words VALUES (?,?)",
                               (normalize(fields[0]), struct.pack(f"<{size}f", *vector)))
                count += 1
            imported = db.execute("SELECT count(*) FROM words").fetchone()[0]
            check(count == total and imported, "Incomplete or empty vocabulary")
        with storage.lock(root, write=True):
            os.replace(tmp, storage.runtime(root, INDEX))
            storage.sync_dir(dest.parent)
        return dict(words=imported, dimensions=size)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def similarities(root, query, documents):
    """Cosine between normalized means. Fall back for missing or damaged indexes."""
    try:
        path = storage.runtime(root, INDEX)
        if not path.exists():
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            check(db.execute("PRAGMA user_version").fetchone()[0] == 1, "Unknown vocabulary")

            @lru_cache(maxsize=4096)
            def lookup(term):
                row = db.execute("SELECT vec FROM words WHERE term=?", (term,)).fetchone()
                if row is None:
                    return ()
                check(0 < len(row[0]) <= 4096 * 4, "Invalid word vector")
                return struct.unpack(f"<{len(row[0]) // 4}f", row[0])

            def mean(text):
                values = []
                for word in dict.fromkeys(terms(text)):
                    v = lookup(word)
                    if v:
                        if not values:
                            values = [0.0] * len(v)
                        check(len(v) == len(values), "Inconsistent vocabulary")
                        for i, x in enumerate(v):
                            values[i] += x
                return unit(values)

            target = mean(query)
            if not target:
                return None
            scores = []
            for document in documents:
                v = mean(document)
                check(not v or len(target) == len(v), "Inconsistent vocabulary")
                scores.append(sum(a * b for a, b in zip(target, v)))
            return scores
    except (OSError, sqlite3.Error, struct.error, TypeError, ValueError, OverflowError):
        return None
