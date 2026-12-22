# Q3 — Sealed Closed-Boundary Shadow DOM Pathfinding & Accessibility Tree Refactoring (1 point)

**Vinod Gundu** · final-year B.Tech CSE, GITAM University, Visakhapatnam ·
Frugal Testing Generative AI role. AI use is explicitly permitted for this
assignment; the code is deliberately small and explainable.

## The exhibit

```html
<enterprise-portal id="root-gateway">
  #shadow-root (open)
    <payment-terminal class="obfuscated_v4_x89a">   <!-- regenerates per reload -->
      #shadow-root (closed)                          <!-- SEALED -->
        <security-sandbox id="iframe-sandbox-wrapper">
          #shadow-root (open)
            <button class="trigger-finalize" data-qa-state="unlocked-token">
              Authorize Ledger Funds</button>
```

## The honest core fact

**Page JavaScript cannot pierce a closed shadow root.** `host.shadowRoot`
returns `null` for a closed root by platform design — it is the
encapsulation guarantee promised to the component author, not a tooling
gap. No CSS selector, XPath, or traversal trick changes it, and any
framework claiming to "pierce closed shadow DOM from page JS" is either
using a privileged driver channel or is wrong. A resilient strategy is
therefore **layered**, escalating only as far as needed:

### Layer 1 — Recursive open-root traversal (`shadow_pierce.js`)

Walk the document and every **open** shadow root recursively. Match on
stable semantics only, scored by strength:

| Signal | Weight | Why it survives |
|---|---|---|
| `data-qa-state="unlocked-token"` | +10 | The contract the app team gave QA |
| implicit/explicit role `button` | required | Platform semantics, redesign-proof |
| accessible name "Authorize Ledger Funds" | +5 | Confirmation only, never sole key |
| class (`obfuscated_v4_x89a`, `trigger-finalize`) | **never used** | Regenerated per reload = flake generator |

Resilience rules: re-traverse from the document on every attempt (never
cache element refs across re-renders), retry with exponential backoff
while components mount asynchronously, require a **unique** top-scoring
match (ambiguity ⇒ fail loudly with candidates, never click the first
match — this button authorises funds), and when a custom element's root
is unreachable, record a **sealed boundary** with its path instead of
silently returning "not found", so the report says exactly where page-JS
visibility ends and Layer 2 must take over.

### Layer 2 — Privileged driver channel (`cdp_fallback.js`)

What the browser grants test drivers but not page JS (Chromium/CDP):

- **Accessibility tree** — `Accessibility.getFullAXTree`: built by the
  browser internally, flattening open *and closed* shadow content. Find
  `role=button` + accessible name/state, act via `backendDOMNodeId`.
- **Pierced DOM** — `DOM.getDocument({depth:-1, pierce:true})` returns
  closed roots too (`shadowRoots[]` with `shadowRootType`). Walk it,
  match `data-qa-state` (still never class), `DOM.resolveNode` +
  `Runtime.callFunctionOn` to click.

This is in essence how Playwright/Selenium-class drivers reach such nodes
in Chromium. Caveats: CDP is Chromium-family; Firefox/WebKit need their
own channels (WebDriver BiDi / Marionette accessibility APIs); a real
cross-origin `<iframe>` (the exhibit's `iframe-sandbox-wrapper` name hints
at one) additionally requires switching to that frame's context first.

### Layer 3 — Pre-load instrumentation (own test environment only)

Wrap `Element.prototype.attachShadow` **before** app code runs (e.g.
Playwright `addInitScript`) and retain closed roots in a `WeakMap`;
Layer 1 then descends into them. Useless after sealing, and only
legitimate on pages you own/are authorised to test. Demonstrated in
`demo.html?instrument=1`, clearly labelled.

## Files

| File | Purpose |
|---|---|
| `shadow_pierce.js` | Layer-1 implementation (browser + Node, no dependencies). |
| `demo.html` | Self-contained exhibit replica; obfuscated class regenerates per reload; `?instrument=1` enables Layer 3. |
| `test_node.js` | 19 Node unit tests (DOM test double — algorithm validation, no jsdom needed), incl. CDP pierced-tree walk on a synthetic tree. |
| `browser_check.py` | Optional headless-Chromium verification of `demo.html` (needs Playwright): sealed without hook, found+clicked with `?instrument=1`. |
| `cdp_fallback.js` | Layer-2 CDP implementation (AX tree + DOM pierce). |
| `system_prompt_accessibility_cot.md` | **Q3(b) deliverable**: dense CoT system prompt forcing OS-accessibility-tree-only reasoning. |
| `run_log.txt` | Captured real execution (19 unit tests + headless browser check). |

## Run it

```bash
node test_node.js                 # 19 algorithm + CDP-walk checks
python3 browser_check.py          # headless Chromium demo check (Playwright)
python3 -m http.server 8000       # then open http://127.0.0.1:8000/demo.html
                                  #   plain URL  -> Layer 1 reports sealed boundary
                                  #   ?instrument=1 -> Layer 3 hook, button found+clicked
# Layer 2 (needs Chrome):
google-chrome --remote-debugging-port=9222 http://127.0.0.1:8000/demo.html
node cdp_fallback.js
```

## Q3(b) — Prompt architecture

