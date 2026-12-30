# Publishing a benchmark run

Runs made with `benchmark-run` need no reporting prompt. Usage is measured into `usage.json` when the agent exits. Publish later, from a separate session, so that the agent being tested never sees other results.

1. Finish all the runs, then `benchmark-stash restore`. `benchmark-import RUN...` adds their sessions to your normal history, if you want them there.
2. Choose the run to publish for each model by a rule set beforehand, such as the median cost.
3. In the benchmark repository, start a normal session and send the prompt below with RUN and BRANCH filled in. BRANCH is `<model-name>-<effort-level>`.

```text
Publish the benchmark run in RUN as BRANCH.

Do not change, fix or improve the game.

Check the rates in RUN/usage.json (benchmark-usage --print-pricing) against the
provider's current official API pricing for the exact model, as they applied on
the run date: tier, cache reads and writes, reasoning and long-context
thresholds. If they are missing or outdated, save a corrected copy of the table
with source URLs, verification date and a new numeric version, and measure again:

  CLAUDE_CONFIG_DIR=RUN/config CODEX_HOME=RUN/config \
    PI_CODING_AGENT_DIR=RUN/config XDG_DATA_HOME=RUN/config/data \
    benchmark-usage --harness HARNESS \
    --cwd RUN/work --through-session-end \
    --pricing prices.json --output verified-usage.json

Publish that table alongside the report. Never guess rates or edit the output
JSON. For a model that was served locally, check the reference rule against that
host's current price instead, and label the cost on the card as the hosted price,
naming the host. With a cache_reads_not_reported warning, show it as "up to".
If there is no price at all, show the cost as unavailable.

Commit the contents of RUN/work to a new branch named BRANCH. On results, add
the game as BRANCH.html with external assets in BRANCH/, and the final report,
unmodified, as BRANCH.usage.json. Add a linked card to index.html following the
existing ones, with model, effort and a representative screenshot.

Show four figures on the card: download size including game assets, active
generation time, generated tokens including reasoning, and estimated
uninterrupted API cost in USD (cost.benchmark_estimate). Put the observed API
equivalent and continuation adjustment in the breakdown. Keep partial labels and
warnings, and show unavailable for missing figures. Preserve existing
submissions.

Never commit anything from RUN/config, or usage.audit.json. They hold the
transcript, private details and possibly a login.

Show me the card before pushing.
```

## Runs made without benchmark-run

Send this in the same session once the game is finished, then publish as above.

```text
[BENCHMARK_REPORT]

Run `benchmark-usage --auto --require-report --output usage.json` in this
session. Retry if the marker has not been saved yet. Do nothing else.
```
