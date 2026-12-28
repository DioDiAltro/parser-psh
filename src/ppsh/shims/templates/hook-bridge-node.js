#!/usr/bin/env node
'use strict';
/**
 * ppsh-hook-bridge.js
 * Lightweight Node.js shim translating Antigravity strict camelCase hook I/O
 * to/from Claude Code snake_case hook scripts without modifying original logic.
 *
 * Usage: node scripts/ppsh-hook-bridge.js <EventName> <RelativeTargetScript>
 */

const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');

const TOOL_MAP = {
  run_command: 'Bash',
  replace_file_content: 'Edit',
  write_to_file: 'Write',
  view_file: 'Read',
  grep_search: 'Grep',
  find_by_name: 'Glob',
  invoke_subagent: 'Agent',
  send_message: 'SendMessage',
  lookup_skill: 'Skill',
};

function readStdin() {
  try {
    const raw = fs.readFileSync(0, 'utf8').trim();
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

function toClaudePayload(agy, eventName) {
  const toolCall = agy.toolCall || {};
  const args = toolCall.args || {};
  const claudeToolName = TOOL_MAP[toolCall.name] || toolCall.name || '';

  const toolInput = Object.assign({}, args);
  if (args.CommandLine !== undefined && toolInput.command === undefined) {
    toolInput.command = args.CommandLine;
  }
  if (args.TargetFile !== undefined && toolInput.file_path === undefined) {
    toolInput.file_path = args.TargetFile;
  }
  if (args.AbsolutePath !== undefined && toolInput.file_path === undefined) {
    toolInput.file_path = args.AbsolutePath;
  }

  return {
    hook_event_name: eventName,
    cwd: agy.cwd || process.cwd(),
    source: agy.source || 'startup',
    tool_name: claudeToolName,
    tool_input: toolInput,
    tool_response: agy.toolResult || agy.tool_response,
  };
}

function toAntigravityOutput(claudeOut, eventName) {
  if (!claudeOut || typeof claudeOut !== 'object') return null;

  const hso = claudeOut.hookSpecificOutput || {};

  if (eventName === 'PreToolUse') {
    if (hso.permissionDecision === 'deny') {
      return {
        decision: 'deny',
        reason: hso.permissionDecisionReason || claudeOut.reason || 'Denied by hook',
      };
    }
    if (claudeOut.decision === 'block') {
      return {
        decision: 'deny',
        reason: claudeOut.reason || 'Blocked by hook',
      };
    }
  }

  if (eventName === 'SessionStart' || eventName === 'PreInvocation') {
    if (hso.additionalContext) {
      return {
        injectSteps: [
          {
            systemMessage: {
              systemMessage: String(hso.additionalContext),
            },
          },
        ],
      };
    }
  }

  if (eventName === 'Stop') {
    if (claudeOut.decision === 'block') {
      return {
        decision: 'continue',
        reason: claudeOut.reason || 'Continuation requested by hook',
      };
    }
  }

  return null;
}

function main() {
  const [, , eventName = 'PreToolUse', relTarget] = process.argv;
  if (!relTarget) {
    process.exit(0);
  }

  const pluginRoot = path.resolve(__dirname, '..');
  const targetScript = path.resolve(pluginRoot, relTarget);
  if (!fs.existsSync(targetScript)) {
    process.exit(0);
  }

  const agyInput = readStdin();
  const claudePayload = toClaudePayload(agyInput, eventName);

  const res = spawnSync(process.execPath, [targetScript], {
    input: JSON.stringify(claudePayload),
    encoding: 'utf8',
    env: Object.assign({}, process.env, {
      CLAUDE_PLUGIN_ROOT: pluginRoot,
      PLUGIN_ROOT: pluginRoot,
    }),
  });

  const stdout = (res.stdout || '').trim();
  if (stdout) {
    try {
      const parsed = JSON.parse(stdout);
      const agyOut = toAntigravityOutput(parsed, eventName);
      if (agyOut) {
        process.stdout.write(JSON.stringify(agyOut) + '\n');
      }
    } catch {
      // Non-JSON stdout from target script: pass through
      process.stdout.write(stdout + '\n');
    }
  }

  process.exit(typeof res.status === 'number' ? res.status : 0);
}

main();
