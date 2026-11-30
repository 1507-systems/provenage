// The disclaimer and privacy cards, the first-visit acknowledgement, saved choices, and the slim phone bar.
import { test, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { readFileSync } from 'node:fs';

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
    localStorage.setItem('provenage.ack', '1');
  });
const card = (page) => page.locator('#card');
const SEL_TEXT = 'alpha-town.city-council.planning-commission_beta-county.board-of-commissioners';

test.describe('first visit', () => {
  test('the card opens by itself, holds both texts, and the page behind is inert', async ({ page }) => {
    await go(page);
    await expect(card(page)).toBeVisible();
    await expect(page.getByRole('dialog', { name: 'Before you start' })).toBeVisible();
    await expect(card(page)).toContainText('not affiliated with any government');
    await expect(card(page)).toContainText('no accounts, no tracking and no analytics');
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
    expect((await store(page)).ack).toBe('1');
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
    await expect(card(page)).toContainText('not an official government calendar');
    await expect(card(page)).toContainText('Early preview');
    await expect(card(page)).toContainText('Longmont, Colorado');
    expect(await card(page).innerText()).not.toContain('GitHub Pages');
  });

  test('the Privacy card says what is kept and where', async ({ page }) => {
    await go(page);
    await page.locator('footer').getByRole('button', { name: 'Privacy' }).click();
    const t = await card(page).innerText();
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
    await expect(page.locator('#bar-status')).toHaveText('2 calendars selected');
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

  test('a huge saved value is clipped and does not break the page', async ({ page }) => {
    await go(page);
    await setStore(page, SEL, 'x'.repeat(200000));
    await page.goto('/index.html');
    await expect(page.locator('#picker')).toBeVisible();
    await expect(page.locator('#restore li')).toHaveCount(1);
    await expect(page.locator('#address')).toHaveValue('');
  });

  test('"Forget my choices" clears both keys and stops saving until reload', async ({ page }) => {
    await go(page, '#v1=alpha-town.city-council');
    expect(await store(page)).toEqual({ ack: '1', sel: 'alpha-town.city-council' });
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
      await expect(page.locator('#bar-status')).toHaveText('3 calendars selected');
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
