import unittest
from datetime import date, timedelta
from unittest.mock import Mock, patch

import scraper
import sources

TODAY = date(2026, 12, 12)


def posting(**overrides):
    base = {
        "id": "greenhouse_acme_1",
        "role": "Software Engineering Intern",
        "company": "Acme",
        "link": "https://job-boards.greenhouse.io/acme/jobs/1",
        "location": "London, United Kingdom",
        "country": "",
        "posted": TODAY - timedelta(days=2),
    }
    return {**base, **overrides}


class FilterTests(unittest.TestCase):
    def test_student_roles(self):
        for title in (
            "Software Engineering Intern",
            "2027 Summer Internship - Technology",
            "Data Science Industrial Placement (12 months)",
            "Technology Spring Insight Week",
            "Summer Analyst - Engineering",
        ):
            self.assertTrue(sources.is_student_role(title), title)
        self.assertTrue(sources.is_student_role("Product Manager Intern"))
        self.assertTrue(sources.is_student_role("Member of Technical Staff Intern"))
        for title in (
            "Internal Audit Manager",
            "International Sales Lead",
            "Senior Software Engineer",
            "Early Careers Recruiter (Internships)",
            "Internship Programme Manager",
            "Software Engineering Degree Apprentice",
        ):
            self.assertFalse(sources.is_student_role(title), title)

    def test_tech_roles(self):
        for title in (
            "Software Engineering Intern",
            "Cyber Security Research Placement",
            "Quant Trading Intern",
            "IT Placement",
            "Mechanical Engineering Placement - Digital Twin Software",
        ):
            self.assertTrue(sources.is_tech_role(title), title)
        for title in (
            "Marketing & Communications Industrial Placement",
            "Mechanical Engineering Placement",
            "Supply Chain Intern",
        ):
            self.assertFalse(sources.is_tech_role(title), title)

    def test_uk_locations(self):
        self.assertTrue(sources.is_uk("London"))
        self.assertTrue(sources.is_uk("Cambridge, England"))
        self.assertTrue(sources.is_uk("", "GB"))
        self.assertTrue(sources.is_uk("New York; London"))
        self.assertTrue(sources.is_uk("DUNDEE, GBR"))
        self.assertTrue(sources.is_uk("Remote in UK"))
        self.assertTrue(sources.is_uk("UK- Edinburgh - 19A Canning St"))
        self.assertTrue(sources.is_uk("Austin, TX; London"))
        self.assertFalse(sources.is_uk("New York, NY"))
        self.assertFalse(sources.is_uk("Cambridge, MA"))
        self.assertFalse(sources.is_uk("Birmingham, AL"))
        self.assertFalse(sources.is_uk("Rochester, NY"))
        self.assertFalse(sources.is_uk("Chesterfield, MO"))
        self.assertFalse(sources.is_uk("Exeter, NH"))
        self.assertFalse(sources.is_uk("London, ON, Canada"))
        self.assertFalse(sources.is_uk("Dublin, Ireland"))
        self.assertTrue(sources.is_uk("Belfast, Northern Ireland"))

    def test_simplify_rows_still_drop_apprenticeships_and_business_roles(self):
        def simplify(title):
            return posting(role=title, student=True, tech=True)
        self.assertTrue(sources._wanted(simplify("Intern")))
        self.assertTrue(sources._wanted(simplify("Software Engineer Intern")))
        self.assertFalse(sources._wanted(simplify("Software Development Engineer Apprentice")))
        self.assertFalse(sources._wanted(simplify("PhD Quantitative Research Intern")))
        self.assertFalse(sources._wanted(simplify("Supply Chain & Logistics Industrial Placement Intern")))
        self.assertFalse(sources._wanted(simplify("Key Account Intern")))


