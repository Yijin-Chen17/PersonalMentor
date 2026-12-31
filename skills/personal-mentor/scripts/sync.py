"""Preview or apply one two-way sync with a trusted SSH peer."""

import argparse
import difflib
from itertools import islice
import json
import os
from pathlib import PurePosixPath, PureWindowsPath
import re
import shlex
import subprocess
import sys
import threading

sys.dont_write_bytecode = True

import learner_profile as profile
import portable
import profile_format as fmt
import storage
import sync_model as model
from storage import check, digest


LIMIT = 64 * 1024 * 1024
TIMEOUT = 180


def send(out, value):
    raw = model.canonical(value)
    check(len(raw) <= LIMIT, "Sync manifest too large")
    out.write(raw + b"\n")
    out.flush()


def receive(stream):
    raw = stream.readline(LIMIT + 1)
    check(raw.endswith(b"\n"), "Missing or oversized SSH response. Check the peer and preview again.")
    value = storage.decode(raw)
    check(isinstance(value, dict), "Unexpected SSH response")
    return value


def send_items(out, items, requested):
    for name, sha in sorted(requested.items()):
        raw = items[name]
        check(len(raw) <= LIMIT and digest(raw) == sha, "Changed item is too large or unavailable")
        send(out, dict(name=name, size=len(raw)))
        out.write(raw)
    out.flush()


def receive_items(stream, requested):
    result = {}
    for name, sha in sorted(requested.items()):
        info = receive(stream)
        size = info["size"]
        check(info["name"] == name and type(size) is int and 0 <= size <= LIMIT,
              "Unexpected item or size")
        raw = stream.read(size)
        check(len(raw) == size and digest(raw) == sha, "Damaged or interrupted transfer")
        result[name] = raw
    return result


def peer_request(replica):
    stream, out = sys.stdin.buffer, sys.stdout.buffer
    send(out, replica.header)
    request = receive(stream)
    if request == {"action": "close"}:
        return
    left = request["left"]
    plan = model.reconcile(left, replica.header, request["choices"])
    if request["action"] == "diff":
        name = request["name"]
        check(any(c["name"] == name for c in plan["conflicts"]), "Not a current conflict")
        if name in replica.items:
            send_items(out, replica.items, {name: digest(replica.items[name])})
        return
    check(request["action"] == "apply" and not plan["conflicts"], "Unresolved sync conflict")
    send_items(out, replica.items, model.delta(left, plan))
    incoming = receive_items(stream, model.delta(replica.header, plan))
    return plan, incoming, receive(stream)


def serve(replica):
    # A stalled binary pipe can block even Python's normal shutdown. Cancel
    # and join the watchdog before making any changes to local data.
    timer = threading.Timer(TIMEOUT, os._exit, (124,))
    timer.start()
    try:
        request = peer_request(replica)
    finally:
        timer.cancel()
        timer.join()
    if request is None:
        return
    plan, incoming, confirmation = request
    replica.prepare(plan, incoming)
    check(confirmation == {"commit": replica.proof}, "Different merge results. Sync cancelled.")
    replica.commit()
    send(sys.stdout.buffer, dict(committed=replica.proof))


def posix_command(args):
    for path in (args.remote_home, args.remote_skill):
        check(path is None or (PurePosixPath(path).is_absolute() and path.isprintable()),
              "Use absolute POSIX paths on the SSH peer")
    script = (shlex.quote(str(PurePosixPath(args.remote_skill) / "scripts/sync.py")) if args.remote_skill
              else '"$HOME/.agents/skills/personal-mentor/scripts/sync.py"')
    prefix = ("env PERSONAL_MENTOR_HOME=" + shlex.quote(args.remote_home) + " "
              if args.remote_home else "")
    return prefix + "python3 -B " + script + " --serve"


def windows_directory(value):
    # cmd.exe expands %variables% (and sometimes !variables!) even in quotes.
    # Allow only simple drive paths. Never pass user-provided shell syntax.
    path = PureWindowsPath(value)
    check(re.fullmatch(r"[A-Za-z]:[\\/][\w .\\/-]*", value)
          and all(not part.endswith((" ", ".")) for part in path.parts[1:]),
          "Use absolute Windows drive paths with only letters, digits, spaces and ._-")
    return path


def windows_command(args):
    skill = (windows_directory(args.remote_skill) if args.remote_skill is not None else
             PureWindowsPath(r"%USERPROFILE%\.agents\skills\personal-mentor"))
    prefix = ""
    if args.remote_home is not None:
        prefix = f'set "PERSONAL_MENTOR_HOME={windows_directory(args.remote_home)}" && '
    script = skill / "scripts" / "sync.py"
    return prefix + f'py -3 -B "{script}" --serve'


