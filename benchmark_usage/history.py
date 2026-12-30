"""Copy the sessions of benchmark runs into the normal session history.

usage: benchmark-import RUN...

RUN is a folder made by benchmark-run, or its name in ~/runs. Its sessions are
copied to where Claude Code, Codex, pi or OpenCode normally keeps them, so that
they are listed, can be resumed and count towards usage there. The run keeps its
own copy, which benchmark-usage and benchmark-run --resume read.

Import again after resuming a run to add what is new. Nothing in the normal
history is ever shortened or replaced by something different.
"""
import glob
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from . import opencode, stash
from .common import lines
from .stash import Problem
from .storage import storage


def find(name):
    for run in (stash.absolute(name), Path.home() / "runs" / name):
        if (run / "config").is_dir():
            return run
    raise Problem(f"no benchmark run in {name}")


def harness(config):
    if (config / "projects").is_dir():
        return "claude"
    if (config / "data/opencode/opencode.db").exists():
        return "opencode"
    for path in (config / "sessions").rglob("*.jsonl"):
        kind = next(lines(path), {}).get("type")
        if kind in ("session_meta", "session"):
            return dict(session_meta="codex", session="pi")[kind]
    raise Problem(f"no session in {config}")


def plan(source, target):
    """Files to copy. A session file only grows, so a longer one is newer."""
    result = []
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        goal = target / path.relative_to(source)
        if goal.exists():
            old, new = goal.read_bytes(), path.read_bytes()
            if old.startswith(new):
                continue
            if not new.startswith(old):
                raise Problem(f"not imported, as something different is there: {goal}")
        result.append((path, goal))
    return result


def copy_files(folders):
    # Look at everything first, so that a session is never left half imported.
    files = [pair for source, target in folders for pair in plan(source, target)]
    for path, goal in files:
        goal.parent.mkdir(parents=True, exist_ok=True)
        temp = goal.with_name(f".{goal.name}.importing")
        # Dates are kept, as they decide the order and when old sessions are deleted.
        shutil.copy2(path, temp)
        os.replace(temp, goal)
    return f"{len(files)} file(s) copied" if files else "already up to date"


def copy_opencode(run):
    """OpenCode has a database, so let it export and import the sessions itself."""
    folder = run / "work"

    def call(*args, env=None, out=subprocess.PIPE):
        try:
            done = subprocess.run(["opencode", "session", *args, "--standalone"], cwd=folder,
                                  env=env, stdout=out, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise Problem(f"opencode or {folder} not found")
        if done.returncode:
            raise Problem(f"opencode session {args[0]}: {done.stderr.decode().strip()}")
        return ((done.stdout or b"") + done.stderr).decode()

    copied = kept = 0
    with tempfile.TemporaryDirectory(prefix="benchmark-import-") as temp:
        # From a copy, as a newer OpenCode would convert the run's own database.
        data = Path(temp) / "data/opencode/opencode.db"
        data.parent.mkdir(parents=True)
        with closing(opencode.database(run / "config/data/opencode/opencode.db")) as db:
            with closing(sqlite3.connect(data)) as new:
                db.backup(new)
            found = [opencode.metadata(row) for row, _ in opencode.sessions(db)]
        env = {k: v for k, v in os.environ.items() if not k.startswith("OPENCODE_")}
        env.update({f"XDG_{k.upper()}_HOME": f"{temp}/{k}" for k in ("config", "data", "state")})
        done = set()
        while len(done) < len(found):
            # Parents first.
            ready = [s for s in found if s.id not in done
                     and (s.parent in done or s.parent not in {x.id for x in found})]
            if not ready:
                raise Problem("the sessions refer to each other in a circle")
            for s in ready:
                export = Path(temp) / "session.json"
                with export.open("wb") as f:
                    call("export", s.id, env=env, out=f)
                if "already exists" in call("import", str(export)):
                    print(f"  already there and left as it is: {s.id}\n  If the run was resumed since, "
                          f"use `opencode session delete {s.id}` and import it again.")
                    kept += 1
                else:
                    copied += 1
                done.add(s.id)
    return f"{copied} session(s) imported" + (f", {kept} already there" if kept else "")


def exposed(run, paths):
    """What benchmark-stash would leave for a later run to read, as lines for its list."""
    hidden = {Path(os.path.normpath(p)) for x in stash.patterns() for p in glob.glob(os.path.expanduser(x))}
    # Claude Code and pi name a folder after the path of the project.
    prefix = "".join(c if c.isalnum() else "-" for c in str(run.parent)) + "-"
    result = set()
    for path in paths:
        if path in hidden or any(p in hidden for p in path.parents):
            continue
        before, found, _ = path.name.partition(prefix)
        result.add(path.with_name(before + prefix + "*") if found else path)
    return sorted(result)


def copy_run(run):
    config = run / "config"
    name = harness(config)
    target = storage()[name].expanduser()
    if run.resolve() in target.resolve().parents:
        raise Problem(f"{target} is the run itself. Import from a normal shell")
    print(f"{run.name}: {name}")
    if name == "opencode":
        result = copy_opencode(run)
        paths = [target]
    else:
        source = config / ("projects" if name == "claude" else "sessions")
        folders = [(source, target)]
        if name == "claude":
            # Earlier versions of edited files, for rewinding.
            folders.append((config / "file-history", target.parent / "file-history"))
        result = copy_files(folders)
        paths = [new / p.name for old, new in folders if old.is_dir() for p in old.iterdir()
                 if (new / p.name).exists()]
    print(f"  {result}, in {target}")
    return exposed(run, paths)


def main():
    names = sys.argv[1:]
    if not names or any(n.startswith("-") for n in names):
        print(__doc__)
        return 0 if names in (["-h"], ["--help"]) else 2
    os.umask(0o077)
    failed, visible = 0, set()
    for name in names:
        try:
            visible.update(copy_run(find(name)))
        except (Problem, OSError, ValueError, sqlite3.Error) as e:
            print(f"benchmark-import: {name}: {e}", file=sys.stderr)
            failed = 1
        except KeyboardInterrupt:
            return 130
    if visible:
        print(f"WARNING: benchmark-stash would not hide these from later runs. Add to {stash.PATHS}:",
              *(f"  {p}" for p in sorted(visible)), sep="\n", file=sys.stderr)
    return failed


if __name__ == "__main__":
    sys.exit(main())
