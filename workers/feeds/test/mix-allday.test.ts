import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { readFileSync, readdirSync, statSync, mkdirSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import worker, { type Env } from '../src/index';
import { resetIndexCache } from '../src/indexcache';
import { resetSourceCache } from '../src/mix/sources';

/**
 * /mix/ with non-timed events and an empty declared body. The merger copies each event as a byte range and never
 * reads DTSTART, so a VALUE=DATE event passes through unchanged; a feed with no VEVENT contributes only its
 * VTIMEZONE. These tests pin that. The fixtures (test/fixtures/allday) are written by the real builder
 * (scripts/gen_mix_fixtures.py) and CI fails if they drift from it.
 */

const HERE = dirname(fileURLToPath(import.meta.url));
const FIX = join(HERE, 'fixtures');
const T0 = new Date('2026-06-01T12:00:00Z');

function walk(dir: string, base = ''): string[] {
  return readdirSync(dir).flatMap((n: string) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? walk(p, `${base}${n}/`) : [`${base}${n}`];
  });
}
const FILES: Record<string, string> = {};
// The ordinary set plus the all-day set, side by side, the way one bucket holds several places.
for (const f of walk(join(FIX, 'calendar'))) FILES[`calendar/${f}`] = readFileSync(join(FIX, 'calendar', f), 'utf8');
const ALLDAY: Record<string, string> = {};
for (const f of walk(join(FIX, 'allday', 'calendar'))) ALLDAY[`calendar/${f}`] = readFileSync(join(FIX, 'allday', 'calendar', f), 'utf8');

const sha = (s: string) => createHash('sha256').update(s, 'utf8').digest('hex');

/** A bucket holding the all-day set alone, and one holding both sets with a merged index. */
function mergedIndex(): string {
  const a = JSON.parse(FILES['calendar/index.json']);
  const b = JSON.parse(ALLDAY['calendar/index.json']);
  a.feeds = [...a.feeds, ...b.feeds];
  a.jurisdictions = { ...a.jurisdictions, ...b.jurisdictions };
  return JSON.stringify(a);
}

function makeBucket(files: Record<string, string>) {
  const meta = (key: string) => ({
    key,
    size: Buffer.byteLength(files[key]),
    etag: `e-${sha(files[key]).slice(0, 8)}`,
    httpEtag: `"e-${sha(files[key]).slice(0, 8)}"`,
    uploaded: T0,
  });
  return {
    async get(key: string) {
      if (!(key in files)) return null;
      const m = meta(key);
      const bytes = Buffer.from(files[key], 'utf8');
      return {
        ...m,
        body: new Response(bytes).body,
        arrayBuffer: async () => bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength),
      };
    },
    async head() {
      throw new Error('unused');
    },
  } as unknown as R2Bucket;
}

let env: Env;
const call = (sel: string) => worker.fetch(new Request(`https://x.test/mix/v1/${sel}.ics`), env);
const events = (s: string) => s.match(/BEGIN:VEVENT\r\n[\s\S]*?END:VEVENT\r\n/g) ?? [];
const unfold = (s: string) => s.replace(/\r\n[ \t]/g, '');
const G = 'delta-town';
const A = 'alpha-town';

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
  resetIndexCache();
  resetSourceCache();
  env = { FEEDS: makeBucket({ ...FILES, ...ALLDAY, 'calendar/index.json': mergedIndex() }) };
});
afterEach(() => vi.useRealTimers());

