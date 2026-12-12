#!/usr/bin/env node
'use strict';

const http = require('node:http');

const PORT = Number(process.env.HYPRQUICKPAPER_PORT) || 47824;
function slim(event) {
  if (!event || typeof event !== 'object' || Array.isArray(event)) return {};
  const name = event.hook_event_name;
  return typeof name === 'string'
    ? { hook_event_name: name.slice(0, 64) }
    : {};
}

function run(adapt = (event) => event) {
  let raw = '';
  let exited = false;

  const bail = () => {
    if (!exited) {
      exited = true;
      process.exit(0);
    }
  };

  setTimeout(bail, 2000).unref();
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => {
    raw += chunk;
    if (raw.length > 8 * 1024 * 1024) bail();
  });
  process.stdin.on('error', bail);
  process.stdin.on('end', () => {
    let event;
    try {
      event = adapt(JSON.parse(raw));
      if (!event || typeof event !== 'object') return bail();
    } catch {
      return bail();
    }

    const body = JSON.stringify(slim(event));
    const request = http.request(
      {
        host: '127.0.0.1',
        port: PORT,
        path: '/event',
        method: 'POST',
        headers: {
          'content-type': 'application/json',
          'content-length': Buffer.byteLength(body),
        },
        timeout: 800,
      },
      (response) => {
        response.resume();
        response.on('end', bail);
      },
    );
    request.on('timeout', () => {
      request.destroy();
      bail();
    });
    request.on('error', bail);
    request.end(body);
  });
}

module.exports = { run, slim };

if (require.main === module) run();
