"""Offline tests: no network. Run with: python -m unittest"""
import tempfile
import unittest

from jobscout import comp
from jobscout.ats import Posting, parse_url, strip_html, _workday_age
from jobscout.config import DEFAULTS
from datetime import date

from jobscout.dedup import Ledger, board_slug, checkin_due, norm, norm_company, role_keys, url_key
from jobscout.filters import Filter


def posting(**kw):
    base = dict(ats="greenhouse", board="acme", job_id="123", title="Senior Product Manager",
                company="Acme", location="San Francisco, CA", url="https://job-boards.greenhouse.io/acme/jobs/1234567")
    base.update(kw)
    return Posting(**base)


class ParseUrl(unittest.TestCase):
    def test_boards(self):
        self.assertEqual(parse_url("https://job-boards.greenhouse.io/abridge/jobs/4451765009"),
                         ("greenhouse", "abridge", "4451765009"))
        self.assertEqual(parse_url("https://job-boards.greenhouse.io/embed/job_app?for=myome&token=4451765009"),
                         ("greenhouse", "myome", "4451765009"))
        self.assertEqual(parse_url("https://jobs.ashbyhq.com/Hippocratic%20AI/0b2f-uuid"),
                         ("ashby", "Hippocratic%20AI", "0b2f-uuid"))
        self.assertEqual(parse_url("https://jobs.lever.co/zapsurgical/abc-123/apply")[:2], ("lever", "zapsurgical"))
        ats, board, jid = parse_url("https://gh.wd1.myworkdayjobs.com/en-US/gh/job/Palo-Alto/Senior-PM_R123")
        self.assertEqual((ats, board, jid), ("workday", "gh.wd1.myworkdayjobs.com gh", "/job/Palo-Alto/Senior-PM_R123"))

    def test_aggregator_and_unknown(self):
        self.assertEqual(parse_url("https://builtin.com/job/pm/123")[0], "aggregator")
        self.assertEqual(parse_url("https://www.linkedin.com/jobs/view/1")[0], "aggregator")
        self.assertEqual(parse_url("https://careers.example.com/jobs/1")[0], "unknown")


class Comp(unittest.TestCase):
    def test_text_ranges(self):
        p = posting(description="... The base pay range for this role is $165,000 - $205,000 per year.")
        self.assertEqual(comp.check(p, 175000), ("STRADDLES", "$165K-$205K"))
        self.assertEqual(comp.check(p, 210000)[0], "BELOW_FLOOR")
        self.assertEqual(comp.check(p, 0)[0], "OK")

    def test_k_and_hourly(self):
        self.assertEqual(comp.ranges("Pay: $180k to $220k"), [(180000.0, 220000.0)])
        self.assertEqual(comp.ranges("$45 - $60 per hour"), [])

    def test_structured(self):
        self.assertEqual(comp.ranges("{'minValue': 182000, 'maxValue': 240000}"), [(182000.0, 240000.0)])
        self.assertEqual(comp.check(posting(), 175000)[0], "NOT_STATED")


class Dedup(unittest.TestCase):
    def test_url_key(self):
        self.assertEqual(url_key("https://job-boards.greenhouse.io/acme/jobs/4451765009?gh_src=x"), "4451765009")
        self.assertEqual(url_key("https://acme.com/careers?gh_jid=4451765009"), "4451765009")
        self.assertEqual(url_key("https://jobs.ashbyhq.com/Unlearn/0B2F1C3D-1111-2222-3333-444455556666"),
                         url_key("https://jobs.ashbyhq.com/unlearn/0b2f1c3d-1111-2222-3333-444455556666/application"))

    def test_checkin_lists_each_pending_application_once(self):
        today = date(2026, 12, 14)
        apps = [{"date": "2026-11-23", "company": "A", "title": "PM", "status": "applied"},       # 21 days
                {"date": "2026-11-17", "company": "B", "title": "PM", "status": "pending"},       # 27 days
                {"date": "2026-11-16", "company": "C", "title": "PM", "status": "applied"},       # 28 days
                {"date": "2026-11-24", "company": "D", "title": "PM", "status": "applied"},       # 20 days
                {"date": "2026-11-20", "company": "E", "title": "PM", "status": "rejected"},
                {"date": "2026-11-20", "company": "F", "title": "PM", "status": "interview 12/01"},
                {"date": "2026-11-20", "company": "G", "title": "PM", "status": "skipped: onsite"},
                {"date": "", "company": "H", "title": "PM", "status": "applied"}]
        self.assertEqual([r[1] for r in checkin_due(apps, today)], ["B", "A"])
        self.assertEqual([r[1] for r in checkin_due(apps, today, window=None)], ["C", "B", "A"])

    def test_norm(self):
        self.assertEqual(norm("Sr. PM, Platform"), norm("Senior Product Manager Platform"))

    def test_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(d)
            p = posting()
            self.assertEqual(led.status(p), "NEW")
            led.record_sent([p])
            self.assertEqual(Ledger(d).status(p), "SEEN")
            led.add_applied("Beta", "Sr. PM")
            self.assertEqual(Ledger(d).status(posting(company="Beta", url="https://x/y")), "APPLIED")


