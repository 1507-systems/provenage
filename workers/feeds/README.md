# provenage-feeds

A tiny Cloudflare Worker that serves subscribable iCalendar (`.ics`) feeds, plus optional JSON sidecars and a feed index, from an R2 bucket. Feeds are public and read-only (GET/HEAD).

**By design it has no RSVP, attendance, auth, or member features.** Those belong to an install's member layer, not to generic calendar publishing.

## URL scheme (relative to the router mount `/provenage/`)

| Route (Worker path) | Methods | Notes |
|---|---|---|
| `/calendar/index.json` | GET, HEAD | The feed index, from an index object in R2. The only route with `Access-Control-Allow-Origin: *` (200, 304, HEAD). |
| `/calendar/<jurisdiction>/<body>.ics` | GET, HEAD | One body's feed (`text/calendar; charset=utf-8`). No CORS. |
| `/calendar/<jurisdiction>/all.ics` | GET, HEAD | The combined feed of a jurisdiction (same path shape). |
| `/calendar/<jurisdiction>/<body>.json` | GET, HEAD | Optional sidecar metadata (the set publisher does not write these). |
| `/mix/v1/<selection>.ics` | GET, HEAD | One calendar merged from several feeds. Matched before the feed route; any path starting `/mix/` goes to it. Grammar, limits and merge rules: `docs/CALENDAR.md`. No CORS. |
| anything else | any | 404 JSON; other methods 405 with `Allow: GET, HEAD`; `OPTIONS` stays 405. |

Example: `https://api.1507.systems/provenage/calendar/longmont-co/city-council.ics` (or `webcal://`).
Jurisdiction slugs are `<place>-<2-letter state>` (`longmont-co`); see `docs/CALENDAR.md`.

Feed and index responses carry ETag, Last-Modified, `Cache-Control: public, max-age=300`, `X-Content-Type-Options: nosniff`; `If-None-Match` yields 304. `/mix/v1/` responses (200, 304, 404, 503) are described in `docs/CALENDAR.md`; its 404 and 503 bodies are JSON with `Cache-Control: no-store`, and a 503 carries `Retry-After` (300, or 60 when a source feed fails its `sha256` check). Bucket names are never exposed. The slug is not in the handler code; only the router config and the publish script know it.

## Refresh semantics

Calendar clients poll on their own schedule; the worker just serves the latest object. Updates to existing events are picked up by clients when the builder bumps `SEQUENCE` (and `LAST-MODIFIED`) in the .ics; the worker does not alter feed content.

## Develop

```
npm ci
npm test
npm run typecheck
```

Tests use a fake R2 binding and run in plain Node via vitest. They can be moved to `@cloudflare/vitest-pool-workers` unchanged.

## Deploy (later; operator runs these)

1. Create the R2 bucket and set `bucket_name` in `wrangler.toml` if it differs from the placeholder `provenage-feeds`.
2. Set `account_id` in `wrangler.toml` (or the `CLOUDFLARE_ACCOUNT_ID` environment variable) for your account.
3. `npx wrangler deploy`
4. Add the mount and service binding to the router of the shared API host per `router-mount.md`, then deploy the router.
5. Publish with `scripts/build_and_publish.py` (next section): `--dry-run` first, then for real.

## Publishing a feed set

`scripts/build_and_publish.py` builds a whole feed set (`python3 -m meeting_ics build-set`) and uploads it to the bucket with wrangler. It is the supported way to publish. It reads no credentials and never prints the environment; for `--target remote` wrangler uses whatever Cloudflare credentials the operator's shell already provides. `--target local` uses wrangler's local R2 simulator and needs none.

```
python3 scripts/build_and_publish.py --input records.json --config set.json --bucket <bucket> \
    --target {local,remote} [--persist-to DIR] [--dry-run] [--force] [--init-ledger] \
    [--more-input FILE ...] [--public-base https://host/slug] [--adapter NAME --uid-namespace NS [--retrieved-at TS|now]]
```

`--target` has no default. `--work-dir` is optional: by default the script builds in a fresh private temporary directory and removes it afterwards. A directory you name must be new, empty, or one this script already used (it carries a `.provenage-publish-workdir` marker file); anything else is refused (exit 2) and left untouched. Only `out/` and `ledger.json` inside it are ever rewritten. `--lock-file` defaults to a private per-user directory under the system temp directory; the lock file is opened without following symlinks. `--persist-to` is only for `local`. `--adapter`, `--uid-namespace` and `--retrieved-at` are passed to the builder unchanged. `--public-base` prints `Public URL: <base>/<key>` for each feed after a successful (non-dry) run. Run `npm ci` once first: the script uses the wrangler in `node_modules/.bin`.

