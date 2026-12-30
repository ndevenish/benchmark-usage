import os
import json
from pathlib import Path
from . import claude, codex, opencode, pi
from .common import lines

JSONL = dict(claude=claude, codex=codex, pi=pi)


def storage(env=os.environ):
    """Where each harness normally keeps its sessions."""
    return dict(
        codex=Path(env.get("CODEX_HOME", "~/.codex")) / "sessions",
        claude=Path(env.get("CLAUDE_CONFIG_DIR", "~/.claude")) / "projects",
        opencode=Path(env.get("XDG_DATA_HOME", "~/.local/share"))
        / "opencode/opencode.db",
        pi=Path(
            env.get("PI_CODING_AGENT_SESSION_DIR")
            or Path(env.get("PI_CODING_AGENT_DIR", "~/.pi/agent")) / "sessions"
        ),
    )


def discover(a):
    env = os.environ
    ids = {
        h: env.get(h.upper() + "_SESSION_ID")
        for h in ("claude", "codex", "opencode", "pi")
    }
    ids["codex"] = env.get("CODEX_THREAD_ID") or ids["codex"]
    h = a.harness
    target = a.session
    f = a.session_file
    if not h and not (target or f or a.cwd or a.root):
        known = [k for k, v in ids.items() if v]
        if len(known) == 1:
            h = known[0]
    if not target and h and not (f or a.cwd or a.root):
        target = ids[h]
        if h == "pi" and target and env.get("PI_SESSION_FILE"):
            # Sessions can be stored anywhere, by a setting or an option.
            f = Path(env["PI_SESSION_FILE"])
    if a.root and not h:
        raise ValueError("specify harness with root")
    candidates = []
    for name, root in storage().items():
        if h and name != h:
            continue
        root = (f or a.root or root).expanduser()
        if not root.exists():
            continue
        if name == "opencode":
            if root.is_dir():
                root = root / "opencode.db"
            if root.suffix == ".jsonl":
                continue
            if root.suffix == ".json":
                obj = json.loads(root.read_bytes())
                s = opencode.metadata(obj["info"])
                candidates.append(
                    (name, s, lambda s: opencode.read_export(obj, s))
                )
            else:
                db = opencode.database(root)
                for row, read in opencode.sessions(db):
                    candidates.append(
                        (
                            name,
                            opencode.metadata(row),
                            lambda s, read=read: read(db, s),
                        )
                    )
        else:
            adapter = JSONL[name]
            paths = [root] if root.is_file() else root.rglob("*.jsonl")
            if f and root.suffix == ".jsonl" and name == "claude":
                paths = [root, *(root.parent / root.stem / "subagents").glob("*.jsonl")]
            for path in paths:
                if not h and f:
                    first = next(lines(path), {}).get("type")
                    kind = dict(session_meta="codex", session="pi").get(first, "claude")
                    if path.suffix != ".jsonl" or kind != name:
                        continue
                s = adapter.metadata(path)
                candidates.append(
                    (name, s, lambda s, p=path, ad=adapter: ad.read(p, s))
                )
    matches = [
        item
        for item in candidates
        for s in [item[1]]
        if (
            s.id == target
            if target
            else not s.parent
            or (f and name == "claude" and f.parent.name == "subagents")
        )
        and (not a.cwd or s.cwd and Path(s.cwd).resolve() == a.cwd.resolve())
    ]
    if len(matches) != 1:
        raise ValueError("ambiguous or missing session")
    name, root, reader = matches[0]
    reader(root)
    sessions = [root]
    for s in sessions:
        for n, child, read in candidates:
            if (
                n == name
                and child.parent == s.id
                and child.id not in [v.id for v in sessions]
            ):
                read(child)
                sessions.append(child)
    if name == "opencode" and root and "db" in locals():
        db.close()
    return name, sessions
