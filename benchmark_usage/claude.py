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


def read(path, s):
    state = None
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
        if k == "system" and d.get("subtype") == "turn_duration":
            s.emit("end", t)
        if k == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for b in results:
                s.emit("result", t, b.get("tool_use_id"))
            if (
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
                s.user(
                    t,
                    d.get("uuid"),
                    content
                    if isinstance(content, str)
                    else "\n".join(
                        b["text"] for b in blocks if b.get("type") == "text"
                    ),
                )
        if s.events and s.events[-1].get("marker") == "REPORT":
            reporting = True
        if k != "assistant" or m.get("model") == "<synthetic>":
            continue
        for b in blocks:
            if b.get("type") in ("tool_use", "server_tool_use"):
                s.emit("tool", t, b.get("id"), spawn=b.get("name") in ("Task", "Agent"))
        u = m.get("usage") or {}
        i, r, w, o = [
            u.get(a)
            for a in "input_tokens cache_read_input_tokens cache_creation_input_tokens output_tokens".split()
        ]
        h = (u.get("output_tokens_details") or {}).get("thinking_tokens")
        key = d.get("requestId") or m.get("id")
        s.request(
            t,
            key,
            m.get("model"),
            "anthropic",
            [i, r, w, add(i, r, w), subtract(o, h), h, o, None],
            effort=d.get("effort"),
            includes=True,
            tier=u.get("service_tier"),
            hour=(u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens"),
            provider_cost=u.get("provider_cost_usd"),
            method="message usage",
        )
        if m.get("stop_reason") == "end_turn":
            s.emit("end", t)
        if not key:
            s.emit("issue", t, reason="missing_request_id")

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
