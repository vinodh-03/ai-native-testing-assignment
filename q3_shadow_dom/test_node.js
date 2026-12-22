/**
 * Node unit test for shadow_pierce.js -- no jsdom, no installs.
 *
 * A minimal DOM test double implements exactly the surface the traversal
 * uses (querySelectorAll('*'), shadowRoot, getAttribute, tagName,
 * textContent). This validates the ALGORITHM (recursion, scoring, sealed-
 * boundary detection, class-independence). It does NOT validate browser
 * fidelity -- for that, open demo.html in a real browser (see README).
 *
 * Run:  node test_node.js
 */
'use strict';
const assert = require('node:assert');
const { findAuthorizeButton, deepSearch, authorizeButtonPredicate,
        waitForAuthorizeButton, accessibleName } =
  require('./shadow_pierce.js');
const { attrsOf, walkPierced } = require('./cdp_fallback.js');

/** Minimal element double. `children` = light-DOM children of this root. */
function el(tag, attrs = {}, text = '') {
  return {
    tagName: tag.toUpperCase(),
    _attrs: attrs,
    textContent: text,
    shadowRoot: null,
    getAttribute(name) { return name in this._attrs ? this._attrs[name] : null; },
  };
}
/** Minimal root double: querySelectorAll('*') returns its elements. */
function root(elements) {
  return { querySelectorAll: (sel) => (sel === '*' ? elements : []) };
}

