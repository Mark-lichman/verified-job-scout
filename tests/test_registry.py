"""Board registry, tagger, tiers and the polite sweep runner, offline."""
import os
import shutil
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path

from jobscout.ats import Posting
from jobscout.registry import Registry, Tagger, slug_from_csv, tier_for
from jobscout.sweep import LOCK_STALE, Locked, state_lock, sweep
from tests.support import job, make_cfg


class RegistryRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.lists = Path(self.tmp, "lists")
        self.lists.mkdir()
        (self.lists / "ats_ashby.csv").write_text(
            "name,slug,url\nAcme Health,acme health,https://jobs.ashbyhq.com/acme%20health\n"
            "Rocket Co,rocket,https://jobs.ashbyhq.com/rocket\nJobgether,jobgether,https://jobs.ashbyhq.com/jobgether\n",
            encoding="utf-8")
        (self.lists / "ats_workday.csv").write_text(
            "name,slug,url\nBig Clinic,bigclinic/Careers,https://bigclinic.wd5.myworkdayjobs.com/en-US/Careers\n"
            "Steel Inc,steel/Ext,https://steel.wd1.myworkdayjobs.com/Ext\n", encoding="utf-8")
        (self.lists / "ats_teamtailor.csv").write_text(
            "name,slug,url\nNordwind,nordwind,https://nordwind.teamtailor.com\n", encoding="utf-8")
        (self.lists / "ats_bamboohr.csv").write_text("name,slug,url\nX,x,https://x.bamboohr.com\n", encoding="utf-8")
        self.cfg = make_cfg(self.tmp)

    def reg(self):
        return Registry(self.cfg, os.path.join(self.tmp, "state"))

    def test_import(self):
        reg = self.reg()
        self.assertEqual(reg.import_lists(self.lists), 6)  # bamboohr is not supported, so skipped
        reg.save()
        reg = self.reg()
        self.assertEqual(reg.rows[("ashby", "acme health")]["tag"], "health")    # name guess
        self.assertEqual(reg.rows[("ashby", "rocket")]["tag"], "")
        self.assertEqual(reg.rows[("ashby", "jobgether")]["tag"], "aggregator")  # blocklist
        self.assertIn(("workday", "bigclinic.wd5.myworkdayjobs.com careers"), reg.rows)
        self.assertIn(("teamtailor", "nordwind.teamtailor.com"), reg.rows)
        self.assertEqual(reg.import_lists(self.lists), 0, "a second import adds nothing")

    def test_slug_from_csv(self):
        self.assertEqual(slug_from_csv("workday", {"slug": "a/Ext", "url": "https://a.wd1.myworkdayjobs.com/en-US/Ext"}),
                         "a.wd1.myworkdayjobs.com Ext")
        self.assertEqual(slug_from_csv("icims", {"slug": "acme", "url": "https://careers-acme.icims.com"}),
                         "careers-acme.icims.com")
        self.assertEqual(slug_from_csv("ashby", {"slug": "hippocratic ai", "url": ""}), "hippocratic ai")

    def test_overrides_win(self):
        Path(self.tmp, "overrides.txt").write_text(
            "# comment\nashby rocket health\nashby acme health other\n", encoding="utf-8")
        reg = self.reg()
        reg.import_lists(self.lists)
        self.assertEqual(reg.rows[("ashby", "rocket")]["tag"], "health")
        reg.record("ashby", "rocket", 200, [])
        self.assertEqual(reg.rows[("ashby", "rocket")]["tag"], "health", "a sweep never changes an override")

    def test_tagger(self):
        t = Tagger(self.cfg["registry"])
        plain = [Posting("ashby", "x", str(i), "Account Executive", "X", "", "") for i in range(4)]
        clinical = [job(str(i)) for i in range(3)]
        self.assertEqual(t.classify("Rocket", []), ("quiet", 0))
        self.assertEqual(t.classify("Rocket", plain)[0], "other")
        self.assertEqual(t.classify("Rocket", plain + clinical)[0], "health")
        self.assertEqual(t.classify("Acme Health", plain + clinical[:1])[0], "health", "name hit plus one job")
        self.assertEqual(t.classify("Rocket", plain + clinical[:1])[0], "other", "1 of 5 is under min_share")

    def test_record_tags_and_status(self):
        reg = self.reg()
        reg.import_lists(self.lists)
        reg.record("ashby", "rocket", 200, [job(str(i)) for i in range(3)])
        reg.record("ashby", "acme health", 404, [])
        reg.record("teamtailor", "nordwind.teamtailor.com", 429, [])
        self.assertEqual(reg.rows[("ashby", "rocket")]["tag"], "health")
        self.assertEqual(reg.rows[("ashby", "acme health")]["tag"], "dead")
        self.assertEqual(reg.rows[("teamtailor", "nordwind.teamtailor.com")]["status"], "429")

    def test_tiers(self):
        reg = self.reg()
        reg.import_lists(self.lists)
        reg.record("ashby", "rocket", 200, [])                       # quiet
        reg.record("teamtailor", "nordwind.teamtailor.com", 429, [])  # erroring, untagged
        own, watch = [("greenhouse", "mine")], [("lever", "watched")]
        daily = reg.pick("daily", own, watch)
        self.assertEqual(daily, [("ashby", "acme health"), ("greenhouse", "mine"), ("lever", "watched")],
                         "registry Workday boards wait for the weekly tier")
        self.assertIn(("workday", "t.wd1.myworkdayjobs.com X"), reg.pick("daily", [("workday", "t.wd1.myworkdayjobs.com X")]))
        weekly = reg.pick("weekly", own, watch)
        self.assertIn(("workday", "bigclinic.wd5.myworkdayjobs.com Careers"), weekly)
        self.assertIn(("ashby", "rocket"), weekly)
        self.assertIn(("teamtailor", "nordwind.teamtailor.com"), weekly)
        self.assertNotIn(("workday", "steel.wd1.myworkdayjobs.com Ext"), weekly)
        full = reg.pick("full", own, watch)
        self.assertNotIn(("ashby", "jobgether"), full, "aggregators are never swept")
        self.assertNotIn(("workday", "steel.wd1.myworkdayjobs.com Ext"), full, "full Workday: your field only")
        self.assertEqual(reg.pick("watch", own, watch), [("lever", "watched")])
        reg.record("ashby", "acme health", 404, [])
        self.assertNotIn(("ashby", "acme health"), reg.pick("daily"))
        self.assertIn(("ashby", "acme health"), reg.pick("full"))

    def test_own_list_spelling_wins(self):
        reg = self.reg()
        reg.import_lists(self.lists)
        self.assertIn(("ashby", "acme%20health"), reg.pick("daily", [("ashby", "acme%20health")]))
        self.assertNotIn(("ashby", "acme health"), reg.pick("daily", [("ashby", "acme%20health")]))

    def test_auto_tier(self):
        self.assertEqual(tier_for("auto", date(2026, 12, 1)), "full")
        self.assertEqual(tier_for("auto", date(2026, 12, 6)), "weekly")  # a Sunday
        self.assertEqual(tier_for("auto", date(2026, 12, 9)), "weekly")  # a Wednesday
        self.assertEqual(tier_for("auto", date(2026, 12, 3)), "daily")
        self.assertEqual(tier_for("weekly"), "weekly")


