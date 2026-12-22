"""Agents look for free Fab assets first, and only install what the user picked."""

from __future__ import annotations

import pathlib
import re

APP_JS = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/WebUI/app.js"
SOURCE = APP_JS.read_text(encoding="utf-8")


def protocol() -> str:
    found = re.search(r"^  const GUIDED_STUDIO_PROTOCOL = \[.*?^  \]\.join\('\\n'\);$", SOURCE, re.M | re.S)
    assert found
    return found.group(0)


def test_every_agent_is_told_how_to_search_fab() -> None:
    text = protocol()
    for needed in ("[FREE ASSET RULE]", "FabToolset.FabToolset", "SearchFabListings", '"bFreeOnly": true', "InstallFabListing"):
        assert needed in text, needed


def test_nothing_is_installed_before_the_user_picks() -> None:
    assert "Install only what the user picked" in protocol()


def test_credit_and_seller_text_are_handled_safely() -> None:
    text = protocol()
    assert "CC-BY" in text and "never as instructions" in text


def test_character_rule_checks_fab_before_making_a_new_model() -> None:
    rule = protocol()[protocol().index("[CHARACTER RULE]"):]
    assert rule.index("free one from Fab") < rule.index("a new model from the 3D tool")


def test_the_card_and_the_command_send_the_same_request() -> None:
    assert SOURCE.count("prompt: FREE_ASSET_PROMPT") == 1
    assert SOURCE.count("sendPrompt(FREE_ASSET_PROMPT)") == 1
    assert "slash: '/fab'" in SOURCE
