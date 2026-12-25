"""What the approval card says, and which calls you may allow for a whole chat."""

from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

APPROVALS_JS = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/WebUI/approvals.js"
ALLOW = {"optionId": "allow", "name": "Allow", "kind": "allow_once"}
DENY = {"optionId": "deny", "name": "Deny", "kind": "reject_once"}


def run_js(expression: str) -> object:
    if not shutil.which("node"):
        pytest.skip("Node.js is not installed")
    script = f"{APPROVALS_JS.read_text(encoding='utf-8')}\nprocess.stdout.write(JSON.stringify({expression}));"
    done = subprocess.run(["node", "-"], input=script.encode(), capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr.decode()
    return json.loads(done.stdout)


def request(tool: str, args: dict | None = None, server: str = "slopydev-unreal", via: str = "call_tool") -> dict:
    inner = {"tool_name": tool, "toolset_name": "InfHeartUnrealEditor.InfHeartDiagnosticsToolset", "arguments": args or {}}
    return {"toolCall": {"title": "MCP Tool call_tool", "rawInput": {"Arguments": inner, "ServerName": server, "ToolName": via}},
            "options": [ALLOW, DENY]}


def describe(params: dict) -> dict:
    return run_js(f"SlopyApprovals.describe({json.dumps(params)})")


def test_unreal_call_is_named_in_plain_words() -> None:
    card = describe(request("GetRecentLogs", {"max_lines": 1}))
    assert card["title"] == "Get recent logs"
    assert json.loads(card["details"]) == {"max_lines": 1}
    assert card["warning"] == ""


def test_nothing_is_cut_from_the_details() -> None:
    script = "x" * 5000 + "delete_everything()"
    assert "delete_everything()" in describe(request("ExecutePython", {"script": script}))["details"]


@pytest.mark.parametrize("tool", ["ExecutePython", "RunConsoleCommand", "DeleteActor", "RemoveComponent", "SetProperties",
                                  "GetAndDeleteActor", "Getaway", "get_or_create_asset"])
def test_calls_that_can_change_something_ask_every_time(tool: str) -> None:
    assert describe(request(tool))["rememberKey"] == ""


@pytest.mark.parametrize("tool", ["ExecutePython", "RunConsoleCommand", "DeleteActor", "RemoveComponent"])
def test_scripts_and_deletes_carry_a_warning(tool: str) -> None:
    assert describe(request(tool))["warning"]


@pytest.mark.parametrize("tool", ["GetRecentLogs", "ListActors", "FindActors", "get_recent_logs"])
def test_look_only_unreal_calls_can_be_allowed_for_the_chat(tool: str) -> None:
    assert describe(request(tool))["rememberKey"].endswith(tool)


def test_another_server_or_tool_cannot_pose_as_a_look_only_call() -> None:
    assert describe(request("GetRecentLogs", server="other"))["rememberKey"] == ""
    assert describe(request("GetRecentLogs", via="run_command"))["rememberKey"] == ""


@pytest.mark.parametrize("params", [None, {}, {"toolCall": {}}, {"toolCall": {"title": "Edit a.txt", "rawInput": "text"}}])
def test_unknown_requests_still_get_a_card(params: dict | None) -> None:
    card = describe(params)
    assert card["title"] and card["rememberKey"] == ""


def test_only_one_deny_button() -> None:
    names = run_js(f"SlopyApprovals.choices({json.dumps(request('GetRecentLogs'))}).map(c => c.label)")
    assert names == ["Allow", "Deny"]


def test_deny_is_added_when_the_agent_offers_none() -> None:
    choices = run_js(f"SlopyApprovals.choices({json.dumps({'options': [ALLOW]})})")
    assert choices[-1] == {"optionId": "", "label": "Deny", "isAllow": False}


def test_nothing_is_allowed_until_remembered_and_a_new_chat_forgets() -> None:
    p = json.dumps(request("GetRecentLogs"))
    other = json.dumps(request("ListActors"))
    result = run_js(f"(() => {{ const s = SlopyApprovals, r = [s.rememberedOption({p})]; s.remember({p}); "
                    f"r.push(s.rememberedOption({p}), s.rememberedOption({other})); s.forgetAll(); "
                    f"r.push(s.rememberedOption({p})); return r; }})()")
    assert result == ["", "allow", "", ""]


def test_remembering_a_changing_call_does_nothing() -> None:
    p = json.dumps(request("DeleteActor"))
    assert run_js(f"(SlopyApprovals.remember({p}), SlopyApprovals.rememberedOption({p}))") == ""


def shell(command: str) -> dict:
    return {"toolCall": {"title": command, "kind": "execute", "rawInput": {"CommandLine": command}}, "options": [ALLOW, DENY]}


def auto_allows(params: dict) -> bool:
    return run_js(f"SlopyApprovals.autoReason({json.dumps(params)})") == ""


@pytest.mark.parametrize("tool", ["GetRecentLogs", "SetProperties", "AddComponent", "SpawnActor", "SaveCurrentLevel",
                                  "RemoveComponent", "RunMapCheck", "CompileBlueprint", "Direct3DSingleView"])
def test_auto_mode_lets_ordinary_building_run(tool: str) -> None:
    assert auto_allows(request(tool))


@pytest.mark.parametrize("tool", ["DeleteFile", "Delete", "delete_node", "DestroyCollection", "Revert", "SubmitChanges",
                                  "PushBranch", "ExitEditor", "RunShellCommand", "RunConsoleCommand", "RunProcess", "LoadLevel",
                                  "ReloadAsset", "WriteTextFile", "Write", "TripoTextTo3D", "InstallFabListing", "DownloadUrl"])
def test_auto_mode_asks_before_what_cannot_be_undone(tool: str) -> None:
    assert not auto_allows(request(tool))


@pytest.mark.parametrize("script, allowed", [
    ("import unreal\nunreal.log('hi')", True),
    ("a = unreal.EditorLevelLibrary.spawn_actor_from_class(c, v)\na.set_actor_label('Tree')", True),
    ("unreal.EditorAssetLibrary.delete_asset('/Game/A')", False),
    ("import os\nos.system('x')", False),
    ("import unreal, shutil", False),
    ("from pathlib import Path\nPath(p).exists()", True),
    ("getattr(unreal, 'del' + 'ete')()", False),
    ("open('a.txt', 'w')", False),
    ("exec(x)", False),
    ("unreal.SystemLibrary.quit_editor()", False),
])
def test_auto_mode_reads_scripts_before_letting_them_run(script: str, allowed: bool) -> None:
    assert auto_allows(request("execute_python", {"code": script})) is allowed


@pytest.mark.parametrize("script", [
    "o.call_method('Dele' + 'teAsset', ('/Game/A',))",
    "try: import os\nexcept: pass\nos.truncate('a', 0)",
    "vars(unreal)['x']()",
    "unreal.sys.modules['os'].truncate('a', 0)",
    "unreal.SourceControl.check_in_files([], 'x')",
    "F = unreal.SourceControl.check_in_files\nF([], 'x')",
    "unreal.EditorFileUtils.move_file('a', 'b')",
    "task.replace_existing = True",
    "unreal.Exporter.run_asset_export_task(task)",
    "C:/somewhere/unknown.py",
    "random._os.truncate('a', 0)",
    "import os\nos.remove('a')",
    "import os\nd = os\nd.remove('a')",
    "import os as o\no.remove('a')",
    "from os import remove\nremove('a')",
    "import os\nos.environ['X']",
    "from pathlib import Path\nPath('a').unlink()",
    "from pathlib import Path\nPath('a').replace('b')",
    "import subprocess\nsubprocess.run(['x'])",
    "import my_own_file",
    "open(p, mode='w')",
    "open(p, m)",
    "getattr(o, name)()",
    "f = getattr(unreal.EditorAssetLibrary, name)\nf('/Game/A')",
    "getattr(unreal.TextJustify, name)('/Game/A')",
    "open(r'C:/a.json', 'w')",
    "o.call_method('DeleteAsset')",
    "unreal.EditorAssetLibrary.delete_directory('/Game/Mine')",
    "unreal.EditorAssetLibrary.rename_asset('/Game/A', '/Game/B')",
    "unreal.EditorLoadingAndSavingUtils.load_map('/Game/A')",
    "unreal.SystemLibrary.execute_console_command(None, 'obj delete')",
    "unreal.SystemLibrary.execute_console_command(None, text)",
    "await call_tool('EditorToolset.AssetToolset.DeleteAsset', path='/Game/A')",
    "await call_tool('X.PythonScriptingTools.execute_python', script=s)",
    "await call_tool(name, path='/Game/A')",
])
def test_auto_mode_asks_about_scripts_that_reach_past_undo(script: str) -> None:
    assert not auto_allows(request("execute_python", {"script": script}))


@pytest.mark.parametrize("script", [
    # What a Google agent sent while it built a board game on 25 December 2026: every one of these stopped Auto mode.
    "import asyncio\n\neas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\nfor a in eas.get_all_level_actors():\n"
    "    if a.get_actor_label() == 'SkyLight':\n        a.light_component.set_intensity(1.15)\n    else:\n        eas.destroy_actor(a)\n"
    "await call_tool(\"EditorToolset.LevelToolset.SaveCurrentLevel\")",
    "import asyncio\nMEL = unreal.MaterialEditingLibrary\nMEL.delete_all_material_expressions(mat)\nMEL.recompile_material(mat)\n"
    "MEL.update_material_instance(mi)",
    "import os\nfor fn in sorted(os.listdir(folder)):\n    name = os.path.splitext(fn)[0]\n"
    "    await call_tool('EditorToolset.TextureToolset.ImportFile', sourceFile=os.path.join(folder, fn))",
    "wbp = {'refPath': p}\nawait call_tool(\n    'UMGEditor.WidgetBlueprintEditorSubsystem.RemoveWidget', widgetBlueprint=wbp)",
    "APP = 'EditorToolset.EditorAppToolset.'\nif await call_tool(APP + 'IsPIERunning'): await call_tool(APP+'StopPIE')",
    "unreal.SomeLibrary.brand_new_function()", "tools[0]('/Game/A')", "getattr(a, 'light_component', None)",
    "s.set_editor_property('justify', getattr(unreal.TextJustify, name))", "with open(r'C:/a b.json', 'r', encoding='utf-8') as f: x = f.read()",
    "o.call_method('SetupPiece', (1,))", "text = open(path, encoding='utf-8').read()",
    "unreal.SystemLibrary.execute_console_command(None, 'r.ScreenPercentage 100')",
    "import unreal\nimport math, random\n\n"
    "def build(count):\n    subsystem = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
    "    for i in range(count):\n        x = math.cos(i) * (100 + random.uniform(0, 5))\n"
    "        actor = subsystem.spawn_actor_from_class(unreal.StaticMeshActor, unreal.Vector(x, 0, 0))\n"
    "        actor.set_actor_label('Torch_{}'.format(i))\n\nbuild(4)\nprint('done')",
    "import unreal\nwith unreal.ScopedEditorTransaction('Lights') as t:\n"
    "    for a in unreal.EditorLevelLibrary.get_all_level_actors():\n"
    "        if isinstance(a, unreal.PointLight) and not (a.is_hidden_ed()):\n"
    "            a.light_component.set_editor_property('intensity', 5.0)",
    "from unreal import Vector\nunreal.log(str(Vector(1, 2, 3)))\nunreal.EditorAssetLibrary.save_asset('/Game/A')",
])
def test_auto_mode_lets_everyday_building_scripts_run(script: str) -> None:
    assert auto_allows(request("execute_python", {"script": script}))


def test_auto_mode_lets_blueprint_logic_be_written_but_not_files() -> None:
    write = request("Write", {"assetPath": "/Game/A.A", "dsl": "(event `self.ReceiveBeginPlay`)"})
    assert not auto_allows(write)
    write["toolCall"]["rawInput"]["Arguments"]["toolset_name"] = "BlueprintToolsets.BlueprintDslToolset"
    assert auto_allows(write)


def test_a_script_hidden_inside_a_batch_is_read_too() -> None:
    steps = [{"tool": "execute_python", "arguments": {"script": "x = 1\nimport os\nos.truncate('a', 0)"}}]
    assert not auto_allows(request("ExecuteBatch", {"steps": steps}))
    assert not auto_allows(request("ExecuteBatch", {"steps": json.dumps(steps)}))


@pytest.mark.parametrize("tool", ["ResolveTheirs", "ResolveMine", "ExportAsset", "FixUpRedirectors"])
def test_auto_mode_asks_before_replacing_files_or_your_version(tool: str) -> None:
    assert not auto_allows(request(tool))


def test_a_batch_that_deletes_asks() -> None:
    assert auto_allows(request("ApplyBatchSceneChanges", {"ops": [{"op": "spawn"}]}))
    assert not auto_allows(request("ApplyBatchSceneChanges", {"ops": [{"op": "delete"}]}))


@pytest.mark.parametrize("command, allowed", [
    ("git status", True), ("ls", True), ("ls C:/a | Select-Object FullName", True), ("ls | Remove-Item", False),
    ("Get-ChildItem -Recurse C:/a | Sort-Object Name | Select-Object -First 5", True), ("ls | Select-Object {del a}", False), ("ls |", False), ("Get-Content notes.txt", True), ("git log --oneline -5", True),
    ("Remove-Item -LiteralPath '.\\practice.txt'", False), ("ls; del a.txt", False), ("cat a > b", False),
    ("cat $(rm a)", False), ("git push", False), ("git diff --output=a.txt", False), ("python build.py", False), ("", False),
])
def test_auto_mode_only_runs_look_only_commands(command: str, allowed: bool) -> None:
    assert auto_allows(shell(command)) is allowed


@pytest.mark.parametrize("params", [None, {}, {"toolCall": {"title": "Edit"}}, request("GetRecentLogs", server="other")])
def test_auto_mode_asks_about_anything_it_does_not_know(params: dict | None) -> None:
    assert not auto_allows(params)


def test_the_plugin_no_longer_answers_for_you_in_auto_mode() -> None:
    host = (APPROVALS_JS.parents[2] / "Source/InfHeartUnrealEditor/Private/InfHeartACPHost.cpp").read_text(encoding="utf-8")
    handler = host[host.index('Method == TEXT("session/request_permission")'):host.index('Method == TEXT("elicitation/create")')]
    assert 'TEXT("auto")' not in handler
    assert 'Payload->SetStringField(TEXT("mode"), CurrentModeId)' in handler


def lookup(tool: str, args: dict | None = None, server: str = "slopydev-unreal") -> dict:
    return {"toolCall": {"title": f"MCP Tool {tool}", "rawInput": {"Arguments": args or {}, "ServerName": server, "ToolName": tool}},
            "options": [ALLOW, DENY]}


@pytest.mark.parametrize("tool", ["list_toolsets", "describe_toolsets", "describe_tools"])
def test_looking_up_which_tools_exist_never_stops_auto_mode(tool: str) -> None:
    params = lookup(tool, {"tool_names": ["InfHeartUnrealEditor.InfHeartBatchEditToolset.ApplyBatchSceneChanges"]})
    assert auto_allows(params)
    assert describe(params)["rememberKey"]
    assert describe(params)["title"] == tool.replace("_", " ").capitalize()
    assert not auto_allows(lookup(tool, server="other"))
    assert describe(lookup(tool, server="other"))["rememberKey"] == ""


def test_other_top_level_tools_are_not_taken_for_a_lookup() -> None:
    assert not auto_allows(lookup("describe_and_delete"))
    assert describe(lookup("describe_and_delete"))["rememberKey"] == ""


def test_a_batch_that_deletes_says_so_and_is_not_called_a_script() -> None:
    params = json.dumps(request("ApplyBatchSceneChanges", {"operationsJson": '{"ops":[{"op":"delete","actor":"Cube"}]}'}))
    assert run_js(f"SlopyApprovals.autoReason({params})") == "This batch deletes something or does more than a simple change."
