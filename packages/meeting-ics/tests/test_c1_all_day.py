"""All-day, date-only and multi-day events, the end basis, statuses unlisted and moved, notice and note lines,
declared empty bodies, schema_version 2, and the rule that none of it changes a record that does not use it.
All data is synthetic."""
import contextlib
import copy
import datetime
import io
import json
import os
import tempfile
import unittest

from meeting_ics import BuildOptions, Ledger, RecordError, build, build_feedset, build_with_report, parse_input
from meeting_ics.adapters import csv_template as ct
from meeting_ics.check import parse_ics, unescape_text
from meeting_ics.check import validate as check_validate
from meeting_ics.cli import main
from meeting_ics.feedset import SetMeta, load_set_meta
from meeting_ics.validate import records_to_data

try:
    import icalendar
except ImportError:  # pragma: no cover
    icalendar = None

HERE = os.path.dirname(os.path.abspath(__file__))
OPTS = BuildOptions(uid_domain="example.org")
PROV = BuildOptions(uid_domain="example.org", dtstamp_basis="last_modified", end_basis_line=True)
T1, T2 = "2026-12-01T06:00:00Z", "2026-12-02T06:00:00Z"


def good(**kw):
    d = {"uid_namespace": "demo", "record_id": "m1", "jurisdiction_slug": "demo-town", "body_slug": "board",
         "body_name": "Board", "meeting_type": "Meeting", "date": "2027-01-06", "start_time": "08:30",
         "timezone": "America/Denver", "status": "scheduled", "retrieved_at": T1}
    d.update(kw)
    return {k: v for k, v in d.items() if v is not None}


def allday(**kw):
    d = dict(start_time=None, time_basis="all-day", date="2027-02-18")
    d.update(kw)
    return good(**d)


def ics(*recs, opts=OPTS, ledger=None):
    return build(parse_input(list(recs)), opts, ledger or Ledger())


def event(data, n=0):
    return parse_ics(data).events[n]


def desc(ev):
    return unescape_text(ev.get("DESCRIPTION") or "")


def problems(*recs):
    with_err = None
    try:
        parse_input(list(recs))
    except RecordError as e:
        with_err = e
    assert with_err is not None, "expected a validation error"
    return [(e.path, e.message) for e in with_err.errors]


class Base(unittest.TestCase):
    def assertProblem(self, recs, path, text):
        got = problems(*recs)
        self.assertTrue(any(p == path and text in m for p, m in got), got)


class AllDayShapes(Base):
    def test_all_day(self):
        data = ics(allday())
        ev = event(data)
        self.assertEqual(ev.get("DTSTART"), "20270218")
        self.assertEqual(ev.get("DTEND"), "20270219")   # exclusive end: the day after the last day
        for name in ("DTSTART", "DTEND"):
            self.assertEqual(ev.all(name)[0].params, {"VALUE": "DATE"})
        self.assertEqual(ev.get("X-MEETING-ICS-TIME-BASIS"), "all-day")
        self.assertEqual(ev.get("X-MEETING-ICS-DTEND-BASIS"), "date-span")
        self.assertEqual(desc(ev), "The source lists this as an all-day event.")
        self.assertEqual(check_validate(data), ([], []))

    def test_date_only(self):
        ev = event(ics(allday(time_basis="date-only")))
        self.assertEqual(ev.get("X-MEETING-ICS-TIME-BASIS"), "date-only")
        self.assertEqual(desc(ev),
                         "Start time not published by the source. Check the official notice before attending.")

    def test_two_day_date_only_with_time_text(self):
        # "February 18-19, 8:00am-3:00pm": the dates are known, the clock is shown as published.
        ev = event(ics(allday(time_basis="date-only", end_date="2027-02-19",
                              time_text="February 18-19, 8:00am-3:00pm")))
        self.assertEqual((ev.get("DTSTART"), ev.get("DTEND")), ("20270218", "20270220"))
        self.assertIn('Time as published: "February 18-19, 8:00am-3:00pm"', desc(ev))

    def test_exclusive_end_crosses_month_and_year(self):
        ev = event(ics(allday(date="2026-12-30", end_date="2026-12-31")))
        self.assertEqual(ev.get("DTEND"), "20270101")
        ev = event(ics(allday(date="2028-02-28", end_date="2028-02-29")))   # leap day
        self.assertEqual(ev.get("DTEND"), "20280301")

    def test_no_tzid_on_dates_but_vtimezone_kept(self):
        data = ics(allday()).decode()
        self.assertNotIn("DTSTART;TZID", data)
        self.assertIn("BEGIN:VTIMEZONE", data)

    def test_timed_multi_day_needs_no_end_rule(self):
        # 2027-01-06 08:30 to 2027-01-07 17:00, with an end rule that would otherwise shorten it
        o = BuildOptions(uid_domain="example.org", end_rules=[("meeting", "10:00")])
        data = ics(good(end_date="2027-01-07", end_time="17:00"), opts=o)
        ev = event(data)
        self.assertEqual(ev.get("DTSTART"), "20270106T083000")
        self.assertEqual(ev.get("DTEND"), "20270107T170000")
        self.assertEqual(ev.get("X-MEETING-ICS-DTEND-BASIS"), "source-observed")
        self.assertEqual(check_validate(data), ([], []))

    def test_timed_multi_day_end_earlier_than_start_clock(self):
        # 18:00 on the 6th to 09:00 on the 8th: not an "overnight" guess, the end day is stated
        ev = event(ics(good(start_time="18:00", end_date="2027-01-08", end_time="09:00", end_basis="source-agenda")))
        self.assertEqual(ev.get("DTEND"), "20270108T090000")
        self.assertEqual(ev.get("X-MEETING-ICS-DTEND-BASIS"), "source-agenda")

    def test_mixed_feed_checks_clean(self):
        data = ics(good(), allday(record_id="m2"),
                   allday(record_id="m3", time_basis="date-only", end_date="2027-02-20"))
        self.assertEqual(check_validate(data), ([], []))

    def test_cancelled_and_postponed_all_day(self):
        ev = event(ics(allday(status="cancelled")))
        self.assertEqual(ev.get("STATUS"), "CANCELLED")
        self.assertTrue(ev.get("SUMMARY").startswith("Cancelled: "))


