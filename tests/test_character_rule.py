"""Every agent is told to give characters a real body, whichever role or AI is picked."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

APP_JS = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/WebUI/app.js"
STUBS = """
const state = { activeRoadmapStages: [], activeRoadmapStageIndex: 0, activeRole: ROLE };
const detectDirectorStage = () => ({ short: '', hats: '', focus: '' });
"""


@pytest.mark.parametrize("role", ["null", "{ id: 'gameplay', prompt: 'P' }", "{ id: 'director', prompt: 'P' }"])
def test_every_role_gets_the_character_rule(role: str) -> None:
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    source = APP_JS.read_text(encoding="utf-8")
    protocol = re.search(r"^  const GUIDED_STUDIO_PROTOCOL = \[.*?^  \]\.join\('\\n'\);$", source, re.M | re.S)
    build = re.search(r"^  function buildEffectiveRolePrompt\(.*?^  }$", source, re.M | re.S)
    assert protocol and build
    script = STUBS.replace("ROLE", role) + protocol.group(0) + build.group(0)
    script += "process.stdout.write(JSON.stringify(buildEffectiveRolePrompt('make a guard', {})));"
    done = subprocess.run(["node", "-"], input=script.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    prompt = json.loads(done.stdout)
    assert "Never make a character out of engine shapes" in prompt
    assert "SKM_Manny_Simple" in prompt and "A-pose" in prompt
    assert "import slopydev_characters as sc" in prompt
    assert "print(sc." not in prompt, "Unreal returns the last line, not printed text"


def test_the_rule_names_functions_that_exist() -> None:
    source = (APP_JS.parents[1] / "Python/slopydev_characters.py").read_text(encoding="utf-8")
    for name in set(re.findall(r"\bsc\.(\w+)\(", APP_JS.read_text(encoding="utf-8"))):
        assert f"def {name}(" in source, name
