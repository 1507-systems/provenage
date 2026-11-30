"""Document size labels: "Packet download (99 MB): <url>". All data is synthetic."""
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from meeting_ics import BuildOptions, Ledger, RecordError, build, build_with_report, cli, parse_input
from meeting_ics.adapters import csv_template as ct
from meeting_ics.check import parse_ics, unescape_text
from meeting_ics.check import validate as check_validate
from meeting_ics.sizes import format_size, label_suffix

from tests.helpers import rec

PKT = "https://demo.example/p/1.pdf"
OPTS = BuildOptions(uid_domain="example.org")
STAMP = "2026-11-24T12:00:00Z"


def desc(data, uid="t-1@example.org"):
    """The DESCRIPTION as a client shows it (TEXT escapes undone: the comma in "(PDF, 120 KB)" is written "\\,")."""
    return unescape_text(parse_ics(data).event(uid).get("DESCRIPTION"))


def record(info=None, **kw):
    links = {"portal": "https://demo.example/m/1", "agenda": "https://demo.example/a/1", "packet": PKT}
    links.update(kw.pop("links", {}))
    return rec(links=links, link_info=info or {}, **kw)


def raw(**kw):
    d = {"uid_namespace": "demo", "record_id": "m1", "body_name": "Council", "meeting_type": "Regular",
         "date": "2026-12-01", "start_time": "18:00", "timezone": "America/Denver", "status": "scheduled",
         "retrieved_at": STAMP, "links": {"packet": PKT, "agenda": "https://demo.example/a/1"}}
    d.update(kw)
    return [d]


class Format(unittest.TestCase):
    def test_tiers(self):
        cases = {0: "0 KB", 1: "1 KB", 499: "1 KB", 1500: "2 KB", 999499: "999 KB", 999500: "1.0 MB",
                 1000000: "1.0 MB", 1473145: "1.5 MB", 9949999: "9.9 MB", 9950000: "10 MB", 10000000: "10 MB",
                 98655037: "99 MB", 999499999: "999 MB", 999500000: "1.0 GB", 1234567890: "1.2 GB",
                 10 ** 12: "1000.0 GB"}
        for n, want in cases.items():
            self.assertEqual(format_size(n), want, n)

    def test_suffix(self):
        self.assertEqual(label_suffix({"size_bytes": 98655037, "media_type": "application/pdf"}), " (PDF, 99 MB)")
        self.assertEqual(label_suffix({"size_bytes": 98655037, "media_type": "application/pdf"}, "packet"), " (99 MB)")
        self.assertEqual(label_suffix({"size_bytes": 1473145}), " (1.5 MB)")
        self.assertEqual(label_suffix({"size_bytes": 1473145, "media_type": "application/zip"}), " (1.5 MB)")
        self.assertEqual(label_suffix({"media_type": "application/pdf"}), "")
        self.assertEqual(label_suffix({}), "")
        self.assertEqual(label_suffix(None), "")


class Render(unittest.TestCase):
    def test_packet_pdf(self):
        d = build([record({"packet": {"size_bytes": 98655037, "media_type": "application/pdf"}})], OPTS, Ledger())
        self.assertEqual(desc(d).split("\n"), ["Meeting page: https://demo.example/m/1",
                                               "Agenda: https://demo.example/a/1",
                                               "Packet download (99 MB): " + PKT])

    def test_unknown_type_and_no_type(self):
        for mt in (None, "application/zip"):
            info = {"size_bytes": 1473145}
            if mt:
                info["media_type"] = mt
            self.assertIn("Packet download (1.5 MB): " + PKT, desc(build([record({"packet": info})], OPTS, Ledger())))

    def test_only_packets_by_default(self):
        info = {"packet": {"size_bytes": 5000000}, "agenda": {"size_bytes": 5000000}}
        d = desc(build([record(info)], OPTS, Ledger()))
        self.assertIn("Packet download (5.0 MB): ", d)
        self.assertIn("Agenda: https://demo.example/a/1", d)

    def test_option_selects_kinds(self):
        info = {"packet": {"size_bytes": 5000000}, "agenda": {"size_bytes": 120000, "media_type": "application/pdf"}}
        o = BuildOptions.from_dict({"uid_domain": "example.org", "size_label_kinds": ["agenda", "packet"]})
        d = desc(build([record(info)], o, Ledger()))
        self.assertIn("Agenda (PDF, 120 KB): ", d)
        self.assertIn("Packet download (5.0 MB): ", d)
        o = BuildOptions.from_dict({"uid_domain": "example.org", "size_label_kinds": []})
        self.assertNotIn("(", desc(build([record(info)], o, Ledger())))

    def test_option_validation(self):
        for bad in ("packet", ["nope"], ["packet", "packet"], [1], None):
            with self.assertRaises(ValueError, msg=bad):
                BuildOptions.from_dict({"uid_domain": "example.org", "size_label_kinds": bad}).validate()

    def test_size_without_link_is_not_rendered_and_rejected(self):
        with self.assertRaises(RecordError) as cm:
            build([record({"minutes": {"size_bytes": 10}})], OPTS, Ledger())
        self.assertEqual(cm.exception.path, "[0].links.minutes")

    def test_no_size_is_byte_identical(self):
        plain = build([record()], OPTS, Ledger())
        self.assertEqual(plain, build([rec(links={"portal": "https://demo.example/m/1",
                                                  "agenda": "https://demo.example/a/1", "packet": PKT})],
                                      OPTS, Ledger()))
        # a type with no size, or a size on a kind that is not labelled, changes nothing
        for info in ({"packet": {"media_type": "application/pdf"}}, {"agenda": {"size_bytes": 5}}):
            self.assertEqual(build([record(info)], OPTS, Ledger()), plain)
        self.assertEqual(Ledger().entries, {})

    def test_ics_check_passes(self):
        d = build([record({"packet": {"size_bytes": 98655037, "media_type": "application/pdf"}})], OPTS, Ledger())
        self.assertEqual(check_validate(d, expect_events=1), ([], []))


