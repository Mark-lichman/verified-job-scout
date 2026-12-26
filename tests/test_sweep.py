"""The change log, run stats and watch rules, offline. Run with: python -m unittest"""
import os
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from jobscout import config, pipeline
from jobscout.ats import Posting
from jobscout.changelog import ChangeLog
from jobscout.filters import Filter
from jobscout.registry import Registry
from tests.support import job, make_cfg


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.responses = []
        self.patch = mock.patch.object(pipeline, "sweep", self.fake_sweep)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fake_sweep(self, boards, terms=(), log=print):
        status, jobs = self.responses.pop(0)
        return {b: (status, list(jobs)) for b in boards}

    def run_once(self, status, jobs, cfg=None, dry_run=False):
        self.responses.append((status, jobs))
        return pipeline.run(cfg or make_cfg(self.tmp), dry_run=dry_run, log=lambda *a: None)

    def ids(self, postings):
        return sorted(p.job_id for p in postings)


class ChangeLogRules(Base):
    def test_first_sweep_reports_target_roles(self):
        self.assertEqual(self.ids(self.run_once(200, [job("a"), job("b", title="Head of Product")])), ["a", "b"])

    def test_same_ids_are_not_new(self):
        self.run_once(200, [job("a")])
        self.assertEqual(self.run_once(200, [job("a")]), [])

    def test_new_id_is_new(self):
        self.run_once(200, [job("a")])
        self.assertEqual(self.ids(self.run_once(200, [job("a"), job("c", title="Director of Product")])), ["c"])

    def test_compare_by_id_not_date(self):
        self.run_once(200, [job("a")])
        # The board republished the same job with today's date: same ID, so not new.
        self.assertEqual(self.run_once(200, [job("a", posted=date.today().isoformat())]), [])

    def test_rate_limit_keeps_snapshot(self):
        self.run_once(200, [job("a")])
        self.run_once(429, [])
        self.run_once(-1, [])
        self.assertEqual(self.run_once(200, [job("a")]), [], "429 and errors must not read as an empty board")

    def test_flicker_inside_two_misses_is_not_new(self):
        self.run_once(200, [job("a"), job("b", title="Director of Product")])
        self.run_once(200, [job("a")])  # b missing once
        self.assertEqual(self.run_once(200, [job("a"), job("b", title="Director of Product")]), [],
                         "b came back inside the window")

    def test_removed_after_two_misses(self):
        cl = ChangeLog(self.tmp)
        cl.update("ashby", "x", 200, [job("a"), job("b")])
        self.assertEqual(cl.update("ashby", "x", 200, [job("a")]).removed, [])
        removed = cl.update("ashby", "x", 200, [job("a")]).removed
        self.assertEqual([r[0] for r in removed], ["b"])
        self.assertEqual([p.job_id for p in cl.update("ashby", "x", 200, [job("a"), job("b")]).new], ["b"],
                         "after removal, a job that comes back is new")

    def test_closed_application_is_counted(self):
        cfg = make_cfg(self.tmp)
        self.run_once(200, [job("a"), job("b", title="Director of Product")], cfg)
        from jobscout.dedup import Ledger
        Ledger(cfg["state_dir"]).add_applied("Acme Health", "Director of Product", job("b").url)
        self.run_once(200, [job("a")], cfg)
        self.run_once(200, [job("a")], cfg)
        stats = (Path(cfg["digest_dir"]) / f"{date.today().isoformat()}-stats.json").read_text(encoding="utf-8")
        self.assertIn('"applied_closed": 1', stats)

    def test_closed_target_title_goes_into_the_history(self):
        cfg = make_cfg(self.tmp)
        self.run_once(200, [job("a"), job("b", title="Director of Product"), job("c", title="Nurse")], cfg)
        self.run_once(200, [], cfg)
        self.run_once(200, [], cfg)
        from jobscout.changelog import History
        h = History(cfg["state_dir"])
        self.assertEqual(len(h.prior("ashby", "acmehealth", "Director of Product", "new-id")), 1)
        self.assertEqual(h.prior("ashby", "acmehealth", "Nurse", "new-id"), [], "only titles your rules match")

    def seed_history(self, cfg, closings):
        from jobscout.changelog import History
        h = History(cfg["state_dir"])
        for i, d in enumerate(closings):
            h.closed("ashby", "acmehealth", f"old{i}", "Head of Product", today=d)
        h.save()

    def test_reposted_twice_is_dropped(self):
        cfg = make_cfg(self.tmp)
        today = date.today()
        self.seed_history(cfg, [(today - timedelta(days=d)).isoformat() for d in (40, 100)])
        self.assertEqual(self.run_once(200, [job("n", title="Head of Product")], cfg), [])

    def test_reposted_once_is_sent_with_a_note(self):
        cfg = make_cfg(self.tmp)
        closed = (date.today() - timedelta(days=40)).isoformat()
        self.seed_history(cfg, [closed])
        got = self.run_once(200, [job("n", title="Head of Product")], cfg)
        self.assertEqual(self.ids(got), ["n"])
        self.assertEqual(got[0].extra["reposted"], closed)

    def test_closings_older_than_the_window_do_not_count(self):
        cfg = make_cfg(self.tmp)
        self.seed_history(cfg, [(date.today() - timedelta(days=d)).isoformat() for d in (200, 300)])
        self.assertEqual(self.ids(self.run_once(200, [job("n", title="Head of Product")], cfg)), ["n"])

    def test_dry_run_leaves_the_change_log(self):
        self.run_once(200, [job("a")], dry_run=True)
        self.assertEqual(self.ids(self.run_once(200, [job("a")])), ["a"])

    def test_snapshot_survives_a_restart_and_board_spelling(self):
        cl = ChangeLog(self.tmp)
        cl.update("ashby", "Hippocratic%20AI", 200, [job("a")])
        cl.save()
        self.assertEqual(ChangeLog(self.tmp).update("ashby", "hippocratic ai", 200, [job("a")]).new, [])

    def test_over_the_cap_stays_new(self):
        cfg = make_cfg(self.tmp, scoring={"max_candidates": 1})
        b = dict(title="Head of Product", posted=date.today().isoformat())
        first = self.run_once(200, [job("a"), job("b", **b)], cfg)
        self.assertEqual(self.ids(first), ["b"])
        self.assertEqual(self.ids(self.run_once(200, [job("a"), job("b", **b)], cfg)), ["a"])

    def test_changelog_off_reports_everything_not_sent(self):
        cfg = make_cfg(self.tmp, changelog={"enabled": False})
        self.run_once(200, [job("a")], cfg)
        # Without the change log, the sent ledger still stops repeats.
        self.assertEqual(self.ids(self.run_once(200, [job("a"), job("b", title="Head of Product")], cfg)), ["b"])


