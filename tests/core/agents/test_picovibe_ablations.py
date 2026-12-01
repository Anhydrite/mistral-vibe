"""The PicoVibe profile turns one module off per `VIBE_ABLATE` switch."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from vibe.core.agents.models import _picovibe_overrides

BATCH_TOOLS = ["read_files", "index", "glob", "multiedit"]


def overrides(*switches: str) -> dict:
    ablated: Callable[[str], bool] = lambda name: name in switches
    return _picovibe_overrides(ablated)


def test_an_unablated_run_keeps_every_module() -> None:
    kept = overrides()
    assert BATCH_TOOLS == [
        tool for tool in kept["enabled_tools"] if tool in BATCH_TOOLS
    ]
    assert "notion_*" in kept["enabled_tools"]
    assert kept["disabled_skills"] == []
    assert kept["disabled_plugins"] == []
    assert kept["enable_mcp"] is True


def test_no_batch_tools_drops_exactly_the_batch_tools() -> None:
    kept = overrides("no-batch-tools")
    assert not [tool for tool in kept["enabled_tools"] if tool in BATCH_TOOLS]
    assert kept["enabled_tools"] == overrides()["enabled_tools"][:6] + [
        "skill",
        "notion_*",
    ]


@pytest.mark.parametrize(
    ("switch", "setting", "value"),
    [("skills", "disabled_skills", ["*"]), ("plugins", "disabled_plugins", ["*"])],
)
def test_a_module_switch_disables_only_its_module(
    switch: str, setting: str, value: list[str]
) -> None:
    ablated = overrides(switch)
    assert ablated[setting] == value
    for other in ("disabled_skills", "disabled_plugins"):
        if other != setting:
            assert ablated[other] == []


def test_mcp_switch_disables_servers_and_its_tool_glob() -> None:
    ablated = overrides("mcp")
    assert ablated["enable_mcp"] is False
    assert "notion_*" not in ablated["enabled_tools"]
    assert ablated["disabled_skills"] == []


def test_switches_are_independent() -> None:
    ablated = overrides("skills", "mcp", "no-batch-tools")
    assert ablated["disabled_skills"] == ["*"]
    assert ablated["disabled_plugins"] == []
    assert ablated["enable_mcp"] is False
    assert not [tool for tool in ablated["enabled_tools"] if tool in BATCH_TOOLS]


def test_the_profile_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from vibe.ablations import ablated

    monkeypatch.delenv("VIBE_ABLATE", raising=False)
    assert ablated("skills") is False
    monkeypatch.setenv("VIBE_ABLATE", "skills, mcp")
    assert ablated("skills") is True
    assert ablated("mcp") is True
    assert ablated("plugins") is False
