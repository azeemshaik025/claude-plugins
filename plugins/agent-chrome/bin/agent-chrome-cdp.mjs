// CDP engine for agent-chrome: create and DRIVE tabs of a headless Chrome entirely over CDP.
// There is no window, so nothing it does can show on screen or steal focus — reads AND interactive
// work (click, fill, type, upload) run on the tab's own debugger socket.
//   node agent-chrome-cdp.mjs <port> read <url> [--wait-fn <js>] [--wait-ms n] [--eval '(expr)'] [--timeout ms] [--scroll n]
//   node agent-chrome-cdp.mjs <port> session <name> <verb> [args]
//       verbs: open|go <url> · url · eval '(expr)' · click <css> · fill <css> <value> · type <text>
//              key <Enter|Tab|Escape|Backspace|ArrowUp|ArrowDown> · upload <css> <abs-path> · wait <css> [ms]
//              · snapshot · close
//   node agent-chrome-cdp.mjs <port> live-sessions                                     -> names of sessions holding a live tab
import { readFileSync, writeFileSync, mkdirSync, rmSync, readdirSync } from 'node:fs';

if (typeof WebSocket === 'undefined') { console.error('agent-chrome: needs Node 22 or later'); process.exit(1); }
const argv = process.argv.slice(2);
const [port, cmd] = argv;
const sleep = ms => new Promise(r => setTimeout(r, ms));
const J = JSON.stringify;
const readStdin = () => { try { return readFileSync(0, 'utf8'); } catch { return ''; } };   // for eval/--eval --stdin (heredoc)
const SDIR = process.env.AGENT_CHROME_SDIR || `${process.env.HOME}/.agent-chrome/cdp-sessions`;
const KEYS = {
  Enter: { key: 'Enter', code: 'Enter', vk: 13, text: '\r' },
  Tab: { key: 'Tab', code: 'Tab', vk: 9 },
  Escape: { key: 'Escape', code: 'Escape', vk: 27 },
  Backspace: { key: 'Backspace', code: 'Backspace', vk: 8 },
  ArrowUp: { key: 'ArrowUp', code: 'ArrowUp', vk: 38 },
  ArrowDown: { key: 'ArrowDown', code: 'ArrowDown', vk: 40 },
};
const SNAP_JS = `(()=>[...document.querySelectorAll('a,button,input,select,textarea,[role=button],[contenteditable=true]')]
  .map(el=>{const r=el.getBoundingClientRect();return{tag:el.tagName.toLowerCase(),type:el.type||null,id:el.id||null,
    name:el.getAttribute('name')||null,text:(el.innerText||el.value||el.placeholder||'').trim().slice(0,60),
    vis:r.width>0&&r.height>0};}).filter(e=>e.vis).slice(0,200))()`;

function client(wsUrl) {
  const ws = new WebSocket(wsUrl);
  let id = 0; const pend = {}, waits = {};
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.id && pend[m.id]) { pend[m.id](m.result || m.error); delete pend[m.id]; }
    else if (m.method && waits[m.method]) { const r = waits[m.method]; waits[m.method] = []; r.forEach(fn => fn(m.params)); }
  };
  const ready = new Promise(r => ws.onopen = r);
  const send = (method, params) => new Promise(r => { const i = ++id; pend[i] = r; ws.send(JSON.stringify({ id: i, method, params })); });
  const once = method => new Promise(r => { (waits[method] = waits[method] || []).push(r); });
  return { ws, ready, send, once };
}

const ver = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
const B = client(ver.webSocketDebuggerUrl); await B.ready;

const pages = async () => (await (await fetch(`http://127.0.0.1:${port}/json/list`)).json()).filter(p => p.type === 'page');

async function withPage(targetId, fn) {
  let wsUrl;
  for (let i = 0; i < 100; i++) { const p = (await pages()).find(x => x.id === targetId && x.webSocketDebuggerUrl); if (p) { wsUrl = p.webSocketDebuggerUrl; break; } await sleep(50); }
  if (!wsUrl) throw new Error('target gone');
  const P = client(wsUrl); await P.ready;
  await P.send('Page.enable', {}); await P.send('Runtime.enable', {});
  await P.send('Emulation.setFocusEmulationEnabled', { enabled: true });   // page behaves as focused w/o coming to front
  const evalv = async expr => (await P.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true }))?.result?.value;
  try { return await fn(P, evalv); } finally { P.ws.close(); }
}

