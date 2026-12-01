# Data model (initial field contract)

Status: initial. Changes get stricter review (see CONTRIBUTING.md). Fields marked
**CC** are calendar-critical: a change bumps the SEQUENCE for that meeting. The one exception is the
routing slugs (jurisdiction and body below): they decide which published feed a meeting appears in, never what
the event says, so they are not hashed and moving a meeting to another feed is not a change to the event.

Every asserted value below also carries the provenance envelope (source id, source
class, source record id, source URL, retrieved_at, content hash, derivation).

## Identity

| Field | Notes | CC |
| --- | --- | --- |
| jurisdiction | Stable slug, for example `longmont-co` (`jurisdiction_slug` in the builder input) | no, routing only |
| body | Stable slug within the jurisdiction, for example `city-council` (`body_slug`; needs the jurisdiction slug) | no, routing only |
| meeting id | Stable id within the body; the basis of the calendar UID | yes |

## Schedule

| Field | Notes | CC |
| --- | --- | --- |
| date | Local calendar date | yes |
| start_time | Local time; absent for an all-day or date-only meeting | yes |
| timezone | IANA name, per jurisdiction | yes |
| status | scheduled, rescheduled, cancelled, postponed, completed, unlisted, moved | yes |
| time_basis | `timed` (default), `all-day` or `date-only`. Non-timed meetings are written as DATE values with an exclusive end | yes |
| end_date | Last local day of a multi-day meeting (1 to 14 days after `date`) | yes |
| time_text | The time as the source printed it; shown in DESCRIPTION | yes |
| status_basis | Why the status is what it is (`source-status`, `source-title`, `source-notice`, `no-longer-listed`, `operator`) | no (emitted as <X>-STATUS-BASIS; the status itself is hashed) |
| unlisted_since | Day the source stopped listing the meeting; needed with `unlisted` | no (shown in DESCRIPTION; not hashed, it never changes while unlisted) |
| moved_to | Day the source says the meeting moved to; needed with `moved` | yes |
| note | One line quoted from the source; shown in DESCRIPTION | yes |

A field is added to the change hash only when it is set, so a record that does not use the new fields keeps its hash, its SEQUENCE and its UID.

Lifecycle states: `scheduled`, `rescheduled`, `cancelled`, `postponed`, `completed`, `unlisted`, `moved`. The calendar builder
also accepts the aliases `confirmed`, `scheduled_not_cancelled` (derived from the title, not observed) and
`canceled`. Any other value is a hard error. A postponed meeting keeps its original date; if the source gives a
new date, the state is `rescheduled`.

Mapping to the calendar feed (`<X>` is the configured property prefix, `X-MEETING-ICS` by default):

| Status | iCalendar STATUS | Extra property | SUMMARY |
| --- | --- | --- | --- |
| scheduled, confirmed | CONFIRMED | none | unchanged |
| scheduled_not_cancelled | CONFIRMED | `<X>-STATUS-BASIS:derived-from-title-not-observed` | unchanged |
| rescheduled | CONFIRMED | `<X>-LIFECYCLE:rescheduled` | unchanged |
| completed | CONFIRMED | `<X>-LIFECYCLE:completed` | unchanged |
| postponed | TENTATIVE | `<X>-LIFECYCLE:postponed` | prefixed `Postponed: ` |
| cancelled, canceled | CANCELLED | none | prefixed `Cancelled: `, event kept |
| unlisted | TENTATIVE | `<X>-LIFECYCLE:unlisted` | prefixed `Unconfirmed: `; the source stopped listing it, not known to be cancelled |
| moved | CANCELLED | `<X>-LIFECYCLE:moved` | prefixed `Moved: `; the source says it moved to `moved_to` |

The SEQUENCE bump comes only from the change hash (which includes the raw status string); there is no separate
status-driven bump.

## Location and remote access

| Field | Notes | CC |
| --- | --- | --- |
| location | Name and address | yes |
| remote access | Video or phone join details as published. In the builder input: `remote_access` = `{"join_url": URL or null, "dial_in": text or null}`; shown in the event DESCRIPTION as `Join online:` and `Dial-in:` | yes |

## Documents

Each document has a kind, URL, publish timestamp and content hash.

| Kind | Notes |
| --- | --- |
| agenda | Publish timestamp recorded |
| packet | Publish timestamp recorded |
| minutes | Publish timestamp recorded |
| video | Link to recording |
| transcript | Publish timestamp recorded |

Adding or removing a document changes the document set and bumps SEQUENCE.

A linked document may also carry an optional size in bytes and media type (`link_info` in the builder input,
accepted for every kind). The size is shown in the event DESCRIPTION for the kinds the builder is configured to
label (packets by default), for example `Packet download (99 MB)`. The size suffix is part of the change hash only while
it is shown, so a size change that alters the shown text bumps SEQUENCE, and nothing that is not shown does.

## Agenda hierarchy

Items form a tree (sections contain items, items may contain sub-items). Per item:

| Field | Notes |
| --- | --- |
| number | As printed, for example `7.b` |
| title | |
| description | |
| type | For example presentation, consent, public hearing, ordinance, resolution |
| attachments | Documents attached to the item |

## Outcomes

| Field | Notes |
| --- | --- |
| motions | Text, mover, seconder if published |
| votes | Per-member or tally, as published |
| ordinances | Number, title, disposition |
| resolutions | Number, title, disposition |

Outcomes are not calendar-critical.
