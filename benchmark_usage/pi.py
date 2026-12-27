import re

from .common import Session, add, lines, stops, subtract, timestamp

# Tools from extensions that run other agents, whose sessions are not linked.
AGENTS = ("agent", "subagent", "task")


def metadata(path):
    d = next(lines(path), {})
    return Session(d.get("id") or path.stem, d.get("cwd"))


def names(m, priced):
    """Provider and model as the pricing table knows them."""
    provider, model, actual = m.get("provider"), m.get("model"), m.get("responseModel")
    if provider == "openai-codex":
        provider = "openai"
    if not priced and provider not in ("openai", "anthropic", "google"):
        # pi has no price for it, as with a server added in models.json.
        return None, model
    # A provider can answer with a fallback model. Its dated name is not one.
    if actual and not re.fullmatch(
        re.escape(str(model)) + r"-(\d{8}|\d{4}-\d\d-\d\d)", actual
    ):
        model = actual
    return provider, model


def record(s, t, key, m, u, thinking=False, **kw):
    i, r, w, o, h, total = [
        u.get(k)
        for k in "input cacheRead cacheWrite output reasoning totalTokens".split()
    ]
    cost = u.get("cost") or {}
    provider, model = names(m, cost.get("total") or not total)
    if not total:
        # pi starts from zeros, and keeps them if the server reports no usage.
        i = r = w = o = h = total = None
    elif thinking and not h:
        # Likewise a zero, but there was some reasoning.
        h = None
    billed = cost.get("total") if provider else None
    s.request(
        t,
        key,
        model,
        provider,
        [i, r, w, add(i, r, w), subtract(o, h), h, o, total],
        includes=True,
        hour=u.get("cacheWrite1h"),
        local_cost=billed,
        provider_cost=billed if cost.get("totalFromProvider") else None,
        method="message usage",
        **kw,
    )


def read(path, s):
    created = None
    current = {}
    spawned = {}
    for d in lines(path):
        k, t, key = d.get("type"), timestamp(d.get("timestamp")), d.get("id")
        m = d.get("message") or {}
        role = m.get("role") if k == "message" else None
        content = m.get("content") or []
        blocks = content if isinstance(content, list) else []
        if k == "invalid":
            s.emit("issue", t, reason="invalid_record")
        elif k == "session":
            created = t
        elif d.get("parentId") is None and None not in (t, created) and t < created:
            # A fork starts with a copy of the entries of the original.
            s.fork = "copied"
        if k == "model_change":
            current = dict(provider=d.get("provider"), model=d.get("modelId"))
        elif k == "custom_message":
            # Extensions can wake the agent.
            s.emit("notice", t)
        elif k == "usage":
            record(s, t, key, d, d.get("usage") or {}, side=True)
        elif k in ("compaction", "branch_summary"):
            if d.get("usage"):
                # The model is not recorded. pi uses the current one.
                model = {} if d.get("fromHook") else current
                record(s, t, key, model, d["usage"], side=True)
            else:
                s.emit("issue", t, reason=k + "_usage_missing")
            if k == "compaction":
                s.emit("compact", t, key)
        elif role == "user":
            s.user(
                t,
                key,
                content
                if isinstance(content, str)
                else "\n".join(b["text"] for b in blocks if b.get("type") == "text"),
            )
        elif role == "toolResult":
            if m.get("usage"):
                # Inference by the tool itself, summed and without a model name.
                record(s, t, key, {}, m["usage"], side=True, aggregate=True)
                if m.get("toolCallId") in spawned:
                    spawned[m["toolCallId"]]["spawn"] = False
            s.emit("result", t, m.get("toolCallId"))
        elif role == "assistant":
            u, reason = m.get("usage") or {}, m.get("stopReason")
            failed = reason not in ("stop", "length", "toolUse")
            if reason == "error" and not blocks and not u.get("totalTokens"):
                # Refused outright, such as a usage limit. pi may try again.
                s.audit.append(["failed request without usage", key])
                s.emit("stop", t)
                continue
            current = m
            thinking = any(b.get("type") == "thinking" for b in blocks)
            effort = m.get("thinkingLevel")
            record(
                s, t, key, m, u, thinking, effort="none" if effort == "off" else effort
            )
            if failed:
                s.emit("issue", t, reason="unfinished_or_failed_request")
            for b in blocks:
                if b.get("type") == "toolCall" and not failed:
                    spawn = str(b.get("name")).lower() in AGENTS
                    s.emit("tool", t, b.get("id"), spawn=spawn)
                    spawned[b.get("id")] = s.events[-1]
            if reason != "toolUse":
                s.emit("stop", t)
    stops(s)
    idle = False
    for e in s.events:
        if e["kind"] == "compact":
            e["idle"] = idle
        elif e["kind"] in ("user", "start", "end"):
            idle = e["kind"] == "end"