class Filters(Base):
    def test_filters_and_drop_counts(self):
        cfg = make_cfg(self.tmp, pay={"floor": 160000})
        out = self.run_once(200, [job("a", title="Lead Production Technician"),
                                  job("b", title="Director of Production"),
                                  job("c", loc="London, UK"),
                                  job("d", posted="2001-01-01"),
                                  job("e", comp="$120K - $150K"),
                                  job("f", title="Director of Product")],
                            make_cfg(self.tmp, pay={"floor": 160000},
                                     search={"location_include": ["Remote", "United States"]}))
        self.assertEqual(self.ids(out), ["f"])
        stats = (Path(cfg["digest_dir"]) / f"{date.today().isoformat()}-stats.json").read_text(encoding="utf-8")
        for reason in ('"title": 2', '"location": 1', '"age": 1', '"below pay floor": 1'):
            self.assertIn(reason, stats)
        self.assertIn('"found": 6', stats)
        self.assertIn('"sent": 1', stats)

    def test_production_is_not_product(self):
        f = Filter(config.DEFAULTS["search"])
        self.assertFalse(f.title_ok("Director of Production"))
        self.assertTrue(f.title_ok("Director of Products"))
        self.assertTrue(f.title_ok("Sr. Director, Product"))

    def test_near_miss(self):
        f = Filter(config.DEFAULTS["search"])
        self.assertTrue(f.near_miss(job("a", title="Director, Platform Strategy")))
        self.assertFalse(f.near_miss(job("a", title="Senior Product Manager")))  # matched already
        self.assertFalse(f.near_miss(job("a", title="Platform Engineer Lead")))  # excluded
        self.assertFalse(f.near_miss(job("a", title="Director, Platform", posted="2001-01-01")))

    def test_in_run_repost_is_a_duplicate(self):
        out = self.run_once(200, [job("a"), job("b")])  # same company and title, two IDs
        self.assertEqual(len(out), 1)