### Keys

| Key | Content | Served by the Worker |
|---|---|---|
| `calendar/index.json` | feed index, schema `provenage-calendar-index/1` | yes |
| `calendar/<jurisdiction>/<body>.ics` | one body's feed | yes |
| `calendar/<jurisdiction>/all.ics` | every meeting of the jurisdiction | yes |
| `state/ledger.json` | the SEQUENCE ledger, one per bucket | **never** (Worker tests V1) |
| `state/ledger.prev.json` | the previous ledger, one version back | **never** |

The ledger must stay under `state/`. Never put it under `calendar/`: `calendar/<x>/<y>.json` is a served path.

### What a run does

1. Takes a local lock (exit 3 if another publish holds it).
2. Reads `calendar/index.json` and `state/ledger.json`. A failed read is never treated as an empty ledger. A missing ledger next to an existing index is refused (exit 5) unless you pass `--init-ledger`, which resets every SEQUENCE. **The first publish to a remote bucket needs `--init-ledger`** (with `--target remote` a missing ledger is always refused without it), because a "missing" read over the network is not proof that the bucket is new. Use it only for a bucket you know is new, and not again afterwards. The key is treated as missing only when wrangler's output positively says the key does not exist (`NoSuchKey`, code 10007, or the message "The specified key does not exist"); any other failure, including a missing bucket or an authentication error, is a storage error (exit 6). If a real not-found is reported as exit 6, check the wrangler output printed with the error.
3. Builds into a work directory (the builder runs offline, from the package directory with absolute paths, `python -E`, and only an allowlisted environment: no `CLOUDFLARE_*` or other token-like variable reaches it; only wrangler gets your environment). Every built feed must match its index sha256.
4. Checks the new ledger against the old one: no UID removed, no SEQUENCE lowered (exit 5).
5. Shrink guard: refuses (exit 4) a set with 0 events, a drop of more than 50% of all events, a drop of more than 50% in one jurisdiction, a disappeared jurisdiction, a previous index it cannot read, and two permanence reasons that protect issued `/mix/v1/` addresses (below). `--force` prints each reason as `WARNING (forced)` and continues.

   **Recovery after an unreadable previous index:** if the stored `calendar/index.json` is corrupt, truncated or a different schema (for example after a failed readback left a bad object in the bucket), every run exits 4 with `previous calendar/index.json is unreadable`. That is the one case where `--force` is the recovery step: run `--dry-run` first, confirm the plan looks right (the new set has the events you expect), then run once with `--force`. The new index overwrites the bad one. Do not use `--force` for a real shrink (the other refusal reasons) until you have confirmed the drop is intended, and never as a default; it disables the guard that protects subscribers from a bad input file.
6. Prints the plan (`plan: PUT|SKIP|ORPHAN ...`; the format is stable for log parsing). `--dry-run` stops here, after every check, and writes nothing.
7. Re-reads the ledger and stops (exit 5) if it changed since step 2.
8. Uploads in this order: `state/ledger.prev.json`, `state/ledger.json` (read back and compared), the changed feeds sorted by key, then `calendar/index.json` (read back and compared). Only changed objects are uploaded, so a rerun with identical input does nothing (`no changes`).

The ledger goes first so a published SEQUENCE is never ahead of the stored ledger. If a run dies partway (exit 6, `publish incomplete`), run it again: it rebuilds byte-identical feeds from the stored ledger and uploads the rest. The index goes last, so it never lists an object that is not there.

**Permanence guards (exit 4).** Compared with the previous index, and only when that index is readable:

