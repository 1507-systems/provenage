"""Build a VCALENDAR from MeetingRecords. Rules 1-13: see README.md.
Deterministic: same records + same ledger => identical bytes."""
import dataclasses
import datetime
import re
from dataclasses import dataclass, field, fields
from typing import List, Optional, Tuple

from .ical import esc, fold, ics_utc, vtimezone
from .ledger import Ledger, sha
from .model import LINK_KEYS, LINK_LABELS, NOTICE_KEY, STATUS_EMIT
from .sizes import label_suffix
from .validate import SLUG_RE, validate_records

_UID_DOMAIN_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")
_X_PREFIX_RE = re.compile(r"X-[A-Za-z0-9-]*[A-Za-z0-9]")
_BASIS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_DURATION_RE = re.compile(r"P(?!$)(?:(?P<w>[0-9]+)W|(?:(?P<d>[0-9]+)D)?(?:T(?=[0-9])(?:(?P<h>[0-9]+)H)?"
                          r"(?:(?P<m>[0-9]+)M)?(?:(?P<s>[0-9]+)S)?)?)")
_CONTROL_RE = re.compile("[\x00-\x1f\x7f]")
_CANCELLED_PREFIX_RE = re.compile(r"^\s*cancell?ed\s*:\s*", re.IGNORECASE)   # leading Cancelled: / Canceled: only
MAX_BASIS = 64
DTSTAMP_BASES = ("retrieved_at", "last_modified")
EMPTY_FEED_NOTE = "No meetings currently listed by the source."


def _duration_seconds(text):
    """Total seconds of an RFC 5545 DURATION (no sign), or None if it is not one."""
    m = _DURATION_RE.fullmatch(text)
    if not m:
        return None
    g = {k: int(v) if v else 0 for k, v in m.groupdict().items()}
    return g["w"] * 604800 + g["d"] * 86400 + g["h"] * 3600 + g["m"] * 60 + g["s"]


