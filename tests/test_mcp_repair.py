"""Harmless mistakes in Unreal tool calls are put right; anything unclear is left alone."""

from __future__ import annotations

import pathlib
import sys

import pytest

BRIDGE = pathlib.Path(__file__).resolve().parents[1] / "Plugins/InfHeartUnreal/Content/Bridge"
sys.path.insert(0, str(BRIDGE))

import slopydev_mcp_repair as repair  # noqa: E402

LEVEL = "EditorToolset.LevelToolset"


def call(tool: str = "GetActorsInFolder", toolset: str = LEVEL, **arguments: object) -> dict:
    return {"name": "call_tool", "arguments": {"toolset_name": toolset, "tool_name": tool, "arguments": arguments}}


def refusal(unknown: str, valid: str, tool: str = "GetActorsInFolder") -> str:
    return (
        f'Function "{tool}" was called with unrecognized parameter(s) [{unknown}]. '
        f"Valid parameters: [{valid}]. Retry with corrected parameter names."
    )


@pytest.mark.parametrize(
    "sent",
    [
        {"toolset_name": LEVEL, "tool_name": "GetActorsInFolder", "arguments": '{"folderPath": "X"}'},
        {"toolset_name": LEVEL, "tool_name": "GetActorsInFolder", "folderPath": "X"},
        {"toolsetName": LEVEL, "toolName": "GetActorsInFolder", "arguments": {"folderPath": "X"}},
        {"toolset_name": LEVEL, "name": "GetActorsInFolder", "arguments": {"folderPath": "X"}},
        {"tool_name": f"{LEVEL}.GetActorsInFolder", "arguments": {"folderPath": "X"}},
        {"toolset_name": "EditorToolset", "tool_name": "LevelToolset.GetActorsInFolder", "arguments": {"folderPath": "X"}},
    ],
)
def test_every_clear_call_shape_becomes_the_right_one(sent: dict) -> None:
    fixed, notes = repair.normalize_call({"name": "call_tool", "arguments": sent})
    assert fixed == call(folderPath="X")
    assert notes


def test_missing_arguments_become_an_empty_object() -> None:
    fixed, notes = repair.normalize_call({"name": "call_tool", "arguments": {"tool_name": "list_toolsets"}})
    assert fixed["arguments"] == {"tool_name": "list_toolsets", "arguments": {}}
    assert notes == []


def test_a_toolset_tool_called_directly_goes_through_call_tool() -> None:
    fixed, notes = repair.normalize_call({"name": f"{LEVEL}.GetActorsInFolder", "arguments": {"folderPath": "X"}})
    assert fixed == call(folderPath="X")
    assert notes


def test_one_name_is_accepted_where_a_list_is_expected() -> None:
    fixed, _ = repair.normalize_call({"name": "describe_tools", "arguments": {"tool_names": "A.B"}})
    assert fixed["arguments"] == {"tool_names": ["A.B"]}


def test_a_correct_call_is_not_touched() -> None:
    good = call(folderPath="X")
    assert repair.normalize_call(good) == (good, [])


def test_the_original_call_is_never_changed_in_place() -> None:
    sent = {"name": "call_tool", "arguments": {"tool_name": f"{LEVEL}.Foo"}}
    repair.normalize_call(sent)
    assert sent == {"name": "call_tool", "arguments": {"tool_name": f"{LEVEL}.Foo"}}


@pytest.mark.parametrize(
    ("unknown", "valid", "expected"),
    [
        ("folder", "bRecursive, folderPath, levelInstance", "folderPath"),
        ("max_results", "bSelectedOnly, maxResults, query", "maxResults"),
        ("asset_path", "assetPath, bIncludePositions, scope", "assetPath"),
        ("inputMappingContextPath", "mappingContextPath", "mappingContextPath"),
        ("cameraRotation", "location, rotation, width", "rotation"),
        ("material", "materialOrFunction", "materialOrFunction"),
        ("code", "script", "script"),
        ("location", "rotation, translation", "translation"),
    ],
)
def test_a_refused_name_is_matched_to_the_real_one(unknown: str, valid: str, expected: str) -> None:
    fixed = repair.repair_refused_call(call(**{unknown: "value"}), refusal(unknown, valid))
    assert fixed is not None
    assert fixed[0]["arguments"]["arguments"] == {expected: "value"}
    assert unknown in fixed[1][0] and expected in fixed[1][0]


def test_several_refused_names_are_fixed_together() -> None:
    fixed = repair.repair_refused_call(
        call("GetRecentLogs", max_lines=5, verbosity="Error"),
        refusal("max_lines, verbosity", "categoryFilter, maxEntries, minVerbosity", "GetRecentLogs"),
    )
    assert fixed is not None
    assert fixed[0]["arguments"]["arguments"] == {"maxEntries": 5, "minVerbosity": "Error"}


def test_set_properties_values_are_sent_as_the_text_unreal_wants() -> None:
    fixed = repair.repair_refused_call(
        call("SetProperties", "EditorToolset.ObjectToolset", instance={"refPath": "/A"}, properties={"Mass": 2}),
        refusal("properties", "bOverrideUnchangedValues, instance, values", "SetProperties"),
    )
    assert fixed is not None
    assert fixed[0]["arguments"]["arguments"] == {"instance": {"refPath": "/A"}, "values": '{"Mass": 2}'}


