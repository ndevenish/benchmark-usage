import datetime as dt
import json
import re
from dataclasses import dataclass, field

FIELDS = "input_uncached input_cache_read input_cache_write input_total output_non_reasoning output_reasoning output_total total_processed".split()


def timestamp(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return x / 1000
    t = dt.datetime.fromisoformat(x.replace("Z", "+00:00"))
    if not t.tzinfo:
        raise ValueError("timezone required")
    return t.timestamp()


def iso(t):
    return (
        dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat()
        if t is not None
        else None
    )


def add(*xs):
    return None if None in xs else sum(xs)


def subtract(x, *xs):
    if x is None or None in xs:
        return None
    return x - sum(xs)


def lines(path, limit=None):
    with path.open("rb") as f:
        remaining = path.stat().st_size if limit is None else limit
        while remaining:
            line = f.readline(remaining)
            if not line:
                yield {"type": "invalid"}
                break
            remaining -= len(line)
            try:
                row = json.loads(line)
                yield row if isinstance(row, dict) else {"type": "invalid"}
            except (ValueError, UnicodeError):
                yield {"type": "invalid"}


@dataclass
class Session:
    id: str
    cwd: str = ""
    version: str = None
    parent: str = None
    fork: str = None
    uncertain: bool = False
    review: bool = False
    provider: str = None
    events: list = field(default_factory=list)
    audit: list = field(default_factory=list)

    def emit(self, kind, t, key=None, **data):
        self.events.append(dict(kind=kind, t=t, id=key, sid=self.id, **data))

    def user(self, t, key, content):
        if not isinstance(content, str):
            return
        s = content.strip()
        if not s or s.startswith(
            (
                "<environment_context>",
                "<permissions instructions>",
                "# AGENTS.md instructions",
                "<subagent_notification>",
                "<turn_aborted>",
                "<system-reminder>",
            )
        ):
            return
        marker = re.match(r"^\[BENCHMARK_(START|REPORT)\](?=\s|$)", s)
        self.emit(
            "user",
            t,
            key,
            marker=marker[1] if marker else None,
            continuation=bool(
                re.fullmatch(
                    r"(?:please )?(continue|resume|keep going|go on)[.!]?", s, re.I
                )
            ),
        )

    def request(self, t, key, model, provider, values, **kw):
        u, r, w, i, n, h, o, total = values
        if total is None:
            total = add(i, o)
        values = [u, r, w, i, n, h, o, total]
        if any(v is not None and (type(v) is not int or v < 0) for v in values) or any(
            a != b
            for a, b in [(add(u, r, w), i), (add(n, h), o), (add(i, o), total)]
            if None not in (a, b)
        ):
            self.emit("issue", t, reason="inconsistent_usage")
            values = [None] * 7 + [total if type(total) is int and total >= 0 else None]
        for k in ("provider_cost", "local_cost"):
            if kw.get(k) is not None and (type(kw[k]) not in (float, int) or kw[k] < 0):
                kw[k] = None
        self.emit(
            "request",
            t,
            key,
            model=model,
            provider=provider,
            tokens=dict(zip(FIELDS, values)),
            **kw,
        )


def stops(s):
    """Settle events whose meaning depends on whether a request follows.

    An API error, such as a usage limit, ends the turn unless work carries on.
    Notice of a subagent whose report was already delivered may get no reply.
    Side requests, such as summaries, are not a reply.
    """
    events, s.events = s.events, []
    following = None
    for e in reversed(events):
        if e["kind"] == "stop":
            if following == "request":
                continue
            e["kind"] = "end"
        elif e["kind"] == "notice":
            if following != "request":
                continue
            following = e["kind"] = "start"
        elif e["kind"] in ("user", "start", "request") and not e.get("side"):
            following = e["kind"]
        s.events.append(e)
    s.events.reverse()
