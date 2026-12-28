import sqlite3
import json
from .common import Session, add, stops, timestamp

TOKENS = "input output reasoning cache_read cache_write".split()


def database(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    db.row_factory = sqlite3.Row
    return db


def metadata(info):
    fork = info.get("fork_session_id") or (info.get("fork") or {}).get("sessionID")
    return Session(
        info["id"],
        info.get("directory") or (info.get("location") or {}).get("directory"),
        info.get("version"),
        info.get("parent_id") or info.get("parentID"),
        fork=fork,
    )


def sessions(db):
    """Session rows with their reader. Version 2 copies older sessions to its own
    tables when it first starts, and only continues them there."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
    seen = set()
    for table, reader in (("session_v2", read_db2), ("session", read_db)):
        if table not in tables:
            continue
        for row in db.execute(f"SELECT * FROM {table}"):
            if row["id"] not in seen:
                seen.add(row["id"])
                yield dict(row), reader


def read_export(obj, s):
    info, messages = obj["info"], obj["messages"]
    if any("info" in m for m in messages):
        read(messages, s)
    else:
        read2(messages, s, flat(info.get("tokens")))


def read_db2(db, s):
    def messages():
        for row in db.execute(
            "SELECT id,type,data FROM session_message WHERE session_id=? ORDER BY seq",
            (s.id,),
        ):
            m = json.loads(row["data"])
            m.update(id=row["id"], type=row["type"])
            # Copied sessions keep the content in the message.
            m["content"] = (m.get("content") or []) + [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT data FROM session_part WHERE message_id=? ORDER BY ordinal",
                    (row["id"],),
                )
            ]
            yield m

    row = db.execute("SELECT * FROM session_v2 WHERE id=?", (s.id,)).fetchone()
    read2(messages(), s, [row["tokens_" + k] for k in TOKENS])


def flat(u):
    """Input, output, reasoning, cache read and cache write, which do not overlap."""
    u = u or {}
    c = u.get("cache") or {}
    return [u.get(k) for k in TOKENS[:3]] + [c.get("read"), c.get("write")]


def read2(messages, s, stored):
    """Version 2: typed messages, with an idle record whenever work stops."""
    busy = False
    current = {}
    counted = []

    def request(m, t, **kw):
        i, o, h, r, w = values = flat(m.get("tokens"))
        counted.append(values)
        model = m.get("model") or current
        s.request(
            t,
            m["id"],
            model.get("id"),
            model.get("providerID"),
            [i, r, w, add(i, r, w), o, h, add(o, h), None],
            includes=h is not None,
            local_cost=m.get("cost"),
            **kw,
        )

    for m in messages:
        kind, key, times = m.get("type"), m["id"], m.get("time") or {}
        start, t = timestamp(times.get("created")), timestamp(times.get("completed"))
        if kind == "user":
            s.user(start, key, m.get("text"))
            busy = True
        elif kind == "synthetic":
            # Such as the report of a subagent in the background.
            s.emit("notice", start)
        elif kind == "idle":
            if busy:
                s.emit("stop", start)
            busy = False
        elif kind == "compaction":
            if m.get("tokens"):
                request(m, start, method="compaction", side=True)
            else:
                s.emit("issue", start, reason="compaction_usage_missing")
            if m.get("status", "completed") == "completed":
                s.emit("compact", start, key, idle=not busy)
        elif kind == "assistant":
            content = m.get("content") or []
            if m.get("error") and not m.get("tokens") and not content:
                # Refused outright, such as when out of credit.
                s.audit.append(["failed request without usage", key])
                s.emit("stop", t or start)
                busy = False
                continue
            current = m.get("model") or current
            for p in content:
                if p.get("type") != "tool":
                    continue
                when, state = p.get("time") or {}, p.get("state") or {}
                s.emit(
                    "tool",
                    timestamp(when.get("ran") or when.get("created")),
                    p.get("id"),
                    # A session is given to send more work to the same subagent.
                    spawn=p.get("name") in ("subagent", "task")
                    and state.get("status") != "error"
                    and not (state.get("input") or {}).get("sessionID"),
                    until=timestamp(when.get("completed")),
                )
            if not t or m.get("error"):
                s.emit("issue", start, reason="unfinished_or_failed_request")
            effort = current.get("variant")
            request(
                m,
                t or start,
                effort=None if effort == "default" else effort,
                method="assistant message",
            )
            busy = m.get("finish") not in ("stop", "length")
            if not busy:
                s.emit("stop", t or start)
    stops(s)
    check(s, counted, stored)


def check(s, counted, stored):
    """Compare with the totals of the session, which also cover the request for a
    title and any messages removed by undo."""
    if None in stored or not counted or any(None in v for v in counted):
        return
    extra = [a - sum(b) for a, b in zip(stored, zip(*counted))]
    s.audit.append(["session totals not in messages", dict(zip(TOKENS, extra))])
    # A title is made from the first prompt alone, so it reads less than the
    # first request, which adds instructions and tools.
    if extra[0] + extra[3] + extra[4] > counted[0][0] + counted[0][3] + counted[0][4]:
        s.emit("issue", None, reason="removed_messages_not_counted")
        # When is not recorded, so keep it inside the measured window.
        users = [j for j, e in enumerate(s.events) if e["kind"] == "user"]
        starts = [j for j in users if s.events[j]["marker"] == "START"]
        at = starts[-1] if starts else users[0] if users else 0
        s.events.insert(at + 1, s.events.pop())


def read_db(db, s):
    def messages():
        for row in db.execute(
            "SELECT id,data,time_created FROM message WHERE session_id=? ORDER BY time_created,id",
            (s.id,),
        ):
            info = json.loads(row["data"])
            info.update(id=row["id"])
            parts = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT data FROM part WHERE message_id=? ORDER BY id", (row["id"],)
                )
            ]
            yield {"info": info, "parts": parts}

    read(messages(), s)


def read(messages, s):
    for row in messages:
        m, parts = row["info"], row.get("parts", [])
        times = m.get("time", {})
        start, t = timestamp(times.get("created")), timestamp(times.get("completed"))
        key = m.get("id")
        if m.get("role") == "user":
            if any(p.get("type") == "compaction" for p in parts):
                s.emit("compact", start, key)
            else:
                s.user(
                    start,
                    key,
                    "\n".join(
                        p["text"]
                        for p in parts
                        if p.get("type") == "text"
                        and not p.get("synthetic")
                        and not p.get("ignored")
                    ),
                )
            continue
        if m.get("role") != "assistant":
            continue
        for p in parts:
            if p.get("type") == "tool":
                when = p.get("state", {}).get("time", {})
                s.emit(
                    "tool",
                    timestamp(when.get("start")),
                    p.get("callID"),
                    spawn=p.get("tool") == "task",
                    until=timestamp(when.get("end")),
                )
        u = m.get("tokens") or {}
        c = u.get("cache") or {}
        i, r, w, o, h = (
            u.get("input"),
            c.get("read"),
            c.get("write"),
            u.get("output"),
            u.get("reasoning"),
        )
        if not t or m.get("error"):
            s.emit("issue", start, reason="unfinished_or_failed_request")
        steps = sum(p.get("type") == "step-finish" for p in parts)
        s.request(
            t or start,
            key,
            m.get("modelID"),
            m.get("providerID"),
            [i, r, w, add(i, r, w), o, h, add(o, h), u.get("total")],
            includes=h is not None,
            effort=m.get("variant"),
            local_cost=m.get("cost"),
            provider_cost=u.get("provider_cost_usd"),
            method="assistant message",
            aggregate=steps > 1,
        )
        if t and m.get("finish") in ("stop", "length") and not m.get("summary"):
            s.emit("end", t)
