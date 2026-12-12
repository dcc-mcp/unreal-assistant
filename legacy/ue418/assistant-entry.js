// This file belongs to the native plugin. The reviewed frontend stays intact.
import { mountHostAssistant } from './host.js';

const root = document.getElementById('root');
const bridge = window.auroraview;
let retired = false;
let unmount;
let retry;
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
    unmount = mountHostAssistant(root, id, {
      read: () => bridge.call('assistant.read', {}, {timeout: 65000}),
      dispatch: intent => bridge.call('assistant.dispatch', intent, {timeout: 30000}),
    }, {surface: 'unreal'});
  } catch {
    if (retired) return;
    root.textContent = 'Unreal 助手 · 正在等待当前编辑器注册';
    retry = setTimeout(connect, 1000);
  }
}
void connect();
