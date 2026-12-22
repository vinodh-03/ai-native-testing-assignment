/**
 * Q3 Layer 2 -- privileged fallback for the SEALED (closed) boundary.
 * Vinod Gundu, GITAM B.Tech CSE. AI use explicitly permitted.
 *
 * When Layer 1 (shadow_pierce.js) reports status:'sealed', page JavaScript
 * has reached a hard platform limit. The correct escalation is a channel
 * the browser grants to test drivers, not a cleverer selector:
 *
 *   A. CDP DOM domain:  DOM.getDocument({depth:-1, pierce:true})
 *      `pierce:true` makes DevTools return shadow trees INCLUDING closed
 *      roots (each node carries shadowRoots[] with shadowRootType
 *      'open'|'closed' and a backendNodeId). We walk that tree matching on
 *      attributes (data-qa-state) -- still never on class -- then
 *      DOM.resolveNode({backendNodeId}) + Runtime.callFunctionOn to click.
 *
 *   B. CDP Accessibility domain: Accessibility.getFullAXTree()
 *      The browser builds the accessibility tree internally, flattening
 *      open AND closed shadow content. Find role='button' with the
 *      expected accessible name/state, take its backendDOMNodeId, resolve
 *      and click the same way. This is the runtime counterpart of the
 *      accessibility-tree system prompt in
 *      system_prompt_accessibility_cot.md.
 *
 * This is also, in essence, how Playwright/Selenium-class drivers reach
 * closed-shadow nodes in Chromium (privileged protocol, not page JS).
 * Caveats: Chromium-family only for CDP; Firefox/WebKit need their own
 * driver channels (e.g. WebDriver BiDi / Marionette accessibility APIs);
 * a genuinely cross-origin <iframe> additionally requires switching to
 * that frame's execution context first.
 *
 * STATUS: tree-walk/attribute logic unit-checked in test_node.js on a
 * synthetic pierced tree mirroring the exhibit (found backendNodeId=42
 * through open>closed>open roots); the live CDP protocol exchange has
 * NOT been executed here and needs a real Chrome session. To run:
 *   1. Serve this folder:   python3 -m http.server 8000
 *   2. Launch Chrome:       google-chrome --remote-debugging-port=9222 \
 *                             http://127.0.0.1:8000/demo.html
 *   3. node cdp_fallback.js            (Node >= 21: global fetch/WebSocket)
 */
'use strict';

const DEBUG_BASE = process.env.CDP_BASE || 'http://127.0.0.1:9222';

/** Minimal CDP client over WebSocket: id-correlated request/response. */
class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.nextId = 1;
    this.pending = new Map();
    ws.addEventListener('message', (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      }
    });
  }
  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
}

async function connectToPage() {
  const targets = await (await fetch(`${DEBUG_BASE}/json/list`)).json();
  const page = targets.find((t) => t.type === 'page');
  if (!page) throw new Error('No page target; open demo.html in Chrome first');
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', reject, { once: true });
  });
  return new Cdp(ws);
}

/** CDP node.attributes is a flat [name, value, name, value, ...] array. */
function attrsOf(node) {
  const out = {};
  const flat = node.attributes || [];
  for (let i = 0; i + 1 < flat.length; i += 2) out[flat[i]] = flat[i + 1];
  return out;
}

/** Depth-first walk of the pierced DOM tree, descending into shadowRoots. */
function* walkPierced(node, path = []) {
  const here = [...path, (node.nodeName || '?').toLowerCase()];
  yield { node, path: here };
  for (const child of node.children || []) yield* walkPierced(child, here);
  for (const shadow of node.shadowRoots || []) {
    yield* walkPierced(shadow,
      [...here, `#shadow-root(${shadow.shadowRootType})`]);
  }
  if (node.contentDocument) yield* walkPierced(node.contentDocument, here);
}

async function clickBackendNode(cdp, backendNodeId) {
  const { object } = await cdp.send('DOM.resolveNode', { backendNodeId });
  await cdp.send('Runtime.callFunctionOn', {
    objectId: object.objectId,
    functionDeclaration: 'function() { this.scrollIntoView(); this.click(); }',
  });
}

/** Strategy A: pierced DOM walk, match on data-qa-state (never class). */
async function findViaDomPierce(cdp) {
  await cdp.send('DOM.enable');
  const { root } = await cdp.send('DOM.getDocument',
    { depth: -1, pierce: true });
  for (const { node, path } of walkPierced(root)) {
    const attrs = attrsOf(node);
    if (attrs['data-qa-state'] === 'unlocked-token') {
      console.log('[CDP-DOM] found via pierce:', path.join(' > '));
      return node.backendNodeId;
    }
  }
  return null;
}

/** Strategy B: accessibility tree, match on role + accessible name/state. */
async function findViaAxTree(cdp) {
  await cdp.send('Accessibility.enable');
  const { nodes } = await cdp.send('Accessibility.getFullAXTree');
  for (const ax of nodes) {
    const role = ax.role && ax.role.value;
    const name = ax.name && ax.name.value;
    if (role === 'button' && name === 'Authorize Ledger Funds' &&
        ax.backendDOMNodeId) {
      console.log('[CDP-AX] found button in accessibility tree, ' +
        `backendDOMNodeId=${ax.backendDOMNodeId}`);
      return ax.backendDOMNodeId;
    }
  }
  return null;
}

async function main() {
  const cdp = await connectToPage();
  // Prefer the accessibility tree (semantic, layout-independent); fall back
  // to the pierced DOM walk. Either way the click goes through
  // backendNodeId -- no page-side selector ever touches the sealed tree.
  const backendNodeId = (await findViaAxTree(cdp)) ??
    (await findViaDomPierce(cdp));
  if (!backendNodeId) {
    console.error('Target not found via CDP either; is demo.html loaded?');
    process.exitCode = 1;
    return;
  }
  await clickBackendNode(cdp, backendNodeId);
  console.log('[CDP] click dispatched through backendNodeId. Verify the ' +
    'aria-live status change inside the sandbox / in the AX tree.');
}

if (require.main === module) {
  main().catch((err) => { console.error(err); process.exitCode = 1; });
}
module.exports = { attrsOf, walkPierced };
