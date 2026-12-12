#!/usr/bin/env node
'use strict';

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const EVENTS = [
  'SessionStart',
  'UserPromptSubmit',
  'PreToolUse',
  'PermissionRequest',
  'PostToolUse',
  'Stop',
  'SessionEnd',
  'Interrupt',
  'PreCompact',
  'SubagentStart',
  'SubagentStop',
];
const MARK = 'codex_hook.js';
const LEGACY_MARK = 'hyprquickpaper-codex-hook.js';

function settingsPath() {
  return path.join(
    process.env.CODEX_HOME || path.join(os.homedir(), '.codex'),
    'hooks.json',
  );
}

function readSettings(file) {
  if (!fs.existsSync(file)) return {};
  const settings = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (
    !settings ||
    typeof settings !== 'object' ||
    Array.isArray(settings)
  ) {
    throw new Error(`Configuracion invalida en ${file}; no se realizaron cambios.`);
  }
  return settings;
}

function status() {
  const file = settingsPath();
  try {
    const settings = readSettings(file);
    const events = Object.entries(settings.hooks || {})
      .filter(([, groups]) =>
        Array.isArray(groups) &&
        groups.some((group) =>
          group?.hooks?.some((hook) =>
            String(hook?.command || '').includes(MARK) ||
            String(hook?.command || '').includes(LEGACY_MARK),
          ),
        ),
      )
      .map(([event]) => event);
    return {
      file,
      installed: EVENTS.every((event) => events.includes(event)),
      events,
    };
  } catch (error) {
    return {
      file,
      installed: false,
      events: [],
      error: error.message,
    };
  }
}

function configure(uninstall = false) {
  const file = settingsPath();
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const before = fs.existsSync(file)
    ? fs.readFileSync(file, 'utf8')
    : '';
  const settings = before.trim() ? readSettings(file) : {};
  const original = JSON.stringify(settings);

  if (
    settings.hooks !== undefined &&
    (!settings.hooks ||
      typeof settings.hooks !== 'object' ||
      Array.isArray(settings.hooks))
  ) {
    throw new Error(`Configuracion invalida en ${file}; no se realizaron cambios.`);
  }

  settings.hooks ||= {};
  for (const [event, groups] of Object.entries(settings.hooks)) {
    if (
      !Array.isArray(groups) ||
      groups.some((group) => !group || !Array.isArray(group.hooks))
    ) {
      throw new Error(`Grupos de hooks invalidos en ${file}; no se realizaron cambios.`);
    }
    settings.hooks[event] = groups.flatMap((group) => {
      const hooks = group.hooks.filter((hook) => {
        const command = String(hook?.command || '');
        return !command.includes(MARK) && !command.includes(LEGACY_MARK);
      });
      if (hooks.length === group.hooks.length) return [group];
      return hooks.length ? [{ ...group, hooks }] : [];
    });
    if (!settings.hooks[event].length) delete settings.hooks[event];
  }

  const script = path
    .resolve(__dirname, MARK)
    .replace(/\\/g, '/');
  const command = `node "${script}"`;

  if (!uninstall) {
    for (const event of EVENTS) {
      settings.hooks[event] ||= [];
      settings.hooks[event].push({
        hooks: [{ type: 'command', command, timeout: 3 }],
      });
    }
  }

  const after = `${JSON.stringify(settings, null, 2)}\n`;
  if (JSON.stringify(settings) !== original) {
    if (before) {
      const stamp = new Date().toISOString().replace(/[:.]/g, '-');
      fs.copyFileSync(file, `${file}.hqp-backup-${stamp}`);
    }
    fs.writeFileSync(file, after);
  }

  return { file, command };
}

module.exports = { configure, EVENTS, status };

if (require.main === module) {
  try {
    const uninstall = process.argv.includes('--uninstall');
    const result = configure(uninstall);
    console.log(
      `Hooks de Codex ${uninstall ? 'eliminados de' : 'instalados en'} ${result.file}`,
    );
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
