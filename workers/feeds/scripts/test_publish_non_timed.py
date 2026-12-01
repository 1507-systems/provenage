"""The publisher with non-timed events and a declared body that has no meetings (synthetic data only).

build_and_publish.py needs no code change for these: it runs the builder, checks the index, hashes and ledger, and
uploads whatever feeds the index lists. These tests pin that, so a later change to the publisher cannot quietly
break it."""
import json
import re

import test_build_and_publish as tbp

CONFIG = {"uid_domain": "example.org", "dtstamp_basis": "last_modified", "end_basis_line": True,
          "jurisdictions": {"demo-town": {
              "name": "Demo Town", "timezone": "America/Denver",
              "bodies": {"city-council": {"name": "City Council"},
                         "planning-commission": {"name": "Planning Commission"},
                         "parks-board": {"name": "Parks Board"}}}}}


def records():
    return tbp.fixture() + [
        tbp.base("CC3", "City Council", "city-council", "2026-03-20", None, "Budget Retreat",
                 time_basis="date-only", end_date="2026-03-21", time_text="March 20-21, all day"),
        tbp.base("CC4", "City Council", "city-council", "2026-03-27", None, "Open House", time_basis="all-day"),
    ]


class PublishNonTimed(tbp.Base):
    def setUp(self):
        super().setUp()
        with open(self.config, "w") as f:
            json.dump(CONFIG, f)

    def args(self, records=None, **kw):
        recs = records if records is not None else globals()["records"]()
        return super().args([{k: v for k, v in r.items() if v is not None} for r in recs], **kw)

    def test_publishes_all_day_events_and_the_empty_feed(self):
        code, out, err = self.go()
        self.assertEqual(code, 0, out + err)
        idx = self.index()
        self.assertEqual(idx["totals"]["events"], 5)
        parks = [f for f in idx["feeds"] if f["body"] == "parks-board"][0]
        self.assertEqual((parks["events"], parks["declared"]), (0, True))
        self.assertIn("calendar/demo-town/parks-board.ics", self.store.data)
        self.assertNotIn(b"BEGIN:VEVENT", self.store.data["calendar/demo-town/parks-board.ics"])
        self.assertIn(b"DTSTART;VALUE=DATE:20260327\r\nDTEND;VALUE=DATE:20260328",
                      self.store.data["calendar/demo-town/city-council.ics"])

    def test_rerun_is_a_no_op(self):
        self.assertEqual(self.go()[0], 0)
        code, out, err = self.go()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.store.puts, [])

    def test_adding_all_day_events_leaves_timed_sequence_alone(self):
        self.assertEqual(self.go(self.args(tbp.fixture()))[0], 0)
        before = self.store.data["calendar/demo-town/city-council.ics"].decode()
        self.assertEqual(self.go()[0], 0)
        after = self.store.data["calendar/demo-town/city-council.ics"].decode()
        seq = lambda text, uid: re.search(r"UID:%s@example.org.*?SEQUENCE:(\d+)" % uid, text, re.S).group(1)  # noqa: E731
        for uid in ("demo-CC1", "demo-CC2"):
            self.assertEqual((seq(before, uid), seq(after, uid)), ("0", "0"), uid)
