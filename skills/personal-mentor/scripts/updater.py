"""Check Personal Mentor releases and install an explicitly confirmed stable tag."""

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.dont_write_bytecode = True

import portable
import storage


REPO = "Yijin-Chen17/PersonalMentor"
NAME = "personal-mentor"
SKILL = Path(__file__).resolve().parents[1]
INTERVAL = 24 * 60 * 60
ERRORS = (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError)
TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def version(tag):
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ValueError("需要稳定版本号，例如 v1.1.0")
    return tuple(map(int, tag[1:].split(".")))


def installed():
    tag = "v" + (SKILL / "VERSION").read_text(encoding="utf-8").strip()
    version(tag)
    return tag


def installation():
    target = Path.home() / ".agents" / "skills" / NAME
    if target.resolve() != SKILL:
        return "other"
    return "checkout" if portable.is_link(target) else "copy"


def github(path, timeout=5):
    request = Request(f"https://api.github.com/repos/{REPO}/{path}",
                      headers={"Accept": "application/vnd.github+json",
                               "User-Agent": NAME})
    context = ssl.create_default_context()
    # A python.org macOS installation may have no CA bundle of its own.
    if (sys.platform == "darwin" and not context.cert_store_stats()["x509_ca"]
            and not os.getenv("SSL_CERT_FILE") and not os.getenv("SSL_CERT_DIR")):
        context.load_verify_locations("/etc/ssl/cert.pem")
    with urlopen(request, timeout=timeout, context=context) as response:
        raw = response.read(1024 * 1024)
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("GitHub 返回格式异常")
    return result


def latest(automatic=False):
    try:
        release = github("releases/latest", timeout=2 if automatic else 8)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError("未找到公开稳定版，请检查仓库可见性或稍后再试") from exc
        raise
    tag = release.get("tag_name")
    version(tag)
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("未找到稳定版")
    notes = release.get("body") or ""
    if not isinstance(notes, str):
        raise ValueError("更新日志格式异常")
    return {"latest_version": tag, "notes": notes.strip()[:2000],
            "url": f"https://github.com/{REPO}/releases/tag/{tag}"}


def check(path, state, current, automatic):
    now = int(time.time())
    if automatic and "last_checked" in state and 0 <= now - state["last_checked"] < INTERVAL:
        return None
    # Count failed requests too, so offline sessions don't retry on every activation.
    state["last_checked"] = now
    try:
        release = latest(automatic)
    except ERRORS:
        storage.atomic_write(path, storage.encode(state))
        raise
    tag = release["latest_version"]
    state["latest_version"] = tag
    storage.atomic_write(path, storage.encode(state))
    newer = version(tag) > version(current)
    ignored = state.get("ignored_version") == tag
    if automatic and (not newer or ignored):
        return None
    return dict(release, current_version=current, available=newer, ignored=ignored,
                installation=installation())


def release_files(tag):
    """Compare against the published tree, not an editable local version string."""
    tree = github(f"git/trees/{tag}?recursive=1")
    prefix = f"skills/{NAME}/"
    if tree.get("truncated") is not False or not isinstance(tree.get("tree"), list):
        raise ValueError("无法取得完整的发行文件清单")
    files = {}
    for entry in tree["tree"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            raise ValueError("发行文件清单异常")
        key = entry["path"]
        if not key.startswith(prefix) or entry.get("type") == "tree":
            continue
        if entry.get("type") != "blob" or entry.get("mode") not in ("100644", "100755") or not entry.get("sha"):
            raise ValueError("发行包包含不支持的文件")
        files[key[len(prefix):]] = entry["sha"]
    if not {"VERSION", "SKILL.md", "scripts/updater.py"} <= files.keys():
        raise ValueError("发行包不完整")
    return files


def blob_id(data):
    # GitHub's tree API identifies blobs by the Git object header and contents.
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def local_files(expected=None):
    files = {}
    for path in SKILL.rglob("*"):
        if portable.is_link(path):
            raise ValueError(f"安装目录内有链接，请先检查 {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"安装目录内有特殊文件 {path}")
        if path.name == ".DS_Store" or (path.parent.name == "__pycache__" and path.suffix == ".pyc"):
            continue
        data = path.read_bytes()
        name = path.relative_to(SKILL).as_posix()
        files[name] = blob_id(data)
        # Git for Windows may have converted all newlines in older releases.
        if (sys.platform == "win32" and expected and files[name] != expected.get(name)
                and (name == "VERSION" or path.suffix in (".md", ".py", ".yaml"))
                and b"\r\n" in data and b"\0" not in data):
            lf = data.replace(b"\r\n", b"\n")
            if lf.replace(b"\n", b"\r\n") == data and blob_id(lf) == expected.get(name):
                files[name] = expected[name]
    return files


def run_cli(command, folder):
    # npx spawns the installer. A timeout must stop both before restoring files.
    group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
             if sys.platform == "win32" else {"start_new_session": True})
    with subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, **group) as proc:
        try:
            if proc.wait(timeout=120):
                raise subprocess.CalledProcessError(proc.returncode, command)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            if proc.poll() is None:
                if sys.platform == "win32":
                    try:
                        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       check=True, timeout=10)
                    except (OSError, subprocess.SubprocessError):
                        proc.kill()
                else:
                    os.killpg(proc.pid, signal.SIGKILL)
            raise


