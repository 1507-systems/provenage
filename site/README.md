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
  product. The "This address is for testing and may stop working." warning appears in that same strip (a polite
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
  names). Every Privacy statement was checked against `app.js` and `workers/feeds` (observability off, no `console.*`). Without JavaScript there is no card and nothing is stored.
* Storage is `localStorage` with exactly three keys, not cookies (a cookie on the host would be sent with every
  request; local storage never leaves the browser): `provenage.ack` (the notice version acknowledged) and
  `provenage.sel` (the current selection, same canonical form as the `#v1=` fragment) and `provenage.hidetest` (`1` when the Hide test data box is ticked; a display preference only). Raise `NOTICE_VERSION` in
  `app.js` when the notice changes materially and the card shows again. Saved choices are validated against the live
  index exactly like a fragment, and a fragment wins. All storage access is guarded; if it throws, the page works and
  the card simply shows again next time. The Privacy card's "Forget my choices on this device" clears all three keys.

* Hide test data: a native checkbox on the same line as the "1. Choose meetings" heading (right-aligned, kept on that
  line down to 320 px). It is shown only when the index has places whose status is not `live`. Unticked (the default)
  everything is listed; ticked, every non-live place is removed (`hidden`, so also from the accessibility tree) from the
  list, the filter results and the "Showing N of M calendars" count. The choice is remembered in `provenage.hidetest`.
  Hiding never changes the selection: meetings already selected in a hidden place stay selected and in the address, and
  a line under the heading says how many, with a Show button that unticks the box. A `#v1=` address that preselects test
  places still restores them. Note: the Privacy card says two items are kept in this browser; the third key is a
  display preference and that wording has not been changed here.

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
