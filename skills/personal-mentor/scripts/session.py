"""Keep a small, local state machine per Codex thread. Never read transcripts."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sys

sys.dont_write_bytecode = True

import learner_profile as profile
import portable
import storage
from storage import check


MODES = {
    "guided": "先引导，一次一个问题。",
    "socratic": "严格提问，不给答案或代码。",
    "direct": "按要求直接交付。",
    "lecture": "先讲解，再安排练习。",
}
# Never promote free-form task text to developer context.
STAGES = {
    "start": "先接已有目标，不重复开场。",
    "diagnose": "沿用已有尝试，只定位当前卡点。",
    "assessment": "摸底中，不提示、不纠错、不授课，作答不进长期档案。",
    "await-plan": "等用户确认当前计划再开课，恢复不算确认，计划缺失先核对。",
    "explain": "从上次停下处继续讲，不重开课程。",
    "practice": "按上轮帮助程度带练，一次推进一步。",
    "await-answer": "先看本轮作答，未答不揭晓，不重复出题。",
    "verify": "核对本人实际表现，不把讲解或代做当掌握。",
    "review": "继续当前复习项，不另开练习。",
    "project": "沿用项目任务，区分本人判断和委托部分。",
}
STATES = ("active", "paused", "exited")
MAX_EVENT_BYTES = 8 * 1024 * 1024


def key(value):
    return storage.digest(value.encode())


def state_name(thread):
    check(thread and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", thread),
          "No reliable Codex thread ID. Keep this state in the current conversation only.")
    return f"system/sessions/{key(thread)}.json"


def read(path):
    if not path.exists():
        return dict(status="inactive")
    state = storage.decode(path.read_bytes())
    check(isinstance(state, dict) and state.get("status") in STATES
          and type(state.get("version")) is int and state["version"] == 1
          and isinstance(state.get("mode"), str) and state["mode"] in MODES
          and isinstance(state.get("stage"), str) and state["stage"] in STAGES
          and state.get("network", "default") in ("default", "offline")
          and ("unit" not in state or (type(state["unit"]) is int and 1 <= state["unit"] <= 9999))
          and set(state) <= {"version", "status", "mode", "stage", "topic", "checkpoint", "network", "unit"}
          and all(re.fullmatch("[0-9a-f]{64}", state[k]) for k in ("topic", "checkpoint") if k in state),
          "Invalid session state")
    return state


def locate(root, state):
    """Resolve only surviving references. Neither goals nor checkpoint bodies are copied."""
    result = {k: v for k, v in state.items() if k not in ("topic", "checkpoint")}
    if state["status"] != "active" or "topic" not in state:
        return result
    topics = root / "topics"
    if not portable.is_link(topics) and topics.is_dir():
        for folder in topics.iterdir():
            if key(folder.name) != state["topic"] or portable.is_link(folder) or not folder.is_dir():
                continue
            if not storage.managed(f"topics/{folder.name}/NOTES.md"):
                break
            result["topic"] = folder.name
            directory = folder / "checkpoints"
            if "checkpoint" in state and not portable.is_link(directory) and directory.is_dir():
                for file in directory.glob("*.md"):
                    if (key(file.stem) == state["checkpoint"] and not portable.is_link(file)
                            and file.is_file() and storage.managed(file.relative_to(root).as_posix())):
                        result["checkpoint"] = file.stem
                        break
            break
    if any(k in state and k not in result for k in ("topic", "checkpoint")):
        result["missing_reference"] = True
    return result


def change(state, args):
    cmd = args.command
    status = state["status"]
    if cmd in ("activate", "exit"):
        check(cmd != "activate" or status != "paused", "Use resume to continue a paused session")
        if cmd == "activate" and status == "active":
            return state
        # Reset the task and teaching mode without silently lifting an offline constraint.
        return dict(version=1, status="active" if cmd == "activate" else "exited",
                    mode="guided", stage="start", network=state.get("network", "default"))
    if cmd == "resume":
        check(status == "paused", "Only a paused session can resume")
        return dict(state, status="active")
    check(status == "active", "Explicit activation or resume required")
    if cmd == "pause":
        return dict(state, status="paused")
    state = dict(state)
    if args.mode:
        state["mode"] = args.mode
    if args.network:
        state["network"] = args.network
    if args.reset_task:
        check(args.topic is None and args.checkpoint is None and args.stage is None and args.unit is None,
              "Choose either a new task or reset")
    if args.reset_task or (args.topic is not None and key(args.topic) != state.get("topic")):
        for field in ("topic", "checkpoint", "unit"):
            state.pop(field, None)
        state["stage"] = "start"
    if args.topic is not None:
        check("/" not in args.topic and storage.managed(f"topics/{args.topic}/NOTES.md"), "Invalid topic")
        state["topic"] = key(args.topic)
    if args.checkpoint is not None:
        check("topic" in state and "/" not in args.checkpoint and args.checkpoint
              and storage.managed(f"topics/x/checkpoints/{args.checkpoint}.md"), "Invalid checkpoint")
        state["checkpoint"] = key(args.checkpoint)
    if args.stage:
        state["stage"] = args.stage
    if args.unit is not None:
        check(0 <= args.unit <= 9999, "Unit must be 1..9999, or 0 to clear")
        if args.unit:
            state["unit"] = args.unit
        else:
            state.pop("unit", None)
    return state


def skill_entry():
    # Only known aliases may enter the reminder, including linked installations.
    here = Path(__file__).resolve().parents[1]
    for folder in (".agents", ".codex"):
        relative = f"{folder}/skills/personal-mentor"
        if (Path.home() / relative).resolve() == here:
            return f"~/{relative}/SKILL.md"
    return "personal-mentor/SKILL.md"


def active_hint(state, event_name):
    stage = state["stage"]
    unit = f"，单元 {state['unit']}" if "unit" in state else ""
    entry = skill_entry()
    if event_name == "UserPromptSubmit":
        instruction = f"遵循 {entry}，规则缺失时重读，断点不清时获准再查 session.py show。"
    else:
        instruction = f"重读 {entry}，获准后用 session.py show 核对任务和断点，勿重复激活。"
    # A pending plan or an unanswered task temporarily takes precedence over
    # ordinary teaching, even when the persistent mode is direct or lecture.
    mode = "" if stage in ("assessment", "await-plan", "await-answer") else MODES[state["mode"]]
    return (f"本线程已显式启用 $personal-mentor，本轮沿用 {state['mode']} / {stage}{unit}。"
            "当前要求（含暂停、退出、直接回答）及隐私限制优先。"
            + instruction + mode + STAGES[stage] + "获准时随进度更新阶段。不新增读写或联网权限。")


def hook(root, event):
    name = event.get("hook_event_name")
    if event.get("agent_id") or event.get("agent_type"):
        return {}
    if name == "SessionStart":
        if event.get("source") not in ("resume", "compact"):
            return {}
    elif name != "UserPromptSubmit":
        return {}
    # Standalone hooks may only have session_id. If both identifiers are present,
    # never attach context from a different thread.
    thread = event["session_id"]
    if os.environ.get("CODEX_THREAD_ID", thread) != thread:
        return {}
    state = read(storage.runtime(root, state_name(thread)))
    if state["status"] == "active":
        hint = active_hint(state, name)
    elif name == "UserPromptSubmit":
        return {}
    elif state["status"] == "paused":
        hint = "本对话的 personal-mentor 已暂停。除非用户要求恢复，否则不教学、不访问学习资料、不记录。"
    elif state["status"] == "exited":
        hint = "本对话已退出 personal-mentor。除非用户显式重新调用，否则保持退出。"
    else:
        return {}
    if state.get("network") == "offline":
        hint += "用户此前要求离线，未解除时不要联网。"
    return dict(hookSpecificOutput=dict(hookEventName=name, additionalContext=hint))


def windows_hook(executable, script, home):
    # Codex can run a Windows hook through cmd or PowerShell. Keep both outer
    # shells from expanding paths before the inner PowerShell reads its literals.
    def literal(path):
        check(path.isprintable() and '"' not in path, "Invalid Windows hook path")
        escaped = re.sub(r'[%!$`‘’‚‛“”„‟]', lambda m: f"' + [char]{ord(m[0])} + '", path.replace("'", "''"))
        return f"('{escaped}')"

    prefix = (f"[Environment]::SetEnvironmentVariable('PERSONAL_MENTOR_HOME', {literal(home)}); "
              if home else "")
    return ('powershell.exe -NoProfile -NonInteractive -Command "'
            + prefix + f'& {literal(executable)} -E -S -B {literal(script)} hook"')


def hook_command():
    script = str(Path(__file__).resolve())
    home = str(profile.data_root()) if "PERSONAL_MENTOR_HOME" in os.environ else None
    if os.name == "nt":
        return windows_hook(sys.executable, script, home)
    prefix = ["env", "PERSONAL_MENTOR_HOME=" + home] if home else []
    return shlex.join(prefix + [sys.executable, "-E", "-S", "-B", script, "hook"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    for cmd in ("activate", "pause", "resume", "exit", "show", "hook", "config"):
        sub.add_parser(cmd)
    update = sub.add_parser("update")
    update.add_argument("--mode", choices=MODES)
    update.add_argument("--stage", choices=STAGES)
    update.add_argument("--unit", type=int, help="Current lesson or chapter (1..9999, 0 clears it)")
    update.add_argument("--network", choices=("default", "offline"))
    update.add_argument("--topic")
    update.add_argument("--checkpoint")
    update.add_argument("--reset-task", action="store_true")
    args = cli.parse_args()
    if args.command == "config":
        handler = dict(type="command", command=hook_command(), timeout=5)
        return dict(hooks=dict(SessionStart=[dict(matcher="^(resume|compact)$", hooks=[handler])],
                               UserPromptSubmit=[dict(hooks=[handler])]))
    if args.command == "hook":
        try:
            raw = sys.stdin.buffer.read(MAX_EVENT_BYTES + 1)
            if len(raw) > MAX_EVENT_BYTES:
                return {}
            return hook(profile.data_root(), storage.decode(raw))
        except (ValueError, AttributeError, KeyError, TypeError, OSError, RuntimeError):
            return {}
    root = profile.data_root()
    name = state_name(os.environ.get("CODEX_THREAD_ID"))
    # Reuse the root mutex only. Local thread state is outside the backup
    # transaction, and damaged history must never block pausing or exiting.
    with storage.lock(root, write=args.command != "show", recovery=True):
        path = storage.runtime(root, name)
        state = read(path)
        if args.command == "show":
            return locate(root, state)
        new = change(state, args)
        if state != new:
            storage.atomic_write(path, storage.encode(new))
        return dict(status=new["status"], mode=new["mode"], stage=new["stage"],
                    network=new.get("network", "default"))


if __name__ == "__main__":
    portable.utf8_stdio()
    try:
        # A PowerShell intermediary may transcode native stdout using the OEM code page.
        print(json.dumps(main(), ensure_ascii=os.name == "nt" and sys.argv[1:] == ["hook"]))
    except (OSError, ValueError, KeyError, TypeError, RecursionError, storage.sqlite3.Error) as exc:
        sys.exit(f"session: {exc}")