class Industry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = make_cfg(self.tmp)

    def reg(self):
        return Registry(self.cfg, os.path.join(self.tmp, "state"))

    def test_outside_industry_is_dropped(self):
        reg = self.reg()
        reg.row("ashby", "rocket", "Rocket")
        cl = ChangeLog(self.tmp)
        from jobscout.dedup import Ledger
        p = Posting("ashby", "rocket", "z", "Senior Product Manager", "Rocket", "Remote", "u", remote=True,
                    description="Launch vehicles.")
        r = pipeline.collect({("ashby", "rocket"): (200, [p])}, reg, cl,
                             Ledger(os.path.join(self.tmp, "state")), Filter(self.cfg["search"]), [])
        self.assertEqual(r.candidates, [])
        self.assertEqual(r.drops["board outside your industry"], 1)


class Cooldown(Base):
    def applied(self, cfg, title, days, status="applied", company="Acme Health"):
        from datetime import timedelta
        from jobscout.dedup import Ledger
        when = (date.today() - timedelta(days=days)).isoformat()
        Ledger(cfg["state_dir"]).add_applied(company, title, "", status, when=when)

    def test_same_family_pending_is_held_and_listed(self):
        cfg = make_cfg(self.tmp)
        self.applied(cfg, "Senior Product Manager", 10)
        self.assertEqual(self.run_once(200, [job("a", title="Staff Product Manager")], cfg), [])
        md = (Path(cfg["digest_dir"]) / f"{date.today().isoformat()}.md").read_text(encoding="utf-8")
        self.assertIn("## Held by cooldown", md)
        self.assertIn("you applied to Senior Product Manager", md)

    def test_other_family_passes(self):
        cfg = make_cfg(self.tmp)
        self.applied(cfg, "Senior Product Manager", 10)
        self.assertEqual(self.ids(self.run_once(200, [job("a", title="Director of Product")], cfg)), ["a"])

    def test_rejection_holds_90_days_and_pending_60(self):
        from jobscout.dedup import Ledger
        cfg = make_cfg(self.tmp)
        self.applied(cfg, "Senior PM", 80, "rejected")
        self.applied(cfg, "Staff PM", 61, company="Other Co")
        led = Ledger(cfg["state_dir"])
        self.assertIsNotNone(led.cooldown("Acme Health", "Principal PM"))
        self.assertIsNone(led.cooldown("Other Co", "Principal PM"), "pending hold ends after 60 days")

    def test_cap_and_interview(self):
        from jobscout.dedup import Ledger
        cfg = make_cfg(self.tmp)
        self.applied(cfg, "Senior PM", 5)
        self.applied(cfg, "Lead Product Manager", 9)
        self.assertIsNotNone(Ledger(cfg["state_dir"]).cooldown("Acme Health", "VP of Product"), "third app")
        self.applied(cfg, "Staff PM", 20, "interview")
        self.assertIsNone(Ledger(cfg["state_dir"]).cooldown("Acme Health", "VP of Product"),
                          "an interview lifts every hold")

    def test_skip_is_not_an_application_and_off_switch(self):
        from jobscout.dedup import Ledger
        cfg = make_cfg(self.tmp)
        self.applied(cfg, "Senior PM", 5, "skipped: RCM")
        self.assertIsNone(Ledger(cfg["state_dir"]).cooldown("Acme Health", "Staff PM"))
        self.applied(cfg, "Senior PM", 5)
        self.assertIsNone(Ledger(cfg["state_dir"], {"enabled": False}).cooldown("Acme Health", "Staff PM"))


