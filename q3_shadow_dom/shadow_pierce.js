/**
 * Q3 -- Sealed Closed-Boundary Shadow DOM Pathfinding
 * Vinod Gundu, final-year B.Tech CSE, GITAM University.
 * Frugal Testing Generative AI role. AI use explicitly permitted.
 *
 * Target exhibit:
 *   <enterprise-portal id="root-gateway">
 *     #shadow-root (open)
 *       <payment-terminal class="obfuscated_v4_x89a">   <- class regenerates
 *         #shadow-root (closed)                          on every reload
 *           <security-sandbox id="iframe-sandbox-wrapper">
 *             #shadow-root (open)
 *               <button class="trigger-finalize"
 *                       data-qa-state="unlocked-token">
 *                 Authorize Ledger Funds</button>
 *
 * THE HONEST CORE FACT (say this first in any interview):
 * Page JavaScript CANNOT pierce a closed shadow root. That is not a tooling
 * gap; it is the encapsulation guarantee the platform promises the component
 * author. `host.shadowRoot` returns null for a closed root, and no selector,
 * XPath, or clever traversal changes that. So a "resilient strategy" is a
 * LAYERED strategy, in this order:
 *
 *   Layer 1 (this file): recursive traversal of every OPEN root, matching on
 *     stable semantics only -- implicit/explicit ARIA role, data-qa-state,
 *     accessible name -- NEVER on class strings (obfuscated_v4_x89a is
 *     regenerated per reload, so a class selector is a flake generator).
 *     When traversal reaches a custom element whose shadowRoot is null, it
 *     records a "sealed boundary" instead of silently failing, so the test
 *     report says exactly where page-JS visibility ends.
 *
 *   Layer 2 (cdp_fallback.js): a PRIVILEGED channel the browser itself
 *     exposes to test drivers -- Chrome DevTools Protocol
 *     (DOM.getDocument {pierce:true} returns closed roots too) and the
 *     Accessibility tree (Accessibility.getFullAXTree), which is built by
 *     the browser internally and therefore includes closed-shadow content.
 *     This is also how Playwright/Selenium-class drivers reach such nodes
 *     in Chromium. The node is then acted on via backendNodeId, never via
 *     a page-side selector.
 *
 *   Layer 3 (optional, own test environment only): pre-load instrumentation
 *     -- wrap Element.prototype.attachShadow BEFORE app code runs (e.g.
 *     Playwright addInitScript) and retain closed roots in a WeakMap.
 *     Useless after the root is already sealed, and only legitimate on
 *     pages you own/are authorised to test. Included in demo.html behind
 *     ?instrument=1 to prove the point, clearly labelled.
 *
 * Resilience rules applied throughout:
 *   - Re-traverse from the document on every attempt; never cache element
 *     references across re-renders/reloads (stale-node flakes).
 *   - Match by role + data-qa-state first; accessible-name text only as a
 *     confirmation signal, never the sole key.
 *   - Wait with retry/backoff + MutationObserver on each open root, because
 *     nested components often mount asynchronously.
 *   - Score candidates and require a UNIQUE winner; ambiguity = fail loudly
 *     with the candidate list, never click the first match blindly.
 */
'use strict';

/** Implicit ARIA role for common native elements (subset we rely on). */
function implicitRole(el) {
  const tag = (el.tagName || '').toLowerCase();
  if (tag === 'button') return 'button';
  if (tag === 'a' && el.getAttribute && el.getAttribute('href')) return 'link';
  if (tag === 'input') {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (['button', 'submit', 'reset'].includes(type)) return 'button';
    if (type === 'checkbox') return 'checkbox';
    if (type === 'radio') return 'radio';
    return 'textbox';
  }
  if (tag === 'select') return 'combobox';
  if (tag === 'textarea') return 'textbox';
  return null;
}

function roleOf(el) {
  return (el.getAttribute && el.getAttribute('role')) || implicitRole(el);
}

function accessibleName(el) {
  if (!el.getAttribute) return '';
  const label = el.getAttribute('aria-label');
  if (label) return label.trim();
  return (el.textContent || '').trim().replace(/\s+/g, ' ');
}

function isCustomElement(el) {
  return (el.tagName || '').includes('-');
}

/**
 * Recursively walk a root (Document or open ShadowRoot) and every open
 * shadow root beneath it.
 *
 * @param {object} root  Document/ShadowRoot (or a test double with
 *                       querySelectorAll('*')).
 * @param {function} predicate  el -> score (0 = no match, higher = better)
 * @param {object} [opts] { retainedRoots: WeakMap } -- Layer-3 hook output:
 *                       closed roots captured pre-load, keyed by host.
 * @returns {{matches: Array, sealedBoundaries: Array, visitedRoots: number}}
 */
