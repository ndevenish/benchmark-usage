import re
from .common import FIELDS, iso, timestamp
from .pricing import price, uninterrupted


# Session-wide checks that say nothing about the measured window, and notes on the
# price used. Reported as warnings, but they do not make the accounting partial.
ADVISORY = {
    "cost_state_differs",
    "child_cost_state_differs",
    "reference_pricing",
    "cache_reads_not_reported",
    "approval_reviews_excluded",
}


def union(spans):
    end = float("-inf")
    total = 0
    for a, b in sorted(spans):
        total += max(0, b - max(end, a))
        end = max(end, b)
    return total


def worked(events):
    """Spans in which a subagent was busy, or None if its end is not recorded."""
    spans = []
    opened = reply = None
    for e in events:
        k = e["kind"]
        if e["t"] is None or e.get("side"):
            continue
        if k == "end":
            if opened is not None:
                spans.append((opened, e["t"]))
            elif spans:
                spans[-1] = (spans[-1][0], max(spans[-1][1], e["t"]))
            opened = None
        elif opened is None and k in ("start", "user", "request", "tool", "result"):
            if k != "request" or not e["id"] or e["id"] != reply:
                opened = e["t"]
        if k == "request":
            reply = e["id"]
    return spans if spans and opened is None else None


def public(model):
    if isinstance(model, str):
        # OpenRouter puts the vendor in front.
        model = re.sub(
            r"^(?:openai|anthropic|google|deepseek|qwen|moonshotai|meta-llama)/", "", model
        )
    if isinstance(model, str) and re.fullmatch(
        r"(?:gpt-[0-9]+(?:[.][0-9]+)?o?|o[134]|claude-(?:opus|sonnet|haiku)-[0-9]+(?:-[0-9]+)?|gemini-[0-9.]+|deepseek-[vr][0-9.]+|qwen[0-9.]+(?:-[0-9]+b)?|inkling-[0-9.]+|kimi-k[0-9.]+|llama-[0-9.]+)"
        r"(?:-(?:mini|small|nano|pro|codex|max|astra|flash|preview|latest|[0-9]{2,8})){0,5}",
        model,
    ):
        return model


def totals(rows):
    result = {}
    for k in FIELDS:
        vals = [r["tokens"][k] for r in rows]
        result[k] = sum(vals) if vals and None not in vals else None
    return result


