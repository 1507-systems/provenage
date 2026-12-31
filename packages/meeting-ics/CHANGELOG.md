# Changelog

## 0.3.0 - 2026-12-30

The changes below were collected under 0.2.1 while it was unreleased; 0.2.1 was never published, so they ship as 0.3.0
(new input schema version, new statuses and index keys make this a minor release).


### Added (all-day events, new statuses, empty feeds; input schema version 2)

- Input `schema_version` 2 is accepted next to 1. Version 1 files build exactly as before: a new field enters the
  change hash only when set, so UIDs and SEQUENCE of existing events do not change.
- All-day and date-only meetings (`time_basis`), multi-day meetings (`end_date`), written as `VALUE=DATE` with the
  RFC 5545 exclusive end. New record fields `time_text`, `status_basis`, `unlisted_since`, `moved_to`, `note`.
- New statuses `unlisted` and `moved`. New link kind `notice`; `link_info.<kind>.opens`. Signed and storage-host URLs
  are refused in `links`.
- Build options `dtstamp_basis` and `end_basis_line` (both default to the old behaviour).
- Declared bodies (`timezone`, `bodies` in a jurisdiction entry): a body with no meetings gets a valid empty feed
  and an index entry with `declared: true`. `check-feed --allow-empty`. New `to-json` command.
- The `/mix/v1/` Worker needed no change: it copies events as byte ranges. New tests and fixtures cover it.

### Added (index contract for the feed builder)

- `calendar/index.json` (still `provenage-calendar-index/1`) gains three additive top-level keys: `jurisdictions`
  (`name`, `short_name`, `status` per jurisdiction in the set), `aliases` (`bodies` and `jurisdictions`, empty by
  default) and `mix` (builder limits). Feed entries and feed bytes are unchanged; consumers should ignore unknown
  fields.
- Set config: each `jurisdictions.<slug>` accepts optional `short_name` (single line, at most 40 characters;
  defaults to `name`, and a longer default is refused) and `status` (`live` default, or `dev`). A top-level
  `aliases` object (`bodies`: `"j/b"` to `"j/b"` or `null`; `jurisdictions`: `"j"` to `"j"` or `null`) records
  renamed or retired slugs. `build-set` exits 2 when an alias source is a current feed or jurisdiction, a target is
  not in the set, or a target is itself an alias source.
- `feedset.load_set_meta` returns the extra settings; `load_set_config` keeps its two-value return.
- Set config: each `jurisdictions.<slug>` may override `uid_namespace`, `prodid`, `calendar_description`,
  `default_duration*` and `end_rules`, so one set can hold jurisdictions with different settings. Absent keys keep
  the set-wide value; a config without them builds byte-identical feeds.
- `build-set` refuses one UID under two jurisdictions (`UID collision across jurisdictions`).
- `build-set` and `validate` accept a repeated `--input`; the publisher script gains `--more-input`.
- `build_feedset` validates the `SetMeta` it receives, not only `load_set_meta`.

### Changed

- Cancelled meetings (status `cancelled` or `canceled`) get a `Cancelled: ` SUMMARY prefix, alongside the existing
  `Postponed: ` prefix, because some clients render a cancelled event in a subscribed calendar like a normal one.
  `STATUS:CANCELLED` is kept. The prefix is never doubled: a source title that already starts with `Cancelled:` or
  `Canceled:` (any case) is normalised to one `Cancelled: `. The prefix is not part of the change hash, so it does
  not bump SEQUENCE or LAST-MODIFIED when an existing feed is republished; clients see the new SUMMARY on their
  next refresh. There is no switch to turn it off.
- The packet link is labelled `Packet download:` in DESCRIPTION instead of `Packet:`, because it is a file to download
  rather than another page to view. With a size the line is `Packet download (99 MB): <url>`: the size alone in
  brackets, never the file type (this replaces the unreleased `Packet (PDF, 99 MB)` form). Other kinds, if enabled in
  `size_label_kinds`, keep `<Label> (PDF, 120 KB)`. The label word is not hashed, so the rename alone does not bump
  SEQUENCE; a packet size is hashed as its rendered suffix, so a feed whose ledger already holds a shown packet size
  from the unreleased size-label build bumps once (its suffix lost `PDF, `); a ledger from any released version,
  where no size was shown, does not. `media_type` is still accepted and validated. Error text: a non-digit CSV or JSON
  size now says `must be whole bytes, digits only`, and a size or type given for a kind with no link is reported
  against the link (`links.packet`, CSV column `packet_url`) instead of against `link_info`.