class Sweeping(unittest.TestCase):
    def test_a_system_that_answers_nothing_is_reported(self):
        lines = []
        fetch = lambda ats, board, terms: (429, []) if ats == "greenhouse" else (200, [])
        boards = [("greenhouse", f"g{i}") for i in range(5)] + [("ashby", f"a{i}") for i in range(5)]
        sweep(boards, log=lines.append, fetch=fetch, pause=lambda s: None)
        warned = [l for l in lines if "WARNING" in l]
        self.assertEqual(len(warned), 1)
        self.assertIn("greenhouse", warned[0])

    def test_parallelism_limits_and_pauses(self):
        live, peak, pauses = {}, {}, []
        lock = threading.Lock()

        def fetch(ats, board, terms):
            with lock:
                live[ats] = live.get(ats, 0) + 1
                peak[ats] = max(peak.get(ats, 0), live[ats])
            time.sleep(0.01)
            with lock:
                live[ats] -= 1
            return 200, []

        boards = [("greenhouse", f"g{i}") for i in range(20)] + [("workday", f"h{i}.wd1 S") for i in range(3)]
        res = sweep(boards, log=lambda *a: None, fetch=fetch, pause=pauses.append)
        self.assertEqual(len(res), 23)
        self.assertLessEqual(peak["greenhouse"], 6)
        self.assertEqual(peak["workday"], 1)
        self.assertEqual(pauses, [3.0] * 3)

    def test_lock(self):
        with tempfile.TemporaryDirectory() as d:
            with state_lock(d):
                with self.assertRaises(Locked):
                    with state_lock(d):
                        pass
            with state_lock(d):  # released
                pass
            lock = Path(d, "sweep.lock")
            lock.write_text("old", encoding="utf-8")
            os.utime(lock, (time.time() - LOCK_STALE - 60,) * 2)
            with state_lock(d):  # a stale lock is taken over
                pass
            self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
