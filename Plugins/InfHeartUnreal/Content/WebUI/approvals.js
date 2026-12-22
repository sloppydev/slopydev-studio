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
  const SAFE_IMPORTS = ['unreal', 'math', 'json', 'random', 're', 'time'];
  const RISKY_SCRIPT = new RegExp(['delete', 'remove', 'destroy', 'unlink', 'rmtree', 'rename', 'overwrite', 'consolidate', 'revert',
    'exec', 'eval', '\\bsystem\\s*\\(', 'console', 'command', 'quit', '\\bexit', 'write', '\\bopen\\s*\\(', '\\bcompile\\s*\\(', '__',
    'getattr', 'setattr', 'globals', 'load_level', 'load_map', 'new_level', 'reload', 'download', 'https?:',
    'call_method', '\\bvars\\b', '\\bos\\b', '\\bsys\\b', '\\bmodules\\b', '\\._', 'check_?(in|out)', 'source_?control', 'move_', 'export',
    'replace_existing', '\\.py\\b'].join('|'), 'i');
  // A script runs unasked only if every call in it is one of these. A list of bad calls would always miss some.
  const SAFE_CALLS = ['print', 'len', 'range', 'str', 'int', 'float', 'bool', 'list', 'dict', 'set', 'tuple', 'sorted', 'reversed', 'min',
    'max', 'sum', 'round', 'abs', 'enumerate', 'zip', 'any', 'all', 'isinstance', 'super'];
  const SAFE_METHODS = ['append', 'extend', 'insert', 'format', 'join', 'split', 'strip', 'lstrip', 'rstrip', 'lower', 'upper', 'title',
    'replace', 'startswith', 'endswith', 'items', 'keys', 'values', 'index', 'dumps', 'loads', 'sub', 'match', 'group', 'sleep', 'time',
    'sqrt', 'sin', 'cos', 'tan', 'atan2', 'hypot', 'radians', 'degrees', 'floor', 'ceil', 'pow', 'uniform', 'randint', 'random', 'choice',
    'shuffle', 'seed', 'gauss', 'cast', 'length', 'lerp', 'normal', 'to_tuple', 'does_asset_exist', 'does_directory_exist'];
  const SAFE_METHOD_VERBS = ['get', 'set', 'find', 'list', 'is', 'has', 'add', 'spawn', 'create', 'make', 'log', 'save', 'load', 'duplicate',
    'attach', 'modify', 'select', 'import', 'count', 'connect', 'k2'];
  const BEFORE_BRACKET = ['if', 'elif', 'while', 'for', 'in', 'is', 'and', 'or', 'not', 'return', 'yield', 'else', 'lambda', 'assert', 'with', 'as'];
  const LOOK_COMMAND = /^(ls|dir|pwd|cat|type|Get-ChildItem|Get-Content|Get-Location|Test-Path)( [\w .:\\/*'"-]+)?$/i;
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

  function isSafeCall(before, ownFunctions) {
    const called = before.match(/(\.\s*)?([A-Za-z_]\w*)\s*$/);
    if (!called) return !/[\])}'"]\s*$/.test(before);  // a bracket that only groups, not one that calls a result
    const [, dot, name] = called;
    if (!dot) return SAFE_CALLS.includes(name) || BEFORE_BRACKET.includes(name) || ownFunctions.includes(name) || /^[A-Z]/.test(name);
    const isOwnMethod = /\bself\s*\.\s*\w+\s*$/.test(before) && ownFunctions.includes(name);
    return isOwnMethod || SAFE_METHODS.includes(name) || SAFE_METHOD_VERBS.includes(name.split('_')[0]) || /^[A-Z]/.test(name);
  }

  function isSafeScript(text) {
    const script = text.normalize('NFKC').replace(/\\\r?\n/g, ' ');
    if (RISKY_SCRIPT.test(script)) return false;
    const importLine = /^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b.*|import[ \t]+(.+))$/gm;
    const imports = [...script.matchAll(importLine)]
      .flatMap(m => (m[1] || m[2]).split(',').map(name => name.trim().split(/[\s.]/)[0]));
    const body = script.replace(importLine, '');
    if (/\bimport\b/.test(body) || !imports.every(name => SAFE_IMPORTS.includes(name))) return false;
    const ownFunctions = [...body.matchAll(/\bdef\s+([A-Za-z_]\w*)/g)].map(m => m[1]);
    return [...body.matchAll(/\(/g)].every(m => isSafeCall(body.slice(Math.max(0, m.index - 200), m.index), ownFunctions));
  }

  function scriptReason(args, words) {
    if (textsIn(args).every(isSafeScript)) return '';
    return words.includes('batch') ? 'This batch deletes something or does more than a simple change.'
      : 'This script may do something that cannot be undone.';
  }

  function commandReason(raw) {
    const command = isObject(raw) && typeof raw.CommandLine === 'string' ? raw.CommandLine.trim() : '';
    return LOOK_COMMAND.test(command) || LOOK_GIT.test(command) ? '' : 'Auto mode cannot tell that this is safe to undo.';
  }

  /** Why Auto mode should stop and ask, or '' when it may go ahead. Anything unknown asks. */
  function autoReason(params) {
    const raw = params && params.toolCall && params.toolCall.rawInput;
    if (isCatalogLookup(raw)) return '';
    const call = unrealCall(raw);
    if (!call) return commandReason(raw);
    const words = wordsOf(call.tool);
    if (isLookOnly(words)) return '';
    if (NO_UNDO_TOOLS.includes(words.join('')) || words.some(w => NO_UNDO_WORDS.includes(w))) return 'This cannot be undone.';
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