class Validation(Base):
    def test_non_timed_must_not_have_times(self):
        self.assertProblem([allday(start_time="18:00")], "[0].start_time", "must be left out")
        self.assertProblem([allday(end_time="19:00")], "[0].end_time", "must be left out")

    def test_timed_still_requires_start_time(self):
        self.assertProblem([good(start_time=None)], "[0].start_time", "required field is missing")
        self.assertProblem([good(time_basis="timed", start_time=None)], "[0].start_time", "required")

    def test_time_basis_values(self):
        self.assertProblem([good(time_basis="allday")], "[0].time_basis", "must be one of: timed, all-day, date-only")
        # an invalid time_basis does not pile a start_time error on top
        self.assertEqual([p for p, _ in problems(allday(time_basis="bogus"))], ["[0].time_basis"])

    def test_end_date_range(self):
        for bad in ("2027-02-18", "2027-02-17"):
            self.assertProblem([allday(end_date=bad)], "[0].end_date", "1 to 14 days after date")
        self.assertProblem([allday(end_date="2027-03-05")], "[0].end_date", "1 to 14 days after date")
        self.assertEqual(len(parse_input([allday(end_date="2027-03-04")])), 1)    # exactly 14 days
        self.assertProblem([allday(end_date="2027-02-30")], "[0].end_date", "not a real calendar date")
        self.assertProblem([allday(end_date="02/19/2027")], "[0].end_date", "YYYY-MM-DD")

    def test_timed_end_date_needs_end_time(self):
        self.assertProblem([good(end_date="2027-01-07")], "[0].end_time", "required when end_date is set")

    def test_end_basis_still_needs_end_time(self):
        self.assertProblem([allday(end_basis="x")], "[0].end_basis", "only together with end_time")

    def test_time_text_and_note(self):
        self.assertProblem([good(time_text="x" * 121)], "[0].time_text", "longer than 120")
        self.assertProblem([good(time_text="a\nb")], "[0].time_text", "control character")
        self.assertProblem([good(note="x" * 301)], "[0].note", "longer than 300")
        self.assertProblem([good(note="a\nb")], "[0].note", "control character")
        self.assertEqual(len(parse_input([good(time_text="x" * 120, note="y" * 300)])), 1)

    def test_status_basis(self):
        self.assertProblem([good(status_basis="guess")], "[0].status_basis", "must be one of")
        self.assertProblem([good(status="scheduled_not_cancelled", status_basis="source-title")],
                           "[0].status_basis", "scheduled_not_cancelled")
        for v in ("source-status", "source-title", "source-notice", "no-longer-listed", "operator"):
            self.assertEqual(len(parse_input([good(status_basis=v)])), 1, v)

    def test_unlisted_and_moved_need_their_dates(self):
        self.assertProblem([good(status="unlisted")], "[0].unlisted_since", "required when status is unlisted")
        self.assertProblem([good(status="moved")], "[0].moved_to", "required when status is moved")
        self.assertProblem([good(unlisted_since="2026-12-01")], "[0].unlisted_since", "only for status unlisted")
        self.assertProblem([good(status="cancelled", moved_to="2027-01-20")], "[0].moved_to", "only for status moved")
        self.assertProblem([good(status="moved", moved_to="2027-13-01")], "[0].moved_to", "not a real calendar date")

    def test_unknown_status_message_lists_new_statuses(self):
        self.assertProblem([good(status="tbd")], "[0].status", "unlisted, moved")

    def test_schema_version(self):
        self.assertEqual(len(parse_input({"schema_version": 2, "records": [allday()]})), 1)
        self.assertEqual(len(parse_input({"schema_version": 1, "records": [allday()]})), 1)   # fields allowed in both
        with self.assertRaises(RecordError) as cm:
            parse_input({"schema_version": 3, "records": [good()]})
        self.assertIn("reads 1 and 2", cm.exception.message)

    def test_signed_and_storage_links_rejected(self):
        bad = ["https://x.example/a.pdf?X-Amz-Signature=abc", "https://x.example/a.pdf?foo=1&Expires=99",
               "https://x.example/a.pdf?sig=abc", "https://x.example/a.pdf?SE=2027&sp=r&sv=2020", "https://x.example/a?st=1",
               "https://x.example/a?token=abc", "https://x.example/a?AWSAccessKeyId=k",
               "https://x.example/a?x-goog-signature=k", "https://x.example/a?x-amz-credential=c",
               "https://x.example/a?x-amz-expires=3", "https://x.example/a?signature=s",
               "https://acct.blob.core.windows.net/c/a.pdf", "https://bucket.s3.amazonaws.com/a.pdf",
               "https://bucket.storage.googleapis.com/a.pdf", "https://ACCT.BLOB.CORE.WINDOWS.NET/c/a.pdf"]
        for url in bad:
            for kind in ("agenda", "notice"):
                with self.subTest(url=url, kind=kind):
                    self.assertProblem([good(links={kind: url})], "[0].links.%s" % kind, "must not be")
        # the secret value never appears in the message
        got = problems(good(links={"agenda": "https://x.example/a?token=SECRETVALUE"}))
        self.assertNotIn("SECRETVALUE", " ".join(m for _, m in got))
        for ok in ("https://x.example/a.pdf?page=2", "https://x.example/designed?signed=1",
                   "https://my.s3.amazonaws.com.example.org/a", "https://x.example/a?v=1#token"):
            self.assertEqual(len(parse_input([good(links={"agenda": ok})])), 1, ok)

    def test_opens_values(self):
        self.assertProblem([good(links={"agenda": "https://x.example/a"}, link_info={"agenda": {"opens": "tab"}})],
                           "[0].link_info.agenda.opens", "must be one of: page, file")
        self.assertProblem([good(link_info={"agenda": {"opens": "page"}})], "[0].links.agenda", "must be set")

    def test_unknown_link_still_lists_the_old_five_first(self):
        self.assertProblem([good(links={"website": "https://x"})], "[0].links.website",
                           "allowed: portal, agenda, packet, minutes, video, notice")