function deepSearch(root, predicate, opts = {}) {
  const matches = [];
  const sealedBoundaries = [];
  let visitedRoots = 0;
  const seenRoots = new Set(); // guard against pathological cycles

  function walk(currentRoot, path) {
    if (!currentRoot || seenRoots.has(currentRoot)) return;
    seenRoots.add(currentRoot);
    visitedRoots += 1;

    const elements = currentRoot.querySelectorAll
      ? Array.from(currentRoot.querySelectorAll('*'))
      : [];

    for (const el of elements) {
      const score = predicate(el);
      if (score > 0) {
        matches.push({ element: el, score, path: [...path, describe(el)] });
      }

      // Descend into an open shadow root, or a Layer-3 retained closed root.
      const openRoot = el.shadowRoot || null;
      const retained = !openRoot && opts.retainedRoots
        ? opts.retainedRoots.get(el)
        : null;
      const childRoot = openRoot || retained || null;

      if (childRoot) {
        walk(childRoot, [...path, `${describe(el)} >> shadow(${openRoot ? 'open' : 'closed, retained'})`]);
      } else if (isCustomElement(el)) {
        // Custom element with no reachable root: either it has no shadow
        // tree at all, or it is CLOSED. Page JS cannot distinguish the two
        // -- record it as a sealed boundary so Layer 2 knows where to look.
        sealedBoundaries.push({ host: el, path: [...path, describe(el)] });
      }
    }
  }

  walk(root, []);
  matches.sort((a, b) => b.score - a.score);
  return { matches, sealedBoundaries, visitedRoots };
}

/** Human-readable, class-free description for logs (never uses className). */
function describe(el) {
  const tag = (el.tagName || '?').toLowerCase();
  const qa = el.getAttribute && el.getAttribute('data-qa-state');
  const role = roleOf(el);
  return tag + (role ? `[role=${role}]` : '') + (qa ? `[data-qa-state=${qa}]` : '');
}

/**
 * Predicate for the exhibit target. Scoring encodes the priority order:
 * data-qa-state is the contract the app team gave QA (strongest), role is
 * platform semantics, accessible name is confirmation only. Class strings
 * (trigger-finalize, obfuscated_*) are deliberately never consulted.
 */
function authorizeButtonPredicate(el) {
  if (roleOf(el) !== 'button') return 0;
  let score = 1; // a button, but not necessarily THE button
  if (el.getAttribute && el.getAttribute('data-qa-state') === 'unlocked-token') {
    score += 10;
  }
  if (accessibleName(el) === 'Authorize Ledger Funds') score += 5;
  return score;
}

/**
 * Find the target, requiring a unique top-scoring match.
 * Returns {status:'found'|'sealed'|'not-found'|'ambiguous', ...}.
 * 'sealed' means: not reachable from page JS, but sealed boundaries exist --
 * escalate to the CDP/accessibility fallback (Layer 2) at those hosts.
 */
function findAuthorizeButton(root, opts = {}) {
  const { matches, sealedBoundaries, visitedRoots } =
    deepSearch(root, authorizeButtonPredicate, opts);
  const strong = matches.filter((m) => m.score >= 11); // role + data-qa-state

  if (strong.length === 1) {
    return { status: 'found', element: strong[0].element,
             path: strong[0].path, visitedRoots, sealedBoundaries };
  }
  if (strong.length > 1) {
    return { status: 'ambiguous', candidates: strong,
             visitedRoots, sealedBoundaries };
  }
  if (sealedBoundaries.length > 0) {
    return { status: 'sealed', sealedBoundaries, visitedRoots,
             hint: 'Target not reachable from page JS; escalate to CDP ' +
                   'DOM pierce / Accessibility tree at the sealed host(s).' };
  }
  return { status: 'not-found', visitedRoots, sealedBoundaries };
}

/**
 * Async resilient wait: re-traverse from scratch on each attempt (components
 * mount late; cached refs go stale). In a browser, pair this with a
 * MutationObserver per open root to wake early; polling with backoff is the
 * portable floor that also works in test doubles.
 */
async function waitForAuthorizeButton(root, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? 5000;
  const deadline = Date.now() + timeoutMs;
  let delay = 50;
  let last;
  for (;;) {
    last = findAuthorizeButton(root, opts);
    if (last.status === 'found' || last.status === 'ambiguous') return last;
    if (Date.now() + delay > deadline) return last; // sealed / not-found
    await new Promise((r) => setTimeout(r, delay));
    delay = Math.min(delay * 2, 500); // exponential backoff, capped
  }
}

const api = {
  implicitRole, roleOf, accessibleName, isCustomElement,
  deepSearch, describe, authorizeButtonPredicate,
  findAuthorizeButton, waitForAuthorizeButton,
};
if (typeof module !== 'undefined' && module.exports) module.exports = api;
if (typeof window !== 'undefined') window.ShadowPierce = api;
