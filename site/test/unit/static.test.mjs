// Static checks on the page source: banned HTML-injection APIs, strict CSP, no inline code, no third parties.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync, readdirSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../${p}`, import.meta.url), 'utf8');
const html = read('index.html');
const app = read('app.js');
const css = read('style.css');

test('banned HTML-injection APIs are absent', () => {
  const banned = /innerHTML|outerHTML|insertAdjacentHTML|document\.write|createContextualFragment|DOMParser|\beval\s*\(|new Function|setTimeout\s*\(\s*['"`]|srcdoc/;
  for (const [name, src] of [['app.js', app], ['canon.js', read('canon.js')]]) assert.doesNotMatch(src, banned, name);
});

test('CSP meta is exactly the specified policy', () => {
  const m = /<meta http-equiv="Content-Security-Policy" content="([^"]+)"/.exec(html);
  assert.ok(m, 'CSP meta present');
  assert.equal(
    m[1],
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src https://api.1507.systems; img-src 'self' data:; base-uri 'none'; form-action 'none'",
  );
});

test('no inline scripts, inline styles or event-handler attributes', () => {
  assert.doesNotMatch(html, /<script(?![^>]*\bsrc=)[^>]*>/i);
  assert.doesNotMatch(html, /<style\b/i);
  assert.doesNotMatch(html, /\sstyle\s*=/i);
  assert.doesNotMatch(html, /\son[a-z]+\s*=/i);
  assert.doesNotMatch(app, /setAttribute\(\s*['"](style|on[a-z]+)['"]/i);
});

test('no third-party code: only same-origin script and stylesheet', () => {
  for (const m of html.matchAll(/<(?:script|link)\b[^>]*\b(?:src|href)="([^"]+)"/gi)) {
    assert.doesNotMatch(m[1], /^(https?:)?\/\//, `external resource ${m[1]}`);
  }
  assert.doesNotMatch(css, /@import|url\(\s*['"]?https?:/);
  assert.doesNotMatch(app, /\bimport\s*\(|from\s+['"]https?:/);
});

test('app.js names only the expected hosts', () => {
  const hosts = [...new Set([...app.matchAll(/https?:\/\/[a-z0-9.-]+/g)].map((m) => m[0]))].sort();
  assert.deepEqual(hosts, ['https://api.1507.systems', 'https://calendar.google.com', 'https://outlook.live.com', 'https://outlook.office.com']);
});

test('index href field is never read', () => {
  assert.doesNotMatch(app, /\b(?:f|feed|entry|item)\.href\b|\[['"]href['"]\]/);
});

test('page files exist and the Pages workflow uploads only the page files', () => {
  const files = ['index.html', 'app.js', 'canon.js', 'style.css', '.nojekyll'];
  for (const f of files) assert.ok(existsSync(new URL(`../../${f}`, import.meta.url)), f);
  const wf = readFileSync(new URL('../../../.github/workflows/pages.yml', import.meta.url), 'utf8');
  const copied = wf.match(/for f in ([^;\n]+);\s*do\b/);
  assert.ok(copied, 'workflow copies an explicit file list');
  assert.deepEqual(copied[1].trim().split(/\s+/).sort(), [...files].sort());
  assert.match(wf, /upload-pages-artifact@[0-9a-f]{40}[\s\S]*?path: _pages\n/);
  assert.doesNotMatch(wf, /path:\s*(\.|site\/?)\s*$/m, 'never uploads the repo root or all of site/');
  assert.doesNotMatch(wf, /pull_request|secrets\./);
  assert.match(wf, /group: pages\n\s*cancel-in-progress: false/);
  assert.match(wf, /environment:\s*\n\s*name: github-pages/);
  for (const m of wf.matchAll(/uses:\s*(\S+)@(\S+)/g)) assert.match(m[2], /^[0-9a-f]{40}$/, `${m[1]} pinned by SHA`);
});

test('storage: two keys only, no cookies, no network storage APIs', () => {
  assert.doesNotMatch(app, /document\.cookie|indexedDB|sessionStorage|caches\./);
  const keys = [...app.matchAll(/const (?:ACK|SEL)_KEY = '([^']+)'/g)].map((m) => m[1]);
  assert.deepEqual(keys, ['provenage.ack', 'provenage.sel']);
  assert.doesNotMatch(app, /provenage\.hidetest/);
});

test('the no-JavaScript text repeats the full card text word for word (storage paragraph is prefixed)', () => {
  const text = (frag) => [...frag.matchAll(/<p>([^<]+)<\/p>/g)].map((m) => m[1]);
  const card = html.slice(html.indexOf('<dialog'), html.indexOf('</dialog>'));
  const full = card.slice(card.indexOf('<section data-section="disclaimer">'), card.indexOf('<div class="card-actions">'));
  const nojs = html.slice(html.indexOf('<noscript>'), html.indexOf('</noscript>'));
  const want = text(full);
  assert.ok(want.length >= 7, 'card has the disclaimer and privacy paragraphs');
  for (const p of want) {
    if (p.startsWith('Two items are kept')) continue; // checked below, with its prefix
    assert.ok(nojs.includes(`<p>${p}</p>`), `noscript is missing: ${p.slice(0, 50)}`);
  }
  const storage = want.find((p) => p.startsWith('Two items are kept'));
  assert.ok(storage, 'card has the storage paragraph');
  const lower = storage[0].toLowerCase() + storage.slice(1);
  assert.match(nojs, new RegExp(`<p>Without JavaScript, nothing is stored in this browser, and this page has no card or button\\. With JavaScript, ${lower.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}</p>`));
});

test('no notice text spells out the state name', () => {
  assert.ok(!html.includes('Colorado'));
});

test('the first-visit summary is brief and carries the key notices and privacy statements', () => {
  const card = html.slice(html.indexOf('<dialog'), html.indexOf('</dialog>'));
  const s = card.slice(card.indexOf('data-section="first-summary"'), card.indexOf('data-section="disclaimer"'));
  const words = [...s.matchAll(/<p>([^<]+)<\/p>/g)].map((m) => m[1]).join(' ').split(/\s+/).length;
  assert.ok(words <= 130, `summary has ${words} words`);
  for (const phrase of ['not affiliated', 'checking the official notice', 'best effort basis', 'early preview', 'Longmont, Louisville and Lafayette, CO', 'XX', 'Your preferences', 'Where data is stored and handled', 'No accounts, no tracking and no cookies', 'Saved in this browser', 'up to three months']) {
    assert.ok(s.includes(phrase) || s.toLowerCase().includes(phrase.toLowerCase()), `summary lacks: ${phrase}`);
  }
});

test('the unofficial notice is the operator wording, word for word, in the card and the no-JavaScript text', () => {
  const notice = 'Unofficial: This is not an official government calendar and is not affiliated with any government entity. Meeting times can change; all data is provided on a best effort basis, we recommend checking the official notice before attending.';
  const card = html.slice(html.indexOf('<dialog'), html.indexOf('</dialog>'));
  const nojs = html.slice(html.indexOf('<noscript>'), html.indexOf('</noscript>'));
  assert.equal(card.split(`<p>${notice}</p>`).length - 1, 2, 'first-visit summary and Disclaimer card');
  assert.ok(nojs.includes(`<p>${notice}</p>`));
});

test('the Privacy card is split into the two named sections, each under a real heading, preferences first', () => {
  const card = html.slice(html.indexOf('<dialog'), html.indexOf('</dialog>'));
  const priv = card.slice(card.indexOf('<section data-section="privacy">'), card.indexOf('<div class="card-actions">'));
  const heads = [...priv.matchAll(/<h3>([^<]+)<\/h3>/g)].map((m) => m[1]);
  assert.deepEqual(heads, ['Your preferences', 'Where data is stored and handled']);
  assert.ok(priv.indexOf('id="forget"') > priv.indexOf('Your preferences') && priv.indexOf('id="forget"') < priv.indexOf('Where data is stored and handled'), 'Forget button is in the preferences section');
  assert.match(app, /const NOTICE_VERSION = 5;/);
});

test('hide test data: native labelled checkbox beside the Choose meetings heading, hidden until the index has test places', () => {
  assert.match(html, /<div class="picker-head">\s*<h2 id="picker-h">[^<]*<\/h2>\s*<label id="hidetest-row" class="hidetest" hidden><input type="checkbox" id="hidetest"><span>Hide test data<\/span><\/label>/);
  assert.match(html, /id="hidden-sel"[^>]*role="status"[^>]*hidden/);
  assert.match(css, /\.picker-head \{[^}]*display: flex[^}]*justify-content: space-between/);
  assert.match(app, /j\.dev && hideActive\(\)/);
});

test('privacy log paragraph states what both logs hold, and both copies match', () => {
  const html = readFileSync(new URL('../../index.html', import.meta.url), 'utf8');
  const paras = html.match(/<p>Requests to api\.1507\.systems are recorded[^]*?<\/p>/g) || [];
  assert.equal(paras.length, 2);
  assert.equal(paras[0], paras[1]);
  assert.ok(!/In our tests/i.test(paras[0]));
  assert.ok(!paras[0].includes('no promise'));
  assert.ok(paras[0].includes('neither place keeps your IP address; a few hours of earlier server logs that did will be deleted by 8 December 2026'));
});