`system_prompt_accessibility_cot.md` contains the full system prompt. It
forces the LLM to reason **exclusively** from the OS accessibility tree
(`nsIAccessible`/AXNode/UIA/AT-SPI nodes: role, states, relations,
`aria-live` metadata, geometry) through a mandatory 9-step
Chain-of-Thought protocol (inventory → goal as state transitions →
role candidates → state filtering → relational disambiguation →
live-region forecast → uniqueness gate → schema-bound action emission →
verification), and **explicitly forbids element IDs, structural absolute
XPaths, text-content string matching, and CSS** — with abstention, not
guessing, when two candidates tie. Design rationale follows the prompt
in that file.

## Architecture

```mermaid
flowchart TD
    START["findAuthorizeButton(document)"] --> L1{"Layer 1: recursive<br/>open-root traversal<br/>role + data-qa-state scoring"}
    L1 -- "unique strong match (score ≥ 11)" --> FOUND["found: act on element"]
    L1 -- "two contract matches" --> AMB["ambiguous: refuse to guess<br/>(this button authorises funds)"]
    L1 -- "custom element, shadowRoot null" --> SEALED["sealed: report boundary path<br/>enterprise-portal > payment-terminal"]
    SEALED --> L2["Layer 2: privileged driver channel<br/>CDP Accessibility.getFullAXTree /<br/>DOM.getDocument pierce:true"]
    L2 --> BACKEND["act via backendDOMNodeId<br/>(never a page-side selector)"]
    SEALED -. "own test env only,<br/>hook installed pre-load" .-> L3["Layer 3: wrap attachShadow<br/>retain closed roots in WeakMap"]
    L3 -.-> L1
    L1 -- "no match, no boundary" --> NF["not-found (retry with backoff<br/>while components mount)"]
    NF -.-> L1
```

Escalation is the design: each layer is used only when the previous
one *provably* cannot work, and the sealed-boundary report is what
tells you which layer you need — instead of a flaky "element not
found" that could mean anything.

## Test report (measured, `run_log.txt`)

| Check | Expected | Measured | Verdict |
|---|---|---|---|
| Node unit tests (`test_node.js`) | traversal, scoring, safety, CDP walk | **19/19 pass** (Node v24.22.1) | ✅ |
| Open variant | button found through 3 nested open roots | found, `visitedRoots = 4`, full path reported | ✅ |
| Closed exhibit (test double) | sealed, no false find | `sealed` at `payment-terminal`, 1 boundary | ✅ |
| Closed exhibit (real Chromium) | `shadowRoot === null`, Layer 1 sealed | `null` confirmed in-page; `status: sealed`, `visitedRoots = 2` | ✅ |
| Layer-3 hook (real Chromium) | found + clicked | `status: found`, `visitedRoots = 4`, click dispatched | ✅ |
| Class regeneration | result unchanged | found with regenerated obfuscated class; class-only impostor scores 0 | ✅ |
| Locked state safety | `locked-token` never treated as target | score 6 < 11 → `not-found` | ✅ |
| Ambiguity | refuse to guess | two contract matches → `ambiguous`, even when one scores higher (16 vs 11) | ✅ |
| Late-mounting component | found via re-traversal + backoff | mounted at ~60 ms, found after 150 ms | ✅ |
| Sealed wait timeout | returns `sealed`, never hangs | returned within the 300 ms budget | ✅ |
| CDP pierced-tree walk | reach button through open→closed→open | found `backendNodeId = 42`, path includes `#shadow-root(closed)` (synthetic tree) | ✅ |
| Syntax | all JS parses | `node --check` clean on all three files | ✅ |

## Design decisions

- **Score semantics, never consult class.** `data-qa-state` (+10) is
  the contract QA was given; role is required platform semantics;
  accessible name (+5) only confirms. The obfuscated class regenerates
  per reload, so any selector using it is a scheduled flake.
- **Strong-match threshold (≥ 11 = role + contract).** A button with
  the right name but a `locked-token` state scores 6 and is *not*
  clicked — state is part of identity for a funds button.
- **Ambiguity fails loudly, even on unequal scores.** Two elements
  claiming the contract means the page is broken; picking the
  higher-scored one would hide that. Candidates are reported instead.
- **Sealed is a first-class result, not an error.** It carries the
  exact boundary path, which is the input Layer 2 needs. "Not found"
  and "sealed" demand opposite responses (wait/retry vs escalate
  channel), so they must never be conflated.
- **Re-traverse from the document on every attempt.** Cached element
  references go stale across re-renders; fresh traversal with capped
  exponential backoff handles asynchronous mounting without flakes.
- **Layer 3 is labelled, gated, and honest about scope:** pre-load
  instrumentation only works on pages you own, before sealing. It is
  a demonstration of *why* timing matters, not a production strategy.

## Limitations (honest)

- The Node tests validate the **algorithm** against a DOM test double;
  `browser_check.py` (Playwright, headless Chromium) validates the
  real sealing behaviour and the Layer-3 hook end to end — both are
  captured in `run_log.txt`. What is still **not** live-verified is
  `cdp_fallback.js` against a real Chrome `--remote-debugging-port`
  session: its pierced-tree walk and attribute parsing are unit
  checked on a synthetic tree mirroring the exhibit, but the live
  CDP protocol exchange has not been executed here. That is the one
  claim in this folder resting on protocol documentation rather than
  a captured run, and it is labelled as such in the file header.
- Layer 1 alone **cannot** reach the exhibit's button — that is the
  correct, expected result for a closed root, and the sealed-boundary
  report is what makes the failure actionable instead of flaky.
- If the app team can change the component, the cheapest fix of all is a
  stable test contract on the *host* (e.g. `data-qa-state` mirrored on
  `payment-terminal`, or an open root in test builds) — piercing should
  be the fallback, not the plan.
