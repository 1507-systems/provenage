# Builder page

The calendar builder: a static page (plain HTML, CSS and an ES module; no build step, no dependencies) that
reads `https://api.1507.systems/provenage/calendar/index.json` and issues one `/mix/v1/` address for the meetings
a person picks. See `docs/CALENDAR.md` for the address rules; `canon.js` is the browser copy of the Worker's
grammar (`workers/feeds/src/mix/parse.ts`), checked against the shared vectors in
`workers/feeds/test/mix-vectors.json`.

Safety rules the tests enforce: strict CSP (meta tag), no HTML-parsing APIs, index strings only via `textContent`,
links built only from validated slugs, no third-party code.

## Layout and notices

* On phones (up to 40rem wide) the result panel is a slim bar pinned to the bottom: a one-line status ("3 calendars
  selected") and a "Get address" button that expands the address, the Copy / Apple / Google / Outlook.com /
  Microsoft 365 buttons and the separate-feed links in place. The collapsed bar stays under 20% of the viewport
  height and holds no disclosure text. On phones the panel has no visible heading and no "N calendars in one address"
  line (the bar already says how many; the region keeps its name through `aria-label`). On wider screens the panel
  is ordinary page content, always open, and keeps its "2. Your calendar address" heading.
* The early-preview note is a compact strip at the very top of the page, above the h1, so screenshots look like the
  product. It says the real meetings so far are unofficial samples for Longmont, Louisville and Lafayette, CO (state
  codes are always two letters, never spelled out), and that places in state XX are made-up test data. The same
  sentence appears in the first-visit card, the Disclaimer card and the no-JavaScript text; change them together.
  The "This address is for testing and may stop working." warning appears in that same strip (a polite
  `role="status"` region) while the selection includes test data (`status: dev` places), and the pinned bar adds
  "· test" to its status (for example "4 calendars selected · test").
* The footer is one line down to 320 px: a short notice ("Unofficial calendar" on phones, the full short notice on
  wide screens), Disclaimer and Privacy, each link at least 44 px tall by padding, with no extra margins.
* "Disclaimer" and "Privacy" are buttons styled as links (footer, and the expanded phone panel). They open one native
  `<dialog>` (`#card`, `showModal`) whose text lives in `index.html`; the same text is repeated inside `<noscript>`
  (a unit test keeps the two identical, apart from the prefix on the storage paragraph), because cards need script. Change the wording in both places.
* First visit: the card opens with a brief summary of the disclaimer and privacy points and a single Acknowledge
  button; Esc does not dismiss it. The card is a flex column with a scrolling body and a fixed action row, so
  Acknowledge is on screen at once (down to 200% zoom on a phone); a shadow at the body's edge shows when it scrolls.
  The full texts stay in the Disclaimer and Privacy cards. The unofficial notice reads the same everywhere
  it appears in full (Disclaimer card, first-visit card, noscript); the Privacy card has two headed sections, "Your
  preferences" and "Where data is stored and handled" (the first-visit card keeps a short summary under the same
  names). Every Privacy statement was checked against `app.js` and `workers/feeds`. The text says plainly that the selection is written into the calendar address and so reaches the hosted server on every fetch, and that records of requests (the calendar address and the calendar app's name) may be kept for up to three months for troubleshooting. Two stores hold them, and the text says what each holds: the shared router's Analytics Engine records (up to three months: calendar address without query string, result, timing, data centre, country, calendar app name) and Workers Logs for the feeds Worker (up to 7 days: calendar address without query string, method, route class, result, timing, calendar app name cut to 200 characters; verified on real stored events). The text says neither keeps the visitor's IP address, which is used only in memory to count requests for one minute. It is dated: it says neither place keeps the IP, that our server's log did for about 20 minutes on 1 December 2026 (UTC), and that those entries are deleted by 8 December 2026 (the exact window, 02:18 to 02:36 UTC, is in `workers/feeds/README.md`). After 8 December 2026 the dated clause can be simplified to the plain statement (bump NOTICE_VERSION if the wording changes materially). Do not claim more than that without new evidence. The notice was last re-worded for this in NOTICE_VERSION 5. The card's spacing is tight on purpose so the first-visit text needs no scrolling at 390x844, 393x852 and 430x739; a test guards those sizes. With Safari's toolbar showing (about 390x664), the records sentence in the summary means the body scrolls a little (measured 67px in both Playwright Chromium and WebKit on macOS); the pinned Acknowledge row and scroll cue cover that case, and no test asserts a fit there. Real iOS font metrics were not measured, so confirm on a device. Without JavaScript there is no card and nothing is stored.
* Storage is `localStorage` with exactly two keys, not cookies (a cookie on the host would be sent with every
  request; local storage never leaves the browser): `provenage.ack` (the notice version acknowledged) and
  `provenage.sel` (the current selection, same canonical form as the `#v1=` fragment). Raise `NOTICE_VERSION` in
  `app.js` when the notice changes materially and the card shows again. Saved choices are validated against the live
  index exactly like a fragment, and a fragment wins. All storage access is guarded; if it throws, the page works and
  the card simply shows again next time. The Privacy card's "Forget my choices on this device" clears both keys.

* Hide test data: a native checkbox on the same line as the "1. Choose meetings" heading (right-aligned, kept on that
  line down to 320 px). It is shown only when the index has places whose status is not `live`. Ticked (the default on every load, so a first-time visitor sees only real places), every non-live place is removed (`hidden`, so also from the accessibility tree) from the
  list, the filter results and the "Showing N of M calendars" count (the line shows only when a search hides some of the listable calendars; with nothing filtered out it is blank). The choice is not stored: it lasts only for the page visit and the box is ticked again after a reload. If the index has no live place at all, the box starts unticked so the page is never empty. Unticking lists everything.
  Hiding never changes the selection: meetings already selected in a hidden place stay selected and in the address, and
  a line under the heading says how many, with a Show button that unticks the box. A `#v1=` address that preselects test
  places still restores them.

The API base can be overridden for tests only by a `<meta name="provenage-base">` tag, which the shipped page
does not contain (and the CSP would block any other host anyway).

## Tests (validation only)

```
cd site
npm ci
npm run test:unit                 # grammar vectors, banned-API grep, CSP text
npx playwright install chromium   # once
npm run test:e2e                  # axe (also with each card open), 320 px width, phone bar height, cards, storage, XSS, CSP (API answered from test/fixtures/index.json)
```

`test/fixtures/index.json` is synthetic (fictional places, one hostile body name).
