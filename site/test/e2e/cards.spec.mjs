// The disclaimer and privacy cards, the first-visit acknowledgement, saved choices, and the slim phone bar.
import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { readFileSync } from 'node:fs';
import { inflateSync } from 'node:zlib';

// Minimal PNG decoder (8-bit RGB/RGBA, non-interlaced) so a pixel can be read without a new dependency.
function decodePng(buf) {
  let off = 8, w = 0, h = 0, ct = 0; const idat = [];
  while (off < buf.length) {
    const len = buf.readUInt32BE(off), type = buf.toString('ascii', off + 4, off + 8), d = buf.subarray(off + 8, off + 8 + len);
    if (type === 'IHDR') { w = d.readUInt32BE(0); h = d.readUInt32BE(4); ct = d[9]; }
    if (type === 'IDAT') idat.push(d);
    off += 12 + len;
  }
  const bpp = ct === 6 ? 4 : 3, raw = inflateSync(Buffer.concat(idat)), stride = w * bpp, out = Buffer.alloc(h * stride);
  for (let y = 0; y < h; y++) {
    const f = raw[y * (stride + 1)];
    for (let x = 0; x < stride; x++) {
      const v = raw[y * (stride + 1) + 1 + x], a = x >= bpp ? out[y * stride + x - bpp] : 0, b = y ? out[(y - 1) * stride + x] : 0, c = x >= bpp && y ? out[(y - 1) * stride + x - bpp] : 0;
      const p = a + b - c, pa = Math.abs(p - a), pb = Math.abs(p - b), pc = Math.abs(p - c);
      out[y * stride + x] = (v + (f === 0 ? 0 : f === 1 ? a : f === 2 ? b : f === 3 ? (a + b) >> 1 : pa <= pb && pa <= pc ? a : pb <= pc ? b : c)) & 255;
    }
  }
  const px = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) px.push([out[y * stride + x * bpp], out[y * stride + x * bpp + 1], out[y * stride + x * bpp + 2]]);
  return px;
}

const fixture = JSON.parse(readFileSync(new URL('../fixtures/index.json', import.meta.url), 'utf8'));
const API = 'https://api.1507.systems/provenage';
const INDEX_URL = `${API}/calendar/index.json`;
const ACK = 'provenage.ack';
const SEL = 'provenage.sel';

// No seeding here: every test starts as a brand-new visitor (each Playwright test has a fresh context).
async function go(page, hash = '') {
  await page.route(INDEX_URL, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', headers: { 'access-control-allow-origin': '*' }, body: JSON.stringify(fixture) }),
  );
  await page.goto(`/index.html${hash}`);
  await expect(page.locator('#picker')).toBeVisible();
}
const store = (page) => page.evaluate(([a, s]) => ({ ack: localStorage.getItem(a), sel: localStorage.getItem(s) }), [ACK, SEL]);
const setStore = (page, key, value) => page.evaluate(([k, v]) => localStorage.setItem(k, v), [key, value]);
const axe = (page) => new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']).analyze();
// Returning visitor: acknowledged once per tab, so a test can later clear the flag and see the card come back.
const seedAck = (page) =>
  page.addInitScript(() => {
    if (sessionStorage.getItem('seeded')) return;
    sessionStorage.setItem('seeded', '1');
    localStorage.setItem('provenage.ack', '5');
  });
const card = (page) => page.locator('#card');
const SEL_TEXT = 'alpha-town.city-council.planning-commission_beta-county.board-of-commissioners';