- The `links.portal` link is labelled `Meeting page:` in DESCRIPTION instead of `Portal:`, since it is usually a
  city's page for that meeting rather than a portal. The label is not hashed, so SEQUENCE does not change. The
  `URL` property and the record field name (`portal`, CSV `portal_url`) are unchanged.

### Added

- Document size labels. Records take an optional `link_info` object, `{"packet": {"size_bytes": 98655037,
  "media_type": "application/pdf"}}`, for any link kind; the CSV adapter reads optional `<kind>_size_bytes` and
  `<kind>_media_type` columns (for example `packet_size_bytes`, `packet_media_type`; not in the shipped template
  header). DESCRIPTION then reads `Packet download (99 MB): <url>` (see the packet label entry below). The new `size_label_kinds` build option picks the kinds that show it (default `["packet"]`, `[]` for none; set-wide
  only). Sizes are decimal units, rounded half up (see README, "Size labels"). A size must be an integer from 0 to
  10^12 bytes and needs its link; errors exit 2. Records without a size build byte-identical output and identical
  change hashes to builds without this feature. A change to the shown label bumps SEQUENCE once; data that is not shown never does.
- `default_duration` config key: an ISO 8601 / RFC 5545 duration (for example `"PT90M"`) for the end time assumed
  when a record has none and no end rule matches. The default stays 3 hours. It sits beside the existing
  `default_duration_hours` and `default_duration_minutes`; giving two of them is an error.

## 0.2.0 - 2026-11-24

### Added

- Fictional demo-town fixture (`tests/fixtures/demo-town/`: v1 and v2 CSVs, `options.json`, golden `build-set`
  outputs), `tests/regen_demo_town.py [--check]`, golden tests, and a README quickstart from the CSV template to a
  subscribable feed.
- CSV adapter `--adapter csv_template` (`meeting_ics/adapters/csv_template.py`) for `build`, `build-set` and
  `validate`, reading the shipped template (`meeting_ics template`). It trims cells, normalizes times
  (`H:MM`, `HH:MM:00`), lowercases status (`canceled` is `cancelled`), skips blank rows and `#` rows/columns, and
  hands each row to the shared validator; errors carry `row N.<column>` paths and are all reported at once.
  New flag `--retrieved-at TS|now` (csv_template only) supplies `retrieved_at` for rows that leave it blank.
- Feed sets: `meeting_ics build-set --input IN --config SET.json --ledger LEDGER --out DIR [--overwrite]
  [--adapter NAME --uid-namespace NS]` and `meeting_ics.feedset` (`build_feedset`, `write_feedset`,
  `load_set_config`, `encode_index`). Records are grouped by `jurisdiction_slug` and `body_slug` into
  `calendar/<j>/<b>.ics`, a combined `calendar/<j>/all.ics` and `calendar/index.json` (schema
  `provenage-calendar-index/1`, documented in `docs/CALENDAR.md`). Records are sorted by (date, start_time, UID);
  one ledger covers the set; reruns are byte-identical. Every built feed is checked with `check.validate` before
  anything is written, and `write_feedset` refuses a symlinked `calendar` directory and any target that resolves
  outside the output directory. `uid_domain` is required, `calendar_name` is rejected, and the body slug `all` is
  reserved.
- Input contract and validation (`meeting_ics/validate.py`). Every record is checked before a build, all
  problems are reported together as `<path>: <message>` lines, and nothing is written on error.
- `meeting_ics validate --input FILE [--adapter NAME --uid-namespace NS]`: checks an input file and prints
  `ok records=N`, or each problem and `meeting_ics: N error(s); input is invalid` (exit 2).
- `RecordError` (a `ValueError` with `.path`, `.message`, `.record_id`, `.errors`), `parse_input`,
  `validate_records`, `load_input`, `SLUG_RE`, `STATUS_EMIT`, `STATUS_CANONICAL`, `STATUS_ALIASES`.
- Input wrapper form `{"records": [...], "schema_version": 1}`; the bare array still works.
- Record fields `remote_access` (`join_url`, `dial_in`; shown in DESCRIPTION, hashed only when set),
  `jurisdiction_slug` and `body_slug` (routing only, not emitted or hashed), and `body_name` (JSON name for
  `body`; `body` remains accepted as a legacy alias).
