// This file belongs to the native plugin. The reviewed frontend stays intact.
import { mountHostAssistant } from './host.js';

const root = document.getElementById('root');
const bridge = window.auroraview;
let retired = false;
let unmount;
let retry;
const transportCache = new WeakMap();

// New frontends may ask for a narrow cumulative reply. Bridge it to the
// native progress call without exposing raw events, tools or credentials.
function hostTransport(instanceId) {
  const cached = transportCache.get(root);
  if (cached && cached.instanceId === instanceId) return cached.transport;
  let reading = false;
  let operating = false;
  const exclusive = async work => {
    if (operating) throw new Error('Assistant operation pending');
    operating = true;
    try { return await work(); }
    finally { operating = false; }
  };
  const transport = {
    read: () => bridge.call('assistant.read', {}, {timeout: 65000}),
    readProgress: async (sessionId, runKey, attempt) => {
      if (reading) return null;
      reading = true;
      try {
        const intent = {sessionId, runKey};
        if (attempt !== undefined) intent.attempt = attempt;
        return await bridge.call('assistant.progress', intent, {timeout: 10000});
      } catch {
        return null;
      } finally {
        reading = false;
      }
    },
    progressAttempts: true,
    dictation: intent => exclusive(() => bridge.call('assistant.dictation', intent, {timeout: 12000})),
    chooseWorkspace: sessionId => exclusive(() =>
      bridge.call('assistant.workspace', {type: 'chooseWorkspace', sessionId}, {timeout: 70000})),
    clearWorkspace: (sessionId, workspaceId) => exclusive(() =>
      bridge.call('assistant.workspace', {type: 'clearWorkspace', sessionId, workspaceId}, {timeout: 70000})),
    dispatch: intent => exclusive(() => bridge.call('assistant.dispatch', intent, {timeout: 30000})),
  };
  transportCache.set(root, {instanceId, transport});
  return transport;
}
window.addEventListener('pagehide', () => {
  retired = true;
  clearTimeout(retry);
  unmount?.();
}, {once: true});

async function connect() {
  if (retired) return;
  try {
    const id = await bridge.call('assistant.identity', {}, {timeout: 4000});
    if (retired) return;
    if (typeof id !== 'string' || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(id)) {
      throw new Error('Waiting for a native registration');
    }
    unmount = mountHostAssistant(root, id, hostTransport(id), {surface: 'unreal'});
  } catch {
    if (retired) return;
    root.textContent = 'Unreal 助手 · 正在等待当前编辑器注册';
    retry = setTimeout(connect, 1000);
  }
}
void connect();