class Statuses(Base):
    def test_unlisted(self):
        ev = event(ics(good(status="unlisted", unlisted_since="2026-12-01")))
        self.assertEqual(ev.get("STATUS"), "TENTATIVE")
        self.assertEqual(ev.get("X-MEETING-ICS-LIFECYCLE"), "unlisted")
        self.assertEqual(unescape_text(ev.get("SUMMARY")), "Unconfirmed: Board Meeting")
        self.assertEqual(desc(ev).split("\n")[0], "No longer listed by the source as of 2026-12-01. "
                                                  "It may have been cancelled or moved; check the meeting page.")

    def test_moved(self):
        data, rep = build_with_report(parse_input([good(status="moved", moved_to="2027-01-20")]), OPTS, Ledger())
        ev = event(data)
        self.assertEqual(ev.get("STATUS"), "CANCELLED")
        self.assertEqual(ev.get("X-MEETING-ICS-LIFECYCLE"), "moved")
        self.assertEqual(unescape_text(ev.get("SUMMARY")), "Moved: Board Meeting")
        self.assertEqual(desc(ev).split("\n")[0], "The source says this meeting moved to 2027-01-20.")
        self.assertEqual(rep["cancelled"], 1)

    def test_moved_keeps_a_source_cancelled_word_in_the_title(self):
        ev = event(ics(good(status="moved", moved_to="2027-01-20", meeting_type="Cancelled: Special Meeting")))
        self.assertEqual(unescape_text(ev.get("SUMMARY")), "Moved: Board Cancelled: Special Meeting")

    def test_status_basis_line(self):
        ev = event(ics(good(status="cancelled", status_basis="source-title")))
        self.assertEqual(ev.get("X-MEETING-ICS-STATUS-BASIS"), "source-title")
        self.assertIsNone(event(ics(good())).get("X-MEETING-ICS-STATUS-BASIS"))
        # the old alias keeps its own basis value
        self.assertEqual(event(ics(good(status="scheduled_not_cancelled"))).get("X-MEETING-ICS-STATUS-BASIS"),
                         "derived-from-title-not-observed")

    def test_status_change_bumps_and_unlisted_since_does_not(self):
        led = Ledger()
        ics(good(), ledger=led)
        _, rep = build_with_report(parse_input([good(status="unlisted", unlisted_since="2026-12-01")]), OPTS, led)
        self.assertEqual(rep["bumped"], ["demo-m1@example.org"])
        _, rep = build_with_report(parse_input([good(status="unlisted", unlisted_since="2026-12-05")]), OPTS, led)
        self.assertEqual(rep["bumped"], [])
        _, rep = build_with_report(parse_input([good(status="moved", moved_to="2027-01-20")]), OPTS, led)
        self.assertEqual(len(rep["bumped"]), 1)
        _, rep = build_with_report(parse_input([good(status="moved", moved_to="2027-01-21")]), OPTS, led)
        self.assertEqual(len(rep["bumped"]), 1)    # moved_to is hashed


class Lines(Base):
    def test_notice_label_follows_status(self):
        url = "https://x.example/notice"
        self.assertIn("Notice: " + url, desc(event(ics(good(links={"notice": url})))))
        self.assertNotIn("Cancellation notice", desc(event(ics(good(links={"notice": url})))))
        self.assertIn("Cancellation notice: " + url, desc(event(ics(good(links={"notice": url}, status="cancelled")))))
        self.assertIn("Cancellation notice: " + url, desc(event(ics(good(links={"notice": url}, status="canceled")))))

    def test_note_and_time_text(self):
        d = desc(event(ics(good(note="Moved to the library", time_text="7 pm or at adjournment"))))
        self.assertEqual(d.split("\n"), ['Time as published: "7 pm or at adjournment"',
                                         'Note from the source: "Moved to the library"'])

    def test_opens_page(self):
        r = good(links={"agenda": "https://x.example/a", "packet": "https://x.example/p"},
                 link_info={"agenda": {"opens": "page"}, "packet": {"opens": "file"}})
        d = desc(event(ics(r))).split("\n")
        self.assertEqual(d, ["Agenda (web page): https://x.example/a", "Packet download: https://x.example/p"])

    def test_opens_and_size_together(self):
        r = good(links={"packet": "https://x.example/p"},
                 link_info={"packet": {"opens": "page", "size_bytes": 98655037}})
        self.assertEqual(desc(event(ics(r))), "Packet download (99 MB) (web page): https://x.example/p")

    def test_label_wording_alone_never_bumps(self):
        led = Ledger()
        base = good(links={"agenda": "https://x.example/a"})
        ics(base, ledger=led)
        _, rep = build_with_report(parse_input([dict(base, link_info={"agenda": {"opens": "page"}})]), OPTS, led)
        self.assertEqual(rep["bumped"], [])

    def test_note_time_text_notice_bump_once(self):
        led = Ledger()
        ics(good(), ledger=led)
        for change in ({"note": "x"}, {"time_text": "x"}, {"links": {"notice": "https://x.example/n"}}):
            _, rep = build_with_report(parse_input([good(**change)]), OPTS, led)
            self.assertEqual(len(rep["bumped"]), 1, change)
            _, rep = build_with_report(parse_input([good(**change)]), OPTS, led)
            self.assertEqual(rep["bumped"], [], change)
            ics(good(), ledger=led)   # back to plain (bumps, not asserted)

    def test_hostile_text_cannot_add_lines(self):
        data = ics(good(note="a\"; b, c\\d", time_text="x;y,z"))
        self.assertEqual(check_validate(data), ([], []))
        self.assertIn('Note from the source: "a"\\; b\\, c\\\\d"', unfolded(data))


