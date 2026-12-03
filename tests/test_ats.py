"""Offline tests for the job-board fetchers: canned answers, no network."""
import json
import unittest
from unittest import mock

from jobscout import ats
from jobscout.ats import fetch_board, parse_url, q
from jobscout.http import Response


class Fake:
    """Stands in for http.request: answers by URL substring, records every URL asked for."""

    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def __call__(self, url, data=None, headers=None, timeout=25, method=None):
        self.urls.append(url)
        for part, answer in self.routes.items():
            if part in url:
                status, body = answer if isinstance(answer, tuple) else (200, answer)
                text = body if isinstance(body, str) else json.dumps(body)
                return Response(status, text, url)
        return Response(404, "", url)


def run(routes, a, board, terms=(), retries=0):
    fake = Fake(routes)
    with mock.patch.object(ats, "request", fake):
        status, jobs = fetch_board(a, board, terms, retries=retries, sleep=lambda s: None)
    return status, jobs, fake.urls


RSS = """<?xml version="1.0"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations"><channel>
<title>Acme Care</title>
<item><title>Senior Product Manager</title><description>&lt;p&gt;Patients first. $180,000 - $220,000&lt;/p&gt;</description>
<pubDate>Wed, 3 Dec 2026 15:44:19 +0100</pubDate>
<link>https://acme.teamtailor.com/jobs/8831837-senior-product-manager</link><remoteStatus>fully</remoteStatus>
<guid>a6703c20-c005-46c5-92ac-2118bbe10562</guid>
<tt:locations><tt:location><tt:name>HQ</tt:name><tt:city>Austin</tt:city></tt:location></tt:locations>
<tt:department>Product</tt:department></item>
</channel></rss>"""

PAYLOCITY = """<html><script>window.pageData = {"ModuleTitle": "Acme Care", "Jobs": [
{"JobId": 4706552, "JobTitle": "Director of Product", "LocationName": "HQ", "PublishedDate": "2026-12-02T16:59:24-06:00",
 "Description": "", "JobLocation": {"City": "Austin", "State": "TX"}, "IsRemote": false}]};</script></html>"""

ICIMS = """<ul><li class="iCIMS_JobCardItem">
<span class="sr-only field-label">Job Locations</span>
<span >
US-TX-Austin</span>
<span class="sr-only field-label">Posted Date</span>
<span title="11/18/2026 3:04 PM">2 weeks ago</span>
<a href="https://careers-acme.icims.com/jobs/16142/senior-product-manager/job?in_iframe=1" class="iCIMS_Anchor">
<h3 >
Senior Product Manager</h3></a>
<div class="col-xs-12 description">Own the roadmap.</div>
</li></ul>"""


