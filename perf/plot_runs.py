#!/usr/bin/env python3
"""Plot every FHE run and trial as a dependency-free SVG.

Each x position is one run (a built Vibe version, or maki). Every trial is a
dot: y is its ``agent_execution`` duration, colour is pass/fail. A horizontal
bar marks the run's median, and the footer repeats the median, pass rate and
trial count. The bottom panel draws the pass rate as bars, so both axes of the
gate (speed and correctness) are visible in one image.

Usage:
    python3 perf/plot_runs.py \
      --run "maki=/tmp/harbor-low/fhe-maki-low@maki" \
      --run "v3.2.0 baseline=/tmp/harbor-n3/fhe-n3-v1@vibe" \
      --run "thinking=off=/tmp/harbor-off/fhe-vibe-off@vibe" \
      --run "image fix=/tmp/harbor-fix1/fhe-vibe-fix1@vibe" \
      --run "image+prompt=/tmp/harbor-final2/fhe-vibe-final2@vibe" \
      --output perf/graphs/fhe-runs.svg

A run path is the Harbor job directory holding ``<trial>/result.json``.
``@vibe`` / ``@maki`` filters trials when a directory holds both agents.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import html
import json
import math
from pathlib import Path
import statistics

WIDTH = 1560
HEIGHT = 1080
LEFT = 92
RIGHT = 36
TOP = 96
PLOT_BOTTOM = 720
BAR_TOP = 790
BAR_BOTTOM = 980

Y_MIN = 8.0
Y_MAX = 1600.0
FULL_RUN_TRIALS = 12 * 3

PASS_COLOR = "#2e7d32"
FAIL_COLOR = "#c62828"
MAKI_COLOR = "#1565c0"
GRID_COLOR = "#d0d7de"
TEXT = "#1f2328"
MUTED = "#57606a"


@dataclass
class Trial:
    run: str
    task: str
    harness: str
    seconds: float | None
    passed: bool | None


@dataclass
class Run:
    label: str
    path: Path
    harness: str | None
    trials: list[Trial] = field(default_factory=list)

    @property
    def timed(self) -> list[Trial]:
        return [t for t in self.trials if t.seconds is not None]

    @property
    def scored(self) -> list[Trial]:
        """Every trial counts; an exception or timeout is a failed trial."""
        return [t for t in self.trials if t.seconds is not None or t.passed is not None]

    @property
    def median(self) -> float | None:
        """Median of per-task medians: the gate's metric, one task one vote."""
        by_task: dict[str, list[float]] = {}
        for trial in self.timed:
            if trial.seconds is not None:
                by_task.setdefault(trial.task, []).append(trial.seconds)
        medians = [statistics.median(values) for values in by_task.values()]
        return statistics.median(medians) if medians else None

    @property
    def pass_rate(self) -> float | None:
        scored = self.scored
        if not scored:
            return None
        return sum(1 for t in scored if t.passed is True) / len(scored)

    @property
    def passed(self) -> int:
        return sum(1 for t in self.scored if t.passed is True)


def parse_run(spec: str) -> Run:
    """``LABEL=PATH[@vibe|@maki]``."""
    label, _, raw = spec.rpartition("=")
    if not raw:
        raise SystemExit(f"run needs LABEL=PATH[@harness], got: {spec}")
    harness = None
    if "@" in raw:
        raw, harness = raw.rsplit("@", 1)
    return Run(label=label.strip(), path=Path(raw).expanduser(), harness=harness)


def trial_seconds(result: dict) -> float | None:
    execution = result.get("agent_execution") or {}
    started, finished = execution.get("started_at"), execution.get("finished_at")
    if not started or not finished:
        return None
    try:
        start = datetime.fromisoformat(started)
        end = datetime.fromisoformat(finished)
    except ValueError:
        return None
    return (end - start).total_seconds()


def trial_passed(result: dict) -> bool | None:
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    reward = rewards.get("reward")
    if reward is None:
        return None
    return float(reward) >= 1.0


