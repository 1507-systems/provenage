"""Tests for build_and_publish.py.

P*: in-process runs against a dict-backed MemoryStore (the real builder runs as a subprocess).
W*: class WranglerLocal runs against wrangler's local R2 simulator. It is skipped unless PROVENAGE_WRANGLER_LOCAL=1
and the wrangler binary exists. No test here touches a remote bucket or any credential.

Works under pytest and under `python3 -m unittest discover -s workers/feeds/scripts`.
"""
import argparse
import contextlib
import fcntl
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "packages", "meeting-ics"))

import build_and_publish as bp  # noqa: E402
from meeting_ics.ledger import Ledger  # noqa: E402

LEDGER, PREV, INDEX = bp.LEDGER_KEY, bp.LEDGER_PREV_KEY, bp.INDEX_KEY
F_ALL = "calendar/demo-town/all.ics"
F_CC = "calendar/demo-town/city-council.ics"
F_PC = "calendar/demo-town/planning-commission.ics"
CONFIG = {"uid_domain": "example.org", "jurisdictions": {"demo-town": {"name": "Demo Town"}}}


def base(rid, body, slug, date, start, mtype, status="scheduled", j="demo-town", **kw):
    d = {"uid_namespace": "demo", "record_id": rid, "body_name": body, "meeting_type": mtype, "date": date,
         "start_time": start, "timezone": "America/Denver", "status": status, "retrieved_at": "2026-03-01T06:00:00Z",
         "jurisdiction_slug": j, "body_slug": slug}
    d.update(kw)
    return d


def fixture():
    return [
        base("CC1", "City Council", "city-council", "2026-03-02", "18:00", "City Council Regular Meeting"),
        base("CC2", "City Council", "city-council", "2026-03-16", "18:00", "City Council Study Session"),
        base("PC1", "Planning Commission", "planning-commission", "2026-03-09", "19:00", "Regular Meeting",
             status="cancelled"),
    ]


class MemoryStore:
    """Dict-backed store with fault hooks. `puts` records the order of writes."""

    def __init__(self):
        self.data = {}
        self.puts = []
        self.fail_keys = set()
        self.corrupt_keys = set()
        self.get_hooks = {}  # key -> callable(store, n) called before the n-th get of that key (1-based)
        self.get_fail = set()
        self.gets = {}

    def get(self, key):
        n = self.gets[key] = self.gets.get(key, 0) + 1
        if key in self.get_fail:
            raise bp.StorageError("injected get failure for %s" % key)
        if key in self.get_hooks:
            self.get_hooks[key](self, n)
        if key not in self.data:
            raise bp.NotFound(key)
        return self.data[key]

    def put(self, key, data, content_type):
        if key in self.fail_keys:
            raise bp.StorageError("injected put failure for %s" % key)
        self.puts.append(key)
        self.data[key] = data + b"#corrupt" if key in self.corrupt_keys else data


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="bp-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.config = os.path.join(self.tmp, "config.json")
        with open(self.config, "w") as f:
            json.dump(CONFIG, f)
        self.store = MemoryStore()
        self.n = 0

    def write_input(self, records):
        path = os.path.join(self.tmp, "records.json")
        with open(path, "w") as f:
            json.dump(records, f)
        return path

    def args(self, records=None, **kw):
        d = dict(input=self.write_input(records if records is not None else fixture()), config=self.config,
                 bucket="test-bucket", target="local", persist_to=None, dry_run=False, force=False,
                 init_ledger=False, work_dir=os.path.join(self.tmp, "work"),
                 lock_file=os.path.join(self.tmp, "lock"), public_base=None, adapter=None, uid_namespace=None,
                 retrieved_at=None)
        d.update(kw)
        return argparse.Namespace(**d)

    def go(self, args=None, store=None):
        """Run and return (exit code, stdout, stderr). Clears the put log first."""
        store = store or self.store
        if hasattr(store, "puts"):
            store.puts.clear()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bp.run(args or self.args(), store, out)
        return code, out.getvalue(), err.getvalue()

    def index(self):
        return json.loads(self.store.data[INDEX])


class Publish(Base):
    def test_p1_first_publish_order(self):
        code, out, _ = self.go()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store.puts, [LEDGER, F_ALL, F_CC, F_PC, INDEX])
        self.assertEqual(self.index()["schema"], bp.INDEX_SCHEMA)
        for ent in self.index()["feeds"]:
            self.assertEqual(bp.sha(self.store.data[ent["key"]]), ent["sha256"])
        self.assertIn("plan: PUT calendar/index.json (new) sha256=", out)

    def test_p2_rerun_is_a_no_op(self):
        self.go()
        code, out, _ = self.go()
        self.assertEqual(code, 0)
        self.assertEqual(self.store.puts, [])
        self.assertIn("no changes", out)

    def test_p3_change_puts_backup_then_ledger_then_changed_feeds(self):
        self.go()
        first_ledger = self.store.data[LEDGER]
        recs = fixture()
        recs[0]["start_time"] = "18:30"
        recs[0]["retrieved_at"] = "2026-03-02T06:00:00Z"
        code, out, _ = self.go(self.args(recs))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.store.puts, [PREV, LEDGER, F_ALL, F_CC, INDEX])
        self.assertEqual(self.store.data[PREV], first_ledger)
        self.assertIn("plan: SKIP %s (unchanged)" % F_PC, out)
        self.assertIn(b"SEQUENCE:1", self.store.data[F_CC])

    def test_p4_dry_run_writes_nothing(self):
        self.go()
        recs = fixture()
        recs[0]["start_time"] = "18:30"
        recs[0]["retrieved_at"] = "2026-03-02T06:00:00Z"
        before = dict(self.store.data)
        code, out, _ = self.go(self.args(recs, dry_run=True))
        self.assertEqual(code, 0)
        self.assertEqual(self.store.puts, [])
        self.assertEqual(self.store.data, before)
        self.assertIn("plan: PUT %s (changed)" % F_CC, out)
        self.assertIn("dry-run: nothing written", out)

    def test_dry_run_on_empty_store_writes_nothing(self):
        code, out, _ = self.go(self.args(dry_run=True))
        self.assertEqual(code, 0)
        self.assertEqual(self.store.data, {})
        self.assertIn("dry-run: nothing written", out)

    def test_public_base_prints_urls(self):
        code, out, _ = self.go(self.args(public_base="https://api.example.org/provenage"))
        self.assertEqual(code, 0)
        self.assertIn("Public URL: https://api.example.org/provenage/%s" % F_ALL, out)
        self.assertNotIn("Public URL: https://api.example.org/provenage/state", out)

    def test_orphan_is_reported_and_left(self):
        # A vanished feed is only publishable without --force in a dev jurisdiction (M2/C2 guard).
        with open(self.config, "w") as f:
            json.dump({"uid_domain": "example.org", "jurisdictions": {"demo-town": {"name": "Demo Town",
                                                                                  "status": "dev"}}}, f)
        self.go()
        recs = [r for r in fixture() if r["body_slug"] != "planning-commission"]
        code, out, _ = self.go(self.args(recs))
        self.assertEqual(code, 0, out)  # 2 of 3 events: exactly above the 50 percent line
        self.assertIn("plan: ORPHAN %s (in previous index, not in new; left in place)" % F_PC, out)
        self.assertIn(F_PC, self.store.data)

    def test_ledger_never_under_calendar_prefix(self):
        self.go()
        self.assertTrue(all(k.startswith(("calendar/", "state/")) for k in self.store.data))
        self.assertEqual([k for k in self.store.data if k.startswith("state/")], [LEDGER])