test.describe('first visit', () => {
  test('the card opens by itself, holds both texts, and the page behind is inert', async ({ page }) => {
    await go(page);
    await expect(card(page)).toBeVisible();
    await expect(page.getByRole('dialog', { name: 'Before you start' })).toBeVisible();
    await expect(card(page)).toContainText('not affiliated with any government');
    await expect(card(page)).toContainText('No accounts, no tracking and no cookies');
    await expect(card(page)).toContainText('Two items are kept in this browser only');
    expect(await card(page).innerText()).not.toContain('GitHub Pages');
    await expect(page.locator('#card-ack')).toBeVisible();
    await expect(page.locator('#card-close')).toBeHidden();
    await expect(page.locator('#forget')).toBeHidden();
    expect((await store(page)).ack).toBeNull();
    // Inert: a click on the page behind cannot reach it.
    expect(await page.evaluate(() => document.elementFromPoint(5, 5) !== document.getElementById('filter'))).toBe(true);
    await page.keyboard.press('Escape');
    await expect(card(page)).toBeVisible();
  });

  test('Acknowledge stores the flag, closes the card, and a reload does not show it again', async ({ page }) => {
    await go(page);
    await page.getByRole('button', { name: 'Acknowledge' }).click();
    await expect(card(page)).toBeHidden();
    expect((await store(page)).ack).toBe('5');
    await page.reload();
    await expect(page.locator('#picker')).toBeVisible();
    await expect(card(page)).toBeHidden();
  });

  test('a stored older notice version shows the card again; the current version does not', async ({ page }) => {
    await go(page);
    await setStore(page, ACK, '0');
    await page.reload();
    await expect(card(page)).toBeVisible();
    await setStore(page, ACK, '1');
    await page.reload();
    await expect(card(page)).toBeVisible();
    await setStore(page, ACK, '2');
    await page.reload();
    await expect(card(page)).toBeVisible(); // the wording changed materially in version 3
    await setStore(page, ACK, '3');
    await page.reload();
    await expect(card(page)).toBeVisible(); // the wording changed materially in version 4
    await setStore(page, ACK, '4');
    await page.reload();
    await expect(card(page)).toBeVisible(); // the wording changed materially in version 5
    await setStore(page, ACK, '5');
    await page.reload();
    await expect(card(page)).toBeHidden();
    await setStore(page, ACK, '99');
    await page.reload();
    await expect(card(page)).toBeHidden();
    await setStore(page, ACK, 'garbage');
    await page.reload();
    await expect(card(page)).toBeVisible();
  });

  test('the card is also there when the list fails to load', async ({ page }) => {
    await page.route(INDEX_URL, (r) => r.abort());
    await page.goto('/index.html');
    await expect(card(page)).toBeVisible();
  });
});

// [both engines] in a title makes the WebKit project run the test too (see playwright.config.mjs).
const ackHit = (page) =>
  page.evaluate(() => {
    const b = document.getElementById('card-ack').getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return {
      inView: b.top >= 0 && b.left >= 0 && b.bottom <= window.innerHeight && b.right <= window.innerWidth && b.width > 0,
      top: !!hit && (hit.id === 'card-ack' || hit.closest('#card-ack') !== null),
    };
  });