def unfolded(data):
    return data.decode().replace("\r\n ", "")


class BuildOptionsTests(Base):
    def test_dtstamp_basis(self):
        led = Ledger()
        ics(good(retrieved_at=T1), ledger=led)
        later = good(retrieved_at=T2)
        default = event(ics(later, ledger=copy.deepcopy(led)))
        self.assertEqual(default.get("DTSTAMP"), "20261202T060000Z")
        kept = event(ics(later, opts=PROV, ledger=copy.deepcopy(led)))
        self.assertEqual(kept.get("DTSTAMP"), "20261201T060000Z")    # the ledger's last_modified
        self.assertEqual(kept.get("SEQUENCE"), "0")

    def test_dtstamp_follows_a_real_change(self):
        led = Ledger()
        ics(good(retrieved_at=T1), ledger=led)
        ev = event(ics(good(retrieved_at=T2, location="Room 2"), opts=PROV, ledger=led))
        self.assertEqual((ev.get("DTSTAMP"), ev.get("LAST-MODIFIED"), ev.get("SEQUENCE")),
                         ("20261202T060000Z", "20261202T060000Z", "1"))

    def test_bad_option_values(self):
        for kw in ({"dtstamp_basis": "now"}, {"end_basis_line": "yes"}):
            with self.assertRaises(ValueError):
                build(parse_input([good()]), BuildOptions(uid_domain="example.org", **kw), Ledger())
        o = BuildOptions.from_dict({"uid_domain": "example.org", "dtstamp_basis": "last_modified",
                                    "end_basis_line": True})
        self.assertEqual((o.dtstamp_basis, o.end_basis_line), ("last_modified", True))

    def test_end_basis_line_durations(self):
        cases = {None: "3 hours", 90: "1 hour 30 minutes", 45: "45 minutes", 60: "1 hour", 150: "2 hours 30 minutes",
                 1: "1 minute"}
        for minutes, want in cases.items():
            o = BuildOptions(uid_domain="example.org", end_basis_line=True,
                             end_rules=[("meeting", {"duration_minutes": minutes})] if minutes else [])
            d = desc(event(ics(good(), opts=o)))
            self.assertEqual(d, "End time not published by the source; shown as %s." % want, minutes)

    def test_end_basis_line_absent_when_observed_or_not_timed(self):
        o = BuildOptions(uid_domain="example.org", end_basis_line=True)
        self.assertEqual(desc(event(ics(good(end_time="10:00"), opts=o))), "")
        self.assertNotIn("End time", desc(event(ics(allday(), opts=o))))
        self.assertEqual(desc(event(ics(good(), opts=OPTS))), "")    # default off

    def test_end_basis_line_never_bumps(self):
        led = Ledger()
        ics(good(), ledger=led)
        _, rep = build_with_report(parse_input([good()]), PROV, led)
        self.assertEqual(rep["bumped"], [])

    def test_body_slug_end_rule(self):
        board = {"body_slug": "board", "duration_minutes": 90, "basis": "board-rule"}
        o = BuildOptions.from_dict({"uid_domain": "example.org",
                                    "end_rules": [["meeting", {"duration_minutes": 60}], board]})
        ev = event(ics(good(), opts=o))
        self.assertEqual((ev.get("DTEND"), ev.get("X-MEETING-ICS-DTEND-BASIS")), ("20270106T100000", "board-rule"))
        other = event(ics(good(body_slug="other"), opts=o))       # another body: the substring rule
        self.assertEqual(other.get("DTEND"), "20270106T093000")
        none = event(ics(good(body_slug=None, jurisdiction_slug=None), opts=o))
        self.assertEqual(none.get("DTEND"), "20270106T093000")

    def test_body_slug_rule_is_overridden_by_observed_end(self):
        o = BuildOptions.from_dict({"uid_domain": "example.org",
                                    "end_rules": [{"body_slug": "board", "duration_minutes": 90}]})
        self.assertEqual(event(ics(good(end_time="12:00"), opts=o)).get("DTEND"), "20270106T120000")

    def test_body_slug_rule_errors(self):
        with self.assertRaises(ValueError):
            BuildOptions.from_dict({"end_rules": [{"match": "a", "body_slug": "b", "duration_minutes": 5}]})
        with self.assertRaises(ValueError):
            bad = {"body_slug": "Bad Slug", "duration_minutes": 5}
            build(parse_input([good()]), BuildOptions.from_dict({"uid_domain": "example.org", "end_rules": [bad]}),
                  Ledger())
        with self.assertRaises(ValueError):
            build(parse_input([good()]), BuildOptions.from_dict(
                {"uid_domain": "example.org", "end_rules": [{"body_slug": "board"}]}), Ledger())


