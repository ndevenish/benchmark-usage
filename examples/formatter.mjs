const compact = new Intl.NumberFormat("en-US", {
  notation: "compact", maximumFractionDigits: 1
});
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 10 });
const show = (v, suffix = "") => v == null ? "Unavailable" :
  (typeof v === "number" ? number.format(v) : String(v)) + suffix;

export function formatUsage(data, downloadBytes) {
  if (!["1.0", "1.1"].includes(data.schema_version)) throw new Error("Unsupported usage schema");
  const { headline: h, accounting: a, tokens: t, timing, cost, activity } = data;
  const label = h.includes_reasoning ? "tokens" : "reported output tokens";
  const headline = h.value == null ? "Usage unavailable" :
    compact.format(h.value).toLowerCase() + " " + label + (h.complete ? "" : " (partial)");
  const details = [
    ["Harness", [data.harness, data.harness_version].filter(Boolean).join(" ")],
    ["Reasoning effort", show(data.reasoning_effort)],
    ["Accounting", a.status], ["Boundary", a.boundary_method],
    ["Input", show(t.input_total)], ["Uncached", show(t.input_uncached)],
    ["Cache read", show(t.input_cache_read)], ["Cache write", show(t.input_cache_write)],
    ["Output", show(t.output_total)], ["Reasoning", show(t.output_reasoning)],
    ["Other output", show(t.output_non_reasoning)], ["Processed", show(t.total_processed)],
    ["Estimated uninterrupted cost", show(cost.benchmark_estimate, " USD")],
    ["Estimated continuation cache premium", show(cost.continuation_cache_adjustment, " USD")],
    ["Observed usage at API rates", show(cost.api_equivalent, " USD")],
    ["Provider reported", show(cost.provider_reported, " USD")],
    ["Harness reported", show(cost.harness_reported, " USD")],
    ...Object.entries(timing).map(([k,v]) => [k.replaceAll("_", " "), show(v)]),
    ...Object.entries(activity).map(([k,v]) => [k.replaceAll("_", " "), show(v)]),
    ...data.models.map(m => [m.model ?? "Unknown model", show(m.tokens.output_total, " output tokens")])
  ];
  if (cost.partial_api_equivalent != null)
    details.push(["Partial API equivalent", show(cost.partial_api_equivalent, " USD")]);
  if (a.warnings.length) details.push(["Warnings", a.warnings.join(", ")]);
  const usd = cost.benchmark_estimate;
  const metrics = [
    ["Download", show(downloadBytes, " bytes")],
    ["Active time", show(timing.active_seconds, " s")],
    ["Generation", headline],
    ["Est. API cost", (usd == null ? "Unavailable" :
      usd > 0 && usd < 0.01 ? "<$0.01" : "$" + usd.toFixed(2)) + (usd == null || cost.complete ? "" : " (partial)")]
  ];
  return { headline, metrics, details };
}