async function navigateWait(P, evalv, url, { waitFn, waitMs, budget = 25000 } = {}) {
  const loaded = P.once('Page.loadEventFired');
  await P.send('Page.navigate', { url: url || 'about:blank' });
  let cap; await Promise.race([loaded, new Promise(r => cap = setTimeout(r, Math.min(budget, 20000)))]);
  clearTimeout(cap);   // a live timer would hold the process open for the full cap after a fast load
  const deadline = Date.now() + budget;
  while (Date.now() < deadline && (await evalv('document.readyState')) !== 'complete') await sleep(150);
  if (waitFn) while (Date.now() < deadline && (await evalv(`!!(${waitFn})`)) !== true) await sleep(200);
  if (waitMs) await sleep(waitMs);
}

// evaluate one expression and report a thrown error instead of a silent null, so a caller never reads a failure as "no data"
async function evalReport(P, expr) {
  const r = await P.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
  if (r.exceptionDetails) return { result: null, error: r.exceptionDetails.exception?.description || r.exceptionDetails.text || 'eval threw' };
  return { result: r.result?.value ?? null };
}

const tidFile = name => `${SDIR}/${name}`;
async function liveTarget(name) {
  try { const id = readFileSync(tidFile(name), 'utf8').trim(); return (await pages()).some(p => p.id === id) ? id : null; } catch { return null; }
}
async function ensureTarget(name) {
  let id = await liveTarget(name);
  if (!id) { const t = await B.send('Target.createTarget', { url: 'about:blank', background: true }); id = t.targetId; mkdirSync(SDIR, { recursive: true }); writeFileSync(tidFile(name), id); }
  return id;
}