class Compatibility(Base):
    """A record that does not use a new feature builds exactly as it did, and keeps its UID and SEQUENCE."""

    def timed_records(self):
        return [good(), good(record_id="m2", date="2027-01-13", end_time="10:00", status="cancelled",
                             location="Room 1", links={"portal": "https://x.example/m2", "packet": "https://x.example/p"},
                             link_info={"packet": {"size_bytes": 1473145}}),
                good(record_id="m3", status="postponed", remote_access={"join_url": "https://x.example/j"})]

    def test_explicit_defaults_change_nothing(self):
        plain = ics(*self.timed_records())
        explicit = ics(*[dict(r, time_basis="timed") for r in self.timed_records()])
        self.assertEqual(plain, explicit)

    def test_hashes_match_a_pre_change_ledger(self):
        # Hashes written before this change (a ledger from 0.2.1) still match: no bump, same SEQUENCE and UIDs.
        with open(os.path.join(HERE, "fixtures", "legacy_records.json"), encoding="utf-8") as f:
            data = json.load(f)
        with open(os.path.join(HERE, "fixtures", "legacy_ledger.json"), encoding="utf-8") as f:
            old = json.load(f)
        led = Ledger(copy.deepcopy(old))
        _, rep = build_with_report(parse_input(data), BuildOptions(uid_domain="example.org"), led)
        self.assertEqual(rep["bumped"], [])
        self.assertEqual(led.entries, old)

    def test_production_options_only_change_dtstamp_and_end_lines(self):
        recs = parse_input(self.timed_records())
        led = Ledger()
        before, _ = build_with_report(recs, OPTS, led)
        later = [dict(r, retrieved_at=T2) for r in self.timed_records()]
        base, rep0 = build_with_report(parse_input(later), OPTS, copy.deepcopy(led))
        prov, rep1 = build_with_report(parse_input(later), PROV, copy.deepcopy(led))
        self.assertEqual((rep0["bumped"], rep1["bumped"]), ([], []))
        end_line = "End time not published by the source\\; shown as 3 hours."
        a, b = unfolded(base).split("\r\n"), []
        for line in unfolded(prov).split("\r\n"):
            if line.startswith("DESCRIPTION:") and end_line in line:
                line = ("DESCRIPTION:" + line[len("DESCRIPTION:"):].replace(end_line, "", 1).removeprefix("\\n"))
                if line == "DESCRIPTION:":
                    continue    # the end line was the whole description
            b.append(line)
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        self.assertEqual(len(a), len(b))
        self.assertTrue(diff)
        for x, y in diff:
            self.assertTrue(x.startswith("DTSTAMP:") and y.startswith("DTSTAMP:"), (x, y))
        # the stamp was kept from the first build
        self.assertEqual({x for x, _ in diff if x.startswith("DTSTAMP")}, {"DTSTAMP:20261202T060000Z"})
        self.assertNotEqual(before, base)

    def test_timed_sequence_survives_a_second_build_with_new_options(self):
        led = Ledger()
        ics(*self.timed_records(), ledger=led)
        _, rep = build_with_report(parse_input(self.timed_records()), PROV, led)
        self.assertEqual(rep["bumped"], [])
        self.assertTrue(all(e["sequence"] == 0 for e in led.entries.values()))

    def test_all_day_record_does_not_move_a_timed_one(self):
        led = Ledger()
        ics(good(), ledger=led)
        before = copy.deepcopy(led.entries)
        ics(good(), allday(record_id="m9"), ledger=led)
        self.assertEqual({k: v for k, v in led.entries.items() if k in before}, before)

    def test_non_timed_hash_has_no_time_keys(self):
        # moving the clock fields of a record is impossible for a non-timed record, so the hash holds none
        led = Ledger()
        ics(allday(), ledger=led)
        _, rep = build_with_report(parse_input([allday(date="2027-02-19")]), OPTS, led)
        self.assertEqual(len(rep["bumped"]), 1)
        _, rep = build_with_report(parse_input([allday(date="2027-02-19", end_date="2027-02-20")]), OPTS, led)
        self.assertEqual(len(rep["bumped"]), 1)
        _, rep = build_with_report(parse_input([allday(date="2027-02-19", end_date="2027-02-20",
                                                       time_basis="date-only")]), OPTS, led)
        self.assertEqual(len(rep["bumped"]), 1)    # all-day -> date-only is a change to what the event says

    def test_status_basis_alone_does_not_bump(self):
        led = Ledger()
        ics(good(status="cancelled"), ledger=led)
        _, rep = build_with_report(parse_input([good(status="cancelled", status_basis="source-title")]), OPTS, led)
        self.assertEqual(rep["bumped"], [])


