// Pure bridge fixture. No renderer, sockets, real timers or native activation.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const file = new URL('../../legacy/ue418/assistant-entry.js', import.meta.url);
const source = readFileSync(file, 'utf8').replace("import { mountHostAssistant } from './host.js';", '');
const id = '00ab00cd-0001-4234-8abc-0123456789ef';
const settle = () => new Promise(resolve => setImmediate(resolve));

function fixture(initial = 'visible') {
  const events = new Map();
  const timers = new Set();
  const calls = [];
  const mounts = [];
  let closes = 0;
  const document = {
    visibilityState: initial,
    getElementById: () => ({}),
    addEventListener: (name, handler) => events.set(name, handler),
    removeEventListener(name, handler) {
      if (events.get(name) === handler) events.delete(name);
    },
  };
  const window = {
    addEventListener: document.addEventListener,
    auroraview: {
      call(method, params, options) {
        return new Promise((resolve, reject) => calls.push({method, params, options, resolve, reject}));
      },
    },
  };
  runInNewContext(source, {
    window, document,
    setTimeout(callback) { timers.add(callback); return callback; },
    clearTimeout(callback) { timers.delete(callback); },
    mountHostAssistant(root, identity, transport, options) {
      mounts.push({identity, transport, options});
      return () => ++closes;
    },
  });
  return {
    calls, mounts, timers, events, closes: () => closes,
    visibility(state) { document.visibilityState = state; events.get('visibilitychange')?.(); },
    close() { events.get('pagehide')(); },
  };
}

test('hidden cold open defers identity and discards an in-flight stale identity', async () => {
  const f = fixture('hidden');
  assert.equal(f.calls.length, 0);
  f.visibility('visible');
  f.visibility('hidden');
  f.visibility('visible');
  assert.equal(f.calls.length, 1);
  f.calls[0].resolve(id);
  await settle();
  assert.equal(f.mounts.length, 0);
  assert.equal(f.calls.length, 2);
  f.calls[1].resolve(id);
  await settle();
  assert.equal(f.mounts.length, 1);
  const {identity, options, transport} = f.mounts[0];
  assert.equal(identity, id);
  assert.equal(options.surface, 'unreal');
  assert.equal(options.linked, false);
  assert.equal('workbenchInput' in transport, false);
  assert.equal('revealFile' in transport, false);
  assert.equal('selectObject' in transport, false);
  assert.equal(f.events.has('visibilitychange'), false);
  f.close();
  assert.equal(f.closes(), 1);
});

test('hidden retry and page retirement never restart the bridge', async () => {
  const f = fixture();
  f.calls[0].reject(new Error('not registered'));
  await settle();
  assert.equal(f.timers.size, 1);
  const [queued] = f.timers;
  f.visibility('hidden');
  assert.equal(f.timers.size, 0);
  queued();
  assert.equal(f.calls.length, 1);
  f.visibility('visible');
  assert.equal(f.calls.length, 2);
  f.close();
  f.calls[1].resolve(id);
  await settle();
  assert.equal(f.mounts.length, 0);
  assert.equal(f.timers.size, 0);
  assert.equal(f.events.has('visibilitychange'), false);
});

test('progress is single-flight and a failed write is never retried', async () => {
  const f = fixture();
  f.calls[0].resolve(id);
  await settle();
  const {transport} = f.mounts[0];
  const progress = transport.readProgress('s', 'run', 1);
  assert.equal(await transport.readProgress('s', 'run', 1), null);
  assert.equal(f.calls[1].method, 'assistant.progress');
  assert.ok(f.calls[1].options.timeout > 10000);
  f.calls[1].resolve(null);
  await progress;
  const write = transport.dispatch({type: 'send', sessionId: 's', text: 'test'});
  f.calls[2].reject(new Error('interrupted'));
  await assert.rejects(write, /interrupted/);
  assert.equal(f.calls.length, 3);
  assert.equal(f.timers.size, 0);
  f.close();
});