test.describe('first-visit card is usable at once', () => {
  for (const [w, h] of [[320, 568], [375, 667], [390, 844], [430, 932], [160, 284], [215, 466]]) {
    test(`[both engines] ${w}x${h}: Acknowledge is in the viewport and topmost right after load`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await go(page);
      expect(await ackHit(page)).toEqual({ inView: true, top: true });
      const box = await card(page).boundingBox();
      expect(box.y).toBeGreaterThanOrEqual(0);
      expect(box.y + box.height).toBeLessThanOrEqual(h);
      const o = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
      expect(o.sw).toBeLessThanOrEqual(o.cw);
    });
  }

  // The first-visit text fits the common phone sizes without scrolling (it may still scroll at 375x667 and 320x568,
  // where the pinned Acknowledge row and the scroll cue take over). Tightened spacing must not mean smaller text.
  for (const [w, h] of [[430, 739], [390, 844], [393, 852]]) {
    test(`[both engines] ${w}x${h}: the first-visit card body does not scroll, and its text is at least 16px`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await go(page);
      const m = await page.evaluate(() => {
        const b = document.getElementById('card-body');
        const sizes = [...b.querySelectorAll('[data-section="first-summary"] p, [data-section="first-summary"] h3')].map((e) => parseFloat(getComputedStyle(e).fontSize));
        return { sh: b.scrollHeight, ch: b.clientHeight, min: Math.min(...sizes), n: sizes.length };
      });
      expect(m.n).toBeGreaterThan(5);
      expect(m.sh).toBeLessThanOrEqual(m.ch);
      expect(m.min).toBeGreaterThanOrEqual(16);
      expect(await ackHit(page)).toEqual({ inView: true, top: true });
    });
  }

  // The scroll cue is a non-text graphic (WCAG 1.4.11): prove it is actually visible in pixels, in both themes.
  for (const scheme of ['light', 'dark']) {
    test(`[both engines] the scroll cue is visible at the body's bottom edge and gone at the end (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width: 320, height: 568 });
      await go(page);
      const geo = await page.evaluate(() => {
        const b = document.getElementById('card-body');
        b.scrollTop = 0;
        const r = b.getBoundingClientRect();
        const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
        return { x: r.left + 3, bottom: r.bottom, bg, more: b.scrollHeight > b.clientHeight };
      });
      expect(geo.more).toBe(true);
      const hex = geo.bg.replace('#', '');
      const bg = [0, 2, 4].map((i) => parseInt(hex.slice(i, i + 2), 16));
      const lum = (c) => 0.2126 * lin(c[0]) + 0.7152 * lin(c[1]) + 0.0722 * lin(c[2]);
      const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
      const contrast = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
      const strip = async () => {
        const png = await page.screenshot({ clip: { x: Math.floor(geo.x), y: Math.floor(geo.bottom) - 3, width: 1, height: 3 } });
        return decodePng(png);
      };
      const cue = await strip();
      expect(Math.max(...cue.map((p) => contrast(p, bg)))).toBeGreaterThanOrEqual(3);
      await page.evaluate(() => { const b = document.getElementById('card-body'); b.scrollTop = b.scrollHeight; });
      const end = await strip();
      expect(end[end.length - 1]).toEqual(bg);
    });
  }

  test('[both engines] at 200% zoom size the body scrolls, the action row stays put, and Tab never lands under it', async ({ page }) => {
    await page.setViewportSize({ width: 160, height: 284 });
    await go(page);
    const m = await page.evaluate(() => {
      const b = document.getElementById('card-body');
      return { scrolls: b.scrollHeight > b.clientHeight, overflowY: getComputedStyle(b).overflowY, bg: getComputedStyle(b).backgroundImage };
    });
    expect(m.scrolls).toBe(true);
    expect(m.overflowY).toBe('auto');
    expect(m.bg).toContain('linear-gradient'); // the scroll cue
    const before = await page.locator('#card-ack').boundingBox();
    await page.evaluate(() => { document.getElementById('card-body').scrollTop = 99999; });
    expect(await page.locator('#card-ack').boundingBox()).toEqual(before);
    for (let i = 0; i < 4; i++) {
      await page.keyboard.press('Tab');
      const r = await page.evaluate(() => {
        const a = document.activeElement;
        if (!a || !a.closest('#card')) return true;
        const b = a.getBoundingClientRect();
        const hit = document.elementFromPoint(b.left + b.width / 2, Math.min(b.bottom - 1, Math.max(b.top + 1, b.top + b.height / 2)));
        return !!hit && (hit === a || a.contains(hit) || hit.contains(a));
      });
      expect(r).toBe(true);
    }
  });

  test('the Privacy card (long) keeps Close on screen at 320x568 and Forget is reachable by scrolling the body', async ({ page }) => {
    await seedAck(page);
    await page.setViewportSize({ width: 320, height: 568 });
    await go(page);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    const close = await page.locator('#card-close').boundingBox();
    expect(close.y + close.height).toBeLessThanOrEqual(568);
    await page.locator('#forget').scrollIntoViewIfNeeded();
    await expect(page.locator('#forget')).toBeInViewport();
    expect(await page.evaluate(() => { const f = document.getElementById('forget').getBoundingClientRect(); const a = document.querySelector('.card-actions').getBoundingClientRect(); return f.bottom <= a.top + 0.5; })).toBe(true);
  });

  test('the summary stays short and the full text is behind the links after acknowledging', async ({ page }) => {
    await go(page);
    expect((await card(page).innerText()).split(/\s+/).length).toBeLessThan(150);
    await page.getByRole('button', { name: 'Acknowledge' }).click();
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    await expect(card(page)).toContainText('GitHub Pages');
  });

  test('without JavaScript the page says nothing is stored and there is no card', async ({ browser }) => {
    const ctx = await browser.newContext({ javaScriptEnabled: false });
    const page = await ctx.newPage();
    await page.goto('/index.html');
    expect(await page.locator('body').innerText()).toContain('Without JavaScript, nothing is stored in this browser, and this page has no card or button.');
    await expect(page.locator('#card')).toBeHidden();
    await ctx.close();
  });
});

test.describe('Disclaimer and Privacy links', () => {
  test.beforeEach(async ({ page }) => {
    await seedAck(page);
  });

  for (const name of ['Disclaimer', 'Privacy']) {
    test(`footer ${name} opens its card, focus moves in, Close and Esc return focus`, async ({ page }) => {
      await go(page);
      const link = page.locator('footer').getByRole('button', { name });
      await expect(link).toBeVisible();
      for (const how of ['close', 'escape']) {
        await link.focus();
        await page.keyboard.press('Enter');
        await expect(page.getByRole('dialog', { name })).toBeVisible();
        expect(await page.evaluate(() => document.getElementById('card').contains(document.activeElement))).toBe(true);
        await expect(page.locator('#card-ack')).toBeHidden();
        if (how === 'close') await page.getByRole('button', { name: 'Close' }).click();
        else await page.keyboard.press('Escape');
        await expect(card(page)).toBeHidden();
        await expect(link).toBeFocused();
      }
    });
  }

  test('the Disclaimer card keeps the unofficial wording and the early-preview note', async ({ page }) => {
    await go(page);
    await page.locator('footer').getByRole('button', { name: 'Disclaimer' }).click();
    await expect(card(page)).toContainText('Unofficial: This is not an official government calendar and is not affiliated with any government entity. Meeting times can change; all data is provided on a best effort basis, we recommend checking the official notice before attending.');
    await expect(card(page)).toContainText('Early preview');
    await expect(card(page)).toContainText('Longmont, Louisville and Lafayette, CO');
    expect(await card(page).innerText()).not.toContain('Colorado');
    expect(await card(page).innerText()).not.toContain('GitHub Pages');
  });

  test('the Privacy card says what is kept and where', async ({ page }) => {
    await go(page);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    const t = await card(page).innerText();
    await expect(card(page).getByRole('heading', { name: 'Your preferences' })).toBeVisible();
    await expect(card(page).getByRole('heading', { name: 'Where data is stored and handled' })).toBeVisible();
    for (const phrase of ['no accounts', 'no analytics', 'Two items are kept in this browser only', 'api.1507.systems', 'GitHub Pages']) {
      expect(t).toContain(phrase);
    }
    await expect(page.locator('#forget')).toBeVisible();
  });

  test('Tab stays inside the open card', async ({ page }) => {
    await go(page);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    for (let i = 0; i < 6; i++) {
      await page.keyboard.press('Tab');
      // Focus may leave the page for the browser's own controls (then the body is active), never for the page behind.
      expect(await page.evaluate(() => !!document.activeElement.closest('main, footer, header'))).toBe(false);
    }
  });

  for (const scheme of ['light', 'dark']) {
    test(`axe clean with each card open (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await go(page, `#v1=${SEL_TEXT}`);
      for (const name of ['Disclaimer', 'Privacy']) {
        await page.locator('footer').getByRole('button', { name }).click();
        await expect(card(page)).toBeVisible();
        expect((await axe(page)).violations).toEqual([]);
        await page.getByRole('button', { name: 'Close' }).click();
      }
      expect((await axe(page)).violations).toEqual([]);
    });

    test(`axe clean with the first-visit card open (${scheme})`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.addInitScript(() => localStorage.removeItem('provenage.ack'));
      await go(page);
      await expect(card(page)).toBeVisible();
      expect((await axe(page)).violations).toEqual([]);
    });
  }

  test('axe clean with a card open at 320 px, and no sideways scroll', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await go(page, `#v1=${SEL_TEXT}`);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    expect((await axe(page)).violations).toEqual([]);
    const o = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
    expect(o.sw).toBeLessThanOrEqual(o.cw);
    const box = await card(page).boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(320);
    expect(box.y + box.height).toBeLessThanOrEqual(568);
  });

  test('the in-bar links open the same cards on a phone', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await go(page, '#v1=alpha-town.all');
    await page.locator('#bar-toggle').click();
    const link = page.locator('#result-body').getByRole('button', { name: 'Privacy' });
    await link.click();
    await expect(page.getByRole('dialog', { name: 'Privacy' })).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(link).toBeFocused();
  });
});

