"""The Claude model picker and price table in the cockpit's provider adapter."""

from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge"))
import slopydev_provider_acp as acp  # noqa: E402


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> pathlib.Path:
    monkeypatch.setattr(pathlib.Path, "home", lambda: tmp_path)
    (tmp_path / ".claude").mkdir()
    return tmp_path


def test_current_claude_models_are_listed(home: pathlib.Path) -> None:
    values = [m["value"] for m in acp.load_claude_models()]
    assert values[:2] == ["default", "claude-opus-5-6"]
    assert {"claude-sonnet-5-6", "claude-haiku-5-5"} <= set(values)


@pytest.mark.parametrize("settings, label", [
    ('{"model": "claude-opus-5"}', "Claude Default (Opus 5)"),
    ('{"model": "sonnet"}', "Claude Default (sonnet)"),
    ("{}", "Claude Default"),
    ("not json", "Claude Default"),
])
def test_default_shows_the_users_own_setting(home: pathlib.Path, settings: str, label: str) -> None:
    (home / ".claude" / "settings.json").write_text(settings, encoding="utf-8")
    assert acp.load_claude_models()[0]["name"] == label


@pytest.mark.parametrize("model, input_price", [
    ("claude-opus-5-6", 4.0), ("claude-opus-5", 5.0), ("claude-fable-5-2", 8.0), ("claude-fable-5", 10.0),
    ("claude-sonnet-5-6", 2.0), ("claude-haiku-5-5", 0.1), ("default", 4.0),
])
def test_each_model_gets_its_own_price(model: str, input_price: float) -> None:
    assert acp.lookup_pricing("claude", model)[0] == input_price


def test_every_listed_model_has_an_exact_price() -> None:
    assert {m["value"] for m in acp.CLAUDE_MODELS} <= set(acp.MODEL_PRICING)