def measure(name, sessions, a, table):
    root = sessions[0]
    log = []
    warnings = set()

    def warn(reason):
        warnings.add(reason)

    for s in sessions:
        log.extend(s.audit)

    main = []
    seen = set()
    for s in sessions:
        if s.parent and s is not root:
            continue
        if s is not root and s.fork:
            raise ValueError("fork cannot be resumed")
        if s is not root and any(
            e["kind"] == "request" and not e["id"] for e in s.events
        ):
            warn("unverified_resume_overlap")
        for e in s.events:
            key = e["kind"], e["id"]
            if e["id"] and key in seen and e["kind"] in ("user", "compact"):
                log.append(["replayed user", e["id"]])
                continue
            seen.add(key)
            main.append(e)
    users = [j for j, e in enumerate(main) if e["kind"] == "user"]

    def bound(side, default):
        key = getattr(a, side + "_id")
        time = getattr(a, side + "_time")
        if key:
            matches = [
                j
                for j, e in enumerate(main)
                if e["id"] == key and e["kind"] in ("user", "request")
            ]
            if len(matches) != 1:
                raise ValueError("unknown or ambiguous boundary")
            return matches[0], "id"
        if time:
            t = timestamp(time)
            return next(
                (j for j, e in enumerate(main) if e["t"] is not None and e["t"] >= t),
                len(main),
            ), "timestamp"
        return default, None

    starts = [i for i in users if main[i]["marker"] == "START"]
    lo, left = bound("start", starts[-1] if starts else users[0] if users else 0)
    if not left:
        if len(starts) > 1:
            raise ValueError("ambiguous start")
        if not users:
            warn("no_user_boundary")
        left = "start_marker" if starts else "first_user"
        if not starts and (root.fork or any(e["kind"] == "request" for e in main[:lo])):
            warn("uncertain_start")
    hi, right = bound("end", len(main))
    reports = [i for i in users if i >= lo and main[i]["marker"] == "REPORT"]
    if a.require_report and not reports:
        raise ValueError("report marker not recorded yet")
    if reports and reports[0] <= hi:
        hi, right = reports[0], "report_marker"
    if not right:
        if a.before_current_prompt:
            if not users or users[-1] <= lo:
                raise ValueError("no separate reporting prompt")
            hi, right = users[-1], "last_user"
        elif a.through_session_end:
            right = "session_end"
        else:
            right = "observed_end"
            warn("unconfirmed_end")
    if hi <= lo:
        raise ValueError("empty or reversed boundary")
    begin = timestamp(a.start_time) if a.start_time else main[lo]["t"]
    stop = main[hi]["t"] if hi < len(main) else None
    if right == "timestamp":
        stop = timestamp(a.end_time)
    log.append(["bounds", left, right, lo, hi, begin, stop])
    selected = main[lo:hi]
    if any(s.uncertain and (s is root or not s.parent) for s in sessions):
        warn("cost_state_differs")
    if a.start_time or right == "timestamp":
        if any(e["t"] is None for e in main if e["kind"] in ("request", "user")):
            warn("undated_boundary_records")
        selected = [
            e
            for e in selected
            if e["t"] is None
            or (
                (not a.start_time or e["t"] >= begin)
                and (right != "timestamp" or e["t"] < stop)
            )
        ]
    excluded_ids = {e["id"] for e in main[:lo] if e["kind"] == "request" and e["id"]}
    selected = [
        e for e in selected if e["kind"] != "request" or e["id"] not in excluded_ids
    ]
    events = selected.copy()
    root_users = {id(e) for e in selected if e["kind"] == "user"}
    if (
        not starts
        and not a.start_id
        and not a.start_time
        and sum(e["kind"] == "user" and not e["continuation"] for e in selected) > 1
    ):
        warn("confirm_first_user_with_explicit_start")
    if any(e["kind"] == "issue" and e["reason"] == "invalid_record" for e in main[:lo]):
        warn("invalid_before_start")
    if (
        root.fork
        and left in ("first_user", "start_marker")
        and not any(e["kind"] == "request" for e in main[:lo])
    ):
        warn("fork_inheritance")
    if right == "last_user":
        warn("verify_last_prompt_flushed")
    for e in main[:lo] + main[hi:]:
        log.append(["outside bounds", e["kind"], e["id"]])
    children = []
    childspans = []
    for s in sessions:
        if (
            not s.parent
            or s is root
            or s.parent
            not in children + [r.id for r in sessions if not r.parent or r is root]
        ):
            continue
        dated = [e["t"] for e in s.events if e["t"] is not None]
        if not dated or begin is None or (hi < len(main) and stop is None):
            warn("undated_child")
            continue
        if min(dated) < begin and max(dated) >= begin:
            warn("child_crosses_start")
        if min(dated) < begin or (stop is not None and min(dated) >= stop):
            log.append(["excluded child", s.id])
            continue
        if s.review:
            # The harness checking a command is not part of the work.
            warn("approval_reviews_excluded")
            log.append(["excluded approval reviews", s.id])
            continue
        if s.fork:
            childspans.append(None)
            continue
        children.append(s.id)
        childspans.append(
            worked(
                e
                for e in s.events
                if stop is None or e["t"] is None or e["t"] < stop
            )
        )
        if s.uncertain:
            warn("child_cost_state_differs")
        if a.parent_includes_agents:
            log.append(["parent includes child usage", s.id])
        for e in s.events:
            if a.parent_includes_agents and e["kind"] in ("request", "issue"):
                continue
            if e["t"] is None and e["kind"] == "request":
                warn("undated_child_request")
                continue
            if e["t"] is not None and stop is not None and e["t"] >= stop:
                log.append(["child after boundary", s.id, e["id"]])
                continue
            selected.append(e)
    unique = {}
    tools = {}
    results = {}
    users = []
    compacts = 0
    for j, e in enumerate(selected):
        k = e["kind"]
        if k == "issue":
            warn(e["reason"])
        if k == "user" and id(e) in root_users:
            users.append(e)
        if k == "compact":
            compacts += 1
        if k == "tool":
            tools[e["sid"], e["id"] or j] = e
        if k == "result":
            results[e["sid"], e["id"]] = e["t"]
        if k != "request":
            continue
        key = e["id"] or j
        if key in unique:
            log.append(["duplicate request", key])
            if name != "claude" and unique[key]["tokens"] != e["tokens"]:
                warn("conflicting_duplicate")
            if (unique[key]["tokens"]["output_total"] or 0) > (
                e["tokens"]["output_total"] or 0
            ):
                continue
        unique[key] = e
    if (
        sum(bool(e.get("spawn")) for e in tools.values()) > len(children)
        and not a.parent_includes_agents
    ):
        warn("missing_agent_records")
    allrows = list(unique.values())
    rows = [e for e in allrows if not a.model or e["model"] in a.model]
    if a.model and any(not e["model"] for e in allrows):
        warn("unknown_model")
    if any(e.get("aggregate") for e in rows):
        warn("aggregate_only")
    if any(e["tokens"]["output_total"] is None for e in rows):
        warn("missing_output")
    if any(e["id"] is None and name != "codex" for e in rows):
        warn("missing_request_id")
    if not rows:
        warn("no_requests")
    if events and events[-1]["kind"] in ("tool", "result", "user"):
        warn("unfinished_turn")
    tokens = totals(rows)
    includes = True if rows and all(e["includes"] for e in rows) else None
    if not includes:
        warn("reasoning_uncertain")
    complete = not warnings - ADVISORY and tokens["output_total"] is not None
    status = (
        "complete"
        if complete and tokens["input_total"] is not None
        else "partial"
        if any(v is not None for v in tokens.values())
        else "unavailable"
    )
    costs = [price(e, table, allrows) for e in rows]
    for e, c in zip(rows, costs):
        log.append(["included", e, str(c) if c is not None else None])
    for e in allrows:
        if a.model and e["model"] not in a.model:
            log.append(["model excluded", e["id"]])
    priced = bool(complete and None not in costs)
    if any(e.get("reference") for e in rows):
        warn("reference_pricing")
        # An agent resends its context, so no hits at all means no reporting.
        if len(rows) > 1 and not tokens["input_cache_read"]:
            warn("cache_reads_not_reported")
    subtotal = sum(v for v in costs if v is not None)
    benchmark, adjustment = uninterrupted([e for e in events if not e.get("side")], rows, subtotal, log) if priced else (None, None)
    if priced and benchmark is None:
        warn("continuation_pricing_uncertain")
    local = [e.get("local_cost") for e in rows]
    provider = [e.get("provider_cost") for e in rows]
    groups = {}
    for e in rows:
        groups.setdefault((e["provider"], e["model"]), []).append(e)
    models = [
        dict(
            model=public(m),
            provider=p
            if p in ("openai", "anthropic", "google", "opencode", "openrouter")
            else None,
            tokens=totals(g),
            requests=None if any(x.get("aggregate") for x in g) else len(g),
        )
        for (p, m), g in groups.items()
    ]
    efforts = {e.get("effort") for e in rows if not e.get("side")}
    effort = next(iter(efforts)) if len(efforts) == 1 else None
    ends = [
        e["t"]
        for e in selected
        if e["t"] is not None
        and e["kind"] in ("end", "result", "request", "compact")
        # pi can compact, or keep its cache warm, after the work is done.
        and not e.get("idle")
        and not (e["kind"] == "request" and e.get("side"))
    ]
    last = max(ends, default=None)
    wall = last - begin if None not in (last, begin) and last >= begin else None
    spans = []
    opened = reply = None
    valid = bool(events and events[0]["kind"] == "user")
    for e in events:
        if e["kind"] in ("user", "start") and opened is None:
            opened = e["t"]
        if e["kind"] == "request" and not e.get("side"):
            # One reply can be logged as several records, each marked as the end.
            if opened is None and (not e["id"] or e["id"] != reply):
                valid = False
            reply = e["id"]
        if e["kind"] == "end" and opened is not None and e["t"] is not None:
            spans.append((opened, e["t"]))
            opened = None
        elif e["kind"] == "end" and spans and opened is None and e["t"] is not None:
            # Claude Code logs turn_duration just after the end_turn response.
            spans[-1] = (spans[-1][0], max(spans[-1][1], e["t"]))
    # Subagents can overlap the main turns and each other, or outlast them.
    known = None not in childspans and not warnings & {
        "undated_child",
        "undated_child_request",
        "child_crosses_start",
        "missing_agent_records",
    }
    if known:
        spans += [x for c in childspans for x in c]
    active = (
        union(spans)
        if valid
        and spans
        and opened is None
        and wall is not None
        and known
        and max(b for _, b in spans) == last
        else None
    )
    toolspans = [(e["t"], e.get("until") or results.get(k)) for k, e in tools.items()]
    tooltime = (
        union(toolspans)
        if all(None not in x and x[0] <= x[1] for x in toolspans)
        else None
    )
    timing = dict(
        first=iso(begin),
        last=iso(last),
        wall_seconds=wall,
        active_seconds=active,
        waiting_for_user_seconds=wall - active if active is not None else None,
        tool_seconds=tooltime,
        external_wait_seconds=None,
    )
    if not priced:
        warn("pricing_incomplete")
    if active is None:
        warn("active_time_unavailable")
    if not re.fullmatch(r"v?[0-9]+(?:[.-][0-9]+)*", table["version"]):
        raise ValueError("invalid pricing version")
    version = root.version
    result = dict(
        schema_version="1.1",
        tool_version="1.1.0",
        harness=name,
        harness_version=version
        if isinstance(version, str) and re.fullmatch(r"\d+(?:\.\d+){1,3}", version)
        else None,
        model=models[0]["model"] if len(models) == 1 else None,
        reasoning_effort=effort
        if effort in ("low", "medium", "high", "xhigh", "minimal", "max", "none", "persistent")
        else None,
        tokens=tokens,
        headline=dict(
            metric="generated_tokens" if includes else "reported_output_tokens",
            value=tokens["output_total"],
            includes_reasoning=includes,
            complete=complete,
        ),
        timing=timing,
        cost=dict(
            currency="USD",
            benchmark_estimate=benchmark,
            continuation_cache_adjustment=adjustment,
            provider_reported=sum(provider)
            if complete and None not in provider
            else None,
            harness_reported=sum(local) if complete and None not in local else None,
            api_equivalent=float(subtotal) if priced else None,
            partial_api_equivalent=float(subtotal)
            if not priced and any(c is not None for c in costs)
            else None,
            pricing_version=table["version"],
            complete=priced,
        ),
        activity=dict(
            model_requests=len(rows)
            if rows and not any(e.get("aggregate") for e in rows)
            else None,
            tool_calls=len(tools),
            context_compactions=compacts,
            manual_continuations=sum(e["continuation"] for e in users[1:]),
            other_followups=sum(not e["continuation"] for e in users[1:]),
            subagents=len(children),
        ),
        models=models,
        accounting=dict(
            status=status,
            method={
                "codex": "responses_or_deltas",
                "claude": "request_usage",
                "opencode": "message_usage",
                "pi": "message_usage",
            }[name],
            boundary_method=left + "/" + right,
            warnings=sorted(warnings),
            model_filtered=bool(a.model),
            parent_includes_agents=a.parent_includes_agents,
            token_complete={k: v is not None and complete for k, v in tokens.items()},
        ),
    )
    log.append(["sum of included requests by field; null if incomplete", tokens])
    log.append(["active intervals and tool intervals (union)", spans, toolspans])
    return result, log