class Sequence(unittest.TestCase):
    """A change to the label text shown in DESCRIPTION bumps SEQUENCE; data that is not shown never does."""

    def run_build(self, ledger, info, opts=OPTS):
        return build_with_report([record(info)], opts, ledger)[1]["bumped"]

    def test_hash_and_sequence(self):
        uid = "t-1@example.org"
        led = Ledger()
        self.assertEqual(self.run_build(led, {}), [])
        before = dict(led.entries[uid])
        # adding a shown size is a change to the event text
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 98655037}}), [uid])
        self.assertEqual(led.entries[uid]["sequence"], before["sequence"] + 1)
        # same again: stable
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 98655037}}), [])
        # another byte count that renders the same label does not bump
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 98655100}}), [])
        # a different rendered size bumps
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 12000000}}), [uid])
        # the type is not shown for a packet, so it never bumps
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 12000000, "media_type": "application/pdf"}}),
                         [])
        # data for a kind that is not labelled never bumps
        self.assertEqual(self.run_build(led, {"packet": {"size_bytes": 12000000, "media_type": "application/pdf"},
                                              "agenda": {"size_bytes": 7}}), [])
        # but it does for a kind that shows it
        o = BuildOptions.from_dict({"uid_domain": "example.org", "size_label_kinds": ["packet", "agenda"]})
        self.assertEqual(self.run_build(led, {"agenda": {"size_bytes": 7}}, o), [uid])
        self.assertEqual(self.run_build(led, {"agenda": {"size_bytes": 7, "media_type": "application/pdf"}}, o), [uid])

    def test_no_size_hashes_as_before(self):
        a, b = Ledger(), Ledger()
        build_with_report([record()], OPTS, a)
        build_with_report([rec(links={"portal": "https://demo.example/m/1", "agenda": "https://demo.example/a/1",
                                      "packet": PKT})], OPTS, b)
        self.assertEqual(a.entries, b.entries)
        # ledgers written before this feature stay valid: no bump when nothing carries a size
        self.assertEqual(self.run_build(a, {}), [])


class Feedset(unittest.TestCase):
    def test_build_set_config_carries_the_option(self):
        from meeting_ics.feedset import build_feedset, load_set_meta
        recs = parse_input(raw(jurisdiction_slug="demo-town", body_slug="council",
                                             link_info={"packet": {"size_bytes": 98655037,
                                                                   "media_type": "application/pdf"},
                                                        "agenda": {"size_bytes": 120000}}))
        for kinds, want_agenda in ((None, False), (["packet", "agenda"], True)):
            cfg = {"uid_domain": "example.org", "jurisdictions": {"demo-town": {"name": "Demo Town"}}}
            if kinds is not None:
                cfg["size_label_kinds"] = kinds
            opts, names, meta = load_set_meta(cfg)
            fs = build_feedset(recs, opts, Ledger(), names, meta)
            text = unescape_text(fs.feeds[0].data.decode("utf-8").replace("\r\n ", ""))
            self.assertIn("Packet download (99 MB): " + PKT, text)
            self.assertEqual("Agenda (120 KB): " in text, want_agenda)

    def test_not_a_per_jurisdiction_override(self):
        from meeting_ics.feedset import load_set_meta
        with self.assertRaises(ValueError):
            load_set_meta({"uid_domain": "example.org",
                           "jurisdictions": {"demo-town": {"name": "D", "size_label_kinds": ["agenda"]}}})