def ssh_command(args):
    check(args.host and re.fullmatch(r"(?:[\w][\w.-]*@)?[a-zA-Z0-9_][a-zA-Z0-9_.-]*", args.host),
          "Specify a trusted SSH host alias or user@host")
    remote = windows_command(args) if args.remote_windows else posix_command(args)
    return ["ssh", "-T", "-x", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
            "-oUpdateHostKeys=no", "-oForwardAgent=no", "-oClearAllForwardings=yes",
            "-oControlPath=none", "-oConnectTimeout=15", "-oServerAliveInterval=15",
            "-oServerAliveCountMax=3", args.host, remote]


def diff(name, local, remote):
    if max(len(local), len(remote)) > 256 * 1024 or b"\0" in local + remote:
        return dict(diff=[], truncated=True, reason="Large or binary item. Review on both devices.")
    try:
        changes = difflib.unified_diff(local.decode().splitlines(True), remote.decode().splitlines(True),
                                       "local", "remote", lineterm="")
        lines = list(islice(changes, 121))
        return dict(diff=lines[:120], truncated=len(lines) > 120)
    except UnicodeDecodeError:
        return dict(diff=[], truncated=True, reason="Binary item. Review on both devices.")


def exchange(args, command, replica, peer):
    stream, out = peer.stdout, peer.stdin
    left, right = replica.header, receive(stream)
    choices = {storage.relative_name(name): side for side, name in args.choose}
    check(len(choices) == len(args.choose), "Choose one side per conflict")
    plan = model.reconcile(left, right, choices)
    report = dict(host=args.host, local=model.preview(left, plan), remote=model.preview(right, plan),
                  conflicts=plan["conflicts"], choices=choices, recheck=plan["recheck"])
    if args.diff:
        name = storage.relative_name(args.diff)
        check(any(c["name"] == name for c in plan["conflicts"]), "Not a current conflict")
        send(out, dict(action="diff", name=name, left=left, choices=choices))
        row = right["rows"][model.identity(name)]
        raw = receive_items(stream, {name: row["sha"]})[name] if row["sha"] else b""
        return dict(report, **diff(name, replica.items.get(name, b""), raw))
    if not plan["conflicts"]:
        report["token"] = fmt.token([command, left["stamp"], right["stamp"], report])
    if not args.apply:
        send(out, dict(action="close"))
        return report
    check(not plan["conflicts"], "Resolve every conflict and preview again")
    check(report["token"] == args.apply, "Sync preview expired. Preview both devices again.")
    send(out, dict(action="apply", left=left, choices=choices))
    incoming = receive_items(stream, model.delta(left, plan))
    replica.prepare(plan, incoming)
    send_items(out, replica.items, model.delta(right, plan))
    replica.reserve()
    send(out, dict(commit=replica.proof))
    try:
        check(receive(stream) == {"committed": replica.proof}, "Invalid sync receipt")
        replica.commit()
    except Exception as exc:
        raise ValueError(f"The peer may have committed. Preview both devices again. {exc}") from exc
    return dict(report, applied=True, verified=replica.proof)


def connect(args, command, replica):
    # Windows has no SIGALRM. Killing the SSH process also releases a blocked
    # pipe read/write, without interrupting a local SQLite transaction.
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as peer:
        expired = threading.Event()

        def disconnect():
            expired.set()
            peer.kill()

        timer = threading.Timer(TIMEOUT, disconnect)
        timer.start()
        try:
            result = exchange(args, command, replica, peer)
            peer.stdin.close()
            check(peer.wait(timeout=15) == 0, "SSH session failed. Preview again.")
            return result
        finally:
            timer.cancel()
            timer.join()
            if peer.poll() is None:
                peer.kill()
            if expired.is_set():
                raise TimeoutError("SSH sync timed out. The peer may have committed. Preview again.")


def main():
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("host", nargs="?", help="Existing trusted SSH alias or user@host")
    cli.add_argument("--remote-windows", action="store_true",
                     help="Windows SSH peer using cmd.exe and py -3 (default: POSIX shell and python3)")
    cli.add_argument("--remote-skill", metavar="PATH", help="Absolute remote Skill directory")
    cli.add_argument("--remote-home", metavar="PATH", help="Absolute remote learning data directory")
    cli.add_argument("--choose", nargs=2, metavar=("local|remote", "ITEM"), action="append", default=[])
    action = cli.add_mutually_exclusive_group()
    action.add_argument("--apply", metavar="PREVIEW_TOKEN")
    action.add_argument("--diff", metavar="CONFLICT")
    action.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)
    args = cli.parse_args()
    if args.serve:
        check(sys.argv[1:] == ["--serve"], "Invalid peer invocation")
        return serve(model.Replica(profile.data_root()))
    command = ssh_command(args)
    replica = model.Replica(profile.data_root())
    result = connect(args, command, replica)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    portable.utf8_stdio()
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError,
            storage.sqlite3.Error, subprocess.SubprocessError) as exc:
        sys.exit(f"sync: {exc}")