function buildTree({ paymentMode, obfuscatedClass }) {
  const button = el('button',
    { class: 'trigger-finalize', 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');
  const sandbox = el('security-sandbox', { id: 'iframe-sandbox-wrapper' });
  sandbox.shadowRoot = root([button]);                    // open
  const terminal = el('payment-terminal', { class: obfuscatedClass });
  const portal = el('enterprise-portal', { id: 'root-gateway' });
  portal.shadowRoot = root([terminal]);                   // open
  const documentRoot = root([portal]);

  if (paymentMode === 'open') {
    terminal.shadowRoot = root([sandbox]);                // open variant
  } else {
    terminal.shadowRoot = null; // CLOSED: page JS sees null; sandbox+button
    // exist in the real browser tree but are unreachable from here.
  }
  return { documentRoot, button, terminal, sandbox };
}

let passed = 0;
const queue = [];
function check(name, fn) { queue.push([name, fn]); }

console.log('Q3 shadow-piercing unit tests (Node, DOM test double)');

check('open variant: recursion reaches button through 3 nested roots', () => {
  const { documentRoot, button } = buildTree(
    { paymentMode: 'open', obfuscatedClass: 'obfuscated_v4_x89a' });
  const r = findAuthorizeButton(documentRoot);
  assert.strictEqual(r.status, 'found');
  assert.strictEqual(r.element, button);
  assert.strictEqual(r.visitedRoots, 4); // document + 3 shadow roots
  console.log(`        path: ${r.path.join(' > ')}`);
});

check('class regeneration does not matter (obfuscated class changed)', () => {
  const { documentRoot } = buildTree(
    { paymentMode: 'open', obfuscatedClass: 'obfuscated_q7_z31c_REGENERATED' });
  assert.strictEqual(findAuthorizeButton(documentRoot).status, 'found');
});

check('closed variant (the exhibit): sealed boundary reported, no false find', () => {
  const { documentRoot, terminal } = buildTree(
    { paymentMode: 'closed', obfuscatedClass: 'obfuscated_v4_x89a' });
  const r = findAuthorizeButton(documentRoot);
  assert.strictEqual(r.status, 'sealed');
  assert.strictEqual(r.sealedBoundaries.length, 1);
  assert.strictEqual(r.sealedBoundaries[0].host, terminal);
  console.log(`        sealed at: ${r.sealedBoundaries[0].path.join(' > ')}`);
  console.log(`        hint: ${r.hint}`);
});

check('Layer-3 retained closed root: find succeeds when hook captured it', () => {
  const { documentRoot, button, terminal, sandbox } = buildTree(
    { paymentMode: 'closed', obfuscatedClass: 'obfuscated_v4_x89a' });
  const retainedRoots = new WeakMap();
  retainedRoots.set(terminal, root([sandbox])); // as attachShadow hook would
  const r = findAuthorizeButton(documentRoot, { retainedRoots });
  assert.strictEqual(r.status, 'found');
  assert.strictEqual(r.element, button);
});

check('scoring: data-qa-state beats a same-text decoy button', () => {
  const decoy = el('button', { class: 'trigger-finalize' },
    'Authorize Ledger Funds'); // same class+text, no data-qa-state
  const { documentRoot, button } = buildTree(
    { paymentMode: 'open', obfuscatedClass: 'obfuscated_v4_x89a' });
  const withDecoy = root([decoy, ...documentRoot.querySelectorAll('*')]);
  const r = findAuthorizeButton(withDecoy);
  assert.strictEqual(r.status, 'found');
  assert.strictEqual(r.element, button);
});

check('ambiguity: two contract-matching buttons -> refuse to guess', () => {
  const a = el('button', { 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');
  const b = el('button', { 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');
  const r = findAuthorizeButton(root([a, b]));
  assert.strictEqual(r.status, 'ambiguous');
  assert.strictEqual(r.candidates.length, 2);
});

check('deepSearch never consults class: predicate ignores class-only match', () => {
  const impostor = el('div', { class: 'trigger-finalize' },
    'Authorize Ledger Funds');
  assert.strictEqual(authorizeButtonPredicate(impostor), 0); // not a button
  const { matches } = deepSearch(root([impostor]), authorizeButtonPredicate);
  assert.strictEqual(matches.length, 0);
});

/* ---- Scoring / safety edge cases ---- */

check('locked state is NOT clicked: data-qa-state=locked-token scores weak', () => {
  // The contract value encodes state: only 'unlocked-token' is the
  // authorise-ready button. A locked button with the right name must
  // not be treated as the target (score 1+5=6 < 11 threshold).
  const locked = el('button', { 'data-qa-state': 'locked-token' },
    'Authorize Ledger Funds');
  assert.strictEqual(authorizeButtonPredicate(locked), 6);
  assert.strictEqual(findAuthorizeButton(root([locked])).status, 'not-found');
});

check('contract on a non-button is ignored (role is required)', () => {
  const div = el('div', { 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');
  assert.strictEqual(authorizeButtonPredicate(div), 0);
  assert.strictEqual(findAuthorizeButton(root([div])).status, 'not-found');
});

check('explicit role=button on a div satisfies the role requirement', () => {
  const div = el('div',
    { role: 'button', 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');
  const r = findAuthorizeButton(root([div]));
  assert.strictEqual(r.status, 'found');
  assert.strictEqual(r.element, div);
});

check('aria-label is the accessible name when present', () => {
  const btn = el('button',
    { 'data-qa-state': 'unlocked-token', 'aria-label': 'Authorize Ledger Funds' },
    'Confirm'); // visible text differs; aria-label wins, as in browsers
  assert.strictEqual(accessibleName(btn), 'Authorize Ledger Funds');
  assert.strictEqual(authorizeButtonPredicate(btn), 16);
});

check('accessible name whitespace is normalised', () => {
  const btn = el('button', { 'data-qa-state': 'unlocked-token' },
    '  Authorize\n   Ledger   Funds  ');
  assert.strictEqual(authorizeButtonPredicate(btn), 16);
});

check('two contract matches stay ambiguous even if one scores higher', () => {
  // Deliberate safety rule: data-qa-state is the identity contract.
  // If two elements claim it, something is wrong with the page --
  // refuse to guess which one authorises funds, name or no name.
  const named = el('button', { 'data-qa-state': 'unlocked-token' },
    'Authorize Ledger Funds');           // score 16
  const unnamed = el('button', { 'data-qa-state': 'unlocked-token' },
    'Pay now');                          // score 11
  const r = findAuthorizeButton(root([named, unnamed]));
  assert.strictEqual(r.status, 'ambiguous');
  assert.strictEqual(r.candidates.length, 2);
});

check('multiple sealed boundaries are all reported with paths', () => {
  const a = el('payment-terminal', {});
  const b = el('fraud-check', {});
  const r = findAuthorizeButton(root([a, b]));
  assert.strictEqual(r.status, 'sealed');
  assert.strictEqual(r.sealedBoundaries.length, 2);
});

check('cyclic shadow references terminate (cycle guard)', () => {
  const host = el('loop-host', {});
  const cyclic = root([host]);
  host.shadowRoot = cyclic; // pathological: root contains its own host
  const r = findAuthorizeButton(cyclic);
  assert.strictEqual(r.status, 'not-found');
  assert.strictEqual(r.visitedRoots, 1);
});

check('async wait: late-mounting component is found via re-traversal', async () => {
  const late = root([]);
  const { documentRoot } = buildTree(
    { paymentMode: 'open', obfuscatedClass: 'obfuscated_v4_x89a' });
  setTimeout(() => {
    late.querySelectorAll = () => documentRoot.querySelectorAll('*');
  }, 60); // component mounts ~60ms after the search starts
  const started = Date.now();
  const r = await waitForAuthorizeButton(late, { timeoutMs: 2000 });
  assert.strictEqual(r.status, 'found');
  console.log(`        found after ${Date.now() - started}ms of retries`);
});

check('async wait: sealed exhibit returns sealed at timeout, not a hang', async () => {
  const { documentRoot } = buildTree(
    { paymentMode: 'closed', obfuscatedClass: 'obfuscated_v4_x89a' });
  const started = Date.now();
  const r = await waitForAuthorizeButton(documentRoot, { timeoutMs: 300 });
  assert.strictEqual(r.status, 'sealed');
  assert.ok(Date.now() - started < 1500, 'must respect the timeout budget');
});

/* ---- Layer-2 CDP tree-walk logic (synthetic pierced tree) ---- */

check('CDP pierced walk reaches button through open>closed>open roots', () => {
  // Mirrors DOM.getDocument({pierce:true}) output for the exhibit:
  // closed roots appear in shadowRoots[] with shadowRootType set.
  const button = { nodeName: 'BUTTON', backendNodeId: 42,
    attributes: ['class', 'trigger-finalize',
                 'data-qa-state', 'unlocked-token'] };
  const sandboxRoot = { nodeName: '#document-fragment',
    shadowRootType: 'open', children: [button] };
  const sandbox = { nodeName: 'SECURITY-SANDBOX',
    attributes: ['id', 'iframe-sandbox-wrapper'],
    shadowRoots: [sandboxRoot] };
  const terminalRoot = { nodeName: '#document-fragment',
    shadowRootType: 'closed', children: [sandbox] };
  const terminal = { nodeName: 'PAYMENT-TERMINAL',
    attributes: ['class', 'obfuscated_v4_x89a'],
    shadowRoots: [terminalRoot] };
  const portalRoot = { nodeName: '#document-fragment',
    shadowRootType: 'open', children: [terminal] };
  const portal = { nodeName: 'ENTERPRISE-PORTAL',
    attributes: ['id', 'root-gateway'], shadowRoots: [portalRoot] };
  const doc = { nodeName: '#document', children: [portal] };

  let found = null;
  for (const { node, path } of walkPierced(doc)) {
    if (attrsOf(node)['data-qa-state'] === 'unlocked-token') {
      found = { backendNodeId: node.backendNodeId, path: path.join(' > ') };
    }
  }
  assert.ok(found, 'button not reached through pierced tree');
  assert.strictEqual(found.backendNodeId, 42);
  assert.ok(found.path.includes('#shadow-root(closed)'), found.path);
  console.log(`        pierced path: ${found.path}`);
});

check('CDP attrsOf handles flat pairs and odd-length attribute lists', () => {
  assert.deepStrictEqual(attrsOf({ attributes: ['a', '1', 'b', '2'] }),
    { a: '1', b: '2' });
  assert.deepStrictEqual(attrsOf({ attributes: ['a'] }), {});
  assert.deepStrictEqual(attrsOf({}), {});
});

/* ---- Runner (sequential; supports async checks) ---- */
(async () => {
  for (const [name, fn] of queue) {
    await fn();
    passed += 1;
    console.log(`  PASS  ${name}`);
  }
  console.log(`\nAll ${passed} checks passed.`);
  console.log('Note: algorithm validation via test double. Browser behaviour ' +
    '(real closed-root sealing) is demonstrated by demo.html and verified ' +
    'headlessly by browser_check.py; the privileged CDP/accessibility ' +
    'fallback logic is unit-checked above, its live protocol run needs ' +
    'Chrome with --remote-debugging-port (see README).');
})().catch((err) => { console.error(err); process.exitCode = 1; });