def install_copy(current, tag):
    if sys.platform == "win32":
        npx = shutil.which("npx.cmd") or shutil.which("npx.exe")
    else:
        npx = shutil.which("npx")
    if not npx:
        raise ValueError("升级需要 npx，请先安装 Node.js 22.20+")
    original = release_files(current)
    expected = release_files(tag)
    if original != local_files(original):
        raise ValueError("本地文件与已发布版本不同，请先备份并处理个人修改")
    # Keep a recovery copy outside the skills search path. Run npx outside any project.
    folder = Path(tempfile.mkdtemp(prefix=".mentor-update-", dir=SKILL.parent.parent))
    backup = folder / "previous"
    keep_backup = False
    try:
        shutil.copytree(SKILL, backup, symlinks=True)
        command = [npx, "--yes", "skills@1.13.1", "add", f"{REPO}@{tag}",
                   "--global", "--agent", "codex", "--skill", NAME, "--yes"]
        try:
            run_cli(command, folder)
            if portable.is_link(SKILL) or installed() != tag or local_files(expected) != expected:
                raise ValueError("新版文件校验失败")
        except (Exception, KeyboardInterrupt):
            try:
                if SKILL.exists() or portable.is_link(SKILL):
                    SKILL.rename(folder / "incomplete")
                backup.rename(SKILL)
            except OSError as exc:
                keep_backup = True
                raise OSError(f"恢复失败，原版保留在 {backup}") from exc
            raise
    finally:
        if not keep_backup:
            shutil.rmtree(folder, ignore_errors=True)


def install_checkout(tag):
    repo = SKILL.parents[1]
    if any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")):
        raise ValueError("请在没有 Git 路径覆盖的终端中升级")

    def git(*args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=60,
                                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        return result.stdout.strip()

    origins = {f"https://github.com/{REPO}", f"git@github.com:{REPO}"}
    if (SKILL != repo / "skills" / NAME or not (repo / ".git").exists()
            or git("remote", "get-url", "origin") not in origins | {s + ".git" for s in origins}
            or git("branch", "--show-current") != "main"):
        raise ValueError("链接升级仅支持指向官方仓库 main 分支的标准安装")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("仓库有本地修改，请先自行处理再升级")
    ref = f"refs/tags/{tag}"
    git("fetch", "--no-tags", "origin", f"{ref}:{ref}")
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}")
    if git("show", f"{commit}:skills/{NAME}/VERSION") != tag[1:]:
        raise ValueError("发布标签与 VERSION 不一致")
    try:
        git("merge-base", "--is-ancestor", "HEAD", commit)
    except subprocess.CalledProcessError as exc:
        raise ValueError("当前分支无法快进到发布标签，已保留本地提交") from exc
    git("merge", "--ff-only", "--no-overwrite-ignore", commit)
    if installed() != tag:
        raise ValueError("未切换到目标版本，请检查当前分支")


def update(current, tag):
    if version(tag) <= version(current):
        raise ValueError("只能升级到更高的稳定版")
    mode = installation()
    if mode == "other":
        raise ValueError("只支持升级当前用户的个人安装，请检查实际安装路径")
    if latest()["latest_version"] != tag:
        raise ValueError("最新稳定版已变化，请重新检查并确认目标版本")
    if mode == "checkout":
        install_checkout(tag)
    else:
        install_copy(current, tag)
    return {"previous_version": current, "current_version": tag, "updated": True}


def run(args):
    if args.command == "version":
        return {"current_version": installed()}
    root = Path(os.environ.get("PERSONAL_MENTOR_HOME", Path.home() / ".personal-mentor"))
    if not root.is_absolute():
        raise ValueError("PERSONAL_MENTOR_HOME 必须是绝对路径")
    directory = root / "system"
    path = directory / "update-state.json"
    if (portable.is_link(directory) or portable.is_link(path) or SKILL in path.resolve().parents
            or any((p / "SKILL.md").exists() for p in path.resolve().parents)):
        raise ValueError("请使用 Skill 之外的独立更新状态目录")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with portable.directory_lock(directory, blocking=False):
        current = installed()
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if not isinstance(state, dict) or type(state.get("last_checked", 0)) is not int:
            raise ValueError(f"更新状态格式异常，请检查 {path}")
        if args.command == "check":
            return check(path, state, current, args.auto)
        if args.command == "ignore":
            if version(args.tag) <= version(current):
                raise ValueError("仅能跳过更高版本")
            if state.get("latest_version") != args.tag:
                raise ValueError("请先检查更新并选择已提示的版本")
            state["ignored_version"] = args.tag
            storage.atomic_write(path, storage.encode(state))
            return {"ignored_version": args.tag}
        return update(current, args.confirm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version")
    commands.add_parser("check").add_argument("--auto", action="store_true")
    commands.add_parser("ignore").add_argument("tag")
    commands.add_parser("update").add_argument("--confirm", required=True, metavar="vX.Y.Z")
    args = parser.parse_args()
    try:
        output = run(args)
    except ERRORS as exc:
        if getattr(args, "auto", False):
            return
        sys.exit(f"personal-mentor: {exc}")
    if output:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    portable.utf8_stdio()
    main()