if (cmd === 'read') {
  const url = argv[2], rest = argv.slice(3);
  let evalJs, waitFn, waitMs = 0, hardMs = 45000, scrollN = 0;
  for (let i = 0; i < rest.length; i++) {
    if (rest[i] === '--eval') evalJs = rest[++i];
    else if (rest[i] === '--wait-fn') waitFn = rest[++i];
    else if (rest[i] === '--wait-ms') waitMs = +rest[++i];
    else if (rest[i] === '--timeout') hardMs = +rest[++i];
    else if (rest[i] === '--scroll') scrollN = +rest[++i];
  }
  if (evalJs === '--stdin') evalJs = readStdin();
  const hard = setTimeout(() => { try { console.log(J({ url: null, timeout: true })); } catch {} process.exit(0); }, hardMs);
  const t = await B.send('Target.createTarget', { url: 'about:blank', background: true });
  const out = await withPage(t.targetId, async (P, evalv) => {
    await navigateWait(P, evalv, url, { waitFn, waitMs, budget: Math.max(10000, hardMs - 8000) });
    let lastH = 0, stable = 0;                                    // scroll to the bottom until the page stops growing (lazy lists)
    for (let i = 0; i < scrollN; i++) {
      await evalv('window.scrollTo(0, document.body.scrollHeight)'); await sleep(800);
      const h = (await evalv('document.body.scrollHeight')) || 0;
      if (h <= lastH) { if (++stable >= 2) break; } else stable = 0;
      lastH = h;
    }
    const o = { url: await evalv('location.href') };
    if (evalJs) { const e = await evalReport(P, evalJs); o.result = e.result; if (e.error) o.error = e.error; }
    return o;
  });
  console.log(J(out));
  clearTimeout(hard);
  try { await B.send('Target.closeTarget', { targetId: t.targetId }); } catch {}
  B.ws.close();

} else if (cmd === 'session') {
  const name = argv[2], verb = argv[3], rest = argv.slice(4);
  if (!/^[\w-][\w.-]*$/.test(name)) { console.log(J({ ok: false, err: 'a session name is letters, digits, dots, dashes and underscores' })); process.exit(2); }   // it names a file
  const needs = !['open', 'new', 'go'].includes(verb);
  let id = await liveTarget(name);
  if (needs && !id) { console.log(J({ ok: false, err: `no session '${name}'; run: agent-chrome --session ${name} open <url>` })); B.ws.close(); process.exit(1); }
  const hard = setTimeout(() => { try { console.log(J({ ok: false, timeout: true })); } catch {} process.exit(0); }, 40000);
  let out;
  if (verb === 'open' || verb === 'new' || verb === 'go') {
    id = await ensureTarget(name);
    out = await withPage(id, async (P, evalv) => { await navigateWait(P, evalv, rest[0]); return { url: await evalv('location.href') }; });
  } else if (verb === 'url') {
    out = await withPage(id, async (P, evalv) => ({ url: await evalv('location.href') }));
  } else if (verb === 'eval') {
    const expr = rest[0] === '--stdin' ? readStdin() : rest.join(' ');
    if (!expr.trim()) out = { ok: false, err: 'eval: empty expression (nothing on --stdin?)' };
    else out = await withPage(id, async (P) => await evalReport(P, expr));
  } else if (verb === 'click') {
    // trusted click: real Input mouse events at the element's centre (isTrusted=true, so forms that ignore synthetic clicks accept it)
    out = await withPage(id, async (P, evalv) => {
      const box = await evalv(`(()=>{const el=document.querySelector(${J(rest[0])});if(!el)return null;el.scrollIntoView({block:'center',inline:'center',behavior:'instant'});const r=el.getBoundingClientRect();return{x:Math.round(r.left+r.width/2),y:Math.round(r.top+r.height/2),w:r.width,h:r.height,tag:el.tagName.toLowerCase()};})()`);
      if (!box) return { ok: false, err: 'no element' };
      if (!box.w || !box.h) return { ok: false, err: 'element not visible' };
      for (const [type, extra] of [['mouseMoved', {}], ['mousePressed', { button: 'left', clickCount: 1 }], ['mouseReleased', { button: 'left', clickCount: 1 }]])
        await P.send('Input.dispatchMouseEvent', { type, x: box.x, y: box.y, ...extra });
      return { ok: true, tag: box.tag, trusted: true };
    });
  } else if (verb === 'fill') {
    const sel = rest[0], val = rest.slice(1).join(' ');
    out = await withPage(id, async (P, evalv) => await evalv(`(()=>{const el=document.querySelector(${J(sel)});if(!el)return{ok:false,err:'no element'};el.focus();const p=el instanceof HTMLTextAreaElement?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;const d=Object.getOwnPropertyDescriptor(p,'value');if(d&&d.set)d.set.call(el,${J(val)});else el.value=${J(val)};el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}));return{ok:true};})()`));
  } else if (verb === 'upload') {
    const sel = rest[0], path = rest.slice(1).join(' ');
    out = await withPage(id, async (P) => {
      await P.send('DOM.enable', {});
      const doc = await P.send('DOM.getDocument', { depth: 0 });
      const root = doc?.root?.nodeId;
      if (!root) return { ok: false, err: 'no document' };
      const q = await P.send('DOM.querySelector', { nodeId: root, selector: sel });
      if (!q?.nodeId) return { ok: false, err: 'no file input' };
      const r = await P.send('DOM.setFileInputFiles', { files: [path], nodeId: q.nodeId });
      if (r && r.message) return { ok: false, err: r.message };          // CDP error (bad path, not a file input)
      return { ok: true, file: path };
    });
  } else if (verb === 'type') {
    await withPage(id, async P => { await P.send('Input.insertText', { text: rest.join(' ') }); });
    out = { ok: true };
  } else if (verb === 'key') {
    const k = KEYS[rest[0]];
    if (!k) out = { ok: false, err: `unknown key '${rest[0]}'` };
    else { await withPage(id, async P => { for (const type of ['keyDown', 'keyUp']) await P.send('Input.dispatchKeyEvent', { type, key: k.key, code: k.code, windowsVirtualKeyCode: k.vk, nativeVirtualKeyCode: k.vk, ...(type === 'keyDown' && k.text ? { text: k.text } : {}) }); }); out = { ok: true }; }
  } else if (verb === 'wait') {
    const sel = rest[0], ms = +(rest[1] || 15000);
    out = await withPage(id, async (P, evalv) => { const d = Date.now() + ms; while (Date.now() < d) { if (await evalv(`!!document.querySelector(${J(sel)})`)) return { ok: true }; await sleep(200); } return { ok: false, err: 'timeout' }; });
  } else if (verb === 'snapshot') {
    out = await withPage(id, async (P, evalv) => ({ els: await evalv(SNAP_JS) }));
  } else if (verb === 'close') {
    try { await B.send('Target.closeTarget', { targetId: id }); } catch {}
    try { rmSync(tidFile(name)); } catch {}
    out = { ok: true };
  } else {
    out = { ok: false, err: `unknown verb '${verb}'` };
  }
  console.log(J(out));
  clearTimeout(hard);
  B.ws.close();

} else if (cmd === 'live-sessions') {
  // names of --session tabs still open, so stop/signin can refuse to quit the shared Chrome under another chat
  const names = [];
  try {
    const live = new Set((await pages()).map(p => p.id));
    for (const name of readdirSync(SDIR)) { try { if (live.has(readFileSync(tidFile(name), 'utf8').trim())) names.push(name); } catch {} }
  } catch {}
  console.log(names.join('\n'));
  B.ws.close();
}
