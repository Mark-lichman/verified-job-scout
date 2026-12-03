"""Skip log and taste review, fact check, lookalike watch list. Run with: python -m unittest"""
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from jobscout import config, factcheck as F, lookalike as L, taste as T
from jobscout.ats import Posting
from jobscout.dedup import Ledger
from jobscout.registry import Registry
from tests.support import make_cfg


def ago(n):
    return (date.today() - timedelta(days=n)).isoformat()


def row(company, title, status, days=10):
    return {"date": ago(days), "company": company, "title": title, "url": "", "status": status}


SKIPS = [row("A", "Senior PM, Payer Enrollment", "skipped: requires 4+ yrs RCM; onsite Boston"),
         row("B", "Product Manager, RCM", "skipped: requires direct RCM experience"),
         row("C", "Director, Product Growth", "skipped: growth role, not interested"),
         row("D", "Head of Growth Product", "skipped: not interested"),
         row("E", "Staff PM", "skipped: one role per company"),
         row("F", "Head of Product", "applied")]


class Taste(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(T.code("requires RN licensure"), "license")
        self.assertEqual(T.code("pay $130K, below floor"), "pay")
        self.assertEqual(T.code(""), "no-reason")
        self.assertEqual(T.code("onsite 5 days"), "location")

    def test_concern_needs_two_skips_and_reads_past_the_first_code(self):
        skips, _ = T.split(SKIPS)
        found = dict(T.concerns(skips))
        self.assertIn("RCM", found)
        self.assertEqual(len(found["RCM"]), 2)

    def test_proposals_capped_and_blocked_by_applications(self):
        skips, apps = T.split(SKIPS)
        self.assertEqual([p[0] for p in T.proposals(skips, apps)], ["growth"])
        self.assertEqual(T.proposals(skips, apps + [row("G", "VP, Growth", "applied")]), [])
        self.assertLessEqual(T.report(SKIPS, review=True, limit=1).count("To accept"), 1)

    def test_concern_lowers_the_score_and_never_drops(self):
        skips, _ = T.split(SKIPS)
        p = Posting("ashby", "x", "1", "Senior PM", "X", "Remote", "u", description="You need RCM experience.")
        p.extra.update(score=80, concern="")
        T.apply_concerns([p], skips, 15)
        self.assertEqual(p.extra["score"], 65)
        self.assertIn("RCM", p.extra["concern"])


class FactCheck(unittest.TestCase):
    src = F.Sources("Raised merged changes from 209 to 497 a month. Cut regressions from 50% to 20%.",
                    "[estimate] about 1,200 users", "Justin Ryea, Viz.ai")

    def test_clean_draft_passes(self):
        d = "Justin, I raised merged changes from 209 to 497 a month. Could we do a 20-minute call?"
        self.assertEqual(F.check_draft("warm", d, self.src), [])

    def test_blocks(self):
        why = F.check_draft("connect", "Hi Dana, I grew revenue 300% — happy to reach out." + " x" * 150, self.src)
        for reason in ("em or en dash", 'stock phrase "reach out"', "number not on file: 300%",
                       "name not on file: Dana"):
            self.assertIn(reason, why)
        self.assertTrue(any("limit 300" in w for w in why))
        self.assertTrue(any("estimate" in w for w in F.check_draft("warm", "About 1,200 users.", self.src)))

    def test_gate_removes_an_invented_number_only(self):
        p = Posting("ashby", "x", "1", "Senior PM", "X", "Remote", "u", description="Team of 12.")
        p.extra.update(why="You cut regressions from 50% to 20%.", lead_with="Lead with your 40% revenue growth.",
                       concern="The team of 12 is small.")
        self.assertEqual(F.gate_postings([p], "Cut regressions from 50% to 20%."), 1)
        self.assertEqual(p.extra["lead_with"], "")
        self.assertTrue(p.extra["why"] and p.extra["concern"])


class Lookalikes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = make_cfg(self.tmp, registry={"industry": "health"})
        self.state = Path(self.cfg["state_dir"])
        self.reg = Registry(self.cfg, self.state)
        for ats, slug, name, tag in (("ashby", "abridge", "Abridge", "health"), ("greenhouse", "suki", "Suki", "other"),
                                     ("ashby", "hippocratic ai", "Hippocratic AI", ""),
                                     ("lever", "gone", "Gone", "dead")):
            self.reg.row(ats, slug, name)["tag"] = tag

    def test_add_matches_the_registry_and_refuses_the_rest(self):
        out = L.add("Seed", ["Abridge", "Suki", "Hippocratic AI", "Gone", "Nowhere"], self.reg, self.state, [])
        self.assertEqual([o.split()[0] for o in out], ["ADDED", "REFUSED", "ADDED", "REFUSED", "NOT_FOUND"])
        self.assertEqual(config.watch_boards(self.cfg), [("ashby", "abridge"), ("ashby", "hippocratic ai")])

    def test_already_and_cap(self):
        L.add("Seed", ["Abridge"], self.reg, self.state, [])
        self.assertTrue(L.add("Seed", ["Abridge"], self.reg, self.state, [])[0].startswith("ALREADY"))
        full = [("ashby", f"b{i}") for i in range(80)]
        self.assertTrue(L.add("Seed", ["Hippocratic AI"], self.reg, self.state, full)[0].startswith("CAP"))

    def test_expire_keeps_a_board_with_a_recent_sent_role(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / L.FILE).write_text(
            f"ashby abridge  # lookalike of S, {ago(70)}\nashby nabla  # lookalike of S, {ago(70)}\n", encoding="utf-8")
        dropped = L.expire(self.state, [(ago(3), "https://jobs.ashbyhq.com/nabla/1111")])
        self.assertEqual(len(dropped), 1)
        self.assertIn("abridge", dropped[0])

    def test_seeds(self):
        rows = [row("One", "Senior PM", "applied"), row("Two", "Senior PM", "applied"),
                row("Two", "Staff PM", "rejected"), row("Int", "Director", "interview"),
                row("Sk", "PM", "skipped: x"), row("Sk", "PM2", "skipped: y")]
        self.assertEqual(L.seeds(rows, self.state), ["Int", "Two"])
        L.add("Int", [], self.reg, self.state, [])
        self.assertEqual(L.seeds(rows, self.state), ["Two"], "searched in the last 8 weeks")


class SkipCommand(unittest.TestCase):
    def test_skip_is_recorded_and_not_an_application(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        cfg = make_cfg(tmp)
        from jobscout.__main__ import main_applied
        self.assertEqual(main_applied(cfg, "", "Acme", "Senior PM", "skipped: requires RCM"), 0)
        led = Ledger(cfg["state_dir"])
        self.assertEqual(led.applied[0]["status"], "skipped: requires RCM")
        self.assertIsNone(led.cooldown("Acme", "Staff PM"), "a skip starts no cooldown")


if __name__ == "__main__":
    unittest.main()
