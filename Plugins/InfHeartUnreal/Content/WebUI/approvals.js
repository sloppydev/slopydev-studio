/* What an approval card says and which calls may be allowed for a whole chat. No page access here, so it can be tested alone. */
const SlopyApprovals = (function () {
  'use strict';

  const UNREAL_SERVERS = ['slopydev-unreal', 'unreal-mcp', 'unreal-infheart'];
  // Unreal's own catalog of tools. Looking something up in it changes nothing.
  const CATALOG_TOOLS = ['list_toolsets', 'describe_toolsets', 'describe_tools'];
  const LOOK_VERBS = ['get', 'list', 'find', 'read', 'describe', 'search'];
  const SCRIPT_WORDS = ['execute', 'run', 'python', 'script', 'console', 'command'];
  const REMOVE_WORDS = ['delete', 'remove', 'destroy', 'clear', 'purge'];
  const CHANGE_WORDS = ['set', 'add', 'create', 'spawn', 'save', 'write', 'update', 'replace', 'import', 'and', 'or'];
  // Auto mode asks before these: they reach outside the open level, spend credits, or throw work away.
  const NO_UNDO_WORDS = ['delete', 'destroy', 'purge', 'wipe', 'discard', 'revert', 'restore', 'submit', 'commit', 'push', 'sync',
    'merge', 'branch', 'publish', 'upload', 'download', 'install', 'exit', 'quit', 'unload', 'reload', 'write', 'overwrite',
    'shell', 'command', 'console', 'export'];
  const NO_UNDO_TOOLS = ['runprocess', 'loadlevel', 'loadassetrevision', 'tripotextto3d', 'tripoimageto3d', 'fabsignin',
    'resolve', 'resolvemine', 'resolvetheirs', 'resolvecomplete', 'fixupredirectors'];
  const SCRIPT_TOOL_WORDS = ['python', 'execute', 'script', 'batch'];
  const SAFE_IMPORTS = ['unreal', 'math', 'json', 'random', 're', 'time', 'asyncio', 'os', 'sys', 'pathlib', 'glob', 'datetime', 'collections',
    'itertools', 'functools', 'traceback', 'textwrap', 'string', 'statistics', 'colorsys', 'copy', 'typing', 'dataclasses', 'enum'];
  // What a script does inside the open project can be undone or is saved in a version. These reach past that: they delete or replace
  // files and assets, throw an unsaved level away, leave Unreal, or hide what they call.
  const RISKY_SCRIPT = new RegExp(['\\bdelete_(?!all_material_expressions|material_expression)', 'delete_object', 'consolidate', 'revert',
    'rename_(asset|director|file|loaded)', 'move_(asset|director|file|folder)', '\\.(unlink|rmdir|rename|truncate|write_text|write_bytes|touch|chmod)\\b',
    '\\.replace\\s*\\(\\s*[^,()]*\\)', 'rmtree', 'overwrite', 'replace_existing', 'exporter', '\\bexport_', '_export_', 'export_task',
    'source_?control', 'check_?(in|out)', 'load_level', 'load_map', 'new_level', 'new_blank_map', 'open_level', 'reload',
    'quit', '\\bexit\\s*\\(', 'request_exit', '\\bsystem\\s*\\(', 'execute_process', 'create_proc', 'launch_', 'download', 'https?:',
    '\\bopen\\b', '\\bexec\\b', '\\beval\\b', '\\bcompile\\s*\\(', '__(?!name__|file__)', '\\bgetattr\\b', '\\bsetattr\\b', '\\bvars\\b', '\\bglobals\\b',
    '\\blocals\\b', '\\bmodules\\b', '\\bcall_method\\b', 'execute_console_command', '\\._', '\\.py\\b'].join('|'), 'i');
  // Forms of the calls above that are harmless, because the script shows exactly what they do. They are taken out before the check.
  const PLAIN_NAME = `\\s*['"](\\w+)['"]\\s*[,)]`;
  const HARMLESS = [
    new RegExp(`\\bgetattr\\s*\\(\\s*[\\w.]+\\s*,${PLAIN_NAME}`, 'g'),
    new RegExp(`\\.call_method\\s*\\(${PLAIN_NAME}`, 'g'),
    // A value out of an enum, such as getattr(unreal.TextJustify, name). A library would hide which function is called.
    /\bgetattr\s*\(\s*unreal\.\w+(?<!Library|Subsystem|Utils|Statics|Tools|SourceControl)\s*,\s*\w+\s*\)(?!\s*\()/g,
    /\bopen\s*\(\s*(?:[\w.]+|r?"[^"\n]*"|r?'[^'\n]*')\s*(?:,\s*['"]r[bt]?['"]\s*)?(?:,\s*encoding\s*=\s*['"][\w-]+['"]\s*)?\)/g,
    /\.execute_console_command\s*\(\s*[\w.()]+\s*,\s*['"](?:r\.|t\.|sg\.|stat |show |viewmode )[\w. -]*['"]/gi
  ];
  const SAFE_OS = /^\s*\.\s*(path|listdir|scandir|walk|makedirs|mkdir|getcwd|stat|sep|linesep|getpid|fspath)\b/;
  const SAFE_SYS = /^\s*\.\s*(version|version_info|platform|path|maxsize|executable)\b/;
  const LOOK_COMMAND = /^(ls|dir|pwd|cat|type|Get-ChildItem|Get-Content|Get-Location|Test-Path)( [\w .:\\/*'"-]+)?$/i;
  const SHOW_COMMAND = /^(Select-Object|Sort-Object|Measure-Object|Format-Table|Format-List|Out-String)( [\w ,.*-]+)?$/i;
  const LOOK_GIT = /^git (status|log|diff)( (-s|--short|--stat|--oneline|-\d+))*$/;
  let rememberedKeys = [];

  const isObject = (value) => !!value && typeof value === 'object' && !Array.isArray(value);
  const lastPart = (name) => String(name || '').split('.').pop();

  /** "GetRecentLogs" and "get_recent_logs" both become ["get", "recent", "logs"]. */
  function wordsOf(name) {
    return lastPart(name).replace(/([a-z0-9])([A-Z])/g, '$1 $2').split(/[\s_-]+/).filter(Boolean).map(w => w.toLowerCase());
  }

  /** Finds the Unreal tool inside a call_tool request, or null for anything else. */
  function unrealCall(raw) {
    if (!isObject(raw) || !UNREAL_SERVERS.includes(raw.ServerName) || raw.ToolName !== 'call_tool') return null;
    const inner = raw.Arguments;
    if (!isObject(inner) || typeof inner.tool_name !== 'string' || !inner.tool_name) return null;
    return { tool: inner.tool_name, toolset: String(inner.toolset_name || ''), args: inner.arguments };
  }

  function isCatalogLookup(raw) {
    return isObject(raw) && UNREAL_SERVERS.includes(raw.ServerName) && CATALOG_TOOLS.includes(raw.ToolName);
  }

  const sentence = (words) => words.join(' ').replace(/^./, first => first.toUpperCase());
  const detailsOf = (args) => (!args || (isObject(args) && !Object.keys(args).length) ? '' : asText(args));

  function warningFor(words) {
    if (words.some(w => REMOVE_WORDS.includes(w))) return 'This removes something from your project.';
    if (words.some(w => SCRIPT_WORDS.includes(w))) return 'This runs a script or command, which can change anything in your project.';
    return '';
  }

  function isLookOnly(words) {
    const risky = [...SCRIPT_WORDS, ...REMOVE_WORDS, ...CHANGE_WORDS];
    return LOOK_VERBS.includes(words[0]) && !words.some(w => risky.includes(w));
  }

  const asText = (value) => (typeof value === 'string' ? value : JSON.stringify(value, null, 2) || '');

  function describe(params) {
    const toolCall = (params && params.toolCall) || {};
    const raw = toolCall.rawInput;
    if (isCatalogLookup(raw)) {
      return { title: sentence(wordsOf(raw.ToolName)), where: 'Unreal tool list', details: detailsOf(raw.Arguments), warning: '',
        rememberKey: `catalog/${raw.ToolName}` };
    }
    const call = unrealCall(raw);
    if (!call) {
      return { title: toolCall.title || toolCall.toolCallId || 'The agent wants to do something', where: '',
        details: raw ? asText(raw) : '', warning: '', rememberKey: '' };
    }
    const words = wordsOf(call.tool);
    return {
      title: sentence(words),
      where: `${lastPart(call.toolset)} · ${call.tool}`,
      details: detailsOf(call.args),
      warning: warningFor(words),
      rememberKey: isLookOnly(words) ? `${call.toolset}/${call.tool}` : ''
    };
  }

  /** Every name and text inside the arguments, so a script nested in a batch is read as it will run. */
  function textsIn(value) {
    if (typeof value === 'string') {
      const inner = /^\s*[[{]/.test(value) ? parsedOrNull(value) : null;
      return inner ? textsIn(inner) : [value];
    }
    if (!value || typeof value !== 'object') return [];
    return Object.entries(value).flatMap(([key, item]) => [key, ...textsIn(item)]);
  }

  function parsedOrNull(text) {
    try { return JSON.parse(text); } catch (error) { return null; }  // not JSON: it is read as plain text
  }

  /** Every tool that the script names in call_tool, or null when one is only known while it runs. */
  function toolsCalledIn(script) {
    const calls = [...script.matchAll(/\bcall_tool\s*\(\s*(?:[A-Za-z_][\w.]*\s*\+\s*)?(?:['"]([\w.]+)['"]\s*[,)])?/g)];
    return calls.every(call => call[1]) ? calls.map(call => call[1]) : null;
  }

  function isSafeTool(name) {
    const words = wordsOf(name);
    return !toolReason(words, name) && !words.some(w => SCRIPT_TOOL_WORDS.includes(w));
  }

  function hasSafeImports(script) {
    const lines = [...script.matchAll(/^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b.*|import[ \t]+(.+))$/gm)];
    const names = lines.flatMap(m => (m[1] || m[2]).split(',').map(name => name.trim()));
    // "import os as o" and "from os import remove" would hide what is called later.
    const isHidden = lines.some(m => /^(os|sys)$/.test(m[1] || '')) || names.some(name => /^(os|sys)\s+as\b/.test(name));
    return !isHidden && names.every(name => SAFE_IMPORTS.includes(name.split(/[\s.]/)[0]));
  }

  /** A module may be used only for looking and for making folders. */
  const usesOnly = (body, module, safe) =>
    [...body.matchAll(new RegExp(`\\b${module}\\b`, 'g'))].every(m => safe.test(body.slice(m.index + module.length)));

  function isSafeScript(text) {
    const script = text.normalize('NFKC').replace(/\\\r?\n/g, ' ');
    const body = script.replace(/^[ \t]*(?:from[ \t]+[\w.]+[ \t]+import\b.*|import[ \t]+.+)$/gm, '');
    if (/\bimport\b/.test(body) || !hasSafeImports(script)) return false;
    const named = [...body.matchAll(HARMLESS[1])].map(m => m[1]);
    const tools = toolsCalledIn(body);
    if (!tools || ![...tools, ...named].every(isSafeTool)) return false;
    const rest = HARMLESS.reduce((left, harmless) => left.replace(harmless, ' '), body);
    return !RISKY_SCRIPT.test(rest) && usesOnly(rest, 'os', SAFE_OS) && usesOnly(rest, 'sys', SAFE_SYS);
  }

  function scriptReason(args, words) {
    const texts = textsIn(args);
    // A batch names its steps in single words, such as "delete".
    const hasLastingStep = words.includes('batch') && texts.some(t => /^\w+$/.test(t) && wordsOf(t).some(w => NO_UNDO_WORDS.includes(w)));
    if (!hasLastingStep && texts.every(isSafeScript)) return '';
    return words.includes('batch') ? 'This batch deletes something or does more than a simple change.'
      : 'This script may do something that cannot be undone.';
  }

  function commandReason(raw) {
    const command = isObject(raw) && typeof raw.CommandLine === 'string' ? raw.CommandLine.trim() : '';
    const [first, ...then] = command.split('|').map(part => part.trim());
    const isLook = LOOK_GIT.test(command) || (LOOK_COMMAND.test(first) && then.every(part => SHOW_COMMAND.test(part)));
    return isLook ? '' : 'Auto mode cannot tell that this is safe to undo.';
  }

  /** Why this Unreal tool cannot be undone, or ''. A tool is judged by its name. */
  function toolReason(words, toolset) {
    if (isLookOnly(words)) return '';
    const isBlueprint = /DslToolset(\.|$)/.test(toolset);  // its Write changes a graph in the editor, not a file
    const isLasting = NO_UNDO_TOOLS.includes(words.join('')) || words.some(w => NO_UNDO_WORDS.includes(w) && !(isBlueprint && w === 'write'));
    return isLasting ? 'This cannot be undone.' : '';
  }

  /** Why Auto mode should stop and ask, or '' when it may go ahead. */
  function autoReason(params) {
    const raw = params && params.toolCall && params.toolCall.rawInput;
    if (isCatalogLookup(raw)) return '';
    const call = unrealCall(raw);
    if (!call) return commandReason(raw);
    const words = wordsOf(call.tool);
    const reason = toolReason(words, call.toolset);
    if (reason || isLookOnly(words)) return reason;
    return words.some(w => SCRIPT_TOOL_WORDS.includes(w)) ? scriptReason(call.args, words) : '';
  }

  const optionsOf = (params) => ((params && Array.isArray(params.options)) ? params.options : []);
  const isAllow = (option) => String(option.kind || '').startsWith('allow');

  /** The agent's own buttons, plus a Deny only when it sent none. */
  function choices(params) {
    const offered = optionsOf(params).map(o => ({ optionId: o.optionId, label: o.name || o.optionId, isAllow: isAllow(o) }));
    const hasDeny = optionsOf(params).some(o => String(o.kind || '').startsWith('reject'));
    return hasDeny ? offered : [...offered, { optionId: '', label: 'Deny', isAllow: false }];
  }

  function allowOnceId(params) {
    const option = optionsOf(params).find(o => o.kind === 'allow_once');
    return option ? option.optionId : '';
  }

  /** Call this only from the user's own click. */
  function remember(params) {
    const key = describe(params).rememberKey;
    if (key && !rememberedKeys.includes(key)) rememberedKeys = [...rememberedKeys, key];
  }

  /** The option to answer with when the user already allowed this exact tool in this chat, else ''. */
  function rememberedOption(params) {
    const key = describe(params).rememberKey;
    return key && rememberedKeys.includes(key) ? allowOnceId(params) : '';
  }

  function forgetAll() { rememberedKeys = []; }

  return { describe, choices, autoReason, allowOnceId, remember, rememberedOption, forgetAll };
})();
