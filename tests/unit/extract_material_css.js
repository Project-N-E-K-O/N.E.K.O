/* Verification helper: extract MATERIAL_CSS from the loader, check balance + markers.
 * Run: node extract_material_css.js  (exit 0 = all checks pass) */
'use strict';
const fs = require('fs');
const path = require('path');

const loaderPath = path.join(__dirname, '..', '..', 'static', 'theme-studio', 'loader', 'neko-theme-studio.js');
const src = fs.readFileSync(loaderPath, 'utf8');

const m = src.match(/var MATERIAL_CSS = (\[[\s\S]*?\])\s*\.\s*join\('\\n'\)/);
if (!m) {
  console.error('FAIL: MATERIAL_CSS array not found');
  process.exit(1);
}
const css = eval(m[1]).join('\n');

// 1. Brace balance (CSS comments are line comments inside the array, already dropped by eval).
let depth = 0;
let line = 1;
let bad = null;
for (let i = 0; i < css.length; i++) {
  const ch = css[i];
  if (ch === '\n') line++;
  if (ch === '{') depth++;
  if (ch === '}') {
    depth--;
    if (depth < 0) { bad = 'extra } at line ' + line; break; }
  }
}
if (bad) { console.error('FAIL: ' + bad); process.exit(1); }
if (depth !== 0) { console.error('FAIL: ' + depth + ' unclosed { at end'); process.exit(1); }

// 2. Required new markers (the GPU fix must stay wired).
const markers = [
  '@keyframes nts-mt-drift-x {',
  'transform: translateX(var(--nts-mt-drift-shift, -31.03%));',
  ':root[data-nts-mt]:root:root:root:root:root body .chat-window::after {',
  'width: var(--nts-mt-drift-x, 145%) !important;',
  'background-size: 100% var(--nts-mt-drift-h, 130%) !important;',
  'animation: var(--nts-mt-anim-x, none) !important;',
  'will-change: transform !important;',
  // 8-layer window override (no dye in the element stack)
  ':root[data-nts-mt]:root:root:root:root:root body .chat-window {',
  // compact kill, supports kill, reduced-motion kill, paused
  '[data-chat-surface-mode="compact"] .chat-window::after {',
  ':root[data-nts-mt]:root:root:root:root:root body .chat-window::after { animation: none !important; }',
  ':root[data-nts-paused]:root:root:root:root:root:root:root body .chat-window::after {',
];
for (const marker of markers) {
  if (css.indexOf(marker) === -1) {
    console.error('FAIL: marker missing: ' + marker);
    process.exit(1);
  }
}

// 2b. The ::after must be claimed by exactly the five expected rules; the two kill
// rules (compact scope + no-backdrop-filter fallback) must both neutralize content.
const afterHeads = css.match(/\.chat-window::after \{/g) || [];
if (afterHeads.length !== 5) {
  console.error('FAIL: expected 5 .chat-window::after rules, found ' + afterHeads.length);
  process.exit(1);
}
const contentNone = css.match(/\.chat-window::after \{[^}]*content: none !important;/g) || [];
if (contentNone.length !== 2) {
  console.error('FAIL: expected 2 content:none kills on ::after, found ' + contentNone.length);
  process.exit(1);
}

// 3. The old background-position drift must no longer target .chat-window.
const driftRule = css.match(/:root\[data-nts-mt\] \.compact-chat-surface-frame,\s*:root\[data-nts-mt\] \.chat-window \{\s*animation: var\(--nts-mt-anim\)/);
if (driftRule) {
  console.error('FAIL: old drift rule still targets .chat-window');
  process.exit(1);
}
const capsuleRule = /:root\[data-nts-mt\] \.compact-chat-surface-frame \{\s*animation: var\(--nts-mt-anim\) !important;\s*\}/.test(css);
if (!capsuleRule) {
  console.error('FAIL: capsule drift rule missing');
  process.exit(1);
}

// 4. The window-level 8-layer override must not paint the dye on the element.
const winOverride = css.slice(css.indexOf(':root[data-nts-mt]:root:root:root:root:root body .chat-window {'));
const winOverrideBlock = winOverride.slice(0, winOverride.indexOf('}') + 1);
if (winOverrideBlock.indexOf('var(--nts-mt-dye)') !== -1) {
  console.error('FAIL: window override still paints the dye layer');
  process.exit(1);
}

console.log('OK: material CSS balance + GPU-fix markers verified (' + css.length + ' chars)');