class Declared(Base):
    META = SetMeta({}, {}, {"bodies": {}, "jurisdictions": {}},
                   bodies={"demo-town": {"board": "Board", "parks": "Parks Board"}},
                   timezones={"demo-town": "America/Denver"})

    def fs(self, *recs, meta=None, opts=OPTS):
        return build_feedset(list(recs), opts, None, {"demo-town": "Demo Town"}, meta or self.META)

    def test_empty_declared_body(self):
        fs = self.fs(good())
        by = {f.key: f for f in fs.feeds}
        empty = by["calendar/demo-town/parks.ics"]
        self.assertEqual((empty.events, empty.cancelled, empty.declared, empty.body_name), (0, 0, True, "Parks Board"))
        cal = parse_ics(empty.data)
        self.assertEqual(cal.events, [])
        self.assertTrue(any(c.name == "VTIMEZONE" for c in cal.children))
        self.assertEqual(unescape_text(cal.get("X-WR-CALDESC")), "No meetings currently listed by the source.")
        self.assertEqual(unescape_text(cal.get("X-WR-CALNAME")), "Demo Town: Parks Board")
        self.assertEqual(check_validate(empty.data, 0, allow_empty=True), ([], []))
        self.assertFalse(by["calendar/demo-town/board.ics"].declared)

    def test_check_refuses_an_empty_feed_unless_allowed(self):
        data = {f.key: f for f in self.fs(good()).feeds}["calendar/demo-town/parks.ics"].data
        errors, _ = check_validate(data)
        self.assertEqual(len(errors), 1)
        self.assertIn("--allow-empty", errors[0])

    def test_index_entry(self):
        fs = self.fs(good())
        entries = {e["key"]: e for e in fs.index["feeds"]}
        e = entries["calendar/demo-town/parks.ics"]
        self.assertEqual((e["events"], e["declared"], e["body_name"], e["kind"]), (0, True, "Parks Board", "body"))
        self.assertNotIn("declared", entries["calendar/demo-town/board.ics"])
        self.assertNotIn("declared", entries["calendar/demo-town/all.ics"])
        self.assertEqual(fs.index["totals"], {"cancelled": 0, "events": 1, "feeds": 3})

    def test_description_appends_to_the_jurisdiction_description(self):
        o = BuildOptions(uid_domain="example.org", calendar_description="Meetings of Demo Town.")
        data = {f.key: f for f in self.fs(good(), opts=o).feeds}["calendar/demo-town/parks.ics"].data
        self.assertEqual(unescape_text(parse_ics(data).get("X-WR-CALDESC")),
                         "Meetings of Demo Town. No meetings currently listed by the source.")

    def test_whole_set_with_no_records_still_refused(self):
        with self.assertRaises(RecordError):
            self.fs()

    def test_declared_jurisdiction_with_no_records_gets_empty_feeds(self):
        meta = SetMeta({}, {}, {"bodies": {}, "jurisdictions": {}}, bodies={"quiet-town": {"board": "Board"}},
                       timezones={"quiet-town": "America/Chicago"})
        fs = build_feedset([good()], OPTS, None, {"demo-town": "Demo Town", "quiet-town": "Quiet Town"},
                           SetMeta({}, {}, {"bodies": {}, "jurisdictions": {}},
                                   bodies={**self.META.bodies, **meta.bodies},
                                   timezones={**self.META.timezones, **meta.timezones}))
        keys = {f.key: f for f in fs.feeds}
        self.assertTrue(keys["calendar/quiet-town/all.ics"].declared)
        self.assertTrue(keys["calendar/quiet-town/board.ics"].declared)
        self.assertEqual(fs.index["jurisdictions"]["quiet-town"]["name"], "Quiet Town")
        self.assertIn("X-WR-TIMEZONE:America/Chicago", keys["calendar/quiet-town/all.ics"].data.decode())

    def test_declared_name_must_match_records(self):
        with self.assertRaises(ValueError) as cm:
            self.fs(good(body_name="Other Name"))
        self.assertIn("declared as 'Board'", str(cm.exception))

    def test_undeclared_bodies_still_get_feeds(self):
        fs = self.fs(good(), good(record_id="m2", body_slug="zoning", body_name="Zoning"))
        self.assertIn("calendar/demo-town/zoning.ics", {f.key for f in fs.feeds})

    def test_repeatable_bytes(self):
        a, b = self.fs(good()), self.fs(good())
        self.assertEqual([f.data for f in a.feeds], [f.data for f in b.feeds])
        self.assertEqual(a.index_bytes, b.index_bytes)

    def test_no_declared_bodies_means_an_unchanged_index(self):
        fs = build_feedset([good()], OPTS, None, {"demo-town": "Demo Town"})
        self.assertTrue(all("declared" not in e for e in fs.index["feeds"]))

    def test_set_config_parsing(self):
        cfg = {"uid_domain": "example.org", "jurisdictions": {"demo-town": {
            "name": "Demo Town", "timezone": "America/Denver", "dtstamp_basis": "last_modified",
            "bodies": {"board": {"name": "Board"}}}}}
        opts, names, meta = load_set_meta(cfg)
        self.assertEqual(meta.bodies, {"demo-town": {"board": "Board"}})
        self.assertEqual(meta.timezones, {"demo-town": "America/Denver"})
        self.assertEqual(meta.overrides["demo-town"], {"dtstamp_basis": "last_modified"})

    def test_set_config_errors(self):
        def cfg(**entry):
            return {"uid_domain": "example.org", "jurisdictions": {"demo-town": dict({"name": "Demo Town"}, **entry)}}
        for entry, text in (({"bodies": {"board": {"name": "Board"}}}, "needs timezone"),
                            ({"timezone": "America/Denver"}, "only for declared bodies"),
                            ({"timezone": "Mars/Base", "bodies": {}}, "unknown IANA timezone"),
                            ({"timezone": "America/Denver", "bodies": {"all": {"name": "x"}}}, "reserved"),
                            ({"timezone": "America/Denver", "bodies": {"Bad Slug": {"name": "x"}}}, "body slug"),
                            ({"timezone": "America/Denver", "bodies": {"b": {"name": ""}}}, "single-line"),
                            ({"timezone": "America/Denver", "bodies": {"b": {"name": "x", "x": 1}}}, "only \"name\""),
                            ({"timezone": "America/Denver", "bodies": []}, "must be an object")):
            with self.subTest(entry=entry), self.assertRaises(ValueError) as cm:
                load_set_meta(cfg(**entry))
            self.assertIn(text, str(cm.exception))


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_check_feed_allow_empty(self):
        with tempfile.TemporaryDirectory() as d:
            fs = Declared().fs(good())
            path = os.path.join(d, "parks.ics")
            with open(path, "wb") as f:
                f.write({f.key: f for f in fs.feeds}["calendar/demo-town/parks.ics"].data)
            code, out, _ = self.run_cli("check-feed", path)
            self.assertEqual(code, 1)
            self.assertIn("--allow-empty", out)
            code, out, _ = self.run_cli("check-feed", path, "--allow-empty")
            self.assertEqual(code, 0)
            self.assertIn("events=0 failures=0", out)

    def test_check_feed_flags_bad_dates(self):
        data = ics(allday()).decode()
        for old, new, text in (("DTSTART;VALUE=DATE:20270218", "DTSTART;VALUE=DATE:20270230", "real date"),
                               ("DTSTART;VALUE=DATE:20270218", "DTSTART;VALUE=DATE;TZID=America/Denver:20270218",
                                "TZID"),
                               ("DTEND;VALUE=DATE:20270219", "DTEND;VALUE=DATE:20270218", "DTEND is not after"),
                               ("DTEND;VALUE=DATE:20270219", "DTEND;TZID=America/Denver:20270219T100000",
                                "both be dates"),
                               ("DTEND;VALUE=DATE:20270219", "DTEND;VALUE=DATE:2027-02-19", "real date")):
            errors, _ = check_validate(data.replace(old, new).encode())
            self.assertTrue(any(text in e for e in errors), (new, errors))

    def test_build_set_with_declared_bodies(self):
        with tempfile.TemporaryDirectory() as d:
            records = os.path.join(d, "in.json")
            with open(records, "w", encoding="utf-8") as f:
                json.dump({"schema_version": 2, "records": [good(), allday(record_id="m2")]}, f)
            config = os.path.join(d, "set.json")
            with open(config, "w", encoding="utf-8") as f:
                json.dump({"uid_domain": "example.org", "dtstamp_basis": "last_modified", "end_basis_line": True,
                           "jurisdictions": {"demo-town": {
                               "name": "Demo Town", "timezone": "America/Denver",
                               "bodies": {"board": {"name": "Board"}, "parks": {"name": "Parks Board"}}}}}, f)
            code, out, err = self.run_cli("build-set", "--input", records, "--config", config,
                                          "--ledger", os.path.join(d, "l.json"), "--out", os.path.join(d, "out"))
            self.assertEqual((code, err), (0, ""))
            self.assertIn("feeds=3 events=2", out)
            index = json.load(open(os.path.join(d, "out", "calendar", "index.json"), encoding="utf-8"))
            self.assertIn({"parks"}, [{e["body"]} for e in index["feeds"] if e.get("declared")])
            parks = os.path.join(d, "out", "calendar", "demo-town", "parks.ics")
            self.assertEqual(self.run_cli("check-feed", parks)[0], 1)
            self.assertEqual(self.run_cli("check-feed", parks, "--allow-empty")[0], 0)
            allics = os.path.join(d, "out", "calendar", "demo-town", "all.ics")
            self.assertEqual(self.run_cli("check-feed", allics)[0], 0)
            code, out, _ = self.run_cli("validate", "--input", records, "--config", config)
            self.assertEqual((code, out), (0, "ok records=2\n"))

    def test_validate_reports_non_timed_problems(self):
        with tempfile.TemporaryDirectory() as d:
            records = os.path.join(d, "in.json")
            with open(records, "w", encoding="utf-8") as f:
                json.dump([allday(start_time="18:00")], f)
            code, _, err = self.run_cli("validate", "--input", records)
            self.assertEqual(code, 2)
            self.assertIn("[0].start_time: must be left out", err)


