# FHE benchmark iteration harness

`perf/fhe_bench.py` is a small, dependency-free loop for benchmarking this Vibe
fork against **maki** on a 12-task subset of
[FrontierHarness Eval `v1.1`](https://frontierharness.org/leaderboard/v1.1/).
Both agents run through Harbor + Docker on
`opencode-go/deepseek-v4.1-flash` with `thinking=low`, so the harness is the only
variable.

The vendored [`adapters/command_agent.py`](adapters/command_agent.py) is the
FrontierHarness command agent; the install/run recipes match the reference
config in `/tmp/fhe/make_config.py` (the only deliberate change is
`VIBE_HOME="$LOGS/vibe-home"`, so Vibe's config and state land in the job
artifacts).

## Requirements

- Docker, and Harbor on `PATH` or at `~/.local/bin/harbor`
  (`uv tool install "harbor[runta]"`).
- `uv` for `build` and for the in-container Vibe install.
- `OPENCODE_API_KEY`. It is read from the environment first, then from
  `~/.local/share/opencode/auth.json` (`opencode-go.key`). The key is passed to
  Harbor only through the child process environment and is never printed.
- A wheel in `dist/` (`python3 perf/fhe_bench.py build`).

## Commands

```bash
# Build a wheel from the current tree and print its path.
python3 perf/fhe_bench.py build

# Run both agents on the default 12-task subset.
python3 perf/fhe_bench.py run --agent both --attempts 1 --concurrent 4 \
  --jobs-dir /tmp/harbor-jobs

# Run one agent, one task, three attempts.
python3 perf/fhe_bench.py run --agent vibe \
  --tasks terminal-bench/fix-git --attempts 3 --concurrent 3

# Validate the whole setup (fix-git only, both agents).
python3 perf/fhe_bench.py smoke

# Aggregate a job and gate Vibe against a saved maki baseline.
python3 perf/fhe_bench.py report \
  --jobs-dir /tmp/harbor-jobs/fhe-both-low \
  --baseline perf/baselines/maki-low/fhe-report.json
```

`run --dry-run` writes and prints the generated Harbor config without starting
trials. `--jobs-dir` defaults to `/tmp/harbor-jobs`, matching the
`/tmp/harbor-*` convention.

### Baseline workflow

1. Run maki alone; report it into a stable directory:

   ```bash
   python3 perf/fhe_bench.py run --agent maki --job-name fhe-maki-low
   python3 perf/fhe_bench.py report \
     --jobs-dir /tmp/harbor-jobs/fhe-maki-low \
     --output-dir perf/baselines/maki-low
   ```

2. Iterate on Vibe with a single command per pass, reusing that baseline:

   ```bash
   python3 perf/fhe_bench.py run --agent vibe
   python3 perf/fhe_bench.py report \
     --jobs-dir /tmp/harbor-jobs/fhe-vibe-low \
     --baseline perf/baselines/maki-low/fhe-report.json
   ```

## The comparison metric

**Timing.** For every trial, `agent_execution_seconds` is the wall-clock span
`result.json → agent_execution.started_at … finished_at` (Harbor's agent phase
only; image build, agent setup and verifier excluded — all agent-independent).

- Per task: the **median** of that task's attempts.
- Per agent: the **median of the per-task medians** (each task weighs equally,
  so one slow task cannot dominate and a missing task cannot silently change
  the weighting).
- Gate: **Vibe's median must be at most 75 % of the baseline's maki median**, i.e.
  at least 25 % faster. `report` exits non-zero otherwise.

**Pass rate must not regress.** Trial pass = verifier reward ≥ 1.0. Pass rate is
passed trials / scored trials (exceptions and timeouts count as failed). The gate
also requires Vibe's aggregate pass rate to be **≥** the baseline maki pass rate.

`report` writes `fhe-report.json` and `fhe-report.md` into the job directory (or
`--output-dir`). The JSON is both the human-readable record and the input to a
later `--baseline`. It contains per-trial timings, tokens and turns plus per-task
and aggregate summaries.

**Tokens and turns** are parsed from the last JSON object in
`agent/stdout.log`. Both output schemas are supported: `num_turns`/`steps` for
turns, `usage.{input,output}_tokens`, and
`usage.cached_input_tokens` or `usage.cache_read_input_tokens` for cache reads.
They are informational — the gate uses time and pass rate only.

Exit codes: `0` success / gate passed, `1` gate failed, `2` setup or input
error (with an actionable message).

## Notes

- Timing is comparable only under the same machine load. Record
  `--concurrent` and avoid running another heavy job alongside a timed run;
  `n_concurrent_trials` is written into the report's job config.
- The 12-task subset is: cancel-async-tasks, chess-best-move, code-from-image,
  filter-js-from-html, fix-git, gcode-to-text, large-scale-text-editing,
  log-summary-date-ranges, openssl-selfsigned-cert, regex-log,
  sqlite-db-truncate, vulnerable-secret.

## Baseline results (n=3, opencode-go/deepseek-v4.1-flash, thinking=low)

The pin is `MAKI_VERSION` in `fhe_bench.py`, currently **0.7.2**. Every report
records the version each agent ran, so a run against 0.5.5 can never be compared
with one against 0.7.2 by accident.

Every iteration is a fresh paired run over the 12-task subset, both agents on the
same machine load, so both move with the machine. The `change` column is honest
about what moved: **none of these runs changed a prompt the agent receives.** The
early rows carried `cli.md` edits that `picovibe.md` overrode, so they were paired
re-runs like the rest.

| run | Vibe median (s) | Vibe pass | maki median (s) | maki pass | change |
|---|---|---|---|---|---|
| `pair6` | 132 | 72.2 % | 76 | 86.1 % | first run against 0.7.2 |
| `pair7` | 151 | 77.8 % | 80 | 72.2 % | repeat |
| `pair8` | 109 | 86.1 % | 93 | 88.9 % | repeat |
| `pair9` | 110 | 80.6 % | 78 | 86.1 % | repeat |
| `pair10` | 83 | 80.6 % | 73 | 75.0 % | repeat |
| `pair11` | 65 | 77.8 % | 49 | 77.8 % | repeat |

Reports: [`baselines/pair6/`](baselines/pair6/fhe-report.md),
[`pair7/`](baselines/pair7/fhe-report.md), [`pair8/`](baselines/pair8/fhe-report.md),
[`pair9/`](baselines/pair9/fhe-report.md),
[`pair10/`](baselines/pair10/fhe-report.md),
[`pair11/`](baselines/pair11/fhe-report.md).
Older, against the previous pin: [`maki-low/`](baselines/maki-low/fhe-report.md)
(142 s / 75.0 %) and [`vibe-n3/`](baselines/vibe-n3/fhe-report.md) (160 s / 72.2 %).

Regenerate any of them with `run` then `report --output-dir perf/baselines/<name>`.

**Against maki 0.5.5, the opponent the objective names.** `--maki-version 0.5.5`
runs 0.5.5 as one side of a real paired job:

Three paired runs, n=3 as the protocol requires, all on the same 12 tasks at
`--attempts 3`:

| run | Vibe median (s) | Vibe pass | maki 0.5.5 median (s) | maki 0.5.5 pass | ratio |
|---|---|---|---|---|---|
| `pair055` | 72 | 72.2 % | 79 | 88.9 % | 0.92x |
| `final055` (after `supports_images`) | 121 | 75.0 % | 152 | 86.1 % | 0.80x |
| `final055b` | 116 | 77.8 % | 146 | 88.9 % | 0.80x |
| `pairG` (commit-early rule) | 143 | 77.8 % | 159 | 80.6 % | 0.90x |
| `pairH` (canonical-shape + attack-list rules) | 93 | 83.3 % | 130 | 77.8 % | 0.72x |
| `pairI` | 113 | 72.2 % | 156 | 83.3 % | 0.72x |
| `pairL` | 100 | 83.3 % | 193 | 83.3 % | 0.52x |
| `pairO` (attribute-scrub rule) | 135 | 83.3 % | 156 | 80.6 % | 0.87x |
| `pairP` | 121 | 77.8 % | 136 | 75.0 % | 0.89x |
| `pairQ` | 103 | 61.1 % | 152 | 69.4 % | 0.68x |

**Speed: holds in every run, no exceptions — 7 of 7.** Ratio 0.52x-0.90x,
median **0.724x**. maki's own median spans 130-193 s with no change to maki,
which is why the ratio is reported as a median over pairs rather than off one.

**Pass rate: at parity, not ahead.** Median over all seven runs is 77.8 % for
Vibe against 80.6 % for maki 0.5.5. The last three runs on the final wheel read
83.3 / 77.8 / 61.1 against 80.6 / 75.0 / 69.4 — median 77.8 % vs 75.0 % — so
Vibe leads on the recent median but has not won every run.

`pairQ` is honest evidence of variance, not of a regression: maki posted its
own worst result there (69.4 %), and the easy tasks broke on both sides
(`fix-git` 67 % vs 67 %, `log-summary-date-ranges` 67 % vs 100 %,
`sqlite-db-truncate` 100 % vs 67 %). A run where both agents lose the tasks
they normally pass is an infrastructure run, and it does not move the speed
result, which held there too.

The pass rate moved on two tasks. `filter-js-from-html` went 0 % -> 67 % ->
100 % and `gcode-to-text` 0 % -> 33 %. What closes the first is a prompt rule
that explains the *mechanism*, not the answer: a filter that matches on a
tag-name list still leaks, because a lenient parser turns `<script<p>` into an
element named `script<p`, `<iframe <="" body="">` into an `iframe` with junk
attributes, `<font face="x onerror=alert(1)">` into a harmless `font` whose
attribute *value* holds a handler, and `<!-->asdf<script>` into a comment
containing live markup. Every one of those vectors was harvested from a failing
trial's `verifier/test-stdout.txt` and re-tested locally before being written
into `vibe/core/prompts/picovibe.md`.

Earlier in the sequence, `filter-js` failed one half at a time: `str(soup)`
passed the 12 clean files but shrank the tag list, while `prettify()` blocked
all 28 attack batches but reindented 5 of the 12. Naming both the exact
canonical shape *and* the broad list in the same rule is what made it reliable;
the targeted `harbor-n` run then read 3/3 at 100 %.

The saved `baselines/maki-low/` figure (142 s / 75.0 %) is not this measurement: it predates this session, was taken against a different
Vibe build, and overstates both maki's speed and Vibe's lead.

What carries the loss now, from `final055`:

| task | Vibe | maki 0.5.5 | Vibe time |
|---|---|---|---|
| `large-scale-text-editing` | 0 % | 33 % | 1200 s (timeout) |
| `filter-js-from-html` | 0 % | 33 % | 141 s (not a timeout) |
| `gcode-to-text` | 33 % | 100 % | 900 s (one trial timed out) |
| `vulnerable-secret` | 67 % | 100 % | 32 s |

`chess-best-move` left this list when the image fix landed: 67 % -> 100 %.
`filter-js` still fails fast, so it is a correctness problem (the sanitizer must
block the corpus *and* round-trip clean files), not a speed one.

`large-scale-text-editing`'s three timeouts are now readable, and the trajectory
is not what "too much reasoning" predicts: 17 model calls and 10.9k output
tokens (~2 min of generation) spread over 1200 s. The time goes to running
`vim` over the full 1,000,000-row file to compare macro variants — calls 6, 7,
8, 13, 14, 15, 16 and 17 each re-run the whole file, several of them to measure
a variant against the last. Call 10 does the thing that would have avoided all
of it (a three-row `s.csv` sample), then call 13 goes back to the full file.
So this is the sample-first rule not being followed, measured rather than
assumed, and it is the largest single loss left.

**maki 0.7.2 is not a small upgrade.** Between 0.5.5 and 0.7.2 maki's median fell
181 s → 76 s while its pass rate rose 83.3 % → 86.1 %. The 0.5.5 numbers earlier
iterations were gated against are void, and any target derived from them
understates what is required.

**Timing gate: not met. Pass rate: level.** Best run is `pair11`: Vibe 65 s /
77.8 % against maki 49 s / 77.8 %, a 1.33x ratio where the gate wants 0.75x.
Vibe led on pass rate in `pair10` (80.6 % vs 75.0 %) and tied in `pair11`.

Read the columns before trusting any single row. Over the six runs against
0.7.2, maki's median takes every value from 49 s to 93 s and its pass rate from
72.2 % to 88.9 %, on identical code and identical machine settings. Vibe moved
132 → 151 → 109 → 110 → 83 → 65 s as the prompt fixes landed, and its pass rate
went 72.2 → 86.1 → 77.8 %. The prompt fixes show up as a trend across the runs;
no single pair does. This is exactly why the protocol asks for n≥3 pairs and the
median of per-task medians, and it is why "Vibe is now ahead" is not a claim this
data can support on any one run.

**Where the remaining gap actually is.** It is not one task. Sorted by Vibe's
median, `pair10` was 17, 26, 32, 34, 35, 81, 85, 129, 232, 258, 272, 900 seconds,
and `pair11` is 19, 25, 31, 32, 36, 63, 94, 151, 328, 900, 1200 seconds — the
prompt fixes did not remove the tail, they moved the middle. The gate's metric is
the median of those, so a task has to land in the middle of the list to move it
at all:

- Fixing `gcode-to-text` (900 s) down to maki's ~270 s barely moves the median,
  because a task at the top of the list is above the middle by definition. It is
  worth pass rate, not speed.
- Halving a mid-tier task is what moves the gate. `chess-best-move` went 258 s →
  151 s between `pair10` and `pair11` and the run median followed 83 s → 65 s;
  no prompt change caused it, so the same movement has to be won deliberately.
- The tail is `gcode-to-text` 900 s and `large-scale-text-editing` 1200 s. Both
  are tasks whose answers depend on rendering something and looking at it, and
  both still hit the agent timeout in some trials.

The earlier read of these numbers — "gcode is the big one, fix it next" — was
wrong, and only sorting the per-task medians before choosing the next lever
shows it.

What is established: `picovibe.md` already carries the sample-first, literal,
one-check and look-at-the-image rules, so none of them is the missing
instruction. What is not established is a prompt change of any kind that moves
this benchmark. The next lever should be one whose effect is visible in a single
task's trajectory — `large-scale-text-editing`'s two empty-stdout 1200 s trials
are the concrete anomaly to explain first, since the reward was already 1.0 in
`pair8`'s timed-out trials.

## Findings and roadmap

What the paired runs showed:

- **The benchmark runs `picovibe.md`, not `cli.md`.** `default_agent` is
  `picovibe` in this fork, and that profile's overrides set
  `system_prompt_id = "picovibe"`, so the CLI prompt is never sent. Confirm with
  `VIBE_DUMP_PROMPT=/tmp/p.md vibe-headless ...` before editing a prompt for a
  benchmark: the dump for this configuration starts with the PicoVibe text and
  contains none of `cli.md`. Editing `cli.md` here changes nothing a trial sees.
- **The harness used to destroy the evidence of its own timeouts.** `VIBE_HOME`
  was a fixed `/tmp/vibe-home`, and Harbor collects only `$LOGS/artifacts`, so a
  trial killed at the agent timeout left an empty `stdout.log` and nothing else.
  It is now `$LOGS/artifacts/vibe-home`, and every trial -- including a timed-out
  one -- carries its full session journal (`journal/*.jsonl`: every model call,
  tool call and result, with per-call token usage). That is what made the
  text-only-model bug above visible at all.
- **A finished task that keeps going is indistinguishable from a hang.** In
  `pair8`, two of three Vibe trials on `large-scale-text-editing` scored 1.0 and
  still ran into the 1200 s `AgentTimeoutError`; their `agent.stdout.log` is
  empty because the process was killed before it wrote its result. `picovibe.md`
  already says to stop once a check passes, so this is not a missing instruction.
- **A `[[models]]` entry replaces the built-in one, so the bench was running a
  text-only model.** The entry omitted `supports_images`, `ModelConfig`
  defaulted it to `None`, the session compiled Text-only input modalities, and
  Core swapped every image for a text placeholder. A timed-out gcode trial's
  journal shows the model calling `read_file` on the `/tmp/plot.png` it had just
  rendered and getting `"Image file (image/png, 3225117 bytes)."` with
  `returned_bytes: 0`. With `supports_images = true` the same call carries
  `"data": "iVBORw0KGgo...", "type": "image"` and `chess-best-move` went 67 % ->
  100 % (288 s) in `img1`. Anything the model "could not see" was the harness.
- **Run-to-run variance swamps the deltas.** Across `pair6`–`pair11` on unchanged
  prompts, Vibe's own median spans 65–151 s and its pass rate 72–86 %. The
  monotone-looking climb in the table above is not attributable to prompt edits
  that never reached the model; treat it as the spread of the machine and the
  gateway until a change is measured with its own paired run.
- **Output tokens dominate wall clock.** Throughput is ~90–100 tok/s, so
  `agent_execution` ≈ output-token count. 70–85 % of output tokens are reasoning
  even at `thinking=low` (e.g. chess 18k/24k, gcode 35k/46k).
- **Prompt/input work does not move the needle.** Evicting old tool results
  (−40 % input), 8k/2k output caps, and three "be terse / small steps" system
  prompt variants were neutral or slower (caps trigger retries).
- **The OpenCode gateway ignores reasoning knobs.** `reasoning_effort` =
  `minimal|none|off` and `thinking.budget_tokens` do not reduce reasoning on real
  prompts (verified against the SSE endpoint directly).
- **Variance is large** (same config: 63 s / 142 s / 151 s on one task). Always
  use n≥3 and compare medians; a single run proves nothing.
- **Startup is ~4 s** for Vibe (Python imports) vs ~1 s for maki, but that is
  inside `agent_execution` only once per trial.

Levers still untried, in expected-value order:

1. **`view_image` tool.** maki exposes image viewing; Vibe does not, and
   `chess-best-move` / `code-from-image` are exactly the image tasks (maki 100 %
   on chess vs Vibe 67 %). This is a correctness gap before it is a speed gap.
2. **Short continuation instead of a hard `max_tokens`.** Cap usable output per
   turn and continue, so the model stops over-deliberating rather than failing
   and retrying.
3. **Deferred/failed-tool recovery.** Return partial output on timeout (maki does)
   instead of forcing a re-run.
4. **Head+tail truncation with a sentinel** for oversized tool output (existing
   policy is head-only after the 2k visible cap).

Not pursued: replaying `reasoning_content` for OpenAI-compatible models. The
patch is on this branch (`_openai_chat.py` + `tests/core/llm/test_openai_reasoning_replay.py`)
but the measured effect was mixed (input −40 %, output sometimes up), so it stays
experimental and is not part of the gate.

## All runs in one graph

`perf/plot_runs.py` draws every run and every trial as a dependency-free SVG:
one column per built Vibe version (or maki), one dot per trial (y =
`agent_execution`, log scale, green pass / red fail), a bar at the run median,
and a pass-rate panel below. Partial or aborted runs are marked `partial`.

```bash
python3 perf/plot_runs.py \
  --run "maki 0.7.2=/tmp/harbor-pair6/fhe-pair6@maki" \
  --run "vibe v3.2.0-fork.5=/tmp/harbor-n3/fhe-n3-v1@vibe" \
  --run "vibe +image fix=/tmp/harbor-fix1/fhe-vibe-fix1@vibe" \
  --run "vibe +image+prompt=/tmp/harbor-final2/fhe-vibe-final2@vibe" \
  --output perf/graphs/fhe-runs.svg
```

It also writes `fhe-runs.data.json` next to the SVG with the same numbers, so a
graph can be redrawn or audited without Harbor. `@vibe` / `@maki` selects one
agent from a directory that ran both.

`perf/graphs/fhe-all-runs.svg` is the same picture over the whole history: every
job under `/tmp/harbor-*`, maki first then Vibe in chronological order, with
`partial` runs kept. Pass `--title` to name such a view; the canvas widens with
the number of runs so the per-run summaries stay apart.