class Repost(unittest.TestCase):
    """The same role under a new job id: a repost, a second board or a renamed board."""
    SENT = dict(ats="ashby", board="acmehealth", company="Acme Health", title="Sr. Product Manager, Payer",
                url="https://jobs.ashbyhq.com/acmehealth/0b2f1c3d-1111-2222-3333-444455556666")

    def ledger(self, d):
        led = Ledger(d)
        led.record_sent([posting(**self.SENT)])
        return Ledger(d)

    def test_norm_company(self):
        self.assertEqual(norm_company("Acme Health, Inc."), "acme")
        self.assertEqual(norm_company("ACME (US) LLC"), "acme")
        self.assertEqual(norm_company("acmehealth"), "acmehealth")

    def test_board_slug(self):
        self.assertEqual(board_slug("https://jobs.lever.co/acme/abc"), "acme")
        self.assertEqual(board_slug("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/X_R1"), "acme")
        self.assertEqual(board_slug("https://careers-acme.icims.com/jobs/1/x/job"), "acme")
        self.assertEqual(board_slug("https://example.com/careers/1"), "")

    def test_role_keys(self):
        self.assertEqual(role_keys("Acme Health", "Sr. PM", self.SENT["url"]),
                         {"acme|senior product manager", "acmehealth|senior product manager"})
        self.assertEqual(role_keys("Acme", "", self.SENT["url"]), set())
        self.assertEqual(role_keys("AB", "PM"), set())  # names under 3 letters are too loose

    def test_new_id_same_board_is_seen(self):
        with tempfile.TemporaryDirectory() as d:
            p = posting(**dict(self.SENT, url="https://jobs.ashbyhq.com/acmehealth/99999999-1111-2222-3333-444455556666"))
            self.assertEqual(self.ledger(d).status(p), "SEEN")

    def test_moved_to_another_system_by_company_name(self):
        with tempfile.TemporaryDirectory() as d:
            p = posting(ats="greenhouse", board="acme", company="Acme Health, Inc.", title="Senior Product Manager - Payer",
                        url="https://job-boards.greenhouse.io/acme/jobs/7654321")
            self.assertEqual(self.ledger(d).status(p), "SEEN")

    def test_board_slug_matches_when_names_differ(self):
        with tempfile.TemporaryDirectory() as d:
            p = posting(ats="lever", board="acmehealth", company="Acmehealth Group", title="Senior PM, Payer",
                        url="https://jobs.lever.co/acmehealth/abcd")
            self.assertEqual(self.ledger(d).status(p), "SEEN")

    def test_other_title_or_company_is_new(self):
        with tempfile.TemporaryDirectory() as d:
            led = self.ledger(d)
            self.assertEqual(led.status(posting(**dict(self.SENT, title="Director of Product",
                             url="https://jobs.ashbyhq.com/acmehealth/x"))), "NEW")
            self.assertEqual(led.status(posting(company="Zenith", title="Senior Product Manager, Payer",
                             url="https://jobs.lever.co/zenith/x")), "NEW")

    def test_repost_of_applied_role(self):
        with tempfile.TemporaryDirectory() as d:
            Ledger(d).add_applied("Acme Health Inc", "Senior Product Manager, Payer", self.SENT["url"])
            p = posting(ats="greenhouse", board="acmehealth", company="Acme Health", title="Sr. PM - Payer",
                        url="https://job-boards.greenhouse.io/acmehealth/jobs/7654321")
            self.assertEqual(Ledger(d).status(p), "APPLIED")


class Filters(unittest.TestCase):
    def test_rules(self):
        s = dict(DEFAULTS["search"], location_include=["San Francisco", "Bay Area"])
        f = Filter(s)
        self.assertIsNone(f.why_not(posting()))
        self.assertEqual(f.why_not(posting(title="Product Marketing Manager")), "title")
        self.assertEqual(f.why_not(posting(location="Austin, TX")), "location")
        self.assertIsNone(f.why_not(posting(location="Remote, US")))
        self.assertEqual(f.why_not(posting(posted="2001-01-01")), "age")
        self.assertIsNone(f.why_not(posting(posted="")))

    def test_title_extra_lifts_the_exclude_for_its_own_words(self):
        f = Filter(DEFAULTS["search"])
        for t in ("Product Engineer", "Founding Product Engineer", "Member of Product Staff, Core Product",
                  "Agent Deployment Lead", "Deployment Strategist", "Head of AI"):
            self.assertTrue(f.title_ok(t), t)
        for t in ("Forward Deployed Engineer", "Solutions Engineer", "Product Engineer, Marketing",
                  "Head of Air Operations", "Product Engineering Manager"):
            self.assertFalse(f.title_ok(t), t)
        self.assertFalse(Filter(dict(DEFAULTS["search"], title_extra=[])).title_ok("Product Engineer"))


class Misc(unittest.TestCase):
    def test_strip_html(self):
        self.assertEqual(strip_html("&lt;p&gt;Hi&lt;/p&gt;<b>there</b>"), "Hi\n there")

    def test_workday_age(self):
        self.assertTrue(_workday_age("Posted Today"))
        self.assertEqual(_workday_age("Posted on a date"), "")


if __name__ == "__main__":
    unittest.main()