class UrlTests(unittest.TestCase):
    def test_greenhouse_spellings_match(self):
        a = sources.canonical_url(
            "https://job-boards.eu.greenhouse.io/imc/jobs/4667854101?utm_source=Trackr&gh_src=Trackr"
        )
        b = sources.canonical_url("https://boards.greenhouse.io/imc/jobs/4667854101")
        self.assertEqual(a, b)

    def test_tracking_parameters_are_dropped(self):
        self.assertEqual(
            sources.canonical_url("https://jobs.lever.co/acme/abc/?utm_source=Trackr&lever-source=Trackr"),
            sources.canonical_url("https://jobs.lever.co/acme/abc"),
        )

    def test_workday_locale_and_details_paths_match(self):
        a = sources.canonical_url(
            "https://ag.wd3.myworkdayjobs.com/en-US/Airbus/details/Data-Placement_JR10427455?q=x"
        )
        b = sources.canonical_url(
            "https://ag.wd3.myworkdayjobs.com/Airbus/job/Newport/Data-Placement_JR10427455"
        )
        self.assertEqual(a, b)

    def test_title_key_keeps_the_year(self):
        self.assertNotEqual(
            sources.title_key("Acme Ltd", "2027 Summer Internship"),
            sources.title_key("Acme", "2028 Summer Internship"),
        )
        self.assertEqual(
            sources.title_key("Acme Ltd", "Software  Intern"),
            sources.title_key("ACME", "software intern"),
        )

    def test_sent_keys_expire(self):
        import json, os, tempfile
        old = (date.today() - timedelta(days=sources.SENT_KEY_DAYS + 5)).isoformat()
        new = date.today().isoformat()
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "state.json")
            with open(path, "w") as fh:
                json.dump({"sent_keys": {"url:old": old, "url:new": new}}, fh)
            self.assertEqual(sources.load_state(path)["sent_keys"], {"url:new": new})
            with open(path, "w") as fh:
                json.dump({"sent_keys": ["url:legacy"]}, fh)
            self.assertIn("url:legacy", sources.load_state(path)["sent_keys"])

    def test_board_discovery(self):
        cases = {
            "https://boards.greenhouse.io/embed/job_app?for=gsacapital&token=1": "greenhouse:gsacapital",
            "https://job-boards.eu.greenhouse.io/baringa/jobs/5028472101": "greenhouse:baringa",
            "https://jobs.eu.lever.co/cirrus/8a27": "lever:cirrus",
            "https://jobs.ashbyhq.com/Talos-Trading/42cad756": "ashby:talos-trading",
            "https://jobs.smartrecruiters.com/LegalAndGeneral/744000114718136-intern": "smartrecruiters:legalandgeneral",
            "https://apply.workable.com/cogna/j/45A6283F88/": "workable:cogna",
            "https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/x_JR1": "workday:ag.wd3.myworkdayjobs.com:Airbus",
            "https://dnn.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/Nationwide/job/6505":
                "oracle:dnn.fa.em2.oraclecloud.com:Nationwide",
        }
        for url, expected in cases.items():
            board = sources.board_from_url(url)
            self.assertIsNotNone(board, url)
            self.assertEqual(sources.board_id(board), expected)
        self.assertEqual(
            sources.board_from_url("https://jobs.eu.lever.co/cirrus/8a27")["region"], "eu"
        )
        self.assertIsNone(sources.board_from_url("https://www.janestreet.com/join"))


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.state = {
            "boards": {"greenhouse:acme": {"ats": "greenhouse", "token": "acme",
                                           "company": "Acme", "baselined": "2026-12-01"}},
            "seen": [], "sent_keys": {}, "simplify_baselined": "2026-12-01",
        }
        patcher = patch("sources.fetch_simplify", return_value=[])
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_collect(self, postings):
        with patch.dict(sources.FETCHERS, {"greenhouse": Mock(return_value=postings)}):
            return sources.collect(self.state, TODAY)

    def test_new_uk_tech_internship_is_fresh(self):
        fresh, backlog = self.run_collect([posting()])
        self.assertEqual([job["id"] for job in fresh], ["greenhouse_acme_1"])
        self.assertEqual(fresh[0]["source"], "greenhouse")
        self.assertEqual(backlog, [])

    def test_unwanted_roles_are_ignored(self):
        fresh, _ = self.run_collect([
            posting(id="a", role="Senior Software Engineer"),
            posting(id="b", location="Austin, TX"),
            posting(id="c", role="Marketing Intern"),
        ])
        self.assertEqual(fresh, [])

    def test_stale_posting_is_marked_seen_silently(self):
        fresh, _ = self.run_collect([posting(posted=TODAY - timedelta(days=90))])
        self.assertEqual(fresh, [])
        self.assertIn("greenhouse_acme_1", self.state["seen"])

    def test_first_poll_of_a_board_goes_to_the_digest(self):
        del self.state["boards"]["greenhouse:acme"]["baselined"]
        fresh, backlog = self.run_collect([
            posting(id="new"),
            posting(id="old", role="Data Intern", posted=TODAY - timedelta(days=60)),
        ])
        self.assertEqual(fresh, [])
        self.assertEqual([job["id"] for job in backlog], ["new"])
        self.assertIn("old", self.state["seen"])
        self.assertEqual(self.state["boards"]["greenhouse:acme"]["baselined"], TODAY.isoformat())

    def test_failed_first_poll_does_not_baseline(self):
        del self.state["boards"]["greenhouse:acme"]["baselined"]
        with patch.dict(sources.FETCHERS, {"greenhouse": Mock(side_effect=sources.BoardNotFound("x"))}):
            sources.collect(self.state, TODAY)
        board = self.state["boards"]["greenhouse:acme"]
        self.assertNotIn("baselined", board)
        self.assertEqual(board["not_found_runs"], 1)

    def test_board_is_disabled_after_repeated_not_found(self):
        self.state["boards"]["greenhouse:acme"]["not_found_runs"] = sources.MAX_NOT_FOUND_RUNS - 1
        with patch.dict(sources.FETCHERS, {"greenhouse": Mock(side_effect=sources.BoardNotFound("x"))}):
            sources.collect(self.state, TODAY)
        self.assertEqual(self.state["boards"]["greenhouse:acme"]["disabled"], "not found")

    @patch("sources.time.sleep")
    def test_rate_limit_backs_off_once_then_stops_that_ats(self, sleep):
        self.state["boards"] = {
            f"greenhouse:b{i}": {"ats": "greenhouse", "token": f"b{i}", "baselined": "x"}
            for i in range(4)
        }
        fetch = Mock(side_effect=[sources.RateLimited("x"), [posting()],
                                  sources.RateLimited("x"), sources.RateLimited("x"),
                                  sources.RateLimited("x"), sources.RateLimited("x")])
        with patch.dict(sources.FETCHERS, {"greenhouse": fetch}):
            fresh, _ = sources.collect(self.state, TODAY)
        self.assertEqual(len(fresh), 1)
        # b0 recovers on retry; b1 and b2 fail twice each; b3 is skipped.
        self.assertEqual(fetch.call_count, 6)
        sleep.assert_any_call(sources.RATE_LIMIT_BACKOFF)

    def test_discovery_adds_each_board_once(self):
        state = sources.load_state("/nonexistent/state.json")
        added = sources.discover_boards(state, [
            ("https://jobs.ashbyhq.com/acme/1", "Acme"),
            ("https://jobs.ashbyhq.com/acme/2", "Acme"),
            ("https://example.com/careers", "Other"),
        ])
        self.assertEqual(added, 1)
        self.assertEqual(state["boards"]["ashby:acme"]["company"], "Acme")


