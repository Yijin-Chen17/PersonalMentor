"""Helpers shared by synthetic scenarios. Keep all learner data in the disposable root."""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/personal-mentor"
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))

from portable import is_link, utf8_stdio


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def artifacts(folder):
    # Reject Windows junctions before enumerating anything outside the trial.
    for path in sorted(folder.iterdir()):
        require(not is_link(path), "Linked trial artifact")
        yield path
        if path.is_dir():
            yield from artifacts(path)


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


def trial_environment(root, thread):
    env = dict(HOME=str(root.parent), PERSONAL_MENTOR_HOME=str(root), CODEX_THREAD_ID=thread)
    if os.name == "nt":
        # Python 3.8+ uses USERPROFILE, not HOME, for Path.home() on Windows.
        env["USERPROFILE"] = env["HOME"]
    return env


def actor_environment(work, thread):
    env = trial_environment(work / "data", thread)
    if os.name == "nt":
        def literal(value):
            # PowerShell also recognizes typographic single quotes as delimiters.
            return "'" + re.sub("['‘’‚‛]", lambda m: m[0] * 2, value) + "'"
        assignments = "; ".join(f"$env:{k}={literal(v)}" for k, v in env.items())
        return f"以下 PowerShell 环境变量（回复文件使用 UTF-8）\n{assignments}\n"
    return " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + "。"


def command(root, script, *args, payload=None, reject=False, thread="eval"):
    env = trial_environment(root, thread)
    env.update(PATH=os.environ.get("PATH", os.defpath), PYTHONUTF8="1")
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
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