@pytest.mark.parametrize(
    ("arguments", "unknown", "valid"),
    [
        ({"wobble": 1}, "wobble", "folderPath, levelInstance"),  # no idea
        ({"path": 1}, "path", "sourcePath, targetPath"),  # two candidates
        ({"folder": 1, "folderPath": 2}, "folder", "folderPath"),  # already given
        ({"folder": 1, "wobble": 2}, "folder, wobble", "folderPath"),  # only half clear
        ({"filter": 1}, "filter", "excludeFilter"),  # opposite meaning
        ({"minHeight": 1}, "minHeight", "height"),  # drops part of the meaning
    ],
)
def test_unclear_names_are_left_to_the_agent(arguments: dict, unknown: str, valid: str) -> None:
    assert repair.repair_refused_call(call(**arguments), refusal(unknown, valid)) is None


def test_deleting_tools_only_accept_the_same_name_in_another_spelling() -> None:
    valid = "actorPath, bForce"
    assert repair.repair_refused_call(call("DeleteActor", actor="X"), refusal("actor", valid, "DeleteActor")) is None
    assert repair.repair_refused_call(call("DeleteActor", actor_path="X"), refusal("actor_path", valid, "DeleteActor"))


@pytest.mark.parametrize("text", ["Done", 'Parameter error: "X" is not valid Object', "Could not find folder"])
def test_other_replies_never_cause_a_second_call(text: str) -> None:
    assert repair.repair_refused_call(call(folder="X"), text) is None


def test_only_a_busy_reply_that_changed_nothing_is_waited_out() -> None:
    busy = "Not run: the Unreal Editor is running a slow task, which blocks editor tools. This call made no changes."
    assert repair.is_safe_to_wait(busy)
    assert not repair.is_safe_to_wait("The editor is running a slow task.")


GUID_REPLY = "Parameter error: '\"0000\"' is not a valid 8-4-4-4-12 hyphenated GUID for property 'Guid'"


def test_the_default_unreal_gets_wrong_is_filled_in() -> None:
    fixed = repair.fill_broken_default(call(folderPath="X"), GUID_REPLY)
    assert fixed == call(folderPath="X", levelInstance={})


def test_a_wrong_id_from_the_agent_is_still_reported() -> None:
    assert repair.fill_broken_default(call(folderPath="X", levelInstance={"guid": "0"}), GUID_REPLY) is None
    assert repair.fill_broken_default(call("GetActorById", guid="0"), GUID_REPLY) is None


UNREADABLE = (
    "GetObjectProperties on '/Game/A.A:Light' (DirectionalLightComponent): the following properties could not be read:\n"
    "  - 'AtmosphereSunLight'\n"
    "The other requested properties are readable: request them again without the ones listed above."
)


def test_readable_properties_are_asked_for_again_without_the_unreadable_one() -> None:
    asked = call("GetProperties", instance={"refPath": "/Game/A"}, properties=["Intensity", "AtmosphereSunLight"])
    fixed = repair.drop_unreadable_properties(asked, UNREADABLE)
    assert fixed is not None
    assert fixed.params["arguments"]["arguments"]["properties"] == ["Intensity"]
    assert "AtmosphereSunLight" in fixed.notes[0]


@pytest.mark.parametrize("properties", [["AtmosphereSunLight"], ["Intensity"], "AtmosphereSunLight", None])
def test_nothing_is_asked_again_if_that_would_not_help(properties: object) -> None:
    assert repair.drop_unreadable_properties(call("GetProperties", properties=properties), UNREADABLE) is None


def test_only_reading_tools_are_asked_again_like_this() -> None:
    asked = call("SetProperties", properties=["Intensity", "AtmosphereSunLight"])
    assert repair.drop_unreadable_properties(asked, UNREADABLE) is None


def _find_actors(sent: dict, unknown: str) -> object:
    params = {"name": "call_tool", "arguments": {"toolset_name": "EditorToolset.LevelToolset", "tool_name": "FindActors",
                                                "arguments": {"filter": sent}}}
    reply = ('Function "FindActors" was called with unrecognized key(s) inside its parameters, which would be ignored: '
             f"no such field on ActorSearchFilter: {unknown}. Example: {{}}. Retry with corrected key names.")
    return repair.repair_refused_call(params, reply)


@pytest.mark.parametrize("word", ["labelContains", "label"])
def test_finding_actors_by_label_uses_the_real_filter_name(word: str) -> None:
    repair = _find_actors({word: "Torch", "bLoadedOnly": True}, f"'Filter.{word}'")
    assert repair.params["arguments"]["arguments"] == {"filter": {"name": "Torch", "bLoadedOnly": True}}
    assert "name" in repair.notes[0]


@pytest.mark.parametrize("sent, unknown", [
    ({"labelContains": "Torch", "name": "Lamp"}, "'Filter.labelContains'"),
    ({"radius": 5}, "'Filter.radius'"),
    ({"label": ["a", "b"]}, "'Filter.label'"),
    ({"label": "a", "radius": 5}, "'Filter.label', 'Filter.radius'"),
])
def test_an_unclear_actor_filter_is_left_to_the_agent(sent: dict, unknown: str) -> None:
    assert _find_actors(sent, unknown) is None
