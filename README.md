# benchmark-usage 1.0

Offline Python 3.9+ CLI. No runtime dependencies, inference, network access or tokenization. Run directly from this checkout or install with `python3 -m pip install .` in a virtual environment. For offline installs with setuptools 61+ and wheel already available use `--no-build-isolation --no-index`. Put the executable on the benchmark agents' PATH.

## Quick start

Use a fresh session per game. Start the generation message with `[BENCHMARK_START]` followed by whitespace and the task. Continue or revise in the same session. Send the `[BENCHMARK_REPORT]` prompt separately, or use `benchmark-run`, which needs none. See [publishing](REPORT.md). The marker must be the first non-whitespace text of a genuine user message. Quoted lines, code fences, assistant text and tool results cannot trigger it. A literal marker pasted at the very start of a user message is indistinguishable from an instruction.

```sh
./benchmark-usage --session-file tests/fixtures/codex.jsonl
./benchmark-usage --auto --before-current-prompt --require-report --output usage.json
./benchmark-usage --harness codex --session SESSION_ID --json
./benchmark-usage --harness claude --session-file PATH --audit local.audit.json
./benchmark-usage --harness opencode --session SESSION_ID --root /path/to/opencode.db
./benchmark-usage --harness pi --session SESSION_ID
./benchmark-usage --harness claude --cwd "$PWD" --start-id FIRST --end-id REPORT
./benchmark-usage --session-file export.json --start-time 2026-06-01T00:00:00Z --end-time 2026-06-01T01:00:00Z
python3 -m unittest discover -s tests
```

JSON is the default. Output and audit files must be new. Errors exit nonzero. Partial and unavailable reports are valid JSON results. Check headline.complete and accounting.status before ranking. Never attach the private audit. It contains session and request IDs, bounds, duplicate and exclusion decisions, normalized operands, counters, intervals and price calculations. The public result restricts model names to recognized patterns and drops arbitrary metadata. Timestamps and public model names remain visible. This is local measurement, with no proof against deliberate tampering.

## Isolated runs

`benchmark-run` starts each attempt in a new clone holding only main, with an empty Claude Code, Codex, pi or OpenCode configuration, and measures usage when the session exits. For pi, models.json, mcp.json, installed packages and the compaction settings are copied in, so that it has its usual local models, MCP servers and skills. Other pi settings are not. OpenCode gets its own XDG config, data and state folders, which programs started by the agent also see, and does not read Claude Code's skills and instructions. Give its API key in the environment, as in `OPENROUTER_API_KEY=... benchmark-run NAME -- opencode --model openrouter/deepseek/deepseek-v4.1-flash`. The full screen interface of OpenCode 2 has no --model, so benchmark-run turns that into a setting. No reporting prompt is needed. It refuses to start while `benchmark-stash check` finds earlier runs that the agent could read.

Hiding OpenCode's database also hides the logins in it until it is restored. Stop its background server first with `opencode service stop`.

`benchmark-stash hide` moves those into an encrypted disk image and `restore` moves them back. Originals are only removed once the copies have been read back and compared. Restore never overwrites anything. There is no way back without the passphrase. List what to hide in `~/.config/benchmark-usage/stash-paths`, one path per line, with ~ and wildcards allowed.

```sh
git -C ~/GTP bundle create ~/task.bundle main     # holds only main
benchmark-stash hide
benchmark-run --repo ~/task.bundle NAME -- claude --model MODEL --effort LEVEL
benchmark-stash hide                              # before the next run
benchmark-stash restore                           # when all are done
```

`benchmark-run --resume RUN` opens the session of an earlier run again, with the same configuration and command, and measures all of it when it exits. RUN is the run's folder, or its name in `~/runs`. Give a command after `--` to use other options. Earlier measurements are kept as `before-TIME.usage.json`. API keys given in the environment have to be given again. A run cannot be resumed after its folder has been moved, so not from an `--archive` folder. Other runs must be hidden as usual:

```sh
benchmark-stash restore ~/runs/RUN                # if it is hidden
benchmark-stash hide --keep ~/runs/RUN            # if others are not
benchmark-run --resume RUN
```

`benchmark-import RUN...` copies the sessions of runs to where the agent normally keeps them, so that they are listed, can be resumed and count towards usage there. The run keeps its own copy for measuring and resuming. Import again after resuming a run to add what is new, except with OpenCode, where the imported session has to be deleted first. A session that was continued in both places is refused. Later runs could read imported sessions, so it warns if `benchmark-stash` would not hide them.

`uv tool install .` installs all four commands. For a firmer boundary run the agent as a separate macOS user, with an `--archive` folder of mode 1733 owned by you.

## Selection and boundaries

Auto uses CODEX_THREAD_ID or CODEX_SESSION_ID, CLAUDE_SESSION_ID or OPENCODE_SESSION_ID, or PI_SESSION_ID with PI_SESSION_FILE, when provided. Otherwise specify a session or a directory that resolves to one root. Multiple matches fail. Use --root with a harness to replace its storage root. Session selection by ID under the full root gives the best child coverage. Direct JSONL files are isolated except adjacent Claude subagent files.

Start is inclusive and end exclusive. IDs select user or request records. Timestamps need a UTC offset. A report marker caps the window even with an explicit later end. Without a start marker the tool uses the first user message and flags ambiguous follow-ups. Multiple starts need explicit selection. For historical data use IDs, dates, --before-current-prompt (last recorded user, flagged for verification), or --through-session-end only for generation-only archives. Otherwise an unconfirmed end is partial. With --require-report retry after storage flushes if the marker is missing. JSONL reads stop at the initial byte length. Malformed records inside the window flag incomplete coverage. SQLite uses a read-only transaction including committed WAL data.

Same-log resumes need no flag. Append --resume-file PATH in chronological order for each known continuation. Only supply verified continuations. Replayed IDs are deduplicated. ID-less overlap cannot reliably be removed. Independent forks are never followed as continuations. For copied history set the start explicitly after the branch. Use --parent-includes-agents only with evidence the parent usage already includes children. Repeat --model for exact model filters on requests, tokens and cost. Activity other than request count and elapsed time cover the task window. Side conversations within that window cannot be classified automatically.

## Publication

[Schema](usage.schema.json) · [Sample](examples/usage.json) · [Formatter](examples/formatter.mjs) · [Accounting notes](ACCOUNTING.md)

Call formatUsage(report) to obtain headline and details pairs. Use textContent on a button and a popover available on hover, focus and tap. Preserve partial labels. No website was present in this checkout.

Schema 1.1 adds an uninterrupted cost estimate. Call formatUsage(report, downloadBytes) and render all four metrics on the card. Use cost.benchmark_estimate for the headline and cost.api_equivalent for the observed usage breakdown. See ACCOUNTING.md for assumptions. Run `benchmark-usage --print-pricing > prices.json` to start a local pricing update. The prior schema remains in usage-1.0.schema.json.
