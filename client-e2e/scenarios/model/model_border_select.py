"""A drag over the footer's model selects its name instead of opening /model; a click on the selection only clears it."""

from __future__ import annotations

from e2e.app_server.scenario import Timeline

env = {"SSH_TTY": "/dev/pts/0"}

# The footer is row 40; "mistral-medium-3.5[medium]" fills columns 75-101 of 120.
_ROW = 40
# A drag stops before the cell under the pointer, so it ends one cell past the text it selects.
_SELECT = f"\x1b[<0;75;{_ROW}M\x1b[<32;85;{_ROW}M\x1b[<32;93;{_ROW}M\x1b[<0;93;{_ROW}m"
_CLICK = f"\x1b[<0;85;{_ROW}M\x1b[<0;85;{_ROW}m"

expected_clipboard = "mistral-medium-3.5"
screen_excludes = ("Select Model",)

timeline: Timeline = [_SELECT, _CLICK]