test.describe('saved choices', () => {
  test.beforeEach(async ({ page }) => {
    await seedAck(page);
  });

  test('choices are saved in the same canonical form as the fragment', async ({ page }) => {
    await go(page);
    await page.getByLabel('Planning Commission (2 meetings)').check();
    await page.getByLabel('City Council (2 meetings)').check();
    expect((await store(page)).sel).toBe('alpha-town.city-council.planning-commission');
    await page.getByLabel('Planning Commission (2 meetings)').uncheck();
    await page.getByLabel('City Council (2 meetings)').uncheck();
    expect((await store(page)).sel).toBeNull();
  });

  test('a fresh visit without a fragment restores the saved choices', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'alpha-town.city-council_beta-county.all');
    await page.goto('/index.html');
    await expect(page.getByLabel('City Council (2 meetings)')).toBeChecked();
    await expect(page.getByLabel(/All meetings in Beta County/)).toBeChecked();
    await expect(page.locator('#restore')).toContainText('restored');
    await expect(page.locator('#address')).toHaveValue(`${API}/mix/v1/alpha-town.city-council_beta-county.all.ics`);
    await expect(page.locator('#bar-status')).toHaveText('2 calendars selected \u00b7 test');
  });

  test('a #v1= fragment wins over the saved choices and replaces them', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'beta-county.all');
    await page.goto('/index.html#v1=alpha-town.city-council');
    await expect(page.getByLabel('City Council (2 meetings)')).toBeChecked();
    await expect(page.getByLabel(/All meetings in Beta County/)).not.toBeChecked();
    expect((await store(page)).sel).toBe('alpha-town.city-council');
  });

  test('hostile and stale saved values are text, listed as not found, never trusted', async ({ page }) => {
    const dialogs = [];
    page.on('dialog', (d) => dialogs.push(d.message()));
    await go(page);
    const hostile = '<img src=x onerror=alert(1)>_alpha-town.city-council.gone-board_nowhere-town.all_alpha-town.<script>alert(2)</script>';
    await setStore(page, SEL, hostile);
    await page.goto('/index.html');
    await expect(page.getByLabel('City Council (2 meetings)')).toBeChecked();
    const restore = page.locator('#restore');
    await expect(restore).toContainText('could not be ticked');
    await expect(restore).toContainText('<img src=x onerror=alert(1)>');
    await expect(restore).toContainText('alpha-town.gone-board (not found)');
    await expect(restore).toContainText('nowhere-town.all (not found)');
    expect(await page.locator('#restore img, #restore script, main img, main script').count()).toBe(0);
    expect(dialogs).toEqual([]);
    expect(await page.locator('#address').inputValue()).toBe(`${API}/mix/v1/alpha-town.city-council.ics`);
    // The cleaned selection replaces the bad value.
    expect((await store(page)).sel).toBe('alpha-town.city-council');
  });

  test('a stale saved value with nothing usable is listed once, then removed from storage', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'nowhere-town.all');
    await page.goto('/index.html');
    await expect(page.locator('#restore')).toContainText('(not found)');
    expect((await store(page)).sel).toBeNull();
    await page.goto('/index.html');
    await expect(page.locator('#restore')).toBeHidden();
  });

  test('a huge saved value is clipped and does not break the page', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'x'.repeat(200000));
    await page.goto('/index.html');
    await expect(page.locator('#picker')).toBeVisible();
    await expect(page.locator('#restore li')).toHaveCount(1);
    await expect(page.locator('#address')).toHaveValue('');
  });

  test('a hashchange to an empty #v1= means no selection and does not restore saved choices', async ({ page }) => {
    await go(page, '#v1=alpha-town.city-council');
    await expect(page.getByLabel('City Council (2 meetings)')).toBeChecked();
    await page.evaluate(() => { location.hash = '#v1='; });
    await expect(page.getByLabel('City Council (2 meetings)')).not.toBeChecked();
    await expect(page.locator('#bar-status')).toHaveText('No calendars selected');
    await expect(page.locator('#restore')).toBeHidden();
    // and the saved copy was not put back: a later hashchange to nothing keeps it empty
    await page.evaluate(() => { location.hash = '#v1='; });
    await page.evaluate(() => { location.hash = '#v1=alpha-town.all'; });
    await expect(page.getByLabel(/All meetings in Alpha Town/)).toBeChecked();
  });

  test('the first load with an empty #v1= still falls back to the saved choices', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'alpha-town.city-council');
    await page.goto('about:blank'); // a real load, not a same-page hash change
    await page.goto('/index.html#v1=');
    await expect(page.getByLabel('City Council (2 meetings)')).toBeChecked();
  });

  test('a well-formed fragment whose parts are all unknown does not delete the saved selection', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'alpha-town.city-council');
    for (const how of ['load', 'hashchange']) {
      if (how === 'load') {
        await page.goto('about:blank');
        await page.goto('/index.html#v1=nowhere-town.all');
      } else {
        await page.evaluate(() => { location.hash = '#v1=gone-town.all'; });
        await expect(page.locator('#restore')).toContainText('gone-town.all (not found)');
      }
      await expect(page.locator('#restore')).toContainText('(not found)');
      await expect(page.locator('#bar-status')).toHaveText('No calendars selected');
      expect((await store(page)).sel).toBe('alpha-town.city-council');
    }
    // the next real change does replace it
    await page.getByLabel('Planning Commission (2 meetings)').check();
    expect((await store(page)).sel).toBe('alpha-town.planning-commission');
  });

  test('"Forget my choices" clears both keys and stops saving until reload', async ({ page }) => {
    await go(page, '#v1=alpha-town.city-council');
    expect(await store(page)).toEqual({ ack: '5', sel: 'alpha-town.city-council' });
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    await page.getByRole('button', { name: 'Forget my choices on this device' }).click();
    await expect(page.locator('#forget-msg')).toContainText('no longer remembers');
    expect(await store(page)).toEqual({ ack: null, sel: null });
    await page.getByRole('button', { name: 'Close' }).click();
    await page.getByLabel('Planning Commission (2 meetings)').check();
    expect((await store(page)).sel).toBeNull();
    // Without the flag, the first-visit card is back on the next visit.
    await page.goto('/index.html');
    await expect(card(page)).toBeVisible();
  });
});

