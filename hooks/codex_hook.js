#!/usr/bin/env node
'use strict';

const { run } = require('./hook');

function adapt(event) {
  if (
    !event ||
    typeof event !== 'object' ||
    typeof event.hook_event_name !== 'string'
  ) {
    return null;
  }

  const adapted = {
    ...event,
    session_id: `codex:${event.session_id || 'default'}`,
  };

  if (adapted.hook_event_name === 'PermissionRequest') {
    adapted.hook_event_name = 'Notification';
    adapted.notification_type = 'permission_prompt';
    adapted.message =
      event.tool_input?.description ||
      `Codex necesita aprobacion: ${event.tool_name || 'herramienta'}`;
  }

  if (event.tool_name === 'apply_patch') {
    adapted.tool_name = 'Edit';
    const files = [
      ...String(event.tool_input?.command || '').matchAll(
        /^\*\*\* (?:Update|Add|Delete) File: (.+)$/gm,
      ),
    ].map((match) => match[1].trim());
    adapted.tool_input = {
      file_path: files[0],
      file_paths: files,
    };
  }

  if (
    event.tool_name === 'exec_command' ||
    event.tool_name === 'shell_command'
  ) {
    adapted.tool_name = 'Bash';
    adapted.tool_input = {
      ...event.tool_input,
      command: event.tool_input?.cmd || event.tool_input?.command,
    };
  }

  if (
    adapted.hook_event_name === 'PreToolUse' &&
    event.tool_name === 'request_user_input'
  ) {
    adapted.hook_event_name = 'Notification';
    adapted.notification_type = 'agent_needs_input';
    adapted.message =
      event.tool_input?.questions
        ?.map((question) => question.question || question.title)
        .filter(Boolean)
        .join('\n') || 'Codex necesita tu respuesta.';
  }

  return adapted;
}

module.exports = { adapt };

if (require.main === module) run(adapt);