class Validate(unittest.TestCase):
    def err(self, info, path, msg):
        with self.assertRaises(RecordError) as cm:
            parse_input(raw(link_info=info))
        e = cm.exception.errors[0]
        self.assertEqual(e.path, path)
        self.assertIn(msg, e.message)

    def test_accepts_and_normalises(self):
        r = parse_input(raw(link_info={"packet": {"size_bytes": 0, "media_type": " Application/PDF "},
                                       "agenda": {"size_bytes": None, "media_type": None}, "minutes": None}))[0]
        self.assertEqual(r.link_info, {"packet": {"size_bytes": 0, "media_type": "application/pdf"}})
        self.assertEqual(parse_input(raw())[0].link_info, {})
        self.assertEqual(parse_input(raw(link_info=None))[0].link_info, {})

    def test_every_kind_accepted(self):
        links = {k: "https://demo.example/" + k for k in ("portal", "agenda", "packet", "minutes", "video")}
        info = {k: {"size_bytes": 1} for k in links}
        self.assertEqual(set(parse_input(raw(links=links, link_info=info))[0].link_info), set(links))

    def test_errors(self):
        self.err({"packet": {"size_bytes": -1}}, "[0].link_info.packet.size_bytes", "between 0 and")
        self.err({"packet": {"size_bytes": 10 ** 12 + 1}}, "[0].link_info.packet.size_bytes", "between 0 and")
        self.err({"packet": {"size_bytes": 1.5}}, "[0].link_info.packet.size_bytes", "digits only")
        self.err({"packet": {"size_bytes": "99"}}, "[0].link_info.packet.size_bytes", "digits only")
        self.err({"packet": {"size_bytes": True}}, "[0].link_info.packet.size_bytes", "digits only")
        self.err({"packet": {"media_type": "pdf"}}, "[0].link_info.packet.media_type", "media type")
        self.err({"packet": {"media_type": 5}}, "[0].link_info.packet.media_type", "string")
        self.err({"packet": {"media_type": "a/b" + "c" * 130}}, "[0].link_info.packet.media_type", "media type")
        self.err({"packet": {"bytes": 5}}, "[0].link_info.packet.bytes", "unknown key")
        self.err({"transcript": {"size_bytes": 5}}, "[0].link_info.transcript", "unknown link")
        self.err({"packet": 5}, "[0].link_info.packet", "object or null")
        self.err("x", "[0].link_info", "object or null")
        self.err({"minutes": {"size_bytes": 5}}, "[0].links.minutes", "must be set: link_info.minutes")

    def test_json_cli_exit_code(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        p = os.path.join(tmp, "r.json")
        with open(p, "w") as f:
            json.dump(raw(link_info={"packet": {"size_bytes": -5}}), f)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["validate", "--input", p])
        self.assertEqual(rc, 2)
        self.assertIn("link_info.packet.size_bytes", err.getvalue())


HEAD = ",".join(ct.TEMPLATE_COLUMNS) + ",packet_size_bytes,packet_media_type"


def csv_row(size="", mtype="", packet=PKT):
    cells = ["m1", "demo-town", "council", "Council", "Regular", "2026-12-01", "18:00", "", "America/Denver",
             "scheduled", "", "", "", "https://demo.example/m/1", "", packet, "", "", STAMP, size, mtype]
    return ",".join(cells)


def convert(*rows, head=HEAD):
    return ct.convert("\n".join((head,) + rows) + "\n", uid_namespace="demo")


class Csv(unittest.TestCase):
    def test_columns(self):
        self.assertEqual(len(ct.INFO_COLUMNS), 10)
        self.assertIn("packet_size_bytes", ct.INFO_COLUMNS)
        self.assertIn("video_media_type", ct.INFO_COLUMNS)
        self.assertNotIn("packet_size_bytes", ct.TEMPLATE_COLUMNS)   # the shipped header row is unchanged

    def test_read_and_render(self):
        r = convert(csv_row("98655037", "application/pdf"))[0]
        self.assertEqual(r.link_info, {"packet": {"size_bytes": 98655037, "media_type": "application/pdf"}})
        self.assertIn("Packet download (99 MB): " + PKT, desc(build([r], BuildOptions(uid_domain="example.org"),
                                                                Ledger()), "demo-m1@example.org"))

    def test_blank_cells_and_missing_columns(self):
        self.assertEqual(convert(csv_row())[0].link_info, {})
        self.assertEqual(convert(csv_row(), head=",".join(ct.TEMPLATE_COLUMNS))[0].link_info, {})

    def test_type_only(self):
        self.assertEqual(convert(csv_row("", "application/pdf"))[0].link_info,
                         {"packet": {"media_type": "application/pdf"}})

    def test_errors_name_the_column(self):
        for size in ("99 MB", "12.5", "-1", "1e6", "99,000"):
            with self.assertRaises(RecordError, msg=size) as cm:
                convert(csv_row(size if "," not in size else '"%s"' % size))
            self.assertEqual(cm.exception.path, "row 2.packet_size_bytes", size)
        with self.assertRaises(RecordError) as cm:
            convert(csv_row("5", "pdf"))
        self.assertEqual(cm.exception.path, "row 2.packet_media_type")
        with self.assertRaises(RecordError) as cm:
            convert(csv_row("5", "", packet=""))
        self.assertEqual(cm.exception.path, "row 2.packet_url")
        self.assertIn("packet_url", cm.exception.message)

    def test_unknown_column_still_rejected(self):
        with self.assertRaises(RecordError) as cm:
            convert(csv_row(), head=HEAD + ",packet_size")
        self.assertEqual(cm.exception.path, "<header>")


if __name__ == "__main__":
    unittest.main()