- `alias <body|jurisdiction> <slug> was removed (aliases are append-only)` and `... was changed from <old> to <new> (aliases are append-only)`: every alias in the previous index must be present and unchanged in the new one. Adding aliases is always allowed.
- `feed calendar/<j>/<b>.ics disappeared without an alias`: every feed key in the previous index must still be in the new one, or be covered by an alias the way the Worker resolves it: a body alias, else a jurisdiction alias, that is either `null` (a retirement) or whose target feed exists in the new index. A non-null alias counts only if its target jurisdiction is not `dev` in the new index (see the next bullet).
- `feed calendar/<j>/<b>.ics aliased into dev jurisdiction <t> (permanence)`: an alias whose target is in a jurisdiction the new index marks `status: "dev"`, whether the jurisdiction is new or already exists, does not cover the feed. Otherwise two ordinary publishes (alias into a dev jurisdiction, then drop its bodies) would remove a promised feed with no warning.
- `jurisdiction <j> status changed from live to dev (permanence)`: a jurisdiction in the previous index (or with feeds in it) that was not `dev` cannot become `dev`. The exemption is read from the **previous** index, so the new index cannot grant it to itself.
- `feed calendar/<j>/<b>.ics moved, but jurisdiction <j> is the target of a jurisdiction alias (...)`: a feed that vanishes into a body alias while another jurisdiction alias still points at `<j>` would break addresses issued through that alias (the Worker applies only one alias step). The refusal is lifted when every jurisdiction alias source `<s>` that points at `<j>` also has a body alias `<s>/<b>`; the re-point check then limits a new non-null alias to the same target as the one it replaces. Otherwise add that alias, retire with `null` only if no address can depend on it, or use `--force` after checking.
- `body alias <s>/<b> re-points an issued address from <now> to <target> (permanence)`: a NEW body alias wins over a jurisdiction alias in the Worker, so if `<s>` is a jurisdiction alias source and `<s>.<b>` already resolved to a promised feed, the new alias must point where that feed now lives (`<now>`). A `null` target stays allowed as an explicit retirement.

A feed in a jurisdiction the **previous** index marks `status: "dev"` is exempt from the vanished-feed check, so a dev jurisdiction's bodies can be renamed, replaced or removed. **Retiring a whole dev jurisdiction** (for example `demo-town` after vetting) still trips the shrink guard (`jurisdiction <j> disappeared (<n> events)`, and the 50% total-drop check if it applies): run with `--dry-run`, confirm the plan lists only what you intend, then publish once with `--force`. `--force` overrides every guard above and prints each reason as `WARNING (forced)`. Without `--force`, the publisher accepts no change that breaks an issued address, with one exception: an explicit retirement by a `null` alias. A retired calendar is counted in `X-Provenage-Missing`, and an address whose only calendars are all retired returns 404. A `null` alias on a feed that a jurisdiction alias points at also retires the addresses issued through that alias.

**Resolving exit 4 for a renamed or removed body: add an alias, not `--force`.** Suppose `longmont-co/planning-commission` is renamed `planning-and-zoning-commission` in the source data. Put the old slug in the set config, then dry-run and publish:

```
"aliases": {"bodies": {"longmont-co/planning-commission": "longmont-co/planning-and-zoning-commission"}}
```

Use `null` as the target to retire a body (`"longmont-co/old-task-force": null`) and `"jurisdictions": {"old-slug": "new-slug"}` for a whole jurisdiction. The builder (`build-set`, exit 2) checks that an alias source is not a current feed or jurisdiction, that a non-null target is in the set, and that a target is not itself an alias source (no chains). Aliases are permanent: keep them in the config forever. `--force` is not the fix: it would let the old slug vanish unredirected, and an address issued with it would silently lose that calendar. Use it only for a change you have confirmed is intended and no address could depend on.

**Orphans.** A feed that is in the previous index but not the new one stays in the bucket and stays servable at its direct `/calendar/<j>/<b>.ics` address, frozen at its last content. The run reports it as `plan: ORPHAN <key> (in previous index, not in new; left in place)` once, on the run that drops it from the index. Because the new index no longer lists it, `/mix/v1/` does not use it: an issued mix address reaches the renamed feed through its alias, and counts a retired (`null`) or unaliased vanished feed as missing (`X-Provenage-Missing`). Aliases do not rewrite direct feed addresses. There is no pruning.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | success, including "no changes" |
| 1 | build failed, or a built file does not match its index sha256 |
| 2 | usage or config error, including a work directory or lock file that cannot be used safely |
| 3 | lock held |
| 4 | publisher guard refused (shrink, alias removed or changed, feed disappeared without an alias, permanence) |
| 5 | ledger integrity refused |
| 6 | storage or file-system error (wrangler failure, readback mismatch, disk or permission problem while running) |
| 7 | unexpected internal error (a bug or unexpected builder output; never reported as exit 1) |