class Watch(Base):
    def setUp(self):
        super().setUp()
        self.live = {}  # url -> verdict; anything not listed is LIVE
        p = mock.patch.object(pipeline, "ats_verify", lambda url: (self.live.get(url, "LIVE"), "test"))
        p.start()
        self.addCleanup(p.stop)

    def watch_cfg(self):
        return make_cfg(self.tmp, boards={"extra": [], "watch": ["ashby acmehealth"]})

    def watch_once(self, status, jobs):
        self.responses.append((status, jobs))
        sent = []
        with mock.patch.object(pipeline.notify, "send", lambda cfg, subj, md, html, log: sent.append(subj) or True):
            out = pipeline.watch(self.watch_cfg(), log=lambda *a: None)
        return self.ids(out), sent

    def test_first_look_seeds_silently(self):
        self.assertEqual(self.watch_once(200, [job("a")]), ([], []))

    def test_alerts_new_role_once(self):
        self.watch_once(200, [job("a")])
        ids, sent = self.watch_once(200, [job("a"), job("b", title="Head of Product")])
        self.assertEqual(ids, ["b"])
        self.assertEqual(sent, ["New on your watch list: Head of Product at Acme Health"])
        self.assertEqual(self.watch_once(200, [job("a"), job("b", title="Head of Product")]), ([], []))

    def test_never_resend_even_after_flicker(self):
        self.watch_once(200, [job("a")])
        self.watch_once(200, [job("a"), job("b", title="Head of Product")])
        self.watch_once(200, [job("a")])
        self.watch_once(200, [job("a")])  # b removed after two misses
        self.assertEqual(self.watch_once(200, [job("a"), job("b", title="Head of Product")]), ([], []))

    def test_failed_send_retries(self):
        self.watch_once(200, [job("a")])
        self.responses.append((200, [job("a"), job("b", title="Head of Product")]))
        with mock.patch.object(pipeline.notify, "send", lambda *a: False):
            pipeline.watch(self.watch_cfg(), log=lambda *a: None)
        self.assertEqual(self.watch_once(200, [job("a"), job("b", title="Head of Product")])[0], ["b"])

    def test_role_closed_before_the_alert_is_not_sent(self):
        self.watch_once(200, [job("a")])
        self.live[job("b").url] = "DEAD"
        self.assertEqual(self.watch_once(200, [job("a"), job("b", title="Head of Product")]), ([], []))

    def test_alert_says_when_it_was_verified(self):
        self.watch_once(200, [job("a")])
        self.responses.append((200, [job("a"), job("b", title="Head of Product", comp="$200K - $250K")]))
        bodies = []
        with mock.patch.object(pipeline.notify, "send", lambda cfg, subj, md, html, log: bodies.append(md) or True):
            pipeline.watch(self.watch_cfg(), log=lambda *a: None)
        self.assertIn("LIVE on the employer's job board at", bodies[0])
        self.assertIn("(pay check: ", bodies[0])

    def test_alerted_roles_do_not_reach_the_daily_digest(self):
        self.watch_once(200, [job("a")])
        self.watch_once(200, [job("a"), job("b", title="Head of Product")])
        cfg = make_cfg(self.tmp, boards={"extra": ["ashby otherboard"], "watch": []})
        # The same role reposted on another board under a new ID: the repost check catches it.
        self.assertEqual(self.run_once(200, [job("c", title="Head of Product", board="otherboard")], cfg), [])


if __name__ == "__main__":
    unittest.main()


class LodelockHook(Base):
    def test_a_run_shares_the_sweep_only_when_turned_on(self):
        calls = []
        with mock.patch.object(pipeline.lodelock, "send", lambda cfg, results, reg, listed, log: calls.append(sorted(results))):
            self.run_once(200, [job("a")])
            self.assertEqual(calls, [], "off by default")
            self.run_once(200, [job("b")], cfg=make_cfg(self.tmp, lodelock={"enabled": True}))
            self.assertEqual(calls, [[("ashby", "acmehealth")]])
            self.run_once(200, [job("c")], cfg=make_cfg(self.tmp, lodelock={"enabled": True}), dry_run=True)
            self.assertEqual(len(calls), 1, "a dry run sends nothing")
