from decimal import Decimal
from .common import iso


def price(e, table, requests):
    t = e["tokens"]
    if e["t"] is None:
        return
    day = iso(e["t"])[:10]
    tier = e.get("tier") or "standard"
    if tier == "default":
        tier = "standard"
    rules = [
        r
        for r in table["rules"]
        if r["model"] == e["model"]
        # Reference rules stand in for models served locally, at a host's price.
        and (r["provider"] == e["provider"] or (r.get("reference") and not e["provider"]))
        and r["tier"] == tier
        and r["from"] <= day
        and (not r.get("until") or day < r["until"])
    ]
    if len(rules) != 1:
        return
    rule = rules[0]
    rates = rule["rates"]
    if "threshold" in rule:
        if e.get("aggregate"):
            return
        group = (
            [x for x in requests if x["sid"] == e["sid"] and x["model"] == e["model"]]
            if rule.get("scope") == "session"
            else [e]
        )
        sizes = [x["tokens"]["input_total"] for x in group]
        if None in sizes or any(x.get("aggregate") for x in group):
            return
        if max(sizes) > rule["threshold"]:
            rates = rule["long"]
    counts = [
        t[k]
        for k in (
            "input_uncached",
            "input_cache_read",
            "input_cache_write",
            "output_total",
        )
    ]
    if counts[2] is None and rule.get("requires_write_counter"):
        return
    if counts[2] is None and e["provider"] == "openai" and counts[0] is not None:
        counts[2] = 0
    if None in counts:
        return
    pairs = list(zip(counts, rates))
    if len(pairs) != 4:
        return
    if "hour" in rule and counts[2]:
        hour = e.get("hour")
        if hour is None or not 0 <= hour <= counts[2]:
            return
        pairs[2] = (counts[2] - hour, rates[2])
        pairs.append((hour, rule["hour"]))
    if "reasoning" in rule:
        if t["output_reasoning"] is None:
            return
        pairs[3] = (t["output_non_reasoning"], rates[3])
        pairs.append((t["output_reasoning"], rule["reasoning"]))
    if any(n and rate is None for n, rate in pairs):
        return
    e["pricing"] = [rule["source"], tier, pairs]
    e["reference"] = bool(rule.get("reference"))
    return sum(Decimal(n) * Decimal(str(rate or 0)) for n, rate in pairs) / 1000000


def uninterrupted(events, rows, subtotal, log):
    """Reprice only lost cache hits at the first request after a manual resume."""
    eligible = {id(r) for r in rows}
    previous = None
    pending = False
    saved = Decimal(0)
    for e in events:
        if e["kind"] == "user":
            pending = e["continuation"]
        if e["kind"] == "compact":
            previous = None
        if e["kind"] != "request":
            continue
        before, previous = previous, e
        if not pending:
            continue
        pending = False
        if id(e) not in eligible or before is None:
            continue
        if any(before[k] != e[k] for k in ("model", "provider", "sid")):
            continue
        prior, current = before["tokens"], e["tokens"]
        if current["input_total"] < prior["input_total"]:
            continue
        lost = max(0, prior["input_cache_read"] - current["input_cache_read"])
        if not lost:
            continue
        # Pricing pairs use uncached, read, write, output, then optional TTL.
        pairs = e["pricing"][2]
        read_rate = pairs[1][1]
        if read_rate is None:
            return None, None
        writes = current["input_cache_write"] or 0
        if writes and len(pairs) > 4 and pairs[4][0] and pairs[2][0]:
            # Multiple write lifetimes cannot be attributed to a specific prefix.
            return None, None
        write_rate = pairs[2][1]
        if writes and not pairs[2][0]:
            write_rate = pairs[4][1]
        change = Decimal(0)
        for n, rate in [(min(lost, writes), write_rate),
                        (max(0, lost - writes), pairs[0][1])]:
            if n:
                change += n * (Decimal(str(rate)) - Decimal(str(read_rate))) / 1000000
        log.append(["estimated lost cache reads", e["id"], lost, str(change)])
        saved += change
    return float(subtotal - saved), float(saved)