- Statuses `scheduled`, `rescheduled`, `postponed`, `completed` and the alias `canceled`. Rescheduled, completed
  and postponed emit `<x_prefix>-LIFECYCLE`; postponed is `STATUS:TENTATIVE` with a `Postponed: ` SUMMARY prefix.
- Client-compatibility options: `method` (default `PUBLISH`), `refresh_interval` (default `PT1H`, written as
  `REFRESH-INTERVAL;VALUE=DURATION` and `X-PUBLISHED-TTL`), and `calendar_description` (`X-WR-CALDESC`).
  `BuildOptions.validate()` checks every option, including end-rule basis labels, before a build.
- `meeting_ics/check.py` (`parse_ics`, `unescape_text`, `validate`) and `meeting_ics check-feed FILE
  [--expect-events N]`, a strict stdlib validator for built feeds (exit 0, 1 or 2).
- `meeting_ics template [--output PATH]` and the packaged CSV header `adapters/csv_template.csv`.
- Ledger: `Ledger.loads`, `Ledger.dumps`, `monotonic_problems`, atomic `save`, and `ValueError`
  (`malformed ledger: ...`) for any ledger that is not well formed.
- `build` warns on stderr when `uid_domain` is the placeholder `example.invalid`.
- Test-only dependency `icalendar` (pinned in `requirements-dev.txt`) for an independent round-trip test.

### Changed

- `end_local` in end rules must now be zero-padded `HH:MM` (for example `09:00`). The old parser also accepted
  `9:00`; that value is now rejected with an error.
- Header order is now `METHOD`, `X-WR-CALNAME`, `X-WR-CALDESC`, `X-WR-TIMEZONE`, `REFRESH-INTERVAL`,
  `X-PUBLISHED-TTL`, then the VTIMEZONEs. Feeds gain `METHOD:PUBLISH`, `REFRESH-INTERVAL` and `X-PUBLISHED-TTL`
  (all PT1H) once; none is hashed, so SEQUENCE does not change. Set `method` and `refresh_interval` to null to keep
  the 0.1.x bytes.
- `BuildOptions.from_dict` raises `ValueError` (was `TypeError`) for an unknown key.
- `esc` deletes control characters other than tab, and the end-basis line is escaped.
- A ledger file that is empty, not JSON or malformed now raises instead of being silently replaced by an empty
  ledger (which would have reset every SEQUENCE). A missing file is still a fresh ledger.
- The `.ics` and ledger are written atomically (temporary file, then rename).
- An unknown or null status is now an error (before, it built with an `unmapped-status` AMBIGUITY note).
- An empty input is refused (before, it built an empty calendar).
- All CLI failures exit 2 and print `meeting_ics: error: <message>` (non-input problems) or the validation
  lines above. Before, a missing `--uid-namespace` exited 1.
- A record with an empty string or whitespace-only value in an optional string field (`location`, a link, a
  document URL) is treated as null. A record built by 0.1.x with `""` there gets one SEQUENCE bump after the
  upgrade. Data that already uses null, such as the Longmont normalized feed, is unaffected.
- Documents whose `url` or `kind` is null no longer raise `TypeError` when sorted for the change hash; inputs that
  sorted before keep their order, so no SEQUENCE bump.
- An end time earlier than the start (after midnight) is accepted only if the meeting lasts at most 12 hours.

### Fixed (review follow-ups)

- `atomic_write` honours the caller's umask (`0666 & ~umask`) instead of forcing mode 0644.
- A config file that is not a JSON object fails with "config must be a JSON object".
- A lone surrogate in `prodid`, `calendar_name` or `calendar_description` is rejected by
  `BuildOptions.validate` with a clear message.
- Lone UTF-16 surrogates (U+D800-U+DFFF) are rejected in text and URL fields instead of failing at encode time.
- The duplicate-UID check runs for every record with a valid `uid_namespace` and `record_id`, so it is reported
  in the same pass as other errors.
- URLs: a malformed URL is reported as "URL is malformed"; URLs with a user name or password (`@` in the
  host part) or a backslash are rejected.
- `atomic_write` creates a unique temporary file exclusively in the target directory, so it never follows a
  symlink planted at a predictable temporary name.
- `BuildOptions` rejects non-positive and non-numeric durations (default duration and end rules) and a
  `prodid` containing `,` `;` `\\` or `"`; the CLI reports bad config values as `meeting_ics: error:` (exit 2).
- `parse_ics` unfolds continuation lines in linear time.

Existing feeds for valid records without the new fields are byte-identical to 0.1.0 (tested against a golden
fixture), and existing ledgers do not bump.
