"""Ablation switches used by the benchmark runs.

``VIBE_ABLATE`` holds a comma-separated list of module names. Unset, every
switch is off and the CLI behaves exactly as configured. The switches exist so
a benchmark can turn one module off at a time without editing files between
runs, and they are read each time they are asked rather than cached, so a
long-lived process still sees the environment it was started with.

The switches the code reads:

``no-batch-tools``
    PicoVibe drops ``read_files``, ``index``, ``glob`` and ``multiedit``.
``skills`` / ``plugins``
    PicoVibe drops its skills / plugins.
``mcp``
    PicoVibe drops the MCP servers and the ``notion_*`` tool glob.
``no-short-reasoning`` / ``no-one-check`` / ``no-efficiency``
    The PicoVibe prompt loses its short-reasoning rule / one-check block /
    efficiency section.
``programmatic``
    PicoVibe keeps programmatic tool calling, which it disables by default.
``no-agents-hook``
    The app server skips the agents hook.
``no-spec-literals``
    The app server skips the post-write leading-colon warning.
``no-progress-guard``
    The app server skips the post-write stop-re-checking nudge.

Usage: ``VIBE_ABLATE=skills,mcp vibe --agent picovibe``.
"""

from __future__ import annotations

import os


def ablated(name: str) -> bool:
    """Whether ``name`` is listed in ``VIBE_ABLATE``."""
    raw = os.environ.get("VIBE_ABLATE", "")
    return name in {part.strip() for part in raw.split(",") if part.strip()}
