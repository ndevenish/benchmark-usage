"""Hide earlier benchmark runs from a new one, and bring them back.

usage: benchmark-stash check [--keep RUN]    list leftovers a new run could read
       benchmark-stash hide [--keep RUN]     move them into an encrypted disk image
       benchmark-stash restore [PATH...]     move them back, or only these
       benchmark-stash list                  show what the image holds

--keep leaves out one run, so that it can be resumed.

Paths come from ~/.config/benchmark-usage/stash-paths, one per line, with ~ and
wildcards allowed. The image is ~/benchmark-stash.sparseimage.

Nothing is removed until its copy in the image has been read back and compared.
Without the passphrase the hidden files cannot be recovered by anyone.
"""
import getpass
import glob
import hashlib
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

HOME = Path.home()
IMAGE = Path(os.environ.get("BENCHMARK_STASH_IMAGE", HOME / "benchmark-stash.sparseimage"))
PATHS = HOME / ".config/benchmark-usage/stash-paths"
DEFAULTS = """\
~/runs/*
~/.claude/projects/*
~/.claude/history.jsonl
~/.claude/file-history
~/.claude/paste-cache
~/.codex/sessions
~/.codex/archived_sessions
~/.codex/history.jsonl
~/.codex/session_index.jsonl
~/.codex/*.sqlite*
~/.codex/log
~/.pi/agent/sessions
~/.local/share/opencode/opencode.db*
~/.local/share/opencode/storage
~/.local/share/opencode/snapshot
~/.local/share/opencode/tool-output
~/.local/share/opencode/log
~/.local/state/opencode/prompt-history.jsonl
"""


class Problem(Exception):
    pass


def patterns():
    text = PATHS.read_text() if PATHS.exists() else DEFAULTS
    return [s for s in (x.strip() for x in text.splitlines()) if s and s[0] != "#"]


def leftovers(keep=None):
    """Existing, non-empty listed paths, without any nested inside another."""
    found = set()
    for pattern in patterns():
        full = os.path.expanduser(pattern)
        if not os.path.isabs(full):
            raise Problem(f"not an absolute path: {pattern}")
        for name in glob.glob(full):
            path = Path(os.path.normpath(name))
            guard(path)
            if path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
                continue
            found.add(path)
    found = sorted(p for p in found if not any(q in found for q in p.parents))
    if keep:
        keep = Path(os.path.realpath(keep))
        real = {p: Path(os.path.realpath(p)) for p in found}
        for path in found:
            if real[path] in keep.parents:
                raise Problem(f"cannot keep {keep}, as all of {path} is listed. List {path}/* instead")
        found = [p for p in found if keep != real[p] and keep not in real[p].parents]
    return found


def absolute(name):
    return Path(os.path.abspath(os.path.expanduser(name)))


def guard(path):
    """Only ever touch things strictly inside the home or temp folders."""
    if path.is_symlink():
        raise Problem(f"refusing a symbolic link: {path}")
    real = Path(os.path.realpath(path))
    inside = [Path(os.path.realpath(p)) for p in (HOME, "/private/tmp")]
    if not any(p in real.parents for p in inside):
        raise Problem(f"refusing a path outside home and /private/tmp: {path}")
    here = (PATHS, IMAGE, Path(__file__), Path.cwd())
    if any(real == q or real in q.parents for q in (Path(os.path.realpath(p)) for p in here)):
        raise Problem(f"refusing {path}: it holds this tool, its files or the current folder")


def snapshot(root):
    """Everything needed to tell that two copies are the same."""
    result = {}

    def visit(path, name):
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            result[name] = ("link", os.readlink(path))
        elif stat.S_ISDIR(info.st_mode):
            result[name] = ("dir", mode)
            for child in sorted(os.listdir(path)):
                visit(path / child, f"{name}/{child}")
        elif stat.S_ISREG(info.st_mode):
            digest = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    digest.update(block)
            result[name] = ("file", mode, info.st_size, digest.hexdigest())
        # Sockets and pipes hold no data and cannot be copied.

    visit(root, "")
    return result


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)

    def skip(folder, names):
        special = []
        for name in names:
            mode = os.lstat(os.path.join(folder, name)).st_mode
            if stat.S_ISSOCK(mode) or stat.S_ISFIFO(mode):
                special.append(name)
        return special

    if source.is_dir():
        shutil.copytree(source, target, symlinks=True, ignore=skip)
    else:
        shutil.copy2(source, target)


def remove(path):
    guard(path)
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def hdiutil(*args, secret=None):
    done = subprocess.run(["hdiutil", *map(str, args)], input=secret, capture_output=True)
    if done.returncode:
        raise Problem(f"hdiutil {args[0]}: {done.stderr.decode().strip()}")
    return done.stdout


def mounted():
    images = plistlib.loads(hdiutil("info", "-plist")).get("images", [])
    return any(os.path.realpath(i.get("image-path", "")) == os.path.realpath(IMAGE) for i in images)


@contextmanager
def attached(secret):
    point = Path(tempfile.mkdtemp(prefix="benchmark-stash-"))
    try:
        hdiutil("attach", IMAGE, "-stdinpass", "-nobrowse", "-owners", "on",
                "-mountpoint", point, secret=secret)
        try:
            yield point
        finally:
            for wait in (0, 1, 3, 5):
                time.sleep(wait)
                try:
                    hdiutil("detach", point)
                    break
                except Problem as e:
                    error = e
            else:
                raise Problem(f"the image is still open at {point}, eject it by hand: {error}")
    finally:
        if not os.path.ismount(point):
            point.rmdir()