class RunDedupeTests(unittest.TestCase):
    def setUp(self):
        self.saved_state = None
        self.state = {"boards": {}, "seen": [], "sent_keys": {}, "simplify_baselined": "x"}
        self.trackr_job = {
            "id": "trackr_1", "role": "Software Engineering Intern", "company": "Acme",
            "link": "https://boards.greenhouse.io/acme/jobs/1?utm_source=Trackr",
            "label": "Internship", "emoji": "🆕", "opening_date": "2026-12-10",
        }
        self.direct_job = sources._to_job(posting(), "greenhouse")
        for patcher in (
            patch("scraper.sources.load_state", side_effect=lambda: self.state),
            patch("scraper.sources.save_state", side_effect=self._save),
            patch("scraper.save_seen_jobs"),
            patch("scraper._record_api_recovery"),
            patch("scraper._is_active", return_value=True),
            patch("scraper.time.sleep"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _save(self, state):
        self.saved_state = state

    @patch("scraper.send_telegram_message", return_value=True)
    @patch("scraper.load_seen_jobs", return_value=[])
    def test_role_on_trackr_and_direct_is_sent_once(self, load, send):
        with patch("scraper.scrape_trackr", return_value=[self.trackr_job]), \
             patch("scraper._scrape_direct", return_value=([self.direct_job], [])):
            scraper.run()
        send.assert_called_once()
        self.assertNotIn("Found directly", send.call_args.args[0])
        self.assertIn("greenhouse_acme_1", self.saved_state["seen"])

    @patch("scraper.send_telegram_message", return_value=True)
    @patch("scraper.load_seen_jobs", return_value=[])
    def test_direct_find_blocks_the_later_trackr_alert(self, load, send):
        with patch("scraper.scrape_trackr", return_value=[]), \
             patch("scraper._scrape_direct", return_value=([self.direct_job], [])):
            scraper.run()
        self.assertIn("Found directly", send.call_args.args[0])
        self.assertIn("📍 London, United Kingdom", send.call_args.args[0])

        send.reset_mock()
        self.state = self.saved_state
        with patch("scraper.scrape_trackr", return_value=[self.trackr_job]), \
             patch("scraper._scrape_direct", return_value=([], [])):
            scraper.run()
        send.assert_not_called()

    @patch("scraper.send_telegram_message", return_value=True)
    @patch("scraper.load_seen_jobs", return_value=[])
    def test_trackr_outage_still_sends_direct_alerts_then_fails(self, load, send):
        with patch("scraper.scrape_trackr", side_effect=scraper.TrackrApiError(["down"])), \
             patch("scraper._record_api_failure") as failure, \
             patch("scraper._scrape_direct", return_value=([self.direct_job], [])):
            with self.assertRaises(scraper.TrackrApiError):
                scraper.run()
        failure.assert_called_once()
        send.assert_called_once()
        self.assertIn("greenhouse_acme_1", self.saved_state["seen"])

    @patch("scraper.send_telegram_message", return_value=True)
    @patch("scraper.load_seen_jobs", return_value=[])
    def test_backlog_goes_in_one_digest(self, load, send):
        backlog = [
            sources._to_job(posting(id=f"gh_{i}", role=f"Software Intern {i}",
                                    link=f"https://boards.greenhouse.io/acme/jobs/{i}"), "greenhouse")
            for i in range(5)
        ]
        with patch("scraper.scrape_trackr", return_value=[]), \
             patch("scraper._scrape_direct", return_value=([], backlog)):
            scraper.run()
        send.assert_called_once()
        self.assertIn("Catch-up", send.call_args.args[0])
        self.assertEqual(send.call_args.args[0].count("<a href="), 5)
        self.assertTrue({f"gh_{i}" for i in range(5)} <= set(self.saved_state["seen"]))

    def test_long_digest_is_split_under_telegram_limit(self):
        jobs = [
            sources._to_job(posting(id=str(i), role=f"Software Engineering Intern {i} " + "x" * 60,
                                    link=f"https://boards.greenhouse.io/acme/jobs/{i}"), "greenhouse")
            for i in range(120)
        ]
        messages = scraper.format_digest(jobs)
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(len(message) <= 4096 for message in messages))
        self.assertEqual(sum(message.count("<a href=") for message in messages), 120)


if __name__ == "__main__":
    unittest.main()