class ShrinkGuard(Base):
    def seeded(self, n_cc, n_pc=0, j="demo-town"):
        recs = [base("C%d" % i, "City Council", "city-council", "2026-04-%02d" % (i + 1), "18:00", "Meeting", j=j)
                for i in range(n_cc)]
        recs += [base("P%d" % i, "Planning", "planning", "2026-05-%02d" % (i + 1), "18:00", "Meeting", j=j)
                 for i in range(n_pc)]
        return recs

    def test_p5_halving_rule(self):
        self.assertEqual(self.go(self.args(self.seeded(10)))[0], 0)
        before = dict(self.store.data)
        code, _, err = self.go(self.args(self.seeded(4)))
        self.assertEqual(code, 4)
        self.assertIn("refused: total events dropped from 10 to 4 (more than 50%)", err)
        self.assertEqual(self.store.puts, [])
        self.assertEqual(self.store.data, before)
        self.assertEqual(self.go(self.args(self.seeded(5)))[0], 0)  # exactly 50% passes

    def test_p5_force(self):
        self.go(self.args(self.seeded(10)))
        code, out, _ = self.go(self.args(self.seeded(4), force=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): total events dropped from 10 to 4 (more than 50%)", out)

    def test_zero_events_refused_even_when_first_publish(self):
        # The builder rejects an empty input, so stub its output to reach the guard.
        real = bp.run_builder

        def zero(cmd, env):
            p = real(cmd, env)
            out_dir = cmd[cmd.index("--out") + 1]
            idx_path = os.path.join(out_dir, INDEX)
            idx = json.load(open(idx_path))
            for f in idx["feeds"]:
                f["events"] = 0
            idx["totals"]["events"] = 0
            data = bp.json.dumps(idx, sort_keys=True, indent=1).encode() + b"\n"
            open(idx_path, "wb").write(data)
            return p

        with mock.patch.object(bp, "run_builder", zero):
            code, _, err = self.go()
        self.assertEqual(code, 4)
        self.assertIn("refused: new feed set has 0 events", err)
        self.assertEqual(self.store.puts, [])

    def test_p6_jurisdiction_shrink_and_disappearance(self):
        both = self.seeded(10) + self.seeded(10, j="other-city")
        for r in both[10:]:
            r["record_id"] = "O" + r["record_id"]
        self.assertEqual(self.go(self.args(both))[0], 0)
        shrunk = both[:10] + both[10:13]
        code, _, err = self.go(self.args(shrunk))
        self.assertEqual(code, 4)
        self.assertIn("refused: jurisdiction other-city events dropped from 10 to 3 (more than 50%)", err)
        gone = both[:10] + both[10:]  # keep totals high, drop one jurisdiction's feed entirely instead
        gone = [r for r in gone if r["jurisdiction_slug"] == "demo-town"] + \
               [dict(r, record_id="X" + r["record_id"]) for r in both[:10]]
        code, _, err = self.go(self.args(gone))
        self.assertEqual(code, 4)
        self.assertIn("jurisdiction other-city disappeared (10 events)", err)

    def test_p13_unreadable_previous_index(self):
        self.store.data[INDEX] = b'{"feeds":[]}'
        self.store.data[LEDGER] = b"{}\n"
        code, _, err = self.go()
        self.assertEqual(code, 4)
        self.assertIn("cannot compare", err)
        self.assertEqual(self.go(self.args(force=True))[0], 0)

    def test_p13_garbage_previous_index(self):
        self.store.data[INDEX] = b"\xff not json"
        self.store.data[LEDGER] = b"{}\n"
        self.assertEqual(self.go()[0], 4)


class AliasGuards(Base):
    """M2/C2: aliases are append-only; a non-dev feed may not vanish without an alias; dev feeds are exempt."""

    def cfg(self, jurisdictions=None, aliases=None):
        c = {"uid_domain": "example.org",
             "jurisdictions": jurisdictions or {"demo-town": {"name": "Demo Town"}}}
        if aliases is not None:
            c["aliases"] = aliases
        with open(self.config, "w") as f:
            json.dump(c, f)

    def recs(self, bodies, j="demo-town"):
        return [base("%s-%s" % (j, b), b.title(), b, "2026-04-01", "18:00", "Meeting", j=j) for b in bodies]

    def seed_live(self):
        self.cfg()
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 0)

    def test_vanished_body_without_alias_refused_then_forced(self):
        self.seed_live()
        before = dict(self.store.data)
        self.cfg()
        code, _, err = self.go(self.args(self.recs(["alpha", "beta"])))
        self.assertEqual(code, 4)
        self.assertIn("refused: feed calendar/demo-town/gamma.ics disappeared without an alias", err)
        self.assertEqual(self.store.puts, [])
        self.assertEqual(self.store.data, before)
        code, out, _ = self.go(self.args(self.recs(["alpha", "beta"]), force=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): feed calendar/demo-town/gamma.ics disappeared without an alias", out)

    def test_vanished_body_covered_by_alias_passes(self):
        self.seed_live()
        self.cfg(aliases={"bodies": {"demo-town/gamma": "demo-town/beta"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta"])))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.index()["aliases"]["bodies"], {"demo-town/gamma": "demo-town/beta"})

    def test_retired_alias_null_covers_a_vanished_body(self):
        self.seed_live()
        self.cfg(aliases={"bodies": {"demo-town/gamma": None}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta"])))[0], 0)

    def test_dev_body_vanishing_passes(self):
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta"])))[0], 0)
        code, out, err = self.go(self.args(self.recs(["alpha"])))
        self.assertEqual(code, 0, err)
        self.assertNotIn("disappeared", out + err)

    def test_new_index_cannot_grant_itself_the_dev_exemption(self):
        self.seed_live()
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta"])))
        self.assertEqual(code, 4)
        self.assertIn("gamma.ics disappeared without an alias", err)

    def test_live_to_dev_flip_refused_then_forced(self):
        # Without this guard, flip (publish 1) then drop bodies (publish 2) both pass with no --force.
        self.seed_live()
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta", "gamma"])))
        self.assertEqual(code, 4)
        self.assertIn("refused: jurisdiction demo-town status changed from live to dev (permanence)", err)
        code, out, _ = self.go(self.args(self.recs(["alpha", "beta", "gamma"]), force=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): jurisdiction demo-town status changed from live to dev (permanence)", out)

    def test_new_dev_jurisdiction_and_dev_rerun_not_a_flip(self):
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha"])))[0], 0)
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}, "other": {"name": "Other", "status": "dev"}})
        recs = self.recs(["alpha"]) + self.recs(["x"], j="other")
        self.assertEqual(self.go(self.args(recs))[0], 0)

    def _into_dev(self, aliases, new_dev_existing=False):
        """Reviewer scenario: live demo-town with alpha/beta/gamma, then alias it into a dev one."""
        self.seed_live()
        jur = {"sandbox": {"name": "Sandbox", "status": "dev"}}
        if new_dev_existing:  # sandbox already exists as dev next to the live demo-town
            self.cfg({"demo-town": {"name": "Demo Town"}, **jur})
            recs = self.recs(["alpha", "beta", "gamma"]) + self.recs(["alpha", "beta", "gamma"], j="sandbox")
            self.assertEqual(self.go(self.args(recs))[0], 0)
        self.cfg({**jur, **({"demo-town": {"name": "Demo Town"}} if new_dev_existing else {})}, aliases=aliases)
        return self.recs(["alpha", "beta", "gamma"], j="sandbox")

    def _refused_then_forced(self, recs, text):
        code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 4)
        self.assertIn("refused: " + text, err)
        self.assertEqual(self.store.puts, [])
        code, out, _ = self.go(self.args(recs, force=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): " + text, out)

    def test_jurisdiction_alias_into_new_dev_jurisdiction_refused_then_forced(self):
        recs = self._into_dev({"jurisdictions": {"demo-town": "sandbox"}})
        for b in ("alpha", "beta", "gamma"):
            code, _, err = self.go(self.args(recs))
            self.assertEqual(code, 4)
            self.assertIn("feed calendar/demo-town/%s.ics aliased into dev jurisdiction sandbox (permanence)" % b, err)
        self._refused_then_forced(recs, "feed calendar/demo-town/alpha.ics aliased into dev jurisdiction sandbox "
                                        "(permanence)")

    def test_body_alias_into_existing_dev_jurisdiction_refused_then_forced(self):
        # demo-town stays live and keeps alpha and beta; only gamma moves, by a body alias, into the dev sandbox
        self.seed_live()
        self.cfg({"demo-town": {"name": "Demo Town"}, "sandbox": {"name": "Sandbox", "status": "dev"}})
        recs = self.recs(["alpha", "beta"]) + self.recs(["gamma"], j="sandbox")
        self.assertEqual(self.go(self.args(recs))[0], 4)  # not yet aliased: plain refusal
        self.cfg({"demo-town": {"name": "Demo Town"}, "sandbox": {"name": "Sandbox", "status": "dev"}},
                 aliases={"bodies": {"demo-town/gamma": "sandbox/gamma"}})
        self._refused_then_forced(recs, "feed calendar/demo-town/gamma.ics aliased into dev jurisdiction sandbox "
                                        "(permanence)")

    def test_alias_into_existing_dev_jurisdiction_via_jurisdiction_alias_refused(self):
        recs = self._into_dev({"jurisdictions": {"demo-town": "sandbox"}}, new_dev_existing=True)
        # demo-town is gone from the set here, replaced by the alias into the existing dev sandbox
        self.cfg({"sandbox": {"name": "Sandbox", "status": "dev"}}, aliases={"jurisdictions": {"demo-town": "sandbox"}})
        self.assertEqual(self.go(self.args(recs))[0], 4)

    def test_alias_into_live_jurisdiction_still_covers(self):
        self.seed_live()
        self.cfg({"sandbox": {"name": "Sandbox"}}, aliases={"jurisdictions": {"demo-town": "sandbox"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta", "gamma"], j="sandbox")))
        self.assertEqual(code, 0, err)

    def test_moving_feed_under_a_jurisdiction_alias_target_refused(self):
        # old-town -> new-town is in force; renaming new-town/beta would silently break old-town.beta addresses
        self.cfg({"old-town": {"name": "Old Town"}, "new-town": {"name": "New Town"}})
        recs = self.recs(["alpha"], j="old-town") + self.recs(["beta", "delta"], j="new-town")
        self.assertEqual(self.go(self.args(recs))[0], 0)
        self.cfg({"new-town": {"name": "New Town"}}, aliases={"jurisdictions": {"old-town": "new-town"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "delta"], j="new-town")))[0], 0)
        self.cfg({"new-town": {"name": "New Town"}},
                 aliases={"jurisdictions": {"old-town": "new-town"}, "bodies": {"new-town/beta": "new-town/delta"}})
        self._refused_then_forced(self.recs(["alpha", "delta"], j="new-town"),
                                  "feed calendar/new-town/beta.ics moved, but jurisdiction new-town is the target "
                                  "of a jurisdiction alias")

    def _renamed_to_newtown(self):
        """Live demo-town (alpha, beta, gamma) renamed to live newtown with a jurisdiction alias."""
        self.seed_live()
        self.cfg({"newtown": {"name": "Newtown"}}, aliases={"jurisdictions": {"demo-town": "newtown"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"], j="newtown")))[0], 0)

    def test_new_body_alias_repointing_issued_address_to_live_feed_refused_then_forced(self):
        self._renamed_to_newtown()
        self.cfg({"newtown": {"name": "Newtown"}},
                 aliases={"jurisdictions": {"demo-town": "newtown"}, "bodies": {"demo-town/alpha": "newtown/beta"}})
        self._refused_then_forced(self.recs(["alpha", "beta", "gamma"], j="newtown"),
                                  "body alias demo-town/alpha re-points an issued address from newtown/alpha to "
                                  "newtown/beta (permanence)")

    def test_new_body_alias_repointing_issued_address_to_dev_feed_refused_then_forced(self):
        self._renamed_to_newtown()
        self.cfg({"newtown": {"name": "Newtown"}, "sandbox": {"name": "Sandbox", "status": "dev"}},
                 aliases={"jurisdictions": {"demo-town": "newtown"}, "bodies": {"demo-town/alpha": "sandbox/alpha"}})
        recs = self.recs(["alpha", "beta", "gamma"], j="newtown") + self.recs(["alpha"], j="sandbox")
        self._refused_then_forced(recs, "body alias demo-town/alpha re-points an issued address from newtown/alpha "
                                        "to sandbox/alpha (permanence)")

    def test_new_body_alias_keeping_or_retiring_issued_address_allowed(self):
        self._renamed_to_newtown()
        recs = self.recs(["alpha", "beta", "gamma"], j="newtown")
        self.cfg({"newtown": {"name": "Newtown"}},
                 aliases={"jurisdictions": {"demo-town": "newtown"}, "bodies": {"demo-town/alpha": "newtown/alpha"}})
        code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 0, err)
        self.cfg({"newtown": {"name": "Newtown"}},
                 aliases={"jurisdictions": {"demo-town": "newtown"},
                          "bodies": {"demo-town/alpha": "newtown/alpha", "demo-town/beta": None}})
        code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 0, err)

    def test_compensated_body_rename_under_jurisdiction_alias_target_allowed(self):
        self._renamed_to_newtown()
        self.cfg({"newtown": {"name": "Newtown"}},
                 aliases={"jurisdictions": {"demo-town": "newtown"},
                          "bodies": {"newtown/alpha": "newtown/alpha2", "demo-town/alpha": "newtown/alpha2"}})
        code, _, err = self.go(self.args(self.recs(["alpha2", "beta", "gamma"], j="newtown")))
        self.assertEqual(code, 0, err)

    def test_retiring_a_whole_dev_jurisdiction_needs_one_forced_publish(self):
        self.cfg({"demo-town": {"name": "Demo Town", "status": "dev"}, "longmont-co": {"name": "Longmont"}})
        recs = self.recs(["alpha", "beta"]) + self.recs(["gamma"], j="longmont-co")
        self.assertEqual(self.go(self.args(recs))[0], 0)
        self.cfg({"longmont-co": {"name": "Longmont"}})
        only = self.recs(["gamma"], j="longmont-co")
        code, _, err = self.go(self.args(only, dry_run=True))
        self.assertEqual(code, 4)
        self.assertIn("jurisdiction demo-town disappeared", err)
        self._refused_then_forced(only, "jurisdiction demo-town disappeared")

    def test_removing_an_alias_refused(self):
        self.seed_live()
        self.cfg(aliases={"bodies": {"demo-town/old": "demo-town/beta"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 0)
        self.cfg()
        code, _, err = self.go(self.args(self.recs(["alpha", "beta", "gamma"])))
        self.assertEqual(code, 4)
        self.assertIn("alias body demo-town/old was removed", err)
        code, out, _ = self.go(self.args(self.recs(["alpha", "beta", "gamma"]), force=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): alias body demo-town/old was removed", out)

    def test_changing_an_alias_refused(self):
        self.seed_live()
        self.cfg(aliases={"bodies": {"demo-town/old": "demo-town/beta"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 0)
        self.cfg(aliases={"bodies": {"demo-town/old": "demo-town/gamma"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta", "gamma"])))
        self.assertEqual(code, 4)
        self.assertIn("alias body demo-town/old was changed", err)
        self.cfg(aliases={"bodies": {"demo-town/old": None}})  # live target to retired is a change too
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 4)

    def test_adding_an_alias_and_unchanged_rerun(self):
        self.seed_live()
        self.cfg(aliases={"bodies": {"demo-town/old": "demo-town/beta"}})
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 0)
        code, out, _ = self.go(self.args(self.recs(["alpha", "beta", "gamma"])))
        self.assertEqual(code, 0)
        self.assertIn("no changes", out)
        self.assertEqual(self.store.puts, [])

    def test_jurisdiction_alias_covers_all_its_feeds(self):
        self.cfg({"old-town": {"name": "Old Town"}, "new-town": {"name": "New Town"}})
        recs = self.recs(["alpha"], j="old-town") + self.recs(["beta"], j="new-town")
        self.assertEqual(self.go(self.args(recs))[0], 0)
        self.cfg({"new-town": {"name": "New Town"}}, aliases={"jurisdictions": {"old-town": "new-town"}})
        code, _, err = self.go(self.args(self.recs(["alpha", "beta"], j="new-town")))
        self.assertEqual(code, 0, err)

    def _alias_target_missing(self, aliases):
        self.cfg({"old-town": {"name": "Old Town"}, "new-town": {"name": "New Town"}})
        recs = self.recs(["alpha", "gamma"], j="old-town") + self.recs(["beta"], j="new-town")
        self.assertEqual(self.go(self.args(recs))[0], 0)
        self.cfg({"new-town": {"name": "New Town"}}, aliases=aliases)
        return self.args(self.recs(["alpha", "beta"], j="new-town"))

    def test_jurisdiction_alias_to_missing_target_feed_refused_then_forced(self):
        a = self._alias_target_missing({"jurisdictions": {"old-town": "new-town"}})
        code, _, err = self.go(a)
        self.assertEqual(code, 4)
        self.assertIn("refused: feed calendar/old-town/gamma.ics disappeared without an alias", err)
        a.force = True
        code, out, _ = self.go(a)
        self.assertEqual(code, 0)
        self.assertIn("WARNING (forced): feed calendar/old-town/gamma.ics disappeared without an alias", out)

    def test_jurisdiction_alias_missing_target_ok_with_body_alias(self):
        for bodies in ({"old-town/gamma": None}, {"old-town/gamma": "new-town/beta"}):
            self.setUp()
            a = self._alias_target_missing({"jurisdictions": {"old-town": "new-town"}, "bodies": bodies})
            code, _, err = self.go(a)
            self.assertEqual(code, 0, err)

    def test_previous_index_without_new_blocks_is_comparable(self):
        self.seed_live()
        idx = self.index()
        for k in ("aliases", "jurisdictions", "mix"):
            idx.pop(k, None)
        self.store.data[INDEX] = json.dumps(idx, sort_keys=True, indent=1).encode() + b"\n"
        self.assertEqual(self.go(self.args(self.recs(["alpha", "beta", "gamma"])))[0], 0)

    def test_malformed_previous_aliases_are_unreadable(self):
        self.seed_live()
        idx = self.index()
        idx["aliases"] = ["not", "an", "object"]
        self.store.data[INDEX] = json.dumps(idx).encode()
        code, _, err = self.go(self.args(self.recs(["alpha", "beta", "gamma"])))
        self.assertEqual(code, 4)
        self.assertIn("cannot compare", err)

    def test_alias_problems_unit(self):
        prev = {"feeds": [{"key": "calendar/a/b.ics"}], "aliases": {"bodies": {"a/x": "a/b"}},
                "jurisdictions": {"a": {"status": "live"}}}
        new = {"feeds": [], "aliases": {"bodies": {"a/x": "a/b"}}}
        self.assertEqual(bp.alias_problems(prev, new), ["feed calendar/a/b.ics disappeared without an alias"])
        self.assertEqual(bp.alias_problems(prev, dict(new, feeds=prev["feeds"])), [])


class LedgerIntegrity(Base):
    def test_p7_missing_ledger_with_index(self):
        self.go()
        del self.store.data[LEDGER]
        code, _, err = self.go()
        self.assertEqual(code, 5)
        self.assertIn("refusing to restart SEQUENCE from 0", err)
        self.assertEqual(self.store.puts, [])
        code, out, _ = self.go(self.args(init_ledger=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING: initializing an empty ledger", out)

    def test_p7_init_ledger_with_ledger_present_is_usage_error(self):
        self.go()
        code, _, err = self.go(self.args(init_ledger=True))
        self.assertEqual(code, 2)
        self.assertIn("--init-ledger only applies", err)
        self.assertEqual(self.store.puts, [])

    def test_malformed_ledger_is_never_an_empty_one(self):
        for bad in (b"", b"not json", b"[]", b'{"u":{"sequence":1}}'):
            store = MemoryStore()
            store.data[LEDGER] = bad
            code, _, err = self.go(store=store)
            self.assertEqual(code, 5, bad)
            self.assertIn("malformed ledger", err)
            self.assertEqual(store.puts, [])

    def test_p8_ledger_read_failure(self):
        self.store.get_fail.add(LEDGER)
        code, _, err = self.go()
        self.assertEqual(code, 6)
        self.assertIn("injected get failure", err)
        self.assertEqual(self.store.puts, [])

    def test_index_read_failure(self):
        self.store.get_fail.add(INDEX)
        self.assertEqual(self.go()[0], 6)
        self.assertEqual(self.store.puts, [])

    def test_p9_ledger_changed_during_run(self):
        self.go()
        recs = fixture()
        recs[0]["start_time"] = "18:30"
        recs[0]["retrieved_at"] = "2026-03-02T06:00:00Z"

        def tamper(store, n):
            if n == 2:
                led = json.loads(store.data[LEDGER])
                next(iter(led.values()))["sequence"] += 5
                store.data[LEDGER] = json.dumps(led, indent=1, sort_keys=True).encode() + b"\n"

        self.store.gets.clear()
        self.store.get_hooks[LEDGER] = tamper
        code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 5)
        self.assertIn("changed during this run", err)
        self.assertEqual(self.store.puts, [])

    def test_p11_builder_that_drops_a_uid(self):
        self.go()
        recs = fixture()
        recs[0]["start_time"] = "18:30"
        recs[0]["retrieved_at"] = "2026-03-02T06:00:00Z"
        real = bp.run_builder

        def drop(cmd, env):
            p = real(cmd, env)
            path = cmd[cmd.index("--ledger") + 1]
            led = json.load(open(path))
            led.pop(sorted(led)[0])
            json.dump(led, open(path, "w"), indent=1, sort_keys=True)
            return p

        with mock.patch.object(bp, "run_builder", drop):
            code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 5)
        self.assertIn("missing from new ledger", err)
        self.assertEqual(self.store.puts, [])

    def test_decreased_sequence_refused(self):
        self.go()
        recs = fixture()
        recs[0]["start_time"] = "18:30"
        recs[0]["retrieved_at"] = "2026-03-02T06:00:00Z"
        real = bp.run_builder

        def lower(cmd, env):
            p = real(cmd, env)
            path = cmd[cmd.index("--ledger") + 1]
            led = json.load(open(path))
            for e in led.values():
                e["sequence"] = 0
            json.dump(led, open(path, "w"), indent=1, sort_keys=True)
            return p

        # Old ledger needs a non-zero sequence for a decrease to be visible.
        led = json.loads(self.store.data[LEDGER])
        for e in led.values():
            e["sequence"] = 3
        self.store.data[LEDGER] = json.dumps(led, indent=1, sort_keys=True).encode() + b"\n"
        with mock.patch.object(bp, "run_builder", lower):
            code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 5)
        self.assertIn("sequence decreased 3 -> 0", err)

    def test_p10_partial_upload_then_rerun_completes(self):
        clean = MemoryStore()
        self.go(store=clean)
        self.store.fail_keys.add(F_CC)
        code, _, err = self.go()
        self.assertEqual(code, 6)
        self.assertIn("publish incomplete: 1 of 3 feeds uploaded; calendar/index.json not updated; rerun to finish",
                      err)
        self.assertNotIn(INDEX, self.store.data)
        self.assertEqual(self.store.data[LEDGER], clean.data[LEDGER])  # the stored ledger is already the new one
        self.store.fail_keys.clear()
        # A later rerun still sees "no index" so the ledger is treated as present and unchanged.
        code, _, _ = self.go()
        self.assertEqual(code, 0)
        self.assertNotIn(LEDGER, self.store.puts)
        self.assertEqual(self.store.data, clean.data)

    def test_p14_ledger_readback_mismatch(self):
        self.store.corrupt_keys.add(LEDGER)
        code, _, err = self.go()
        self.assertEqual(code, 6)
        self.assertIn("readback of state/ledger.json does not match what was written", err)
        self.assertEqual(self.store.puts, [LEDGER])

    def test_index_readback_mismatch(self):
        self.store.corrupt_keys.add(INDEX)
        code, _, err = self.go()
        self.assertEqual(code, 6)
        self.assertIn("readback of calendar/index.json does not match", err)

    def test_ledger_put_failure_stops_before_feeds(self):
        self.store.fail_keys.add(LEDGER)
        code, _, _ = self.go()
        self.assertEqual(code, 6)
        self.assertEqual(self.store.puts, [])


class Exits(Base):
    def test_p12_lock_held(self):
        lock_path = os.path.join(self.tmp, "lock")
        with open(lock_path, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, _, err = self.go()
        self.assertEqual(code, 3)
        self.assertIn("another publish is running", err)
        self.assertEqual(self.store.puts, [])
        self.assertEqual(self.go()[0], 0)  # released

    def test_build_failure_exit_1(self):
        recs = fixture()
        recs[0]["status"] = "bogus"
        code, _, err = self.go(self.args(recs))
        self.assertEqual(code, 1)
        self.assertIn("build failed", err)
        self.assertEqual(self.store.puts, [])

    def test_empty_input_is_a_build_failure(self):
        code, _, _ = self.go(self.args([]))
        self.assertEqual(code, 1)

    def test_built_file_hash_mismatch(self):
        real = bp.run_builder

        def tamper(cmd, env):
            p = real(cmd, env)
            path = os.path.join(cmd[cmd.index("--out") + 1], F_CC)
            with open(path, "ab") as f:
                f.write(b"X")
            return p

        with mock.patch.object(bp, "run_builder", tamper):
            code, _, err = self.go()
        self.assertEqual(code, 1)
        self.assertIn("does not match index sha256", err)

    def test_pass_through_flags(self):
        seen = {}
        real = bp.run_builder

        def spy(cmd, env):
            seen["cmd"] = cmd
            return real(cmd, env)

        with mock.patch.object(bp, "run_builder", spy):
            self.go(self.args(adapter="nope", uid_namespace="ns", retrieved_at="2026-01-01T00:00:00Z"))
        cmd = seen["cmd"]
        for flag, val in (("--adapter", "nope"), ("--uid-namespace", "ns"), ("--retrieved-at", "2026-01-01T00:00:00Z")):
            self.assertEqual(cmd[cmd.index(flag) + 1], val)

    def test_csv_adapter_end_to_end(self):
        repo = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
        header = open(os.path.join(repo, "packages", "meeting-ics", "meeting_ics", "adapters",
                                   "csv_template.csv"), encoding="utf-8").read().splitlines()[0]
        cols = header.split(",")
        row = {"record_id": "1", "jurisdiction_slug": "demo-town", "body_slug": "board", "body_name": "Board",
               "meeting_type": "Regular Meeting", "date": "2026-06-01", "start_time": "18:00",
               "timezone": "America/Denver", "status": "scheduled"}
        path = os.path.join(self.tmp, "m.csv")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(header + "\n" + ",".join(row.get(c, "") for c in cols) + "\n")
        a = self.args(adapter="csv_template", uid_namespace="demo", retrieved_at="2026-05-01T00:00:00Z")
        a.input = path
        code, out, err = self.go(a)
        self.assertEqual(code, 0, err)
        self.assertIn("calendar/demo-town/board.ics", self.store.data)

    def test_check_args(self):
        a = self.args()
        self.assertIsNone(bp.check_args(a))
        for kw, text in ((dict(target="remote", persist_to="x"), "--persist-to only applies to --target local"),
                         (dict(bucket="Bad_Bucket"), "valid R2 bucket name"),
                         (dict(input="/nonexistent/records.json"), "--input file not found"),
                         (dict(public_base="http://insecure.example"), "https URL")):
            msg = bp.check_args(self.args(**kw))
            self.assertIn(text, msg or "")

    def test_main_usage_errors_exit_2(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code = bp.main(["--input", "/nonexistent", "--config", self.config, "--bucket", "test-bucket",
                            "--target", "local"])
        self.assertEqual(code, 2)

    def test_target_is_required(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            bp.parse_args(["--input", "a", "--config", "b", "--bucket", "test-bucket"])
        self.assertEqual(cm.exception.code, 2)


class MoreInput(unittest.TestCase):
    def test_more_input_is_repeatable_and_optional(self):
        a = bp.parse_args(["--input", "a", "--config", "b", "--bucket", "test-bucket", "--target", "local"])
        self.assertEqual(a.more_input, [])
        a = bp.parse_args(["--input", "a", "--more-input", "c", "--more-input", "d", "--config", "b",
                           "--bucket", "test-bucket", "--target", "local"])
        self.assertEqual(a.more_input, ["c", "d"])


class Hardening(Base):
    """Wave 2 review follow-ups for the publisher."""

    def test_work_dir_with_foreign_files_is_refused_and_untouched(self):
        wd = os.path.join(self.tmp, "precious")
        os.makedirs(os.path.join(wd, "out"))
        for rel in ("out/keep", "ledger.json", "notes.txt"):
            with open(os.path.join(wd, rel), "w") as f:
                f.write("mine")
        code, _, err = self.go(self.args(work_dir=wd))
        self.assertEqual(code, 2)
        self.assertIn("refusing", err)
        for rel in ("out/keep", "ledger.json", "notes.txt"):
            with open(os.path.join(wd, rel)) as f:
                self.assertEqual(f.read(), "mine")
        self.assertEqual(self.store.puts, [])
        # a lone out/ directory is foreign too
        wd2 = os.path.join(self.tmp, "only-out")
        os.makedirs(os.path.join(wd2, "out"))
        self.assertEqual(self.go(self.args(work_dir=wd2))[0], 2)

    def test_work_dir_empty_new_or_marked_is_used(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for wd in (empty, os.path.join(self.tmp, "fresh")):
            self.store.data.clear()
            self.assertEqual(self.go(self.args(work_dir=wd))[0], 0)
            self.assertTrue(os.path.isfile(os.path.join(wd, bp.WORK_MARKER)))
        # marked: rerun reuses it; unrelated files beside out/ and ledger.json survive
        with open(os.path.join(empty, "other.txt"), "w") as f:
            f.write("x")
        self.assertEqual(self.go(self.args(work_dir=empty))[0], 0)
        self.assertTrue(os.path.isfile(os.path.join(empty, "other.txt")))
        link = os.path.join(self.tmp, "link")
        os.symlink(empty, link)
        self.assertEqual(self.go(self.args(work_dir=link))[0], 2)

    def _victim(self, name="victim.txt"):
        v = os.path.join(self.tmp, name)
        with open(v, "w") as f:
            f.write("precious")
        return v

    def _assert_untouched(self, v):
        with open(v) as f:
            self.assertEqual(f.read(), "precious")
        self.assertEqual(self.store.puts, [])

    def test_symlinked_marker_is_refused_and_target_untouched(self):
        v = self._victim()
        wd = os.path.join(self.tmp, "wd-marker")
        os.mkdir(wd, 0o700)
        os.symlink(v, os.path.join(wd, bp.WORK_MARKER))
        self.assertEqual(self.go(self.args(work_dir=wd))[0], 2)
        self._assert_untouched(v)

    def test_symlinked_ledger_or_out_in_marked_dir_is_refused(self):
        for name in ("ledger.json", "out"):
            v = self._victim("victim-" + name)
            wd = os.path.join(self.tmp, "wd-" + name)
            self.assertEqual(self.go(self.args(work_dir=wd))[0], 0)  # creates a marked dir
            self.store.data.clear()
            self.store.puts.clear()
            target = os.path.join(wd, name)
            if os.path.lexists(target):
                shutil.rmtree(target) if os.path.isdir(target) and not os.path.islink(target) else os.unlink(target)
            os.symlink(v, target)
            self.assertEqual(self.go(self.args(work_dir=wd))[0], 2, name)
            self._assert_untouched(v)
            self.assertTrue(os.path.islink(target))

    def test_group_or_other_writable_existing_dir_is_refused(self):
        for mode in (0o770, 0o707):
            wd = os.path.join(self.tmp, "open-%o" % mode)
            os.mkdir(wd)
            os.chmod(wd, mode)
            code, _, err = self.go(self.args(work_dir=wd))
            self.assertEqual(code, 2)
            self.assertFalse(os.path.exists(os.path.join(wd, bp.WORK_MARKER)))

    def test_default_work_dir_is_a_fresh_private_dir_removed_afterwards(self):
        seen = {}
        real = bp.run_builder

        def spy(cmd, env):
            out = cmd[cmd.index("--out") + 1]
            seen["work"] = os.path.dirname(out)
            seen["mode"] = os.stat(seen["work"]).st_mode & 0o777
            return real(cmd, env)

        with mock.patch.object(bp, "run_builder", spy):
            self.assertEqual(self.go(self.args(work_dir=None))[0], 0)
        self.assertEqual(seen["mode"], 0o700)
        self.assertFalse(os.path.exists(seen["work"]))

    def test_builder_cannot_be_shadowed_from_the_current_directory(self):
        evil = os.path.join(self.tmp, "cwd")
        os.makedirs(os.path.join(evil, "meeting_ics"))
        with open(os.path.join(evil, "meeting_ics", "__init__.py"), "w") as f:
            f.write("raise SystemExit(99)\n")
        a = self.args()
        a.input, a.config = os.path.relpath(a.input, evil), os.path.relpath(a.config, evil)  # relative on purpose
        old = os.getcwd()
        os.chdir(evil)
        try:
            with mock.patch.dict(os.environ, {"PYTHONPATH": evil}):
                code, out, err = self.go(a)
        finally:
            os.chdir(old)
        self.assertEqual(code, 0, err)
        self.assertIn(INDEX, self.store.data)

    def test_builder_command_uses_absolute_paths_and_package_cwd(self):
        calls = []
        real_run = bp.subprocess.run

        def spy(*a, **kw):
            calls.append((a, kw))
            return real_run(*a, **kw)

        with mock.patch.object(bp.subprocess, "run", spy):
            self.assertEqual(self.go()[0], 0)
        (argv,), kw = calls[0]
        self.assertEqual(kw["cwd"], bp.PKG)
        self.assertIn("-E", argv)
        for flag in ("--input", "--config", "--ledger", "--out"):
            self.assertTrue(os.path.isabs(argv[argv.index(flag) + 1]), flag)

    def test_builder_env_has_no_credentials_but_storage_keeps_them(self):
        secret = {"CLOUDFLARE_API_TOKEN": "t1", "CLOUDFLARE_ACCOUNT_ID": "a1", "MY_SERVICE_TOKEN": "t2",
                  "AWS_SECRET_ACCESS_KEY": "t3", "GITHUB_TOKEN": "t4", "PYTHONPATH": "/elsewhere", "PATH": "/usr/bin"}
        seen = {}
        real = bp.run_builder

        def spy(cmd, env):
            seen["env"] = dict(env)
            return real(cmd, env)

        with mock.patch.dict(os.environ, secret):
            with mock.patch.object(bp, "run_builder", spy):
                self.assertEqual(self.go()[0], 0)
            for k in secret:
                if k != "PATH":
                    self.assertNotIn(k, seen["env"], k)
            self.assertIn("PATH", seen["env"])
            st = bp.WranglerStore("b", "remote", wrangler="/bin/true")
            with mock.patch.object(bp.subprocess, "run") as run:
                st._run(["whoami"])
            self.assertEqual(run.call_args[1]["env"]["CLOUDFLARE_API_TOKEN"], "t1")

    def test_exit_codes_for_unexpected_failures(self):
        class Boom(MemoryStore):
            def put(self, key, data, ct):
                raise OSError("disk full")

        code, _, err = self.go(store=Boom())
        self.assertEqual(code, 6)
        self.assertIn("disk full", err)

        class Odd(MemoryStore):
            def get(self, key):
                raise RuntimeError("surprise")

        code, _, err = self.go(store=Odd())
        self.assertEqual(code, 7)
        self.assertIn("internal error (RuntimeError: surprise)", err)
        self.assertNotIn("Traceback", err)

    def test_builder_index_without_totals_is_a_build_failure_not_a_crash(self):
        real = bp.run_builder

        def strip(cmd, env):
            p = real(cmd, env)
            path = os.path.join(cmd[cmd.index("--out") + 1], INDEX)
            with open(path, "rb") as f:
                idx = json.load(f)
            del idx["totals"]
            with open(path, "w") as f:
                json.dump(idx, f)
            return p

        with mock.patch.object(bp, "run_builder", strip):
            code, _, err = self.go()
        self.assertEqual(code, 1)
        self.assertIn("cannot read the build output", err)

    def test_lock_setup_problems_exit_2(self):
        code, _, err = self.go(self.args(lock_file=os.path.join(self.tmp, "no-such-dir", "lock")))
        self.assertEqual(code, 2)
        self.assertIn("cannot set up", err)
        target = os.path.join(self.tmp, "target")
        open(target, "w").close()
        link = os.path.join(self.tmp, "lock-link")
        os.symlink(target, link)
        code, _, err = self.go(self.args(lock_file=link))
        self.assertEqual(code, 2)
        self.assertEqual(self.store.puts, [])

    def test_default_lock_is_in_a_private_per_user_directory(self):
        with mock.patch.object(bp.tempfile, "gettempdir", return_value=self.tmp):
            a = self.args(lock_file=None)
            self.assertEqual(self.go(a)[0], 0)
            d = os.path.join(self.tmp, "provenage-publish-%d" % os.getuid())
            self.assertEqual(os.stat(d).st_mode & 0o777, 0o700)
            self.assertEqual(os.listdir(d), ["test-bucket-local.lock"])
            self.assertEqual(os.stat(os.path.join(d, "test-bucket-local.lock")).st_mode & 0o777, 0o600)
            os.chmod(d, 0o777)  # someone loosened it: refuse
            code, _, err = self.go(a)
            self.assertEqual(code, 2)
            self.assertIn("not a private directory", err)
            os.chmod(d, 0o700)
            shutil.rmtree(d)
            elsewhere = os.path.join(self.tmp, "elsewhere")
            os.mkdir(elsewhere)
            os.symlink(elsewhere, d)  # a planted symlink is refused
            self.assertEqual(self.go(a)[0], 2)
            self.assertEqual(os.listdir(elsewhere), [])

    def test_not_found_detection_is_positive_only(self):
        yes = [b"The specified key does not exist.", b"\x1b[31mNoSuchKey\x1b[0m", b"error [code: 10007]"]
        no = [b"", b"boom", b"The specified bucket does not exist. [code: 10006]",
              b"Authentication error [code: 10000] The specified key does not exist", b"fetch failed",
              b"The specified object could not be found"]
        for text in yes:
            self.assertTrue(bp.is_not_found(text), text)
        for text in no:
            self.assertFalse(bp.is_not_found(text), text)

    def test_unrecognised_failure_on_remote_is_storage_error_not_a_fresh_start(self):
        st = bp.WranglerStore("b", "remote", wrangler="/bin/true")
        odd = mock.Mock(returncode=1, stdout=b"", stderr=b"some new wording about a missing thing")
        with mock.patch.object(st, "_run", return_value=odd):
            with self.assertRaises(bp.StorageError):
                st.get("calendar/index.json")

    def test_first_remote_publish_needs_init_ledger(self):
        code, _, err = self.go(self.args(target="remote"))
        self.assertEqual(code, 5)
        self.assertIn("--init-ledger", err)
        self.assertEqual(self.store.puts, [])
        code, out, _ = self.go(self.args(target="remote", init_ledger=True))
        self.assertEqual(code, 0)
        self.assertIn("WARNING: initializing an empty ledger", out)

    def test_public_base_validation(self):
        ok = ["https://api.example.org", "https://api.example.org/provenage", "https://api.example.org:8443/p"]
        bad = ["http://x.example", "https://", "https:///path", "https://user@host.example/p",
               "https://user:pw@host.example", "https://host.example/p?x=1", "https://host.example/#f",
               "https://host.example/a b", "https://host.example\x00/", "https://host.example\\evil",
               "https://host.example:99999/", "ftp://host.example", "//host.example", "https://@host.example"]
        for u in ok:
            self.assertIsNone(bp.check_public_base(u), u)
        for u in bad:
            self.assertIn("--public-base", bp.check_public_base(u) or "", u)


class Units(unittest.TestCase):
    def test_wrangler_store_get_maps_not_found_and_errors(self):
        st = bp.WranglerStore("b", "local", wrangler="/bin/true")
        ok = mock.Mock(returncode=0, stdout=b"data", stderr=b"")
        missing = mock.Mock(returncode=1, stdout=b"", stderr=b"\x1b[31mThe specified key does not exist.\x1b[0m")
        other = mock.Mock(returncode=1, stdout=b"", stderr=b"boom")
        with mock.patch.object(st, "_run", side_effect=[ok, missing, other]) as run:
            self.assertEqual(st.get("k"), b"data")
            self.assertIn("--pipe", run.call_args_list[0][0][0])
            self.assertNotIn("--file", run.call_args_list[0][0][0])
            with self.assertRaises(bp.NotFound):
                st.get("k")
            with self.assertRaises(bp.StorageError):
                st.get("k")

    def test_shrink_problems_exactly_half_passes(self):
        idx = lambda n: {"totals": {"events": n}, "feeds": []}  # noqa: E731
        prev = {"schema": bp.INDEX_SCHEMA, "totals": {"events": 10}, "feeds": []}
        self.assertEqual(bp.shrink_problems(prev, idx(5)), [])
        self.assertEqual(len(bp.shrink_problems(prev, idx(4))), 1)

    def test_no_credentials_referenced(self):
        src = open(bp.__file__, encoding="utf-8").read()
        code = src.split('"""', 2)[2]  # everything after the module docstring
        for word in ("API_TOKEN", "CLOUDFLARE_API", "Authorization", "Bearer"):
            self.assertNotIn(word, code)


WRANGLER_OK = os.environ.get("PROVENAGE_WRANGLER_LOCAL") == "1" and os.path.isfile(bp.WRANGLER)


@unittest.skipUnless(WRANGLER_OK, "set PROVENAGE_WRANGLER_LOCAL=1 and run `npm ci` in workers/feeds")
class WranglerLocal(Base):
    def setUp(self):
        super().setUp()
        self.persist = os.path.join(self.tmp, "r2-state")
        self.ws = bp.WranglerStore("provenage-test", "local", self.persist)

    def test_w1_missing_key_is_not_found(self):
        with self.assertRaises(bp.NotFound):
            self.ws.get("state/nope.json")

    def test_w2_bytes_round_trip(self):
        data = b"A\r\nB\xc3\xa9\r\n"
        self.ws.put("calendar/x/y.ics", data, bp.CT_ICS)
        self.assertEqual(self.ws.get("calendar/x/y.ics"), data)

    def test_w3_full_run_and_rerun(self):
        a = self.args(persist_to=self.persist)
        code, out, err = self.go(a, store=self.ws)
        self.assertEqual(code, 0, err)
        idx = json.loads(self.ws.get(INDEX))
        self.assertEqual(idx["schema"], bp.INDEX_SCHEMA)
        for ent in idx["feeds"]:
            self.assertEqual(bp.sha(self.ws.get(ent["key"])), ent["sha256"])
        Ledger.loads(self.ws.get(LEDGER))
        puts = []
        real = self.ws.put
        self.ws.put = lambda k, d, c: (puts.append(k), real(k, d, c))[1]
        code, out, _ = self.go(self.args(persist_to=self.persist), store=self.ws)
        self.assertEqual(code, 0)
        self.assertEqual(puts, [])
        self.assertIn("no changes", out)

    def test_main_end_to_end_local(self):
        code = bp.main(["--input", self.write_input(fixture()), "--config", self.config, "--bucket", "provenage-test",
                        "--target", "local", "--persist-to", self.persist, "--lock-file",
                        os.path.join(self.tmp, "lock2"), "--public-base", "https://example.org/p"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(self.ws.get(INDEX))["totals"]["events"], 3)


if __name__ == "__main__":
    unittest.main()