### Limits to know

- One publishing host. wrangler has no conditional write, so two publishers racing between the pre-write check and the ledger upload are not detected.
- DTSTAMP is the record's `retrieved_at`, so a new fetch changes every feed's bytes and every feed is re-uploaded.
- `--dry-run` still reads the bucket (it needs the previous index and ledger), so with `--target remote` it needs credentials, but it never writes.

### `publish-feed.sh`

`scripts/publish-feed.sh` is unchanged and kept as a manual tool for uploading one `.ics` file to a key you name. It does not touch the index or the ledger, has no shrink guard or readback, and hardcodes the public host in its printed URLs. Do not use it on a bucket the set publisher manages for routine publishing: the set publisher compares each feed to the index sha256, so the next set publish simply overwrites a hand-uploaded feed with the built one.

## Tests

- `python -m pytest workers/feeds/scripts` : in-memory store tests (P*). No network.
- `PROVENAGE_WRANGLER_LOCAL=1 python -m pytest workers/feeds/scripts -k WranglerLocal` : the same flow against wrangler's local R2 simulator (needs `npm ci`). Local only; nothing remote is ever touched.

## Index cache, CORS and logging

- `GET/HEAD /calendar/index.json` is the only route with `Access-Control-Allow-Origin: *` (200, 304 and HEAD). Feeds and error responses carry no CORS header; `OPTIONS` stays 405.
- The index is held in memory per isolate, rechecked against R2 at most every 60 s (conditional read), and the last good copy is served for up to 1 h if R2 fails (503 after that).
- Workers Logs is ON in `wrangler.toml` so problems can be troubleshot, but visitor IP addresses are not stored. Cloudflare's automatic invocation logs are OFF (`[observability.logs] invocation_logs = false`) because a read of real stored events showed they record request headers, including the visitor's IP address, country and user-agent, for 7 days. Instead `src/requestlog.ts` writes exactly one JSON line per request (method, route class, status, duration in ms, outcome hints, and a user-agent truncated to 200 characters). It never holds the IP, cookies, authorization, the query string or exception messages (error class names come from a fixed allowlist), and it is synchronous and wrapped in try/catch so it cannot break or delay a response. Cloudflare still attaches the request URL and path to each event (for Provenage the path is the calendar address, so it includes the visitor's choices); the query string is not stored. A read of real stored events after the change (version 7be797d3) showed these fields only: our line (`source.event`, `method`, `route`, `status`, `ms`, `outcome`, `conditional`, `ua`), `$workers` (script name and version, event type, execution model, truncated flag, request method, url and path) and `$metadata` (ids, trace ids, timestamp, service, account, type, origin, size). There is no request headers object, so no IP address, country or cookie is stored; the only visitor-supplied values are the calendar address and the truncated user-agent. Earlier window: during 2026-12-01 02:18 to 02:36 UTC (version 8d97c93a, about 18 minutes; 2026-11-30 evening US time) (PR #38 deploy until invocation logs were turned off) invocation logs were on and those events did hold visitor IP addresses, country and user-agent; they expire within 7 days of being written. The public site text mentions this window and its 8 December 2026 deletion date. Retention is 7 days on the Workers Paid plan (3 on Free). Tests enforce all of this: invocation logs off, one `console.log` call site in `src/`, and canary values (IP, cookie, authorization, query string) never appearing in the line. Changing `wrangler.toml` does nothing until the Worker is deployed with `npx wrangler deploy` (CI does not deploy it).
- The hosted instance at api.1507.systems sits behind a shared front router. The router stores one record per request in Cloudflare Analytics Engine, kept up to three months: method, path (for Provenage the whole calendar address, so it includes the choices), status, timing, datacentre, country, the calendar app's name (User-Agent) and the rate-limit outcome. It does not store IP addresses and never stores query strings; it uses the IP address in memory only, to count requests for one minute. A self-hosted copy of this Worker keeps what you configure; Cloudflare still handles ordinary request data.
- `/mix/v1/` keeps a per-isolate cache of parsed source feeds keyed by the index `sha256` (content-addressed, at most 32 MiB), and no composite body cache and no Cache API. Every source read is verified against its index `sha256`. At most 1 index read plus 32 source reads per uncached request.
