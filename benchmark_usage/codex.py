from collections import Counter
from .common import Session, lines, timestamp, subtract, add


def metadata(path):
    d = next(lines(path), {})
    x = d.get("payload", {})
    source = x.get("source")
    agent = source.get("subagent", {}) if isinstance(source, dict) else {}
    parent = (
        agent.get("thread_spawn", {}).get("parent_thread_id")
        if isinstance(agent, dict)
        else None
    )
    # Only spawned agents name their parent in the source. Others, such as approval
    # reviews, have it beside the thread's own ID.
    return Session(
        x.get("id", path.stem),
        x.get("cwd"),
        x.get("cli_version"),
        parent or x.get("parent_thread_id"),
        x.get("forked_from_id"),
        review=isinstance(agent, dict) and agent.get("other") == "guardian",
        provider=x.get("model_provider") or "openai",
    )


def read(path, s):
    limit = path.stat().st_size
    raw = False
    tier = None
    previous_last = None
    model = effort = turn = prev = None
    accounted = Counter()
    seen = set()
    pending = None
    for j, d in enumerate(lines(path, limit)):
        k, x, t = d.get("type"), d.get("payload", {}), timestamp(d.get("timestamp"))
        a = x.get("type")
        if k == "invalid":
            s.emit("issue", t, reason="invalid_record")
        elif k == "turn_context":
            tier = x.get("service_tier")
            model, effort, turn = x.get("model"), x.get("effort"), x.get("turn_id")
        elif k == "response_item":
            if a == "message" and x.get("role") == "user":
                content = "\n".join(
                    b["text"]
                    for b in x.get("content", [])
                    if b.get("type") == "input_text"
                )
                s.user(t, x.get("id") or turn, content)
                pending = (
                    len(s.events) - 1
                    if s.events and s.events[-1]["kind"] == "user"
                    else None
                )
            elif a in (
                "function_call",
                "custom_tool_call",
                "web_search_call",
                "local_shell_call",
                "image_generation_call",
            ):
                s.emit(
                    "tool",
                    t,
                    x.get("call_id") or x.get("id"),
                    spawn=x.get("name", "").endswith("spawn_agent"),
                )
            elif a in ("function_call_output", "custom_tool_call_output"):
                s.emit("result", t, x.get("call_id"))
        elif k == "event_msg" and a == "context_compacted":
            if not any(e["kind"] == "compact" for e in s.events[-1:]):
                s.emit("compact", t)
        elif k == "compacted":
            s.emit("compact", t)
        elif k == "event_msg" and a == "user_message":
            if pending is None:
                s.user(t, x.get("id") or turn, x.get("message"))
            pending = None
        elif k == "event_msg" and a in ("task_complete", "turn_aborted"):
            s.emit("end", t)
        elif k == "event_msg" and a == "token_count":
            info = x.get("info") or {}
            cur = info.get("total_token_usage")
            last = info.get("last_token_usage")
            if raw:
                if cur and prev and cur != prev:
                    s.audit.append([j, "secondary snapshot differs from thread ledger"])
                continue
            if not cur and not last:
                continue
            if not cur and last == previous_last:
                s.audit.append([j, "repeated last usage without cumulative counter"])
                continue
            previous_last = last
            if cur and cur == prev:
                s.audit.append([j, "duplicate snapshot"])
                continue
            delta = {
                p: v - (prev or {}).get(p, 0)
                for p, v in (cur or {}).items()
                if type(v) is int
            }
            if any(v < 0 for v in delta.values()):
                s.audit.append([j, "counter reset"])
                delta = cur
                if not last or any(cur.get(p) != v for p, v in last.items()):
                    s.emit("issue", t, reason="reset_without_request")
            aggregate = bool(
                cur and (not last or any(delta.get(p) != v for p, v in last.items()))
            )
            u = delta if aggregate else ({**delta, **last} if cur else last)
            s.audit.append([j, "counter", prev, cur, u])
            prev = cur
            if not cur:
                s.emit("issue", t, reason="unverified_snapshot")
            record(
                s,
                t,
                None,
                model,
                effort,
                u,
                info.get("last_usage_includes_reasoning"),
                aggregate,
                {"service_tier": tier} | x,
            )
        elif k == "token_usage_record":
            if not raw and prev:
                s.emit("issue", t, reason="mixed_counter_formats")
                accounted = Counter(prev)
            raw = True
            prev = x.get("thread_token_usage")
            rid = x.get("response_id")
            if not rid:
                s.emit("issue", t, reason="missing_response_id")
            if not rid or rid not in seen:
                accounted.update(x.get("usage") or {})
                seen.add(rid)
                if prev and any(prev.get(k) != v for k, v in accounted.items()):
                    s.emit("issue", t, reason="thread_counter_mismatch")
                    accounted = Counter(prev)
            record(
                s,
                t,
                x.get("response_id"),
                x.get("model") or model,
                effort,
                x.get("usage") or {},
                x.get("last_usage_includes_reasoning"),
                False,
                {"service_tier": tier} | x,
            )


def record(s, t, key, model, effort, u, includes, aggregate, x):
    i, r, w, o, h, total = [
        u.get(k)
        for k in "input_tokens cached_input_tokens cache_write_input_tokens output_tokens reasoning_output_tokens total_tokens".split()
    ]
    if includes is False:
        o = add(o, h)
    s.request(
        t,
        key,
        model,
        s.provider,
        [subtract(i, r, w or 0), r, w, i, subtract(o, h), h, o, total],
        effort=effort,
        aggregate=aggregate,
        includes=h is not None or includes is True,
        tier=x.get("service_tier"),
        provider_cost=u.get("provider_cost_usd"),
        method="response" if key else "counter difference",
    )