def load_trials(run: Run) -> None:
    if not run.path.is_dir():
        print(f"skip missing run path: {run.path}")
        return
    for result_path in sorted(run.path.glob("*/result.json")):
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        task = result.get("task_name")
        if not task:
            continue
        config_path = result_path.parent / "config.json"
        try:
            config_text = config_path.read_text(encoding="utf-8")
        except OSError:
            config_text = ""
        harness = ""
        marker = '"harness": "'
        position = config_text.find(marker)
        if position >= 0:
            rest = config_text[position + len(marker) :]
            harness = rest.split('"', 1)[0]
        if run.harness and harness != run.harness:
            continue
        run.trials.append(
            Trial(
                run=run.label,
                task=task.split("/")[-1],
                harness=harness,
                seconds=trial_seconds(result),
                passed=trial_passed(result),
            )
        )


def y_position(seconds: float) -> float:
    bounded = min(max(seconds, Y_MIN), Y_MAX)
    ratio = (math.log10(bounded) - math.log10(Y_MIN)) / (
        math.log10(Y_MAX) - math.log10(Y_MIN)
    )
    return PLOT_BOTTOM - ratio * (PLOT_BOTTOM - TOP)


def text(
    x: float,
    y: float,
    value: str,
    *,
    size: int = 13,
    color: str = TEXT,
    anchor: str = "start",
    weight: str = "normal",
    rotate: float | None = None,
) -> str:
    transform = f' transform="rotate({rotate} {x:.1f} {y:.1f})"' if rotate else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="ui-monospace,SFMono-Regular,'
        f'Menlo,monospace" font-size="{size}" fill="{color}" text-anchor="{anchor}" '
        f'font-weight="{weight}"{transform}>{html.escape(value)}</text>'
    )


def dot(cx: float, cy: float, color: str) -> str:
    return (
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.2" fill="{color}" '
        f'fill-opacity="0.78" stroke="white" stroke-width="0.8"/>'
    )


