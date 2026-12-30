"""The Lodelock sender: what it sends and what it never sends. No network."""
import json
import tempfile
import unittest

from jobscout import lodelock
from jobscout.ats import Posting
from tests.support import job, make_cfg


class FakeRegistry:
    def __init__(self, industry=()):
        self.industry = set(industry)

    def in_industry(self, ats, board):
        return (ats, board) in self.industry


def gh(i, title, url=None, company="Tidewater Labs", board="tidewater"):
    return Posting("greenhouse", board, str(i), title, company, "Remote", url or f"https://job-boards.greenhouse.io/{board}/jobs/{i}",
                   posted="2026-12-20", remote=True)


class Sender(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.results = {
            ("greenhouse", "tidewater"): (200, [gh(1, "Senior Data Engineer", "https://www.tidewater.example/careers?gh_jid=1"), gh(2, "Product Designer")]),
            ("ashby", "acmehealth"): (200, [job("a1")]),
            ("lever", "elsewhere"): (200, [gh(3, "Engineer", board="elsewhere", company="Elsewhere")]),
            ("greenhouse", "gone"): (404, []),
            ("workday", "big.wd5.myworkdayjobs.com Careers"): (200, [Posting("workday", "big.wd5.myworkdayjobs.com Careers", "R1", "Director, Product", "Big", "?", "https://big.wd5.myworkdayjobs.com/Careers/job/R1")]),
        }
        self.listed = {("greenhouse", "tidewater"), ("ashby", "acmehealth"), ("workday", "big.wd5.myworkdayjobs.com Careers")}

    def test_items_cover_your_boards_only(self):
        items = lodelock.build_items(self.results, FakeRegistry(), self.listed)
        self.assertEqual([i["board"]["board"] for i in items], ["acmehealth", "tidewater", "big.wd5.myworkdayjobs.com Careers"])
        tide = items[1]
        self.assertEqual(tide["company"], {"name": "Tidewater Labs", "website": "https://tidewater.example"})
        self.assertEqual(tide["roles"][0], {"job_id": "1", "title": "Senior Data Engineer", "url": "https://www.tidewater.example/careers?gh_jid=1",
                                            "location": "Remote", "remote": True, "posted": "2026-12-20"})
        self.assertTrue(tide["complete"])
        self.assertFalse(items[2]["complete"], "a searched Workday board is never a complete list")
        self.assertNotIn("website", items[0]["company"], "a board link is not the company website")
        everything = lodelock.build_items(self.results, FakeRegistry(), self.listed, only_industry=False)
        self.assertEqual(len(everything), 4)

    def test_nothing_about_the_person_is_sent(self):
        sent = []
        cfg = make_cfg(self.tmp, lodelock={"enabled": True, "api": "https://lodelock.test/api/lodelock/v1/intake"}, notify={"to": "me@example.com"})
        def post(url, body, key):
            sent.append(body)
            return 200, {"accepted": 2, "merged": 1, "rejected": 0, "results": []}
        totals = lodelock.send(cfg, self.results, FakeRegistry(), self.listed, log=lambda *_: None, post=post)
        self.assertEqual(totals, {"accepted": 2, "merged": 1, "rejected": 0})
        text = json.dumps(sent)
        for word in ("me@example.com", "profile", "score", "applied", "skip", "shortlist", "description"):
            self.assertNotIn(word, text)
        self.assertEqual(sent[0]["format"], "lodelock-intake/1")
        self.assertEqual(set(sent[0]), {"format", "sent_at", "client", "items"})

    def test_a_failed_send_does_not_stop_the_run(self):
        logs = []
        cfg = make_cfg(self.tmp, lodelock={"enabled": True, "api": "https://lodelock.test/api/lodelock/v1/intake"})
        out = lodelock.send(cfg, self.results, FakeRegistry(), self.listed, log=logs.append, post=lambda *a: (503, None))
        self.assertEqual(out, {})
        self.assertIn("answered 503", logs[0])

    def test_big_sweeps_go_in_chunks(self):
        results = {("greenhouse", f"b{i}"): (200, [gh(1, "Engineer", board=f"b{i}", company=f"Co {i}")]) for i in range(60)}
        calls = []
        cfg = make_cfg(self.tmp, lodelock={"enabled": True, "api": "https://lodelock.test/api/lodelock/v1/intake"})
        lodelock.send(cfg, results, FakeRegistry(), set(results), log=lambda *_: None,
                      post=lambda u, b, k: (calls.append(len(b["items"])), (200, {"accepted": 0}))[1])
        self.assertEqual(calls, [5] * 12)

    def test_a_send_waits_long_enough_for_board_checks(self):
        seen = {}

        class Answer:
            status = 200

            def json(self):
                return {}

        def fake_request(url, data=None, headers=None, method=None, timeout=None):
            seen["timeout"] = timeout
            return Answer()

        real = lodelock.request
        lodelock.request = fake_request
        try:
            lodelock._post("https://lodelock.test/api/lodelock/v1/intake", {}, "")
        finally:
            lodelock.request = real
        self.assertEqual(seen["timeout"], 180)

    def test_no_api_no_send(self):
        logs = []
        cfg = make_cfg(self.tmp, lodelock={"enabled": True})
        self.assertIsNone(lodelock.send(cfg, self.results, FakeRegistry(), self.listed, log=logs.append, post=lambda *a: self.fail("sent")))
        self.assertIn("set [lodelock] api", logs[0])

    def test_off_by_default(self):
        from jobscout.config import DEFAULTS
        self.assertFalse(DEFAULTS["lodelock"]["enabled"])


if __name__ == "__main__":
    unittest.main()
