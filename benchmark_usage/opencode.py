import sqlite3
import json
from .common import Session, add, timestamp


def database(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    db.row_factory = sqlite3.Row
    return db


def metadata(info):
    return Session(
        info["id"],
        info.get("directory"),
        info.get("version"),
        info.get("parent_id") or info.get("parentID"),
    )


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