def build_svg(
    runs: list[Run],
    maki_median: float | None,
    *,
    title: str | None = None,
    width: int | None = None,
) -> str:
    usable = [run for run in runs if run.trials]
    if not usable:
        raise SystemExit("no trials found for any run")

    # A complete history holds many more runs than the curated gate view, so the
    # canvas grows with them instead of squeezing the columns.
    width = width or max(WIDTH, LEFT + RIGHT + 110 * len(usable))
    step = (width - LEFT - RIGHT) / max(len(usable), 1)
    centers = [LEFT + step * (index + 0.5) for index in range(len(usable))]
    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{HEIGHT}" '
        f'viewBox="0 0 {width} {HEIGHT}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    parts.append(
        text(
            LEFT,
            42,
            title
            or (
                "Vibe vs maki - FrontierHarness Eval v1.1, 12 tasks, n=3, "
                "deepseek-v4.1-flash, thinking=low"
            ),
            size=19,
            weight="bold",
        )
    )
    parts.append(
        text(
            LEFT,
            66,
            "Each dot is one trial's agent_execution time (log scale). "
            "Green = pass, red = fail. Bar = run median.",
            size=13,
            color=MUTED,
        )
    )

    # y grid
    for tick in (10, 30, 60, 120, 300, 600, 1200):
        y = y_position(tick)
        parts.append(
            f'<line x1="{LEFT}" y1="{y:.1f}" x2="{width - RIGHT}" y2="{y:.1f}" '
            f'stroke="{GRID_COLOR}" stroke-width="0.8"/>'
        )
        parts.append(
            text(LEFT - 12, y + 4, f"{tick}s", size=12, color=MUTED, anchor="end")
        )

    if maki_median:
        target = maki_median * 0.85
        for value, label, color in (
            (maki_median, f"maki median {maki_median:.0f}s", MAKI_COLOR),
            (target, f"target -15% {target:.0f}s", MUTED),
        ):
            y = y_position(value)
            parts.append(
                f'<line x1="{LEFT}" y1="{y:.1f}" x2="{width - RIGHT}" y2="{y:.1f}" '
                f'stroke="{color}" stroke-width="1.4" stroke-dasharray="7 5" '
                f'stroke-opacity="0.75"/>'
            )
            parts.append(
                text(width - RIGHT, y - 6, label, size=12, color=color, anchor="end")
            )

    # pass-rate panel background
    parts.append(
        f'<line x1="{LEFT}" y1="{BAR_TOP}" x2="{width - RIGHT}" y2="{BAR_TOP}" '
        f'stroke="{GRID_COLOR}" stroke-width="1"/>'
    )
    parts.append(
        text(LEFT - 12, BAR_TOP + 5, "100%", size=12, color=MUTED, anchor="end")
    )
    parts.append(
        text(LEFT - 12, BAR_BOTTOM + 5, "0%", size=12, color=MUTED, anchor="end")
    )
    parts.append(text(LEFT, BAR_TOP - 12, "Pass rate", size=13, weight="bold"))

    for run, center in zip(usable, centers, strict=True):
        # trials
        for trial_index, trial in enumerate(run.timed):
            if trial.seconds is None:
                continue
            # deterministic jitter spread over the column width
            count = max(len(run.timed), 1)
            offset = ((trial_index + 0.5) / count - 0.5) * step * 0.55
            color = (
                MAKI_COLOR
                if run.harness == "maki"
                else (PASS_COLOR if trial.passed else FAIL_COLOR)
            )
            parts.append(dot(center + offset, y_position(trial.seconds), color))

        median = run.median
        if median is not None:
            y = y_position(median)
            parts.append(
                f'<line x1="{center - step * 0.34:.1f}" y1="{y:.1f}" '
                f'x2="{center + step * 0.34:.1f}" y2="{y:.1f}" '
                f'stroke="{TEXT}" stroke-width="2.4"/>'
            )

        rate = run.pass_rate
        bar_height = 0.0 if rate is None else rate * (BAR_BOTTOM - BAR_TOP)
        bar_color = MAKI_COLOR if run.harness == "maki" else PASS_COLOR
        parts.append(
            f'<rect x="{center - step * 0.26:.1f}" y="{BAR_BOTTOM - bar_height:.1f}" '
            f'width="{step * 0.52:.1f}" height="{bar_height:.1f}" '
            f'fill="{bar_color}" fill-opacity="0.55"/>'
        )

        # x label, rotated to stay readable
        parts.append(
            text(center, PLOT_BOTTOM + 18, run.label, size=12, anchor="end", rotate=-32)
        )

        summary = []
        if median is not None:
            summary.append(f"med {median:.0f}s")
        if rate is not None:
            summary.append(f"{rate * 100:.0f}% ({run.passed}/{len(run.scored)})")
        parts.append(
            text(center, BAR_BOTTOM + 26, " · ".join(summary), size=12, anchor="middle")
        )
        if len(run.scored) < FULL_RUN_TRIALS:
            parts.append(
                text(
                    center,
                    BAR_BOTTOM + 44,
                    "partial",
                    size=11,
                    color=MUTED,
                    anchor="middle",
                )
            )

    # legend
    legend_y = 42
    for offset, label, color in (
        (0, "pass", PASS_COLOR),
        (80, "fail", FAIL_COLOR),
        (160, "maki", MAKI_COLOR),
    ):
        x = width - RIGHT - 230 + offset
        parts.append(dot(x, legend_y, color))
        parts.append(text(x + 10, legend_y + 4, label, size=12))

    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run",
        action="append",
        required=True,
        help="LABEL=PATH[@vibe|@maki]; repeat once per run, in x order",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--title",
        default=None,
        help="heading drawn on the graph (default: the 12-task gate view)",
    )
    parser.add_argument(
        "--maki-median",
        type=float,
        default=None,
        help="reference maki median in seconds (default: median of maki runs)",
    )
    args = parser.parse_args()

    runs = [parse_run(spec) for spec in args.run]
    for run in runs:
        load_trials(run)

    maki_median = args.maki_median
    if maki_median is None:
        maki_runs = [run.median for run in runs if run.harness == "maki" and run.median]
        maki_median = statistics.median(maki_runs) if maki_runs else None

    svg = build_svg(runs, maki_median, title=args.title)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(svg, encoding="utf-8")

    data = {
        "maki_median": maki_median,
        "runs": [
            {
                "label": run.label,
                "path": str(run.path),
                "harness": run.harness,
                "median_seconds": run.median,
                "pass_rate": run.pass_rate,
                "passed": run.passed,
                "scored": len(run.scored),
                "trials": [
                    {
                        "task": trial.task,
                        "seconds": trial.seconds,
                        "passed": trial.passed,
                    }
                    for trial in run.trials
                ],
            }
            for run in runs
        ],
    }
    data_path = args.output.with_suffix(".data.json")
    data_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.output} and {data_path}")
    for run in runs:
        median = f"{run.median:.0f}s" if run.median else "-"
        rate = f"{run.pass_rate * 100:.0f}%" if run.pass_rate is not None else "-"
        print(
            f"  {run.label}: {median}, {rate} ({run.passed}/{len(run.scored)}), {len(run.trials)} trials"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