CSV_HEAD = ("record_id,jurisdiction_slug,body_slug,body_name,meeting_type,date,start_time,end_time,timezone,status,"
            "location,retrieved_at")


def csv_text(extra_cols, *rows):
    head = CSV_HEAD + ("," + ",".join(extra_cols) if extra_cols else "")
    return "\n".join([head] + list(rows)) + "\n"


BASE_ROW = "{rid},demo-town,board,Board,Meeting,{date},{start},{end},America/Denver,{status},,2026-12-01T06:00:00Z"


def row(rid="a1", date="2027-02-18", start="", end="", status="scheduled", extra=""):
    return BASE_ROW.format(rid=rid, date=date, start=start, end=end, status=status) + (("," + extra) if extra else "")


class CsvAndToJson(unittest.TestCase):
    def convert(self, cols, *rows):
        return ct.convert(csv_text(cols, *rows), uid_namespace="demo")

    def test_all_day_row(self):
        r = self.convert(["time_basis"], row(extra="all-day"))[0]
        self.assertEqual((r.time_basis, r.start_time), ("all-day", None))

    def test_new_columns(self):
        cols = ["time_basis", "end_date", "time_text", "status_basis", "notice_url", "note", "moved_to",
                "unlisted_since"]
        r = self.convert(cols, row(status="moved", extra="DATE-ONLY,2027-02-19,\"Feb 18-19, 8am\",Source-Title,"
                                                         "https://x.example/n,a note,2027-03-01,"))[0]
        self.assertEqual((r.time_basis, r.end_date, r.time_text, r.status_basis, r.note, r.moved_to),
                         ("date-only", "2027-02-19", "Feb 18-19, 8am", "source-title", "a note", "2027-03-01"))
        self.assertEqual(r.links, {"notice": "https://x.example/n"})

    def test_blank_start_time_needs_a_non_timed_basis(self):
        with self.assertRaises(RecordError) as cm:
            self.convert([], row())
        self.assertEqual(cm.exception.path, "row 2.start_time")
        with self.assertRaises(RecordError) as cm:
            self.convert(["time_basis"], row(extra="timed"))
        self.assertEqual(cm.exception.path, "row 2.start_time")

    def test_start_time_with_non_timed_is_reported_on_the_column(self):
        with self.assertRaises(RecordError) as cm:
            self.convert(["time_basis"], row(start="18:00", extra="all-day"))
        self.assertEqual(cm.exception.path, "row 2.start_time")
        self.assertIn("must be left out", cm.exception.message)

    def test_unlisted_without_date_names_the_column(self):
        with self.assertRaises(RecordError) as cm:
            self.convert([], row(start="18:00", status="unlisted"))
        self.assertEqual(cm.exception.path, "row 2.unlisted_since")

    def test_shipped_header_is_unchanged(self):
        self.assertEqual(len(ct.TEMPLATE_COLUMNS), 19)
        for c in ct.V2_COLUMNS:
            self.assertNotIn(c, ct.TEMPLATE_COLUMNS)

    def test_to_json_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, "in.csv"), os.path.join(d, "out.json")
            cols = ["time_basis", "end_date", "time_text", "note"]
            with open(src, "w", encoding="utf-8", newline="") as f:
                f.write(csv_text(cols, row(rid="a1", start="18:00", extra=",,,"),
                                 row(rid="a2", extra="date-only,2027-02-19,\"Feb 18-19, 8am\",hello")))
            code = main(["to-json", "--adapter", "csv_template", "--uid-namespace", "demo", "--input", src,
                         "--output", out])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["schema_version"], 2)
            first, second = data["records"]
            self.assertNotIn("time_basis", first)             # defaults left out
            self.assertEqual(second["time_basis"], "date-only")
            self.assertNotIn("start_time", second)
            again = parse_input(data)                          # the JSON passes the same validation
            self.assertEqual(records_to_data(again), data["records"])
            self.assertEqual(ics(*data["records"]), ics(*records_to_data(ct.load(src, uid_namespace="demo"))))

    def test_to_json_writes_nothing_on_error(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = os.path.join(d, "in.csv"), os.path.join(d, "out.json")
            with open(src, "w", encoding="utf-8", newline="") as f:
                f.write(csv_text([], row()))
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["to-json", "--adapter", "csv_template", "--uid-namespace", "demo",
                                       "--input", src, "--output", out]), 2)
            self.assertFalse(os.path.exists(out))

    def test_to_json_needs_an_adapter(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["to-json", "--input", "x", "--output", "y"]), 2)


