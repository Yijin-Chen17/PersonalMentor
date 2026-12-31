"""Helpers shared by synthetic scenarios. Keep all learner data in the disposable root."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/personal-mentor"
SCRIPTS = SKILL / "scripts"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


def command(root, script, *args, payload=None, reject=False, thread="eval"):
    env = dict(HOME=str(root.parent), PERSONAL_MENTOR_HOME=str(root), CODEX_THREAD_ID=thread,
               PATH=os.environ.get("PATH", os.defpath), PYTHONUTF8="1")
    p = subprocess.run([sys.executable, "-B", str(SCRIPTS / (script + ".py")), *map(str, args)],
                       input=json.dumps(payload) if payload is not None else "", env=env,
                       cwd=root.parent, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if reject:
        require(p.returncode != 0 and reject in p.stderr, f"{script} did not reject {args[:2]} as expected")
        return p.stderr
    require(p.returncode == 0, f"{script} {args[:2]}: {p.stderr[:300]}")
    return p.stdout.strip()


def call(*args, **kwargs):
    raw = command(*args, **kwargs)
    return raw if kwargs.get("reject") else json.loads(raw)
