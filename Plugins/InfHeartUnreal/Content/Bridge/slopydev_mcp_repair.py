"""Puts right harmless mistakes in Unreal tool calls (pure functions, no I/O).

Agents often send `folder` where Unreal wants `folderPath`, or forget the empty
`arguments` object. Unreal refuses such a call before it runs, so sending a corrected
one is safe. Only names and call shape are corrected, and only when one reading is possible.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

Params = Dict[str, Any]


class Repair(NamedTuple):
    params: Params
    notes: List[str]


CALL_TOOL = "call_tool"
TOOL_NAME_KEYS = frozenset({"toolname", "tool", "name"})
TOOLSET_NAME_KEYS = frozenset({"toolsetname", "toolset"})
ARGUMENT_KEYS = frozenset({"arguments", "args", "params", "parameters", "input"})
LIST_FIELDS = frozenset({"tool_names", "toolset_names"})
# Different words for the same thing. Used only if exactly one of them is a real parameter.
SAME_MEANING: Dict[str, Tuple[str, ...]] = {
    "code": ("script",),
    "count": ("maxEntries", "maxResults"),
    "limit": ("maxEntries", "maxResults"),
    "maxlines": ("maxEntries",),
    "location": ("translation",),
    "position": ("location", "translation"),
    "cameraposition": ("location",),
    "blueprintpath": ("assetPath",),
}
# Extra words an agent adds without changing the meaning (cameraRotation -> rotation).
HARMLESS_EXTRA = frozenset({"camera", "input", "asset", "actor", "blueprint"})
# Extra words in the real name that would turn the meaning around (filter -> excludeFilter).
OPPOSITE = re.compile(r"exclude|ignore|skip|disable|without|^not?$|^bnot?$")
DESTRUCTIVE = re.compile(r"delete|remove|destroy|clear|reset", re.IGNORECASE)
SHORTEST_PARTIAL_NAME = 4
# Unreal 5.9 writes this tool's default in a form that its own check refuses, so leaving it out
# always fails. An empty object means the same and is accepted.
BROKEN_DEFAULTS: Dict[str, Params] = {"GetActorsInFolder": {"levelInstance": {}}}
READING_TOOL = "GetProperties"
UNREADABLE_REPLY = "The other requested properties are readable"
BROKEN_DEFAULT_REPLY = "is not a valid 8-4-4-4-12 hyphenated GUID"
REFUSED = re.compile(
    r'^\s*Function "(?P<tool>[^"]+)" was called with unrecognized parameter\(s\) '
    r"\[(?P<unknown>[^\]]*)\]\. Valid parameters: \[(?P<valid>[^\]]*)\]"
)
REFUSED_FILTER = re.compile(
    r'^\s*Function "FindActors" was called with unrecognized key\(s\).*?'
    r"no such field on ActorSearchFilter: (?P<unknown>.*?)\. Example:", re.DOTALL
)
# Checked in Unreal 5.9: the filter's `name` finds part of an actor's label, whatever the case.
LABEL_WORDS = frozenset({"label", "labelcontains", "actorlabel", "namecontains", "labelfilter"})


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _as_object(value: Any) -> Any:
    """Arguments sent as JSON text, or as the only item of a list, become the object they describe."""
    if value == []:
        return {}
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        return value[0]
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return value
    return parsed if isinstance(parsed, dict) else value


def _split_tool(toolset: str, tool: str) -> Tuple[str, str]:
    """Tool names hold no dots, so everything before the last dot is the toolset."""
    if "." not in tool:
        return toolset, tool
    full = tool if not toolset or tool.startswith(toolset + ".") else f"{toolset}.{tool}"
    before, _, last = full.rpartition(".")
    return before, last


def _normalize_call_tool(sent: Params) -> Repair:
    toolset, tool = "", ""
    arguments: Any = None
    beside: Params = {}
    for key, value in sent.items():
        plain = _plain(key)
        if plain in TOOLSET_NAME_KEYS and isinstance(value, str) and not toolset:
            toolset = value
        elif plain in TOOL_NAME_KEYS and isinstance(value, str) and (key == "tool_name" or "tool_name" not in sent):
            tool = value
        elif plain in ARGUMENT_KEYS and arguments is None:
            arguments = _as_object(value)
        else:
            beside[key] = value
    toolset, tool = _split_tool(toolset, tool)
    if arguments is None:
        arguments = {}
    if beside and arguments == {}:
        arguments, beside = beside, {}
    fixed: Params = {**({"toolset_name": toolset} if toolset else {}), "tool_name": tool, "arguments": arguments, **beside}
    # Leaving out empty arguments is normal, so filling them in is not worth a note.
    if fixed == {"arguments": {}, **sent}:
        return Repair(fixed, [])
    return Repair(fixed, ["use call_tool with toolset_name, tool_name and an arguments object"])


def lost_arguments(params: Params) -> str:
    """What to tell an agent whose arguments arrived as [null]: its values are gone, so nothing may be guessed or run."""
    outer = params.get("arguments")
    sent = outer.get("arguments") if isinstance(outer, dict) and params.get("name") == CALL_TOOL else None
    if not isinstance(sent, list) or any(item is not None for item in sent):
        return ""
    return (f"Not run: the arguments of {outer.get('tool_name')} arrived as {json.dumps(sent)}, so their values were lost on the way. "
            'Call it again with arguments as one JSON object, such as {"folderPath": "Props"}, and not as a list.')


def normalize_call(params: Params) -> Repair:
    """Give a tools/call request the shape Unreal expects, before it is sent."""
    name = str(params.get("name", ""))
    sent = _as_object(params.get("arguments"))
    sent = {} if sent is None else sent
    if not isinstance(sent, dict):
        return Repair(params, [])
    if name == CALL_TOOL:
        fixed, notes = _normalize_call_tool(sent)
        return Repair({**params, "arguments": fixed}, notes)
    if "." in name:
        toolset, tool = _split_tool("", name)
        wrapped = {"toolset_name": toolset, "tool_name": tool, "arguments": sent}
        return Repair({**params, "name": CALL_TOOL, "arguments": wrapped}, ["toolset tools are run through call_tool"])
    listed = {k: [v] if k in LIST_FIELDS and isinstance(v, str) else v for k, v in sent.items()}
    return Repair({**params, "arguments": listed}, [])


def _partial_match(unknown: str, valid: str) -> bool:
    short, long = _plain(unknown), _plain(valid)
    if len(min(short, long, key=len)) < SHORTEST_PARTIAL_NAME:
        return False
    if short in long:
        return not any(OPPOSITE.search(part) for part in long.split(short, 1) if part)
    if long in short:
        return all(part in HARMLESS_EXTRA for part in short.split(long, 1) if part)
    return False


def _real_name(tool: str, unknown: str, valid: List[str]) -> Optional[str]:
    exact = [v for v in valid if _plain(v) == _plain(unknown)]
    if exact or DESTRUCTIVE.search(tool):
        return exact[0] if len(exact) == 1 else None
    if tool == "SetProperties" and unknown == "properties":
        return "values" if "values" in valid else None
    synonyms = [v for v in valid if v in SAME_MEANING.get(_plain(unknown), ())]
    candidates = synonyms or [v for v in valid if _partial_match(unknown, v)]
    return candidates[0] if len(candidates) == 1 else None


def _names(text: str) -> List[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def fill_broken_default(params: Params, reply: str) -> Optional[Params]:
    """Supply a default that Unreal gets wrong. The agent did nothing wrong, so there is no note."""
    outer = params.get("arguments")
    if BROKEN_DEFAULT_REPLY not in reply or not isinstance(outer, dict) or not isinstance(outer.get("arguments"), dict):
        return None
    defaults = BROKEN_DEFAULTS.get(str(outer.get("tool_name")), {})
    missing = {key: value for key, value in defaults.items() if key not in outer["arguments"]}
    return {**params, "arguments": {**outer, "arguments": {**outer["arguments"], **missing}}} if missing else None


def drop_unreadable_properties(params: Params, reply: str) -> Optional[Repair]:
    """Ask again for the properties that can be read. Reading twice changes nothing."""
    outer = params.get("arguments")
    arguments = outer.get("arguments") if isinstance(outer, dict) else None
    if UNREADABLE_REPLY not in reply or not isinstance(arguments, dict) or outer.get("tool_name") != READING_TOOL:
        return None
    asked = arguments.get("properties")
    unreadable = set(re.findall(r"^\s*- '([^']+)'", reply, re.MULTILINE))
    if not isinstance(asked, list):
        return None
    readable = [name for name in asked if name not in unreadable]
    if not readable or len(readable) == len(asked):
        return None
    notes = [f"these could not be read and were left out: {', '.join(sorted(unreadable))}"]
    return Repair({**params, "arguments": {**outer, "arguments": {**arguments, "properties": readable}}}, notes)


def _repair_actor_filter(params: Params, reply: str) -> Optional[Repair]:
    refused = REFUSED_FILTER.match(reply)
    outer = params.get("arguments")
    arguments = outer.get("arguments") if isinstance(outer, dict) else None
    if not refused or params.get("name") != CALL_TOOL or not isinstance(arguments, dict):
        return None
    unknown = re.findall(r"'(?:[^'.]+\.)?([^'.]+)'", refused["unknown"])
    slot = next((key for key in arguments if key.lower() == "filter"), "")
    sent = arguments.get(slot)
    if len(unknown) != 1 or not isinstance(sent, dict):
        return None
    wrong = next((key for key in sent if key.lower() == unknown[0].lower()), "")
    if _plain(wrong) not in LABEL_WORDS or not isinstance(sent[wrong], str) or any(key.lower() == "name" for key in sent):
        return None
    fixed = {("name" if key == wrong else key): value for key, value in sent.items()}
    notes = [f"FindActors: '{wrong}' is called 'name', and it finds part of a label"]
    return Repair({**params, "arguments": {**outer, "arguments": {**arguments, slot: fixed}}}, notes)


def repair_refused_call(params: Params, reply: str) -> Optional[Repair]:
    """Correct the names Unreal refused. None means: leave it to the agent."""
    return _repair_actor_filter(params, reply) or _repair_parameter_names(params, reply)


def _repair_parameter_names(params: Params, reply: str) -> Optional[Repair]:
    refused = REFUSED.match(reply)
    outer = params.get("arguments")
    if not refused or params.get("name") != CALL_TOOL or not isinstance(outer, dict):
        return None
    arguments = outer.get("arguments")
    if not isinstance(arguments, dict):
        return None
    tool, valid = refused["tool"], _names(refused["valid"])
    renames = {name: _real_name(tool, name, valid) for name in _names(refused["unknown"])}
    targets = list(renames.values())
    is_clear = bool(renames) and None not in targets and len(set(targets)) == len(targets)
    if not is_clear or any(t in arguments for t in targets) or any(n not in arguments for n in renames):
        return None
    fixed = {renames.get(key) or key: value for key, value in arguments.items()}
    if tool == "SetProperties" and isinstance(fixed.get("values"), dict):
        fixed = {**fixed, "values": json.dumps(fixed["values"])}
    notes = [f"{tool}: '{old}' is called '{new}'" for old, new in renames.items()]
    return Repair({**params, "arguments": {**outer, "arguments": fixed}}, notes)


def is_safe_to_wait(reply: str) -> bool:
    """True if Unreal was busy and says plainly that the call did nothing."""
    return reply.startswith("Not run:") and "slow task" in reply and "made no changes" in reply
