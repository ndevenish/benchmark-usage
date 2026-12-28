# Accounting and compatibility

## Codex

Search `$CODEX_HOME/sessions` (default ~/.codex/sessions) for rollout JSONL. Prefer token_usage_record.usage by response_id and check thread_token_usage. Secondary token_count snapshots can diverge after compaction. Legacy event_msg.token_count uses successive total_token_usage differences checked against last_token_usage, skipping repeats and restarting at decreases. Aggregate-only differences lack reliable request counts. Repeated last-only observations are ambiguous. Read turn_context model and effort, preferring response model. Input includes cached input. Cache writes, where present, are treated as a separate input subset. Output normally includes reasoning. Only an explicit false inclusion flag triggers addition. Missing reasoning evidence changes the headline label. Count compacted records, tool calls and children linked by source.subagent.thread_spawn or parent_thread_id. User response items and legacy user events supply boundaries.

With automatic approval review, Codex has a separate model (codex-auto-review) check commands before they run, in a child thread with the source guardian. These reviews do not contribute to the output and are not counted, as in Codex's own totals. That adds approval_reviews_excluded, which does not make the report partial. Time spent waiting for a review is still part of the active time.

[Codex protocol](https://github.com/openai/codex/blob/main/codex-rs/protocol/src/protocol.rs) · [OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning)

## Claude Code

Search `$CLAUDE_CONFIG_DIR/projects` (default ~/.claude/projects). Collapse assistant blocks by requestId, falling back to message.id, retaining the largest output snapshot and latest tie. Separate recorded retry IDs count separately. Input equals input_tokens plus cache_read_input_tokens plus cache_creation_input_tokens. Thinking is included in output_tokens. output_tokens_details.thinking_tokens can supply the split. Ignore user tool_result wrappers, meta and summary messages. Count compact_boundary and microcompact_boundary. Follow session-ID/subagents transcripts. A saved cost-state.modelUsage disagreement adds the cost_state_differs warning but does not make the report partial, since it covers the whole session and only Claude Code offers the check. It can include work outside visible requests or be stale. Never allocate the discrepancy to the game. Haiku requests made by the WebSearch tool are not in the transcript, so their tokens and search fees are not counted.

An API error message, such as a usage limit, ends the active interval unless requests carry on without a new prompt. When Claude Code resumes by itself after a limit resets, that counts as a continuation. Commands handled locally, such as /login and /model, are not prompts.

/btw side questions do not contribute to the output and are not counted. Compaction summary requests are read from subagents/model-calls and counted where the compaction takes effect, not where the summary was written. A compaction that takes effect outside the measured window is therefore not counted, even if its summary was precomputed inside it. Older Claude Code versions do not log these requests. A compaction in the window without one adds compaction_usage_missing and makes the report partial.

[Claude Code costs](https://code.claude.com/docs/en/costs) · [Hooks and transcripts](https://code.claude.com/docs/en/hooks) · [Extended thinking](https://platform.claude.com/docs/en/build-with-claude/extended-thinking)

## OpenCode

Read `$XDG_DATA_HOME/opencode/opencode.db` (default ~/.local/share/opencode/opencode.db), tables session, message and part, or a JSON export with info and messages containing info and parts. For API data save the same structure locally. No server is contacted. Follow parent_id. Count assistant messages once by ID, excluding redundant step and session totals. Multiple step finishes flag uncertain request count. Installed client code subtracts cache reads and writes from input and reasoning from output before storing. Add these disjoint components back and cross-check tokens.total. Costs on messages are harness values. Use time.created/completed and tool state times in milliseconds. Compaction parts indicate summaries. Synthetic text is ignored.

Version 2 uses the tables session_v2, session_message and session_part. It copies older sessions there when it first starts and only continues them there, so these are preferred. The copies have the same usage, but completion times can differ, mostly by a millisecond or two. The export of either version can be read. Count each assistant and compaction message once. A compaction made in several attempts counts as one request, and does not extend the timing when it happens after the final answer. An idle record or a final answer ends the active interval, and the report of a background subagent starts it again. Retries of a failed request are not recorded separately. A request refused outright, such as when out of credit, has no usage and is not counted.

The request that makes a title is only included in the totals of the session. It does not contribute to the output and is not counted. The audit gives the difference. Undo deletes messages, but not their usage from those totals. If the difference is larger than a title can explain, that adds removed_messages_not_counted and makes the report partial.

[OpenCode repository](https://github.com/anomalyco/opencode) · [CLI](https://opencode.ai/docs/cli/)

## pi

Search `$PI_CODING_AGENT_SESSION_DIR`, or else sessions under `$PI_CODING_AGENT_DIR` (default ~/.pi/agent), for session JSONL. A sessionDir setting is not read, so use --root. Count every assistant message once by entry ID, on abandoned /tree branches too, since that work was done. Input excludes cache reads and writes and output includes reasoning. An entry's own timestamp is when the reply finished, the one inside the message is when it was requested. pi does not record its version, so harness_version is null.

pi starts all counters at zero. A reply with no tokens at all is therefore taken as missing usage, and zero reasoning tokens next to visible thinking as an unknown split. Unreported cache reads or writes cannot be told from none. Service tiers are not recorded, so standard rates are assumed.

Summaries for compaction and branches are counted from their own usage and attributed to the model in use. One made in two parts counts as one request. Cache warming requests are counted, as in pi's own totals, including those sent while idle. Neither extends the timing when it happens after the final answer. Usage reported by a tool is counted, but without a model or number of requests, which makes the report partial. pi has no subagents of its own. Calls to an extension tool named subagent, agent or task without usage add missing_agent_records.

Refused requests, such as at a usage limit, have no usage and end the active interval unless pi retries. Interrupted ones can be missing tokens and make the report partial. A session made by /fork or /clone starts with a copy of earlier entries, so set the start explicitly.

openai-codex is priced as openai. A provider for which pi has no price, such as a local server in models.json, is treated as local, so reference rules apply. The reported model is the one that answered, if a provider fell back to another.

[Session format](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/session-format.md)

## Coverage and timing

All adapters count recorded inference including tool context and summaries. There is no separate token charge for unsubmitted tool output. Missing requests, background work, hidden retries, detached agents, inherited records without IDs and unflushed data cannot always be detected. Unknown layouts may fail or produce partial results. Version strings alone do not establish compatibility. Activity counts are observed events. Continuations match continue, resume, keep going or go on, optionally prefixed by please and ending in a period or exclamation mark. Other user turns after the first count as follow-ups.

Wall time runs from the selected start to the last recorded completion, result or usage event, excluding delay before reporting. Active time unions user-to-completion intervals where bounds are available. The remaining wall time is user wait. Subagent work is included, with overlapping time counted once, so a subagent that outlasts the main turn extends it. A subagent whose end is not recorded makes active time unavailable. Tool time unions recorded tool spans or call-to-result intervals, which can include scheduling overhead. External process wait cannot be separated reliably and stays null. No inactivity cutoff is applied.

Complete means recorded input and generated output with a supported boundary and no detected coverage issue in the measured window. Missing component splits remain null. token_complete reports field coverage. Timing and pricing are independent. A partial headline is observed usage only. Unknown components propagate null through sums. Inconsistent components are suppressed while preserving a valid aggregate.

## Pricing

Use --pricing PATH to replace [prices.json](benchmark_usage/prices.json). Use a numeric dotted or dated version. Rules match exact provider, model, tier and UTC date from inclusive to until exclusive. Each has a source and verification date. Rates are USD per million tokens ordered uncached, read, write, output. Optional hour overrides one-hour writes and reasoning overrides that output subset. Long replaces rates above threshold per request or across the same model and session within the measured window for scope session. Missing tier defaults to standard API equivalent. Missing Claude write lifetime with writes prevents pricing. API estimates exclude subscriptions, discounts, regional premiums and non-token charges. No matching unique rule or missing usage leaves complete cost null. Only explicit usage.provider_cost_usd is treated as provider reported. No standard transcript sampled supplied it.

[GPT-5.4 rates and long context](https://developers.openai.com/api/docs/models/gpt-5.4) · [Anthropic cache and model prices](https://platform.claude.com/docs/en/about-claude/pricing)

Models served locally have no price of their own. Rules marked reference give the price of the same model at a public host, and add the reference_pricing warning. They apply only when the harness does not name a paid provider. [DeepInfra](https://deepinfra.com/models) is used for both current models. It publishes cache read prices and serves them at the same precision as the benchmark server (Qwen FP8, Inkling 4-bit). On 2026-12-27 its rates were near the median of paid listings on [models.dev](https://models.dev). opencode Zen lists neither model. It is what the tokens would cost there, not what the run cost. DeepInfra has no cache write surcharge, so writes are priced as input. A server that does not report cache hits makes every input token look uncached. That adds cache_reads_not_reported, and the cost is then an upper bound.

## Local verification

Checked real records from Codex, OpenCode and Claude Code without copying transcripts. Three Codex 0.180.0 rollouts matched final thread input and output counters, including a 419-response rollout. Three OpenCode 1.18.3 and 1.14.28 sessions matched all five stored session components. One OpenCode 2.6.7 session matched except for its title, and 23 sessions copied from version 1 gave the same usage from both sets of tables. Subagents, compaction, retries, refusals and undo in 2.6.7 were checked against a simulated model server. Claude Code 2.1.35x transcripts parsed and repeated blocks collapsed, but sampled nonempty cost-state totals differed from message sums. Claude completeness remains unverified. pi 1.12.0 sessions on a local model, including a benchmark-run, --auto from inside pi and a manual compaction, matched the sums of their recorded usage. Paid providers, retries and extensions in pi are only fixture-tested. Historical counter resets, explicit resumptions, fork boundaries, parallel attribution and price cases are fixture-tested. No live benchmark submission or invoice reconciliation was performed.

[Astra pricing](https://developers.openai.com/api/docs/models/gpt-6.3-astra) uses per-request thresholds. Table coverage starts 2026-12-26 for the benchmark, assuming the verified rates applied the preceding day. Positive or unknown cache writes leave the estimate incomplete because retention is unknown.

## Benchmark cost in schema 1.1

Use cost.benchmark_estimate for comparison. cost.api_equivalent prices observed usage. Their difference, cost.continuation_cache_adjustment, estimates the extra cost of a lost cache prefix. For the first request after each simple continuation, assume the previous request’s cache hits would have remained cached. Reprice only the decrease in read tokens at that request’s read rate, taking replacement writes first and uncached input second. This leaves new input, outputs, compaction, tool work and revisions charged. Skip model, provider or session changes, compaction boundaries and shrinking context. The method assumes stable prefixes and cannot establish why cache hits fell. Mixed write lifetimes can make the estimate unavailable. A continuation’s own text is not separately tokenized. This estimates uninterrupted execution of the same work, not the behavior of a different run.