@unittest.skipIf(icalendar is None, "icalendar is not installed (test-only dependency)")
class RoundTrip(unittest.TestCase):
    """The independent `icalendar` parser must read every new shape the way this package means it."""

    def parse(self, data):
        cal = icalendar.Calendar.from_ical(data)
        return {str(e["UID"]): e for e in cal.walk("VEVENT")}, cal

    def test_all_day_and_date_only(self):
        events, _ = self.parse(ics(allday(), allday(record_id="m2", time_basis="date-only", date="2027-03-01",
                                                    end_date="2027-03-03")))
        one, two = events["demo-m1@example.org"], events["demo-m2@example.org"]
        self.assertEqual((one["DTSTART"].dt, one["DTEND"].dt), (datetime.date(2027, 2, 18), datetime.date(2027, 2, 19)))
        self.assertEqual((two["DTSTART"].dt, two["DTEND"].dt), (datetime.date(2027, 3, 1), datetime.date(2027, 3, 4)))
        self.assertIs(type(one["DTSTART"].dt), datetime.date)    # a date, not a datetime
        self.assertEqual(int(two["SEQUENCE"]), 0)

    def test_multi_day_timed(self):
        events, _ = self.parse(ics(good(end_date="2027-01-07", end_time="17:00")))
        ev = events["demo-m1@example.org"]
        self.assertEqual(ev["DTSTART"].dt.replace(tzinfo=None), datetime.datetime(2027, 1, 6, 8, 30))
        self.assertEqual(ev["DTEND"].dt.replace(tzinfo=None), datetime.datetime(2027, 1, 7, 17, 0))
        self.assertEqual(str(ev["DTEND"].params["TZID"]), "America/Denver")

    def test_statuses_notes_and_notice(self):
        data = ics(good(status="unlisted", unlisted_since="2026-12-01", note="n, m; k"),
                   good(record_id="m2", status="moved", moved_to="2027-01-20", links={"notice": "https://x.example/n"}),
                   good(record_id="m3", time_text="7 pm"))
        events, _ = self.parse(data)
        u, m, t = (events["demo-m%d@example.org" % i] for i in (1, 2, 3))
        self.assertEqual((str(u["STATUS"]), str(u["SUMMARY"])), ("TENTATIVE", "Unconfirmed: Board Meeting"))
        self.assertIn("Note from the source: \"n, m; k\"", str(u["DESCRIPTION"]))
        self.assertEqual((str(m["STATUS"]), str(m["SUMMARY"])), ("CANCELLED", "Moved: Board Meeting"))
        self.assertIn("Notice: https://x.example/n", str(m["DESCRIPTION"]))
        self.assertEqual(str(t["DESCRIPTION"]), 'Time as published: "7 pm"')

    def test_empty_declared_body(self):
        fs = Declared().fs(good())
        data = {f.key: f for f in fs.feeds}["calendar/demo-town/parks.ics"].data
        cal = icalendar.Calendar.from_ical(data)
        self.assertEqual(list(cal.walk("VEVENT")), [])
        self.assertEqual(len(list(cal.walk("VTIMEZONE"))), 1)
        self.assertEqual(str(cal["X-WR-CALDESC"]), "No meetings currently listed by the source.")


if __name__ == "__main__":
    unittest.main()