@dataclass
class BuildOptions:
    prodid: str = "-//meeting_ics//meeting_ics 0.1//EN"
    uid_domain: str = "example.invalid"
    default_duration: datetime.timedelta = datetime.timedelta(hours=3)
    # list of (meeting_type substring (case-insensitive), rule). rule is "HH:MM" fixed local end, or a
    # timedelta / {"duration_minutes": n} / {"end_local": "HH:MM", "basis": "..."} dict. First match wins.
    end_rules: List = field(default_factory=list)
    x_prefix: str = "X-MEETING-ICS"
    detail: str = "links"          # 'links' implemented; 'topics' and 'full' are stubs
    calendar_name: Optional[str] = None
    method: Optional[str] = "PUBLISH"          # "PUBLISH" or None (omit METHOD)
    refresh_interval: Optional[str] = "PT1H"   # RFC 5545 DURATION or None; drives REFRESH-INTERVAL and X-PUBLISHED-TTL
    calendar_description: Optional[str] = None  # X-WR-CALDESC
    # Link kinds whose DESCRIPTION line shows the document size (and PDF type, except for packets) when the record
    # has one, e.g. "Packet download (99 MB): <url>". Default: packets only. [] turns the labels off.
    size_label_kinds: Tuple[str, ...] = ("packet",)
    # DTSTAMP is the record's retrieved_at ("retrieved_at", the default) or the ledger entry's last_modified
    # ("last_modified", so a republish with no change leaves the bytes of an event alone). Never hashed.
    dtstamp_basis: str = "retrieved_at"
    # When true, a timed event whose end the source did not publish gets a DESCRIPTION line saying so, with the
    # assumed length. Never hashed (DTEND and its basis already are).
    end_basis_line: bool = False

    @classmethod
    def from_dict(cls, d):
        """Options from a JSON object. JSON null becomes None. Unknown keys raise ValueError, so a misspelt or
        stray key (a pasted token, say) fails loudly instead of being ignored."""
        if not isinstance(d, dict):
            raise ValueError("config must be a JSON object")
        d = dict(d)
        given = [k for k in ("default_duration", "default_duration_hours", "default_duration_minutes") if k in d]
        if len(given) > 1:
            raise ValueError("give only one of default_duration, default_duration_hours, default_duration_minutes, got "
                             + ", ".join(given))
        if isinstance(d.get("default_duration"), str):
            # ISO 8601 / RFC 5545 duration such as "PT90M" or "PT2H30M"; stored as a timedelta
            secs = _duration_seconds(d["default_duration"])
            if not secs:
                raise ValueError("default_duration must be a positive RFC 5545 duration like PT3H or PT90M, got %r"
                                 % (d["default_duration"],))
            try:
                d["default_duration"] = datetime.timedelta(seconds=secs)
            except OverflowError:
                raise ValueError("default_duration is out of range: %r" % (d["default_duration"],)) from None
        for key, unit in (("default_duration_minutes", "minutes"), ("default_duration_hours", "hours")):
            if key in d:
                n = d.pop(key)
                if isinstance(n, bool) or not isinstance(n, (int, float)):
                    raise ValueError("%s must be a number, got %r" % (key, n))
                try:
                    d["default_duration"] = datetime.timedelta(**{unit: n})
                except (OverflowError, ValueError):
                    raise ValueError("%s is out of range: %r" % (key, n)) from None
        known = {f.name for f in fields(cls)}
        unknown = sorted(str(k) for k in d if k not in known)
        if unknown:
            raise ValueError("unknown option(s): " + ", ".join(unknown))
        rules = []
        raw_rules = d.get("end_rules") or []
        if not isinstance(raw_rules, (list, tuple)):
            raise ValueError("end_rules must be a list, got %r" % (raw_rules,))
        for r in raw_rules:
            if isinstance(r, (list, tuple)):
                rules.append(tuple(r))
            elif isinstance(r, dict) and "match" in r and "body_slug" in r:
                raise ValueError("an end_rules entry takes either \"match\" or \"body_slug\", not both, got %r"
                                 % (r,))
            elif isinstance(r, dict) and "match" in r:
                rules.append((r["match"], r))
            elif isinstance(r, dict) and "body_slug" in r:
                rules.append((None, r))     # a per-body rule; checked before the substring rules
            else:
                raise ValueError("each end_rules entry must be [substring, rule] or an object with a \"match\" "
                                 "or \"body_slug\" key, got %r" % (r,))
        d["end_rules"] = rules
        if "size_label_kinds" in d:
            k = d["size_label_kinds"]
            if not isinstance(k, (list, tuple)):
                raise ValueError("size_label_kinds must be a list of link kinds, got %r" % (k,))
            d["size_label_kinds"] = tuple(k)
        return cls(**d)

    def validate(self):
        """Raise ValueError for an option that could break the feed or inject lines into it."""
        for name in ("prodid", "calendar_name", "calendar_description"):
            v = getattr(self, name)
            if isinstance(v, str):
                m = re.search("[\ud800-\udfff]", v)
                if m:
                    raise ValueError("%s contains an invalid character (U+%04X) at position %d"
                                     % (name, ord(m.group()), m.start()))
        if (not isinstance(self.prodid, str) or not self.prodid or _CONTROL_RE.search(self.prodid)
                or any(c in self.prodid for c in ',;\\"')):
            raise ValueError("prodid must be non-empty text without control characters or any of , ; \\ \"")
        _check_duration("default_duration", self.default_duration)
        if not isinstance(self.uid_domain, str) or not _UID_DOMAIN_RE.fullmatch(self.uid_domain):
            raise ValueError("uid_domain must be a host name like example.org, got %r" % (self.uid_domain,))
        if not isinstance(self.x_prefix, str) or not _X_PREFIX_RE.fullmatch(self.x_prefix):
            raise ValueError("x_prefix must look like X-NAME, got %r" % (self.x_prefix,))
        if self.method not in ("PUBLISH", None):
            raise ValueError('method must be "PUBLISH" or null, got %r' % (self.method,))
        if self.refresh_interval is not None:
            secs = (_duration_seconds(self.refresh_interval)
                    if isinstance(self.refresh_interval, str) else None)
            if not secs:
                raise ValueError("refresh_interval must be a positive RFC 5545 duration like PT1H or P1D, got %r"
                                 % (self.refresh_interval,))
        kinds = self.size_label_kinds
        if (not isinstance(kinds, (list, tuple)) or any(not isinstance(k, str) or k not in LINK_KEYS for k in kinds)
                or len(set(kinds)) != len(kinds)):
            raise ValueError("size_label_kinds must be a list of distinct link kinds (%s), got %r"
                             % (", ".join(LINK_KEYS), kinds))
        for name in ("calendar_name", "calendar_description"):
            v = getattr(self, name)
            if v is not None and not isinstance(v, str):
                raise ValueError("%s must be text or null" % name)
        if self.dtstamp_basis not in DTSTAMP_BASES:
            raise ValueError("dtstamp_basis must be one of: %s; got %r" % (", ".join(DTSTAMP_BASES),
                                                                           self.dtstamp_basis))
        if not isinstance(self.end_basis_line, bool):
            raise ValueError("end_basis_line must be true or false, got %r" % (self.end_basis_line,))
        if not isinstance(self.end_rules, (list, tuple)):
            raise ValueError("end_rules must be a list, got %r" % (self.end_rules,))
        for i, item in enumerate(self.end_rules):
            if not (isinstance(item, (list, tuple)) and len(item) == 2):
                raise ValueError("end_rules[%d] must be [substring, rule] or an object with a \"match\" key" % i)
            match, rule = item
            if match is None:
                slug = rule.get("body_slug") if isinstance(rule, dict) else None
                if not (isinstance(slug, str) and len(slug) <= 64 and re.fullmatch(SLUG_RE, slug)):
                    raise ValueError("end_rules[%d].body_slug must be a slug (lowercase letters, digits, single "
                                     "hyphens), got %r" % (i, slug))
            elif not isinstance(match, str) or not match:
                raise ValueError("end_rules[%d] match must be non-empty text, got %r" % (i, match))
            if isinstance(rule, str):
                rule = {"end_local": rule}
            if isinstance(rule, datetime.timedelta):
                _check_duration("end_rules[%d]" % i, rule)
            elif isinstance(rule, dict):
                if "end_local" not in rule and "duration_minutes" not in rule:
                    raise ValueError("end_rules[%d] needs end_local or duration_minutes" % i)
                if "end_local" in rule:
                    el = rule["end_local"]
                    if not (isinstance(el, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", el)):
                        raise ValueError("end_rules[%d].end_local must be HH:MM, got %r" % (i, el))
                if "duration_minutes" in rule:
                    _check_duration("end_rules[%d].duration_minutes" % i, rule["duration_minutes"], minutes=True)
            else:
                raise ValueError("end_rules[%d] rule must be \"HH:MM\", a duration or an object, got %r" % (i, rule))
            basis = rule.get("basis") if isinstance(rule, dict) else None
            if basis is not None and not (isinstance(basis, str) and len(basis) <= MAX_BASIS
                                          and _BASIS_RE.fullmatch(basis)):
                raise ValueError("end_rules[%d].basis must match [A-Za-z0-9][A-Za-z0-9._-]* (max %d), got %r"
                                 % (i, MAX_BASIS, basis))


def _check_duration(what, value, minutes=False):
    """A duration must be a whole number of minutes, 1 minute to 366 days (a timedelta unless minutes=True).
    DTEND is written to whole seconds, so anything shorter or fractional could give DTEND == DTSTART."""
    if minutes:
        ok = (isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
              and 1 <= value <= 24 * 60 * 366 and float(value).is_integer())
    else:
        ok = (isinstance(value, datetime.timedelta)
              and datetime.timedelta(minutes=1) <= value <= datetime.timedelta(days=366)
              and value.total_seconds() % 60 == 0)
    if not ok:
        raise ValueError("%s must be a positive whole number of minutes (at most 366 days), got %r" % (what, value))


def _duration_basis(delta):
    secs = int(delta.total_seconds())
    if secs % 3600 == 0:
        return "default-duration-%dh-assumed" % (secs // 3600)
    return "default-duration-%dm-assumed" % (secs // 60)


def _hm(s):
    return datetime.datetime.strptime(s, "%H:%M")


def _derive_end(rec, start_dt, opts):
    """Returns (end_dt, basis). Precedence: record.end_time > first matching end rule > default duration."""
    if rec.end_time:
        t = _hm(rec.end_time)
        if rec.end_date:    # a multi-day meeting: the end is on end_date, so there is no overnight guess
            end_day = datetime.datetime.strptime(rec.end_date, "%Y-%m-%d")
            return end_day.replace(hour=t.hour, minute=t.minute), (rec.end_basis or "source-observed")
        end = start_dt.replace(hour=t.hour, minute=t.minute)
        return (end if end > start_dt else end + datetime.timedelta(days=1)), (rec.end_basis or "source-observed")
    low = (rec.meeting_type or "").lower()
    slug = getattr(rec, "body_slug", None)
    # Per-body rules (match is None) come first, then the substring rules in their given order.
    ordered = [x for x in opts.end_rules if x[0] is None] + [x for x in opts.end_rules if x[0] is not None]
    for match, rule in ordered:
        if match is None:
            if not slug or rule["body_slug"] != slug:
                continue
        elif match.lower() not in low:
            continue
        if isinstance(rule, str):
            rule = {"end_local": rule}
        if isinstance(rule, datetime.timedelta):
            rule = {"duration_minutes": rule.total_seconds() / 60}
        if "end_local" in rule:
            t = _hm(rule["end_local"])
            end = start_dt.replace(hour=t.hour, minute=t.minute)
            if end <= start_dt:
                end += datetime.timedelta(days=1)
            return end, rule.get("basis") or "rule-end-%s-local" % rule["end_local"].replace(":", "")
        d = datetime.timedelta(minutes=rule["duration_minutes"])
        return start_dt + d, rule.get("basis") or _duration_basis(d)
    return start_dt + opts.default_duration, _duration_basis(opts.default_duration)


SUMMARY_PREFIX = {"postponed": "Postponed: ", "cancelled": "Cancelled: ", "canceled": "Cancelled: ",
                  "unlisted": "Unconfirmed: ", "moved": "Moved: "}


def _header_lines(opts, zones):
    """The calendar header and its VTIMEZONE blocks. `zones` maps a zone name to the set of years it is used in."""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:" + opts.prodid, "CALSCALE:GREGORIAN"]
    if opts.method:
        lines.append("METHOD:" + opts.method)
    if opts.calendar_name:
        lines.append("X-WR-CALNAME:" + esc(opts.calendar_name))
    if opts.calendar_description:
        lines.append("X-WR-CALDESC:" + esc(opts.calendar_description))
    if len(zones) == 1:
        lines.append("X-WR-TIMEZONE:" + next(iter(zones)))
    if opts.refresh_interval:
        lines.append("REFRESH-INTERVAL;VALUE=DURATION:" + opts.refresh_interval)
        lines.append("X-PUBLISHED-TTL:" + opts.refresh_interval)
    for tz in sorted(zones):
        lines += vtimezone(tz, zones[tz])
    return lines


def _encode(lines):
    return "".join(p + "\r\n" for ln in lines for p in fold(ln)).encode("utf-8")


def _plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def _human_duration(delta):
    """"3 hours", "1 hour 30 minutes" or "45 minutes" for a whole number of minutes."""
    minutes = int(delta.total_seconds() // 60)
    h, m = divmod(minutes, 60)
    if h and m:
        return "%s %s" % (_plural(h, "hour"), _plural(m, "minute"))
    return _plural(h, "hour") if h else _plural(m, "minute")


def _lead_lines(rec, opts, timed, duration):
    """The DESCRIPTION lines before the links: what the status and the time statement say, in a fixed order."""
    out = []
    if rec.status == "unlisted":
        out.append("No longer listed by the source as of %s. It may have been cancelled or moved; check the "
                   "meeting page." % rec.unlisted_since)
    elif rec.status == "moved":
        out.append("The source says this meeting moved to %s." % rec.moved_to)
    if not timed:
        out.append("Start time not published by the source. Check the official notice before attending."
                   if rec.time_basis == "date-only" else "The source lists this as an all-day event.")
    if rec.time_text:
        out.append('Time as published: "%s"' % rec.time_text)
    if timed and opts.end_basis_line and not rec.end_time:
        out.append("End time not published by the source; shown as %s." % _human_duration(duration))
    if rec.note:
        out.append('Note from the source: "%s"' % rec.note)
    return out


def build_empty(options, timezone, year):
    """A feed for a declared body that has no meetings: the header and the VTIMEZONE, no VEVENT. X-WR-CALDESC is the
    configured description plus a note that nothing is listed. `year` picks the VTIMEZONE years for zones without a
    built-in rule (use the build's data year, never the wall clock, so the bytes are repeatable)."""
    opts = options or BuildOptions()
    opts.validate()
    desc = (opts.calendar_description + " " if opts.calendar_description else "") + EMPTY_FEED_NOTE
    opts = dataclasses.replace(opts, calendar_description=desc)
    return _encode(_header_lines(opts, {timezone: {year}}) + ["END:VCALENDAR"])


def build_with_report(records, options=None, ledger=None):
    """Returns (ics_bytes, report). report = {events, cancelled, bumped:[uid], ledger}. The ledger (a Ledger,
    default fresh) is updated in place; the caller decides whether to save it."""
    opts = options or BuildOptions()
    ledger = ledger if ledger is not None else Ledger()
    if opts.detail in ("topics", "full"):
        raise NotImplementedError("detail level %r is a stub: topics/full are pending a design decision; "
                                  "only 'links' is implemented" % opts.detail)
    if opts.detail != "links":
        raise ValueError("unknown detail level %r" % opts.detail)
    opts.validate()
    X = opts.x_prefix
    records = validate_records(records)
    zones = {}
    for r in records:
        zones.setdefault(r.timezone, set()).add(int(r.date[:4]))
        if r.end_date:
            zones[r.timezone].add(int(r.end_date[:4]))

    lines = _header_lines(opts, zones)

    events = cancelled = 0
    bumped = []
    for rec in records:
        uid = "%s-%s@%s" % (rec.uid_namespace, rec.record_id, opts.uid_domain)
        tzid = rec.timezone
        stamp = rec.retrieved_at
        body, mtype = rec.body, rec.meeting_type
        status, loc = rec.status, rec.location
        timed = rec.time_basis == "timed"
        if timed:
            start_dt = datetime.datetime.strptime(rec.date + " " + rec.start_time, "%Y-%m-%d %H:%M")
            end_dt, end_basis = _derive_end(rec, start_dt, opts)
        else:
            # RFC 5545: a DATE DTEND is exclusive, so the day after the last day of the meeting.
            last = datetime.datetime.strptime(rec.end_date or rec.date, "%Y-%m-%d")
            end_basis = "date-span"

        info = rec.link_info or {}
        links = [(key, label, (rec.links or {}).get(key)) for key, label in LINK_LABELS]
        notice = (rec.links or {}).get(NOTICE_KEY)
        suffix = {key: (label_suffix(info.get(key), key) if key in opts.size_label_kinds else "")
                  for key, _ in LINK_LABELS}
        suffix[NOTICE_KEY] = ""
        link_lines = []
        if notice:
            links.append((NOTICE_KEY, "Cancellation notice" if status in ("cancelled", "canceled") else "Notice",
                          notice))
        for key, label, u in links:
            if u:
                where = " (web page)" if (info.get(key) or {}).get("opens") == "page" else ""
                link_lines.append("%s%s%s: %s" % (label, suffix[key], where, u))
        desc_lines = _lead_lines(rec, opts, timed, None if not timed else (end_dt - start_dt)) + link_lines
        ra = rec.remote_access
        if ra:
            if ra.get("join_url"):
                desc_lines.append("Join online: " + ra["join_url"])
            if ra.get("dial_in"):
                desc_lines.append("Dial-in: " + ra["dial_in"])
        desc = "\n".join(desc_lines)

        if timed:
            critical = {"body": body, "date": rec.date, "start_time": rec.start_time, "timezone": tzid,
                        "status": status, "location": loc, "meeting_type": mtype,
                        "end_time": end_dt.strftime("%H:%M"), "end_basis": end_basis}
        else:   # no start or end keys: there is no time to change
            critical = {"body": body, "date": rec.date, "time_basis": rec.time_basis, "timezone": tzid,
                        "status": status, "location": loc, "meeting_type": mtype}
        # Fields added after 0.2 enter the hash only when set, so a record without them hashes as before.
        if rec.end_date:
            critical["end_date"] = rec.end_date
        if rec.moved_to:
            critical["moved_to"] = rec.moved_to
        if ra is not None:
            critical["remote_access"] = ra
        docs = {"links": [u for _, _, u in links[:len(LINK_LABELS)]],
                "documents": sorted(([d["kind"], d["url"], d["publish_date"]] for d in rec.documents),
                                    key=lambda t: [(v is not None, v or "") for v in t])}
        shown = [[key, suffix[key]] for key, _ in LINK_LABELS if suffix[key] and (rec.links or {}).get(key)]
        if shown:
            docs["size_labels"] = shown   # only when a size is shown, so records without one hash as before
        for name, value in (("time_text", rec.time_text), ("note", rec.note), ("notice", notice)):
            if value:
                docs[name] = value
        led, was_bumped = ledger.update(uid, sha(critical), sha(docs), stamp)
        if was_bumped:
            bumped.append(uid)

        if status in ("cancelled", "canceled"):
            mtype = _CANCELLED_PREFIX_RE.sub("", mtype, count=1) or mtype   # idempotent: never "Cancelled: Cancelled:"
        summary = mtype if mtype.lower().startswith(body.lower()) else "%s %s" % (body, mtype)
        if status in SUMMARY_PREFIX:
            summary = SUMMARY_PREFIX[status] + summary
        dtstamp = led["last_modified"] if opts.dtstamp_basis == "last_modified" else stamp
        if timed:
            when = ["DTSTART;TZID=%s:%s" % (tzid, start_dt.strftime("%Y%m%dT%H%M%S")),
                    "DTEND;TZID=%s:%s" % (tzid, end_dt.strftime("%Y%m%dT%H%M%S"))]
        else:
            when = ["DTSTART;VALUE=DATE:" + rec.date.replace("-", ""),
                    "DTEND;VALUE=DATE:" + (last + datetime.timedelta(days=1)).strftime("%Y%m%d")]
        ev = ["BEGIN:VEVENT", "UID:" + uid, "DTSTAMP:" + ics_utc(dtstamp)] + when + ["SUMMARY:" + esc(summary)]
        if desc:
            ev.append("DESCRIPTION:" + esc(desc))
        if loc:
            ev.append("LOCATION:" + esc(loc))
        portal = (rec.links or {}).get("portal")
        if portal:
            ev.append("URL:" + portal)
        amb = []
        ical_status, basis, lifecycle = STATUS_EMIT[status]
        ev.append("STATUS:" + ical_status)
        basis = basis or rec.status_basis
        if basis:
            ev.append("%s-STATUS-BASIS:%s" % (X, basis))
        if lifecycle:
            ev.append("%s-LIFECYCLE:%s" % (X, lifecycle))
        if ical_status == "CANCELLED":
            cancelled += 1
        if not portal:
            amb.append("no-portal-meeting-page-url")
        if not loc:
            amb.append("no-location")
        ev += ["SEQUENCE:%d" % led["sequence"], "LAST-MODIFIED:" + ics_utc(led["last_modified"])]
        if not timed:
            ev.append("%s-TIME-BASIS:%s" % (X, rec.time_basis))
        ev.append(X + "-DTEND-BASIS:" + esc(end_basis))
        for a in amb:
            ev.append(X + "-AMBIGUITY:" + esc(a))
        ev.append("END:VEVENT")
        lines += ev
        events += 1
    lines.append("END:VCALENDAR")

    return _encode(lines), {"events": events, "cancelled": cancelled, "bumped": bumped, "ledger": ledger}


def build(records, options=None, ledger=None):
    """build(records, options) -> bytes."""
    return build_with_report(records, options, ledger)[0]