def idle():
    """An agent that is still running would keep writing to its log."""
    for name in ("claude", "codex", "pi", "opencode"):
        found = subprocess.run(["pgrep", "-x", name], capture_output=True, text=True).stdout.split()
        if found:
            how = "Quit it and run `opencode service stop`" if name == "opencode" else "Quit it"
            raise Problem(f"{name} is running (process {', '.join(found)}). {how} first.")


def batches(root):
    return sorted(p.parent for p in root.glob("*/index.json"))


def index(batch):
    return json.loads((batch / "index.json").read_text())


def save(batch, items):
    temp = batch / "index.tmp"
    temp.write_text(json.dumps(items, indent=1))
    os.replace(temp, batch / "index.json")


def size(path):
    files = [path] if path.is_file() else (p for p in path.rglob("*") if p.is_file() and not p.is_symlink())
    return f"{sum(p.stat().st_size for p in files) / 1e6:,.1f} MB"


def check(keep=None):
    items = leftovers(keep)
    for path in items:
        print(f"readable: {path}")
    if mounted():
        print(f"readable: {IMAGE} is open")
    elif not items:
        print("No leftovers from earlier runs.")
        return 0
    if not PATHS.exists():
        print(f"(using the built-in list, as there is no {PATHS})")
    return 1


def hide(keep=None):
    idle()
    items = leftovers(keep)
    if not items:
        print("Nothing to hide.")
        return 0
    for path in items:
        print(f"{size(path):>12}  {path}")
    if mounted():
        raise Problem(f"{IMAGE} is already open. Eject it first.")
    if IMAGE.exists():
        secret = getpass.getpass("Passphrase: ").encode()
    else:
        print("\nChoose a passphrase. If it is lost, so is everything hidden with it.")
        secret = getpass.getpass("New passphrase: ").encode()
        if len(secret) < 8:
            raise Problem("use at least 8 characters")
        if getpass.getpass("Again: ").encode() != secret:
            raise Problem("the passphrases differ")
        hdiutil("create", "-size", "100g", "-type", "SPARSE", "-fs", "APFS", "-encryption",
                "AES-256", "-stdinpass", "-volname", "benchmark-stash", IMAGE, secret=secret)
        IMAGE.chmod(0o600)

    name = time.strftime("%Y-%m-%dT%H%M%S")
    with attached(secret) as root:
        batch = root / name
        batch.mkdir()
        for n, path in enumerate(items):
            copy(path, batch / str(n))
        save(batch, [dict(path=str(p), copy=str(n), restored=False) for n, p in enumerate(items)])
    # Open it afresh, so that what is compared was really written to the image.
    with attached(secret) as root:
        batch = root / name
        same = [p for n, p in enumerate(items) if snapshot(p) == snapshot(batch / str(n))]
        if same != items:
            shutil.rmtree(batch)
            changed = "\n  ".join(str(p) for p in items if p not in same)
            raise Problem(f"these changed or did not copy, so nothing was removed:\n  {changed}")
        # Copies that are back in place are no longer needed.
        for old in batches(root):
            if all(i["restored"] for i in index(old)):
                shutil.rmtree(old)
    idle()
    for path in items:
        remove(path)
    print(f"Hidden and checked: {len(items)} item(s) in {IMAGE}")
    return 0


def restore(*wanted):
    idle()
    if not IMAGE.exists():
        raise Problem(f"there is no {IMAGE}")
    if mounted():
        raise Problem(f"{IMAGE} is already open. Eject it first.")
    secret = getpass.getpass("Passphrase: ").encode()
    kept = back = 0
    missing = set(wanted)
    with attached(secret) as root:
        for batch in batches(root):
            items = index(batch)
            for item in items:
                path, source = Path(item["path"]), batch / item["copy"]
                if item["restored"] or wanted and path not in wanted:
                    continue
                missing.discard(path)
                if path.is_dir() and not path.is_symlink() and not any(path.iterdir()):
                    path.rmdir()
                if os.path.lexists(path):
                    print(f"kept in the image, as something new is there: {path}")
                    kept += 1
                    continue
                temp = path.with_name(f".{path.name}.restoring")
                if os.path.lexists(temp):
                    raise Problem(f"left over from an interrupted restore, delete it first: {temp}")
                copy(source, temp)
                if snapshot(temp) != snapshot(source):
                    raise Problem(f"the copy does not match, still in the image: {path}")
                os.rename(temp, path)
                item["restored"] = True
                save(batch, items)
                back += 1
    print(f"Restored {back} item(s)" + (f", {kept} still in the image" if kept else ""))
    for path in sorted(missing):
        print(f"not hidden in the image: {path}")
    return 1 if kept or missing else 0


def show():
    if not IMAGE.exists():
        print("No image yet.")
        return 0
    secret = getpass.getpass("Passphrase: ").encode()
    with attached(secret) as root:
        for batch in batches(root):
            print(batch.name)
            for item in index(batch):
                print(f"  {'restored' if item['restored'] else 'hidden  '}  {item['path']}")
    return 0


def main():
    commands = dict(check=check, hide=hide, restore=restore, list=show)
    name, args = (sys.argv[1:] or [""])[0], sys.argv[2:]
    if name in ("check", "hide") and len(args) == 2 and args[0] == "--keep":
        args = args[1:]
    elif args and name != "restore" or any(a.startswith("-") for a in args):
        name = ""
    if name not in commands:
        print(__doc__)
        return 0 if sys.argv[1:] in (["-h"], ["--help"]) else 2
    try:
        return commands[name](*map(absolute, args))
    except (Problem, OSError, shutil.Error) as e:
        print(f"benchmark-stash: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
