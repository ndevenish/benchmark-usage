import re

from .common import Session, lines, timestamp, subtract, add


def metadata(path):
    for d in lines(path):
        if d.get("sessionId") and d.get("cwd"):
            if path.parent.name == "subagents":
                return Session(
                    path.stem, d["cwd"], d.get("version"), path.parent.parent.name
                )
            return Session(d["sessionId"], d["cwd"], d.get("version"))
    return Session(path.stem)


def record(s, t, key, model, u, **kw):
    i, r, w, o = [
        u.get(a)
        for a in "input_tokens cache_read_input_tokens cache_creation_input_tokens output_tokens".split()
    ]
    h = (u.get("output_tokens_details") or {}).get("thinking_tokens")
    s.request(
        t,
        key,
        model,
        # Claude Code can also be pointed at a local server.
        "anthropic" if str(model).startswith("claude-") else None,
        [i, r, w, add(i, r, w), subtract(o, h), h, o, None],
        includes=True,
        tier=u.get("service_tier"),
        hour=(u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens"),
        provider_cost=u.get("provider_cost_usd"),
        method="message usage",
        **kw,
    )


def summaries(path):
    """Compaction requests, which Claude Code logs outside the transcript."""
    log = path.parent / path.stem / "subagents/model-calls/calls.jsonl.record"
    model = None
    for d in lines(log) if log.is_file() else ():
        a = d.get("attachment")
        if not isinstance(a, dict) or a.get("source") != "compact":
            continue
        model = (a.get("sent") or {}).get("model") or model
        came = a.get("came") or {}
        if came.get("usage") and d.get("timestamp"):
            key = came.get("requestId") or d.get("uuid")
            yield timestamp(d["timestamp"]), key, model, came["usage"]


def compactions(path, s, anchors, written):
    """Charge each summary where its compaction takes effect.

    A summary can be precomputed long before that, so match its request to the
    time the summary message was written rather than to the boundary.
    """
    calls = list(summaries(path))
    events, s.events = s.events, []
    for e in events:
        if e["kind"] == "compact" and e["id"] in anchors:
            t = written.get(anchors[e["id"]], e["t"])
            near = [c for c in calls if t is not None and abs(c[0] - t) <= 5]
            if near:
                call = min(near, key=lambda c: abs(c[0] - t))
                calls.remove(call)
                record(s, e["t"], *call[1:], side=True)
            else:
                s.emit("issue", e["t"], reason="compaction_usage_missing")
        s.events.append(e)
    for call in calls:
        s.audit.append(["compaction summary not used", call[1]])


def stops(s):
    """Settle events whose meaning depends on whether a request follows.

    An API error, such as a usage limit, ends the turn unless work carries on.
    Notice of a subagent whose report was already delivered may get no reply.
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
        elif e["kind"] in ("user", "start", "request"):
            following = e["kind"]
        s.events.append(e)
    s.events.reverse()


def read(path, s):
    state = None
    command = None
    anchors, written = {}, {}
    handbacks, reported = set(), set()
    reporting = False
    for d in lines(path):
        k, t, m = d.get("type"), timestamp(d.get("timestamp")), d.get("message") or {}
        content = m.get("content", []) if isinstance(m, dict) else []
        blocks = content if isinstance(content, list) else []
        if k == "cost-state" and not reporting:
            state = d
        if k == "invalid":
            s.emit("issue", t, reason="invalid_record")
        if k == "system" and d.get("subtype") in (
            "compact_boundary",
            "microcompact_boundary",
        ):
            s.emit("compact", t, d.get("uuid"))
            if d["subtype"] == "compact_boundary":
                kept = (d.get("compactMetadata") or {}).get("preservedSegment") or {}
                anchors[d.get("uuid")] = kept.get("anchorUuid")
        if d.get("isCompactSummary") and t is not None:
            written[d.get("uuid")] = t
        if k == "system" and d.get("subtype") == "turn_duration":
            s.emit("end", t)
        if k == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for b in results:
                s.emit("result", t, b.get("tool_use_id"))
                if b.get("tool_use_id") in handbacks:
                    s.emit("end", t)
            text = (
                content
                if isinstance(content, str)
                else "\n".join(b["text"] for b in blocks if b.get("type") == "text")
            )
            if d.get("isSidechain") and not results:
                # Subagent prompts are not user prompts, but do set it working.
                stopped = text.startswith("[Request interrupted by user")
                s.emit("end" if stopped else "start", t)
            elif (d.get("origin") or {}).get("kind") == "peer":
                # A subagent's report can wake the main session.
                reported.update(re.findall(r'<agent-message from="([^"]+)"', text))
                s.emit("start", t)
            if (d.get("origin") or {}).get("kind") == "auto-continuation":
                # Claude Code resumed by itself once a usage limit reset.
                s.emit("user", t, d.get("uuid"), marker=None, continuation=True)
            elif (d.get("origin") or {}).get("kind") == "task-notification" and (
                reported & set(re.findall(r"<task-id>([^<]+)</task-id>", text))
            ):
                s.emit("notice", t)
            elif text.startswith(("<local-command-stdout>", "<local-command-stderr>")):
                # The preceding command, such as /login, ran locally: not a prompt.
                s.events = [e for e in s.events if e is not command]
                command = None
            elif "<command-name>/clear</command-name>" in text:
                pass
            elif (
                not results
                and not any(
                    d.get(a)
                    for a in (
                        "isMeta",
                        "isCompactSummary",
                        "toolUseResult",
                        "isSynthetic",
                    )
                )
                and not d.get("isSidechain")
            ):
                count = len(s.events)
                s.user(t, d.get("uuid"), text)
                command = None
                if len(s.events) > count and "<command-name>" in text:
                    command = s.events[-1]
        if s.events and s.events[-1].get("marker") == "REPORT":
            reporting = True
        if k == "assistant" and d.get("isApiErrorMessage"):
            s.emit("stop", t)
        if k != "assistant" or m.get("model") == "<synthetic>":
            continue
        for b in blocks:
            if b.get("type") in ("tool_use", "server_tool_use"):
                s.emit("tool", t, b.get("id"), spawn=b.get("name") in ("Task", "Agent"))
                if b.get("name") == "SubagentHandback":
                    handbacks.add(b.get("id"))
        u = m.get("usage") or {}
        key = d.get("requestId") or m.get("id")
        record(s, t, key, m.get("model"), u, effort=d.get("effort"))
        if m.get("stop_reason") == "end_turn":
            s.emit("end", t)
        if not key:
            s.emit("issue", t, reason="missing_request_id")

    stops(s)
    compactions(path, s, anchors, written)
    if state and isinstance(state.get("modelUsage"), dict):
        expected = sum(x.get("outputTokens", 0) for x in state["modelUsage"].values())
        before_report = next(
            (j for j, e in enumerate(s.events) if e.get("marker") == "REPORT"),
            len(s.events),
        )
        recorded = sum(
            {
                e["id"]: e["tokens"]["output_total"] or 0
                for e in s.events[:before_report]
                if e["kind"] == "request"
            }.values()
        )
        if expected != recorded:
            s.audit.append(["cost-state differs", expected, recorded])
            s.uncertain = True