describe('all-day events in a merged calendar', () => {
  it('the fixtures hold every non-timed shape', () => {
    const all = ALLDAY[`calendar/${G}/all.ics`];
    expect(all).toContain('DTSTART;VALUE=DATE:20260312\r\nDTEND;VALUE=DATE:20260313\r\n'); // all-day, exclusive end
    expect(all).toContain('DTSTART;VALUE=DATE:20260318\r\nDTEND;VALUE=DATE:20260320\r\n'); // two days, date-only
    expect(all).toContain('DTEND;TZID=America/Denver:20260325T160000'); // multi-day timed
    expect(all).toContain('X-MEETING-ICS-LIFECYCLE:moved');
    expect(events(all)).toHaveLength(5);
  });

  it('copies every event byte for byte, DATE values included', async () => {
    const r = await call(`${G}.all`);
    expect(r.status).toBe(200);
    const out = await r.text();
    const src = ALLDAY[`calendar/${G}/all.ics`];
    expect(events(out)).toEqual(events(src));
    expect(out).toContain('DTSTART;VALUE=DATE:20260312\r\nDTEND;VALUE=DATE:20260313\r\n');
    expect(out.endsWith('END:VEVENT\r\nEND:VCALENDAR\r\n')).toBe(true);
    // one source zone, so the merged header still names it
    expect(out).toContain('X-WR-TIMEZONE:America/Denver\r\n');
    expect(out.match(/BEGIN:VTIMEZONE/g)).toHaveLength(1);
  });

  it('a body feed and the combined feed serve the same event bytes', async () => {
    const body = await (await call(`${G}.delta-board`)).text();
    const all = await (await call(`${G}.all`)).text();
    expect(events(body)).toEqual(events(all));
  });

  it('puts the place prefix on an all-day SUMMARY when several places are mixed', async () => {
    const r = await call(`${A}.city-council_${G}.all`);
    expect(r.status).toBe(200);
    const out = unfold(await r.text());
    expect(out).toContain('SUMMARY:Delta: Delta Board Open House');
    expect(out).toContain('SUMMARY:Alpha: City Council Regular Meeting');
    // the prefix is the only change to an event
    const delta = events(unfold(ALLDAY[`calendar/${G}/all.ics`]));
    const merged = events(out).filter((e) => e.includes('@example.org') && e.includes('delta-town-'));
    expect(merged.length).toBe(delta.length);
    for (const e of merged) {
      expect(delta).toContain(e.replace('SUMMARY:Delta: ', 'SUMMARY:'));
    }
  });
});

describe('a declared body with no events in a merged calendar', () => {
  it('the index lists it with zero events and the declared flag', () => {
    const idx = JSON.parse(ALLDAY['calendar/index.json']);
    const q = idx.feeds.find((f: any) => f.body === 'quiet-board');
    expect(q).toMatchObject({ events: 0, declared: true, kind: 'body', body_name: 'Quiet Board' });
    expect(events(ALLDAY[`calendar/${G}/quiet-board.ics`])).toHaveLength(0);
  });

  it('serves it alone: a valid calendar with its zone and no events', async () => {
    const r = await call(`${G}.quiet-board`);
    expect(r.status).toBe(200);
    const out = await r.text();
    expect(events(out)).toHaveLength(0);
    expect(out).toContain('BEGIN:VTIMEZONE\r\nTZID:America/Denver\r\n');
    expect(out).toContain('X-WR-CALNAME:Delta Town: Quiet Board\r\n');
    expect(out.startsWith('BEGIN:VCALENDAR\r\n')).toBe(true);
    expect(out.endsWith('END:VTIMEZONE\r\nEND:VCALENDAR\r\n')).toBe(true);
  });

  it('adds nothing to a mix and loses nothing from it', async () => {
    const both = await (await call(`${G}.delta-board.quiet-board`)).text();
    const one = await (await call(`${G}.delta-board`)).text();
    expect(events(both)).toEqual(events(one));
    expect(both.match(/BEGIN:VTIMEZONE/g)).toHaveLength(1);
  });

  it('mixes with another place that has events', async () => {
    const r = await call(`${A}.all_${G}.quiet-board`);
    expect(r.status).toBe(200);
    const out = await r.text();
    expect(events(out)).toHaveLength(events(FILES[`calendar/${A}/all.ics`]).length);
  });
});

describe('merged outputs with non-timed events for the external validator', () => {
  // CI sets MIX_OUT_DIR when it runs the mix tests; python -m meeting_ics check-feed then reads every file here.
  // Mixes that hold events only: an event-less calendar needs `check-feed --allow-empty`, which CI does not pass.
  const dir = process.env.MIX_OUT_DIR;
  const sels = [`${G}.all`, `${G}.delta-board.quiet-board`, `${A}.all_${G}.all`];
  it.each(sels)('writes %s', async (sel) => {
    const r = await call(sel);
    expect(r.status).toBe(200);
    if (dir) {
      mkdirSync(dir, { recursive: true });
      writeFileSync(join(dir, `allday-${sel.replace(/[^a-z0-9.-]/g, '_')}.ics`), await r.text(), 'utf8');
    }
  });
});