test.describe('storage unavailable', () => {
  test('a throwing localStorage does not break the page; the card shows each time', async ({ page }) => {
    await page.addInitScript(() => {
      Object.defineProperty(window, 'localStorage', { get() { throw new DOMException('blocked', 'SecurityError'); } });
    });
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await go(page, '#v1=alpha-town.city-council');
    await expect(card(page)).toBeVisible();
    await page.getByRole('button', { name: 'Acknowledge' }).click();
    await expect(card(page)).toBeHidden();
    await page.getByLabel('Planning Commission (2 meetings)').check();
    await expect(page.locator('#address')).toHaveValue(`${API}/mix/v1/alpha-town.city-council.planning-commission.ics`);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    await page.getByRole('button', { name: 'Forget my choices on this device' }).click();
    await page.getByRole('button', { name: 'Close' }).click();
    await page.reload();
    await expect(page.locator('#picker')).toBeVisible();
    await expect(card(page)).toBeVisible();
    expect(errors).toEqual([]);
  });

  test('setItem that throws (quota or private mode) is also harmless', async ({ page }) => {
    await page.addInitScript(() => {
      Storage.prototype.setItem = () => { throw new DOMException('full', 'QuotaExceededError'); };
    });
    await go(page);
    await page.getByRole('button', { name: 'Acknowledge' }).click();
    await page.getByLabel('City Council (2 meetings)').check();
    await expect(page.locator('#address')).not.toHaveValue('');
  });
});