class Fetchers(unittest.TestCase):
    def test_slug_is_encoded_once(self):
        self.assertEqual(q("hippocratic ai"), "hippocratic%20ai")
        self.assertEqual(q("Hippocratic%20AI"), "Hippocratic%20AI")
        _, _, urls = run({"ashbyhq": {"jobs": []}}, "ashby", "hippocratic ai")
        self.assertIn("/job-board/hippocratic%20ai?", urls[0])

    def test_greenhouse_uses_first_published(self):
        body = {"jobs": [{"id": 1, "title": "PM", "location": {"name": "Remote"}, "absolute_url": "u",
                          "first_published": "2026-10-01T00:00:00Z", "updated_at": "2026-12-01T00:00:00Z",
                          "requisition_id": "R-9"}]}
        st, jobs, _ = run({"boards-api.greenhouse.io": body}, "greenhouse", "acme")
        self.assertEqual((st, jobs[0].posted, jobs[0].remote), (200, "2026-10-01", True))
        self.assertEqual(jobs[0].extra["requisition_id"], "R-9")

    def test_smartrecruiters(self):
        body = {"totalFound": 1, "content": [{"id": "744000165109909", "name": "Senior Product Manager",
                "company": {"name": "Acme Care"}, "releasedDate": "2026-12-03T18:43:27.683Z",
                "location": {"city": "Austin", "region": "TX", "country": "us", "remote": True},
                "function": {"label": "Product"}}]}
        st, jobs, _ = run({"api.smartrecruiters.com": body}, "smartrecruiters", "AcmeCare")
        p = jobs[0]
        self.assertEqual((p.job_id, p.company, p.posted, p.remote), ("744000165109909", "Acme Care", "2026-12-03", True))
        self.assertEqual(p.url, "https://jobs.smartrecruiters.com/AcmeCare/744000165109909")
        self.assertEqual(parse_url(p.url), ("smartrecruiters", "AcmeCare", "744000165109909"))

    def test_rippling(self):
        body = {"totalPages": 1, "items": [{"id": "ae2c5f14", "name": "Product Lead",
                "url": "https://ats.rippling.com/acme/jobs/ae2c5f14", "department": {"name": "Product"},
                "locations": [{"name": "Austin, TX", "workplaceType": "REMOTE"}]}]}
        st, jobs, _ = run({"ats.rippling.com": body}, "rippling", "acme")
        self.assertEqual((jobs[0].job_id, jobs[0].remote, jobs[0].department), ("ae2c5f14", True, "Product"))
        self.assertEqual(parse_url(jobs[0].url), ("rippling", "acme", "ae2c5f14"))

    def test_teamtailor_rss(self):
        st, jobs, urls = run({"acme.teamtailor.com/jobs.rss": RSS}, "teamtailor", "acme")
        p = jobs[0]
        self.assertEqual(urls[0], "https://acme.teamtailor.com/jobs.rss")
        self.assertEqual((p.job_id, p.company, p.posted, p.remote), ("8831837", "Acme Care", "2026-12-03", True))
        self.assertIn("$180,000", p.description)
        self.assertEqual(parse_url(p.url), ("teamtailor", "acme.teamtailor.com", "8831837"))

    def test_teamtailor_not_rss_is_gone(self):
        self.assertEqual(run({"jobs.rss": "<html>not a board</html>"}, "teamtailor", "acme")[0], 404)

    def test_paylocity_page_data(self):
        st, jobs, _ = run({"Jobs/All/abc": PAYLOCITY}, "paylocity", "abc")
        p = jobs[0]
        self.assertEqual((p.job_id, p.company, p.location, p.posted), ("4706552", "Acme Care", "Austin, TX, HQ", "2026-12-02"))
        self.assertEqual(parse_url(p.url), ("paylocity", "", "4706552"))
        # An unknown board redirects to a page without pageData.
        self.assertEqual(run({"Jobs/All/abc": "<html>Job Not Found</html>"}, "paylocity", "abc")[0], 404)

    def test_icims_search_page(self):
        st, jobs, urls = run({"careers-acme.icims.com": ICIMS}, "icims", "acme", ("product manager",))
        p = jobs[0]
        self.assertIn("searchKeyword=product%20manager", urls[0])
        self.assertEqual((p.job_id, p.title, p.location, p.posted), ("16142", "Senior Product Manager", "US-TX-Austin", "2026-11-18"))
        self.assertEqual(p.url, "https://careers-acme.icims.com/jobs/16142/senior-product-manager/job")
        self.assertEqual(parse_url(p.url), ("icims", "careers-acme.icims.com", "16142"))


class Status(unittest.TestCase):
    def test_gone_rate_limited_and_error(self):
        self.assertEqual(run({"greenhouse": (404, "")}, "greenhouse", "x")[0], 404)
        self.assertEqual(run({"greenhouse": (403, "")}, "greenhouse", "x")[0], 404)
        self.assertEqual(run({"greenhouse": (429, "")}, "greenhouse", "x")[0], 429)
        self.assertEqual(run({"greenhouse": (0, "timeout")}, "greenhouse", "x")[0], -1)
        self.assertEqual(run({"greenhouse": (200, "not json")}, "greenhouse", "x")[0], -1)
        self.assertEqual(run({"lever": {"ok": False}}, "lever", "x")[0], 404)  # Lever: error object, not 404

    def test_retry_after_429(self):
        answers = [Response(429, "", "u"), Response(200, json.dumps({"jobs": []}), "u")]
        with mock.patch.object(ats, "request", lambda *a, **k: answers.pop(0)):
            self.assertEqual(fetch_board("greenhouse", "x", retries=2, sleep=lambda s: None), (200, []))


if __name__ == "__main__":
    unittest.main()