test.describe('slim bar on phones', () => {
  test.beforeEach(async ({ page }) => {
    await seedAck(page);
  });

  for (const [w, h] of [[320, 568], [375, 667], [390, 844], [430, 932]]) {
    test(`${w}x${h}: with a selection the bar takes at most 20% of the height; address is one tap away`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await go(page, `#v1=${SEL_TEXT}`);
      const bar = await page.locator('#result').boundingBox();
      expect(bar.height).toBeLessThanOrEqual(h * 0.2);
      expect(bar.y + bar.height).toBeCloseTo(h, 0);
      await expect(page.locator('#bar-status')).toHaveText('3 calendars selected \u00b7 test');
      // Nothing in the collapsed bar is disclosure text, an address or a subscribe button.
      for (const id of ['address', 'copy', 'apple', 'google', 'outlook', 'm365', 'result-hint']) await expect(page.locator(`#${id}`)).toBeHidden();
      expect(await page.locator('#result .bar').innerText()).not.toMatch(/Unofficial|Privacy|Disclaimer|affiliated/);
      await expect(page.locator('#result-body').getByRole('button', { name: 'Privacy' })).toBeHidden();
      const toggle = page.locator('#bar-toggle');
      expect((await toggle.boundingBox()).height).toBeGreaterThanOrEqual(43.5);
      await expect(toggle).toHaveAttribute('aria-expanded', 'false');
      await toggle.click();
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      for (const id of ['address', 'copy', 'apple', 'google', 'outlook', 'm365']) await expect(page.locator(`#${id}`)).toBeVisible();
      const open = await page.locator('#result').boundingBox();
      expect(open.height).toBeLessThanOrEqual(h * 0.7 + 1);
      expect((await axe(page)).violations).toEqual([]);
      await toggle.click();
      await expect(page.locator('#address')).toBeHidden();
      const o = await page.evaluate(() => ({ sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth }));
      expect(o.sw).toBeLessThanOrEqual(o.cw);
    });
  }

  test('with nothing selected the bar says so and stays slim', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 568 });
    await go(page);
    await expect(page.locator('#bar-status')).toHaveText('No calendars selected');
    expect((await page.locator('#result').boundingBox()).height).toBeLessThanOrEqual(568 * 0.2);
  });

  test('wide screens show the address and buttons without any tap, and no bar', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await go(page, '#v1=alpha-town.all');
    await expect(page.locator('#bar-toggle')).toBeHidden();
    for (const id of ['address', 'copy', 'apple', 'google', 'outlook', 'm365']) await expect(page.locator(`#${id}`)).toBeVisible();
    expect(await page.evaluate(() => getComputedStyle(document.getElementById('result')).position)).not.toBe('sticky');
  });

  test('dark mode: bar and expanded view are axe clean', async ({ page }) => {
    await page.emulateMedia({ colorScheme: 'dark' });
    await page.setViewportSize({ width: 390, height: 844 });
    await go(page, `#v1=${SEL_TEXT}`);
    expect((await axe(page)).violations).toEqual([]);
    await page.locator('#bar-toggle').click();
    expect((await axe(page)).violations).toEqual([]);
  });

  test('an expanded bar never hides a control Tab moves to (SC 2.4.11)', async ({ page }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await go(page, '#v1=alpha-town.all');
    await page.locator('#bar-toggle').click();
    await page.locator('details.group').evaluateAll((ds) => ds.forEach((d) => (d.open = true)));
    await page.locator('#filter').focus();
    const bad = [];
    for (let i = 0; i < 14; i++) {
      await page.keyboard.press('Tab');
      await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      const r = await page.evaluate(() => {
        const a = document.activeElement;
        if (!a || !a.closest('#picker')) return null;
        const b = a.getBoundingClientRect();
        const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
        return !!hit && !!hit.closest('#result') ? a.outerHTML.slice(0, 70) : null;
      });
      if (r) bad.push(r);
    }
    expect(bad).toEqual([]);
  });
});

// Layout and banners (operator request, 2026-11-30): footer on one line, tight vertical space, banners above the page.
test.describe('footer, bar and banners', () => {
  test.beforeEach(async ({ page }) => {
    await seedAck(page);
  });

  for (const w of [390, 320]) {
    test(`[both engines] ${w} px: the short notice, Disclaimer and Privacy sit on one line and the footer stays short`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: 844 });
      await go(page, '#v1=alpha-town.city-council');
      const foot = page.locator('footer');
      await foot.scrollIntoViewIfNeeded();
      const tops = [];
      for (const loc of [foot.locator('.legal-note'), foot.getByRole('button', { name: 'Disclaimer' }), foot.getByRole('button', { name: 'Privacy' })]) {
        const b = await loc.boundingBox();
        tops.push(b.y);
        expect(b.height, 'tap target height').toBeGreaterThanOrEqual(43.5);
        expect(b.x + b.width).toBeLessThanOrEqual(w);
      }
      expect(Math.max(...tops) - Math.min(...tops), `tops ${tops}`).toBeLessThanOrEqual(1);
      expect((await foot.boundingBox()).height).toBeLessThanOrEqual(52);
      // Bar plus footer together, at the end of the page, stay small: no dead bands around the footer.
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      const bar = await page.locator('#result').boundingBox();
      const f = await foot.boundingBox();
      expect(f.y - (bar.y + bar.height), 'gap between bar and footer').toBeLessThanOrEqual(8);
      expect(bar.height + (f.y + f.height - bar.y - bar.height) + (f.y - (bar.y + bar.height))).toBeLessThanOrEqual(120);
      const pageBottom = await page.evaluate(() => document.documentElement.scrollHeight - (window.scrollY + window.innerHeight));
      expect(pageBottom).toBeLessThanOrEqual(1);
      expect(844 - (f.y + f.height), 'space below footer').toBeLessThanOrEqual(8);
    });
  }

  test('[both engines] banners come before the page heading in the document and on screen', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await go(page, `#v1=${SEL_TEXT}`);
    const order = await page.evaluate(() => {
      const strip = document.querySelector('.strip');
      const h1 = document.querySelector('h1');
      return { before: !!(strip.compareDocumentPosition(h1) & Node.DOCUMENT_POSITION_FOLLOWING), stripBottom: strip.getBoundingClientRect().bottom, h1Top: h1.getBoundingClientRect().top, stripTop: strip.getBoundingClientRect().top, firstInBody: document.body.firstElementChild === strip };
    });
    expect(order.before).toBe(true);
    expect(order.firstInBody).toBe(true);
    expect(order.stripTop).toBeLessThanOrEqual(1);
    expect(order.stripBottom).toBeLessThanOrEqual(order.h1Top);
    const strip = page.locator('.strip');
    await expect(strip).toContainText('Early preview.');
    await expect(strip).toContainText('This address is for testing and may stop working.');
    await expect(page.locator('#notes')).not.toContainText('for testing');
    await expect(page.locator('#test-warn')).toHaveAttribute('role', 'status');
    await expect(page.locator('#bar-status')).toHaveText('3 calendars selected \u00b7 test');
    expect((await axe(page)).violations).toEqual([]);
  });

  test('the testing warning shows only while test data is selected, and the bar tag goes with it', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await go(page, '#v1=alpha-town.city-council');
    await expect(page.locator('#test-warn')).toHaveText('');
    await expect(page.locator('#bar-status')).toHaveText('1 calendar selected');
    await go(page, '#v1=alpha-town.city-council_beta-county.board-of-commissioners');
    await expect(page.locator('#test-warn')).toHaveText('This address is for testing and may stop working.');
    await expect(page.locator('#bar-status')).toHaveText('2 calendars selected \u00b7 test');
  });

  for (const scheme of ['light', 'dark']) {
    test(`${scheme}: the top strip with the testing warning is axe clean at 320 px`, async ({ page }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await page.setViewportSize({ width: 320, height: 640 });
      await go(page, `#v1=${SEL_TEXT}`);
      expect((await axe(page)).violations).toEqual([]);
      await page.locator('#bar-toggle').click();
      expect((await axe(page)).violations).toEqual([]);
    });
  }

  test('phone panel has no "Your calendar address" heading or count line; wide screens keep the heading', async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await go(page, `#v1=${SEL_TEXT}`);
    await page.locator('#bar-toggle').click();
    await expect(page.getByRole('heading', { name: /Your calendar address/ })).toHaveCount(0);
    await expect(page.locator('#result')).toHaveAccessibleName('Your calendar address');
    await expect(page.locator('#result')).not.toContainText('in one address');
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(page.getByRole('heading', { name: '2. Your calendar address' })).toBeVisible();
    await expect(page.locator('#result')).not.toContainText('in one address');
  });
});
