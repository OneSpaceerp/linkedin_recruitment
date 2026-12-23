"""Pure-Python tests of the LinkedIn protocol layer. Run without a bench:

    python -m unittest discover -s linkedin_recruitment/tests -t .

DocType behaviour is tested on a bench with `bench --site test_site run-tests --app linkedin_recruitment`.
"""

import hashlib
import hmac
import json
import unittest
from datetime import UTC, datetime, timedelta

from linkedin_recruitment.linkedin import applications as A
from linkedin_recruitment.linkedin import branding, csv_import
from linkedin_recruitment.linkedin import payloads as P
from linkedin_recruitment.linkedin import posting as M
from linkedin_recruitment.linkedin import signatures as S
from linkedin_recruitment.linkedin.client import LinkedInAPIError, LinkedInClient

LONG = "<p>We are looking for a passionate engineer to design, build and run the services that power our hiring products.</p>"

JOB = {
    "external_id": "acme-HR-OPN-2026-0001",
    "title": "Software Engineer",
    "description": LONG,
    "apply_url": "https://hr.example.com/jobs/acme/software-engineer",
    "location": "Cairo, Egypt",
    "employment_status": "FULL_TIME",
    "workplace_type": "Hybrid",
    "experience_level": "MID_SENIOR_LEVEL",
    "listing_type": "BASIC",
    "job_functions": ["eng", "it"],
    "industries": ["4", "urn:li:industry:96"],
}
COMPANY = {"company_id": "12345678"}

# Sample payload from LinkedIn's "Receive job applications" page (Apply Connect)
APPLICATION = {
    "type": "EXPORT_JOB_APPLICATION",
    "externalJobId": "acme-HR-OPN-2026-0001",
    "jobApplicationId": "urn:li:jobApplication:12345678",
    "jobApplicant": "urn:li:person:abc123",
    "appliedAt": 1602137400011,
    "applicantSkills": [{"skillUrn": "urn:li:skill:12345", "skillName": "Java", "jobMatched": True,
                         "assessmentVerified": True}],
    "questionResponses": {
        "resumeQuestionResponses": {"resumeQuestionAnswer": {"mediaUrl": "https://www.linkedin.com/ambry/?x=1",
                                                             "mediaUrn": "urn:li:media:AgAAA"}},
        "contactInformationQuestionResponses": {
            "firstNameAnswer": {"value": "First"}, "lastNameAnswer": {"value": "Last"},
            "emailAnswer": {"value": "Applicant@LinkedIn.com"},
            "cellphoneNumberQuestionAnswer": {"countryCode": "20", "nationalNumber": "1001234567"},
        },
        "voluntarySelfIdentificationQuestionResponses": {"disabilityAnswer": "NO", "genderAnswer": "MALE",
                                                         "raceAnswer": "ASIAN", "veteranStatusAnswer": "NOT_PROTECTED_VETERAN"},
        "educationQuestionResponses": {"educationExperienceQuestionSetResponses": [{"school": {"value": "UC Berkeley"}}]},
        "workQuestionResponses": {"workExperienceQuestionSetResponses": [
            {"company": {"value": "LinkedIn"}, "title": {"value": "Software Engineer"}}]},
        "locationAnswer": {"locationStateAnswer": "San Francisco, California, United States",
                           "locationCityAnswer": "San Francisco", "locationCountryAnswer": "US"},
        "additionalQuestionResponses": {"customQuestionSetResponses": [{"customQuestionResponses": [
            {"questionIdentifier": "question1", "answer": {"multipleChoiceAnswerValue": {"symbolicNames": ["right"]}}}]}]},
    },
}


class TestJobPayload(unittest.TestCase):
    def test_full_element(self):
        el = P.job_posting_element(JOB, COMPANY, "CREATE", now=datetime(2026, 11, 19, tzinfo=UTC))
        self.assertEqual(el["externalJobPostingId"], "acme-HR-OPN-2026-0001")
        self.assertEqual(el["jobPostingOperationType"], "CREATE")
        self.assertEqual(el["company"], "urn:li:company:12345678")
        self.assertEqual(el["workplaceTypes"], ["hybrid"])
        self.assertEqual(el["industries"], ["urn:li:industry:4", "urn:li:industry:96"])
        self.assertEqual(el["jobFunctions"], ["eng", "it"])
        self.assertEqual(el["listedAt"], 1795046400000)  # 2026-11-19T00:00Z
        self.assertNotIn("onsiteApplyConfiguration", el)

    def test_onsite_is_default_and_omitted(self):
        el = P.job_posting_element({**JOB, "workplace_type": "On-site"}, COMPANY)
        self.assertNotIn("workplaceTypes", el)

    def test_integration_context_wins(self):
        el = P.job_posting_element(JOB, {"integration_context": "urn:li:organization:1", "company_id": "2"})
        self.assertEqual(el["integrationContext"], "urn:li:organization:1")
        self.assertNotIn("company", el)

    def test_listed_at_never_in_future(self):
        now = datetime(2026, 1, 1, tzinfo=UTC)
        el = P.job_posting_element({**JOB, "listed_at": now + timedelta(days=3)}, COMPANY, now=now)
        self.assertEqual(el["listedAt"], P.epoch_ms(now))

    def test_problems_are_all_reported(self):
        bad = {**JOB, "title": "", "description": "<p>short</p>", "location": "", "apply_url": "jobs/1",
               "listing_type": "PREMIUM", "job_functions": ["a", "b", "c", "d"]}
        with self.assertRaises(P.PayloadError) as ctx:
            P.job_posting_element(bad, {})
        text = " ".join(ctx.exception.problems)
        for expected in ("Job Title", "100 characters", "location", "apply URL", "contract URN", "three", "Organization ID"):
            self.assertIn(expected, text)

    def test_apply_connect_needs_https(self):
        job = {**JOB, "apply_connect": {"webhook_url": "http://insecure.example.com/hook"}}
        self.assertTrue(any("HTTPS" in p for p in P.validate_job(job, COMPANY)))
        job["apply_connect"]["webhook_url"] = "https://hr.example.com/api/method/x"
        el = P.job_posting_element(job, COMPANY)
        self.assertEqual(el["onsiteApplyConfiguration"]["jobApplicationWebhookUrl"], "https://hr.example.com/api/method/x")
        self.assertEqual(el["onsiteApplyConfiguration"]["questions"]["resumeQuestions"]["resumeQuestionRequirement"], "REQUIRED")

    def test_employment_status_mapping(self):
        cases = {"Full-time": "FULL_TIME", "Part-time": "PART_TIME", "Intern": "INTERNSHIP", "Apprentice": "INTERNSHIP",
                 "Contract": "CONTRACT", "Probation": "FULL_TIME", "Piecework": "CONTRACT", "Something": "OTHER",
                 None: "FULL_TIME", "FULL_TIME": "FULL_TIME"}
        for given, expected in cases.items():
            self.assertEqual(P.employment_status(given), expected, given)

    def test_clean_description(self):
        html = ('<div style="color:red" class="x"><h2>About</h2><p onclick="x()">Hello <b>team</b> &amp; '
                '<span>friends</span></p><script>alert(1)</script><style>p{}</style><ul><li a="1">One</li></ul></div>')
        clean = P.clean_description(html)
        self.assertEqual(clean, "<p><b>About</b></p><p>Hello <b>team</b> &amp; friends</p><ul><li>One</li></ul>")
        self.assertNotIn("style", clean)
        self.assertNotIn("alert", clean)

    def test_batch_response(self):
        body = {"elements": [
            {"id": "urn:li:simpleJobPostingTask:1", "entity": {"externalJobPostingId": "a"}, "status": 202},
            {"error": {"code": "ERROR_INVALID_LISTED_AT_FIELD", "message": "future", "status": 400,
                       "errorDetails": {"externalJobPostingId": "b"}}, "status": 400},
        ]}
        ok, bad = P.parse_batch_response(body)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["task_urn"], "urn:li:simpleJobPostingTask:1")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["external_id"], "b")
        self.assertIn("ERROR_INVALID_LISTED_AT_FIELD", bad["error"])

    def test_task_summary(self):
        body = {"results": {
            "urn:li:simpleJobPostingTask:x-1": {"id": "urn:li:simpleJobPostingTask:x-1", "status": "SUCCEEDED",
                                                "jobPosting": "urn:li:jobPosting:4215800322", "externalJobPostingId": "a"},
            "urn:li:simpleJobPostingTask:x-2": {"id": "urn:li:simpleJobPostingTask:x-2", "status": "FAILED",
                                                "errorMessage": "missing location", "externalJobPostingId": "a"},
        }, "statuses": {}, "errors": {}}
        state, urn, error = P.summarise_tasks(P.parse_task_results(body))
        self.assertEqual(state, "succeeded")
        self.assertEqual(urn, "urn:li:jobPosting:4215800322")
        self.assertEqual(error, "missing location")
        self.assertEqual(P.job_url(urn), "https://www.linkedin.com/jobs/view/4215800322/")
        self.assertEqual(P.summarise_tasks([{"status": "IN_PROGRESS", "error": "", "job_posting_urn": ""}])[0], "pending")
        self.assertEqual(P.summarise_tasks([{"status": "FAILED", "error": "", "job_posting_urn": ""}])[0], "failed")


class TestPostPayload(unittest.TestCase):
    def test_article_post(self):
        body = P.post_payload("urn:li:organization:5515715", "We're hiring (2 roles) #now", link="https://x.io/j",
                              title="Engineer", description="<p>Great <b>team</b></p>", tags="hiring, Cairo jobs, #Hiring")
        self.assertEqual(body["commentary"], "We're hiring \\(2 roles\\) #now\n\n#hiring #CairoJobs")
        self.assertEqual(body["content"]["article"], {"source": "https://x.io/j", "title": "Engineer",
                                                      "description": "Great team"})
        self.assertEqual(body["distribution"]["feedDistribution"], "MAIN_FEED")
        self.assertEqual(body["lifecycleState"], "PUBLISHED")

    def test_post_validation(self):
        with self.assertRaises(P.PayloadError):
            P.post_payload("urn:li:company:1", "")
        with self.assertRaises(P.PayloadError):
            P.post_payload("urn:li:person:abc", "x" * 3001)


class TestSignatures(unittest.TestCase):
    secret = "s3cr3t"

    def test_challenge(self):
        expected = hmac.new(b"s3cr3t", b"890e4665-4dfe-4ab1-b689-ed553bceeed0", hashlib.sha256).hexdigest()
        body = S.challenge_body("890e4665-4dfe-4ab1-b689-ed553bceeed0", self.secret)
        self.assertEqual(body["challengeResponse"], expected)
        self.assertEqual(body["challengeCode"], "890e4665-4dfe-4ab1-b689-ed553bceeed0")

    def test_signature_with_and_without_prefix(self):
        raw = json.dumps(APPLICATION).encode()
        digest = hmac.new(b"s3cr3t", b"hmacsha256=" + raw, hashlib.sha256).hexdigest()
        self.assertTrue(S.verify_signature(raw, digest, self.secret))
        self.assertTrue(S.verify_signature(raw, "hmacsha256=" + digest, self.secret))
        self.assertTrue(S.verify_signature(raw, digest.upper(), self.secret))
        self.assertFalse(S.verify_signature(raw + b" ", digest, self.secret))
        self.assertFalse(S.verify_signature(raw, digest, "other"))
        self.assertFalse(S.verify_signature(raw, "", self.secret))
        self.assertTrue(S.verify_any(raw, digest, ["", "old", self.secret]))


class TestApplications(unittest.TestCase):
    def test_parse_sample(self):
        a = A.parse(APPLICATION)
        self.assertEqual(a["applicant_name"], "First Last")
        self.assertEqual(a["email"], "applicant@linkedin.com")
        self.assertEqual(a["phone"], "+20 1001234567")
        self.assertEqual(a["location"], "San Francisco, California, United States, US")
        self.assertEqual(a["resume_url"], "https://www.linkedin.com/ambry/?x=1")
        self.assertEqual(a["work_history"], ["Software Engineer at LinkedIn"])
        self.assertEqual(a["education"], ["UC Berkeley"])
        self.assertEqual(a["skills"], ["Java"])
        self.assertEqual(a["answers"], [{"section": "Additional", "question": "question1", "answer": "right"}])
        self.assertEqual(a["applied_at"], datetime(2020, 10, 8, 6, 10, 0, 11000))

    def test_redact_removes_self_identification(self):
        clean = A.redact(APPLICATION)
        text = json.dumps(clean)
        for value in ("MALE", "ASIAN", "NOT_PROTECTED_VETERAN"):
            self.assertNotIn(value, text)
        self.assertIn("applicant@linkedin.com".lower(), text.lower())
        self.assertIn("NOT_PROTECTED_VETERAN", json.dumps(APPLICATION))  # original untouched

    def test_missing_contact(self):
        broken = json.loads(json.dumps(APPLICATION))
        del broken["questionResponses"]["contactInformationQuestionResponses"]["emailAnswer"]
        with self.assertRaises(ValueError):
            A.parse(broken)
        with self.assertRaises(ValueError):
            A.parse({**APPLICATION, "type": "SOMETHING_ELSE"})

    def test_delivery_error(self):
        self.assertEqual(A.delivery_error("JOB_POSTING_CLOSED"), {"errors": [{"errorCode": "JOB_POSTING_CLOSED"}]})
        self.assertEqual(A.delivery_error("NOPE")["errors"][0]["errorCode"], "OTHER")


class TestCsvImport(unittest.TestCase):
    def test_aliases_and_dedupe(self):
        text = ("\ufeffFirst Name;Last Name;Email Address;Phone Number;Profile URL;Current Title\n"
                "Mona;Saleh;MONA@example.com;+20 100 000;linkedin.com/in/mona;Engineer\n"
                ";;not-an-email;;;\n"
                "Mona;S;mona@example.com;;;\n")
        rows, problems = csv_import.parse_rows(text.encode("utf-8"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["applicant_name"], "Mona Saleh")
        self.assertEqual(rows[0]["email"], "mona@example.com")
        self.assertEqual(rows[0]["profile_url"], "https://linkedin.com/in/mona")
        self.assertEqual(rows[0]["headline"], "Engineer")
        self.assertEqual(len(problems), 2)

    def test_no_email_column(self):
        rows, problems = csv_import.parse_rows("Name,Phone\nA,1\n")
        self.assertEqual(rows, [])
        self.assertIn("No email column", problems[0])


class FakeResponse:
    def __init__(self, status, body=None, headers=None, content=b""):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = json.dumps(body) if body is not None else ""
        self._content = content

    def json(self):
        return self._body

    def iter_content(self, size):
        yield self._content

    def close(self):
        pass


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class TestClient(unittest.TestCase):
    def make(self, responses):
        logs = []
        session = FakeSession(responses)
        client = LinkedInClient("id", "secret", session=session, logger=logs.append, sleep=lambda s: None)
        return client, session, logs

    def test_retries_then_succeeds(self):
        client, session, logs = self.make([
            FakeResponse(429, {"message": "slow down"}, {"Retry-After": "1"}),
            ConnectionError("reset"),
            FakeResponse(200, {"elements": [{"id": "urn:li:simpleJobPostingTask:1", "status": 202}]}),
        ])
        body = client.submit_job_postings("tok", [{"x": 1}])
        self.assertEqual(body["elements"][0]["status"], 202)
        self.assertEqual(len(session.calls), 3)
        _method, url, kw = session.calls[-1]
        self.assertEqual(url, "https://api.linkedin.com/rest/simpleJobPostings")
        self.assertEqual(kw["headers"]["X-Restli-Method"], "batch_create")
        self.assertEqual(kw["headers"]["LinkedIn-Version"], "202604")
        self.assertNotIn("X-Restli-Protocol-Version", kw["headers"])
        self.assertEqual([entry["attempt"] for entry in logs], [1, 2, 3])

    def test_error_is_raised_with_details(self):
        client, _, _ = self.make([FakeResponse(403, {"message": "Not enough permissions", "status": 403},
                                               {"x-li-uuid": "req-1"})])
        with self.assertRaises(LinkedInAPIError) as ctx:
            client.create_post("tok", {})
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.request_id, "req-1")
        self.assertIn("Not enough permissions", str(ctx.exception))

    def test_token_secrets_not_logged(self):
        client, session, logs = self.make([FakeResponse(200, {"access_token": "AQV", "expires_in": "1800"})])
        body = client.client_credentials_token()
        self.assertEqual(body["expires_in"], 1800)
        self.assertEqual(session.calls[0][2]["data"]["grant_type"], "client_credentials")
        self.assertEqual(logs[0]["request_body"]["client_secret"], "***")
        self.assertEqual(logs[0]["response_body"]["access_token"], "***")

    def test_post_urn_from_header_and_task_query(self):
        client, session, _ = self.make([
            FakeResponse(201, None, {"x-restli-id": "urn:li:share:684"}),
            FakeResponse(200, {"results": {}}),
        ])
        self.assertEqual(client.create_post("tok", {"a": 1}), "urn:li:share:684")
        self.assertEqual(session.calls[0][2]["headers"]["X-Restli-Protocol-Version"], "2.0.0")
        client.job_posting_tasks("tok", ["urn:li:simpleJobPostingTask:a-1", "urn:li:simpleJobPostingTask:b"])
        self.assertTrue(session.calls[1][1].endswith(
            "?ids=urn%3Ali%3AsimpleJobPostingTask%3Aa-1&ids=urn%3Ali%3AsimpleJobPostingTask%3Ab"))

    def test_authorize_url(self):
        client, _, _ = self.make([])
        url = client.authorize_url("https://hr.example.com/api/method/cb", ["openid", "profile"], "st")
        self.assertIn("response_type=code", url)
        self.assertIn("scope=openid%20profile", url)
        self.assertIn("redirect_uri=https%3A%2F%2Fhr.example.com%2Fapi%2Fmethod%2Fcb", url)

    def test_download_limit(self):
        client, _, _ = self.make([FakeResponse(200, None, {"Content-Type": "application/pdf"}, content=b"x" * 20)])
        with self.assertRaises(LinkedInAPIError):
            client.download("https://www.linkedin.com/ambry/?x=1", "tok", max_bytes=10)


class TestBranding(unittest.TestCase):
    def test_hex_and_fonts_are_sanitised(self):
        self.assertEqual(branding.normalise_hex("C11"), "#cc1111")
        self.assertEqual(branding.normalise_hex("#CC1111"), "#cc1111")
        self.assertIsNone(branding.normalise_hex("red; background:url(x)"))
        self.assertEqual(branding.font_name("  Barlow   Condensed "), "Barlow Condensed")
        self.assertEqual(branding.font_name("Barlow'; } body{"), "")

    def test_fonts_url(self):
        url = branding.google_fonts_url("Barlow Condensed", "Barlow", "Barlow", "bad;name")
        self.assertTrue(url.startswith("https://fonts.googleapis.com/css2?family=Barlow+Condensed:wght@"))
        self.assertEqual(url.count("family="), 2)
        self.assertEqual(branding.google_fonts_url("", None), "")

    def test_kayan_dark_theme_is_readable(self):
        t = branding.theme("Dark", "#cc1111", "#990000", "Barlow Condensed", "Barlow", True)
        self.assertEqual(t["style"], "dark")
        self.assertEqual(t["on_brand"], "#ffffff")
        self.assertGreaterEqual(branding.contrast(t["on_brand"], t["brand"]), 4.5)
        self.assertGreaterEqual(branding.contrast(t["brand_text"], t["surface"]), 4.5)
        self.assertGreaterEqual(branding.contrast(t["muted"], t["surface"]), 4.5)
        self.assertTrue(t["uppercase"])

    def test_light_brand_gets_dark_text(self):
        t = branding.theme("Light", "#ffd400")
        self.assertEqual(t["on_brand"], "#111111")
        self.assertGreaterEqual(branding.contrast(t["brand_text"], t["surface"]), 4.5)
        self.assertEqual(branding.theme("Nope")["style"], "light")
        self.assertEqual(branding.theme()["brand"], branding.DEFAULT_BRAND)


# ------------------------------------------------------------------ posts: images, text, tokens

# Request bodies produced by the code before images were added (captured from that code), for
# posts without images. They must not change.
LEGACY_BODIES = {
    "li_post_00001": (
        dict(author="urn:li:organization:86907124",
             commentary="We're hiring! Join KAYAN IMPORT as Application Engineer in Sheikh Zayed City, Giza.\n\n"
                        "Apply here: https://onespace.kayan-eg.net/linkedin-apply/HR-OPN-2026-0001",
             link="https://onespace.kayan-eg.net/linkedin-apply/HR-OPN-2026-0001", title="Application Engineer",
             description="Technical Office Department · Full-time · Sheikh Zayed City, Giza Job Summary",
             visibility="PUBLIC", tags="hiring, jobs"),
        {"author": "urn:li:organization:86907124",
         "commentary": "We're hiring! Join KAYAN IMPORT as Application Engineer in Sheikh Zayed City, Giza.\n\n"
                       "Apply here: https://onespace.kayan-eg.net/linkedin-apply/HR-OPN-2026-0001\n\n#hiring #jobs",
         "visibility": "PUBLIC",
         "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
         "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
         "content": {"article": {"source": "https://onespace.kayan-eg.net/linkedin-apply/HR-OPN-2026-0001",
                                 "title": "Application Engineer",
                                 "description": "Technical Office Department · Full-time · Sheikh Zayed City, Giza Job Summary"}}},
    ),
    "reserved_no_hash": (
        dict(author="urn:li:person:abc",
             commentary="Senior engineer (MEP) [Cairo] {urgent} <b> a@b *x* _y_ ~z~ | back\\slash",
             link=None, title=None, description=None, visibility="CONNECTIONS", tags=""),
        {"author": "urn:li:person:abc",
         "commentary": "Senior engineer \\(MEP\\) \\[Cairo\\] \\{urgent\\} \\<b\\> a\\@b \\*x\\* \\_y\\_ \\~z\\~ \\| back\\\\slash",
         "visibility": "CONNECTIONS",
         "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
         "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False},
    ),
}


def make_image(fmt="PNG", size=(4, 3), frames=1):
    import io

    from PIL import Image

    buffer = io.BytesIO()
    first = Image.new("RGB", size, (204, 17, 17))
    if frames > 1:
        first.save(buffer, format="GIF", save_all=True,
                   append_images=[Image.new("RGB", size, (i % 255, 0, 0)) for i in range(1, frames)])
    else:
        first.save(buffer, format=fmt)
    return buffer.getvalue()


def init_response(n):
    return FakeResponse(200, {"value": {"uploadUrl": f"https://www.linkedin.com/dms-uploads/img{n}?sig=SECRET{n}",
                                        "image": f"urn:li:image:IMG{n}", "uploadUrlExpiresAt": 1}})


class TestPostCompatibility(unittest.TestCase):
    def test_posts_without_images_send_the_same_body(self):
        for name, (args, expected) in LEGACY_BODIES.items():
            with self.subTest(name):
                body = P.post_payload(args["author"], args["commentary"], link=args["link"], title=args["title"],
                                      description=args["description"], visibility=args["visibility"], tags=args["tags"])
                self.assertEqual(body, expected)
                self.assertEqual(P.post_payload(args["author"], args["commentary"], link=args["link"],
                                                title=args["title"], description=args["description"],
                                                visibility=args["visibility"], tags=args["tags"], images=[]), expected)


class TestLittleText(unittest.TestCase):
    def test_reserved_characters_are_escaped(self):
        self.assertEqual(P.escape_little("( ) [ ] { } < > @ * _ ~ | \\"),
                         "\\( \\) \\[ \\] \\{ \\} \\< \\> \\@ \\* \\_ \\~ \\| \\\\")

    def test_hashtags_stay_hashtags(self):
        self.assertEqual(P.escape_little("Join us #hiring #مهندس (Cairo)"), "Join us #hiring #مهندس \\(Cairo\\)")
        self.assertEqual(P.escape_little("#jobs at start"), "#jobs at start")
        self.assertEqual(P.escape_little("line\n#Egypt"), "line\n#Egypt")

    def test_other_hashes_are_escaped(self):
        self.assertEqual(P.escape_little("C# and F#"), "C\\# and F\\#")
        self.assertEqual(P.escape_little("room # 4"), "room \\# 4")
        self.assertEqual(P.escape_little("##double"), "\\#\\#double")
        self.assertEqual(P.escape_little("#cairo_jobs"), "#cairo\\_jobs")

    def test_hashtag_field_not_doubled(self):
        body = P.post_payload("urn:li:organization:1", "We're hiring #Hiring in Cairo", tags="hiring, jobs, Cairo jobs")
        self.assertEqual(body["commentary"], "We're hiring #Hiring in Cairo\n\n#jobs #CairoJobs")
        body = P.post_payload("urn:li:organization:1", "Open roles #hiring #jobs", tags="hiring, jobs")
        self.assertEqual(body["commentary"], "Open roles #hiring #jobs")
        self.assertEqual(P.hashtags("hiring, jobs", exclude={"jobs"}), "#hiring")


class TestAuthor(unittest.TestCase):
    def test_organization_fallback(self):
        self.assertEqual(P.choose_author("Organization", "urn:li:organization:5", "urn:li:organization:6", "7"),
                         "urn:li:organization:5")
        self.assertEqual(P.choose_author("Organization", None, "urn:li:organization:86907124", "7"),
                         "urn:li:organization:86907124")
        self.assertEqual(P.choose_author("Organization", "", "", "7"), "urn:li:organization:7")
        with self.assertRaises(P.PayloadError):
            P.choose_author("Organization", None, None, None)

    def test_member(self):
        self.assertEqual(P.choose_author("Member", "urn:li:organization:5", None, None, "urn:li:person:x"),
                         "urn:li:person:x")
        with self.assertRaises(P.PayloadError):
            P.choose_author("Member", None, None, None, None)


class TestTokenRefresh(unittest.TestCase):
    now = datetime(2026, 12, 15, 12, 0)

    def test_refresh_within_a_day(self):
        self.assertEqual(M.token_action(self.now + timedelta(hours=23), self.now, True), "refresh")
        self.assertEqual(M.token_action(self.now - timedelta(minutes=1), self.now, True), "refresh")

    def test_no_refresh_needed(self):
        self.assertEqual(M.token_action(self.now + timedelta(days=2), self.now, True), "ok")
        self.assertEqual(M.token_action(None, self.now, False), "ok")

    def test_without_refresh_token(self):
        self.assertEqual(M.token_action(self.now + timedelta(hours=5), self.now, False), "ok")
        self.assertEqual(M.token_action(self.now - timedelta(seconds=1), self.now, False), "expired")

    def test_refresh_uses_the_accounts_app_client(self):
        logs = []
        session = FakeSession([FakeResponse(200, {"access_token": "NEW", "expires_in": 5184000, "refresh_token": "R2",
                                                  "refresh_token_expires_in": 31536000})])
        client = LinkedInClient("posting-app-id", "posting-secret", session=session, logger=logs.append,
                                sleep=lambda s: None)
        body = client.refresh_member_token("R1")
        form = session.calls[0][2]["data"]
        self.assertEqual((form["grant_type"], form["client_id"], form["refresh_token"]),
                         ("refresh_token", "posting-app-id", "R1"))
        self.assertEqual(body["access_token"], "NEW")
        self.assertEqual(logs[0]["operation"], "Refresh Member Token")
        self.assertEqual(logs[0]["request_body"]["client_secret"], "***")
        self.assertEqual(logs[0]["request_body"]["refresh_token"], "***")
        self.assertEqual(logs[0]["response_body"]["access_token"], "***")


class TestImages(unittest.TestCase):
    def client(self, responses):
        logs = []
        session = FakeSession(responses)
        return LinkedInClient("id", "secret", marketing_version="202611", session=session, logger=logs.append,
                              sleep=lambda s: None), session, logs

    def test_single_image(self):
        client, session, logs = self.client([init_response(1), FakeResponse(201, None)])
        png = make_image("PNG")
        images = M.upload_images(client, "tok", "urn:li:organization:86907124",
                                 [{"name": "team.png", "content": png, "alt_text": " Our team "}])
        self.assertEqual(images, [{"id": "urn:li:image:IMG1", "alt_text": "Our team"}])
        method, url, kw = session.calls[0]
        self.assertEqual((method, url), ("POST", "https://api.linkedin.com/rest/images?action=initializeUpload"))
        self.assertEqual(kw["json"], {"initializeUploadRequest": {"owner": "urn:li:organization:86907124"}})
        for _method, _url, call in session.calls:
            self.assertEqual(call["headers"]["LinkedIn-Version"], "202611")
            self.assertEqual(call["headers"]["X-Restli-Protocol-Version"], "2.0.0")
            self.assertEqual(call["headers"]["Authorization"], "Bearer tok")
        method, url, kw = session.calls[1]
        self.assertEqual((method, url, kw["data"]), ("PUT", "https://www.linkedin.com/dms-uploads/img1?sig=SECRET1", png))
        self.assertEqual(logs[1]["url"], "https://www.linkedin.com/dms-uploads/img1?***")
        self.assertEqual(logs[1]["request_body"], {"file_name": "team.png", "content_type": "image/png", "bytes": len(png)})
        self.assertNotIn("tok", json.dumps(logs, default=str))
        body = P.post_payload("urn:li:organization:86907124", "Meet the team", link="https://x.io/j", images=images)
        self.assertEqual(body["content"], {"media": {"id": "urn:li:image:IMG1", "altText": "Our team"}})

    def test_multi_image(self):
        client, session, _ = self.client([init_response(1), FakeResponse(201, None), init_response(2),
                                          FakeResponse(201, None), init_response(3), FakeResponse(201, None)])
        files = [{"name": "a.jpg", "content": make_image("JPEG"), "alt_text": "A"},
                 {"name": "b.png", "content": make_image("PNG"), "alt_text": ""},
                 {"name": "c.gif", "content": make_image(frames=3), "alt_text": "C"}]
        images = M.upload_images(client, "tok", "urn:li:person:abc", files)
        self.assertEqual([c[0] for c in session.calls], ["POST", "PUT"] * 3)
        body = P.post_payload("urn:li:person:abc", "Site visit", link="https://x.io/j", images=images)
        self.assertEqual(body["content"], {"multiImage": {"images": [
            {"id": "urn:li:image:IMG1", "altText": "A"}, {"id": "urn:li:image:IMG2"},
            {"id": "urn:li:image:IMG3", "altText": "C"}]}})
        self.assertNotIn("article", json.dumps(body))

    def test_upload_failure_stops_before_posting(self):
        client, session, _ = self.client([init_response(1), FakeResponse(201, None), init_response(2),
                                          FakeResponse(400, {"message": "Bad image", "status": 400})])
        files = [{"name": "ok.png", "content": make_image()}, {"name": "broken.png", "content": make_image()},
                 {"name": "never.png", "content": make_image()}]
        with self.assertRaises(M.ImageError) as ctx:
            M.upload_images(client, "tok", "urn:li:organization:1", files)
        self.assertEqual(ctx.exception.index, 2)
        self.assertIn("broken.png", str(ctx.exception))
        self.assertIn("Bad image", str(ctx.exception))
        self.assertEqual(len(session.calls), 4)  # third image never started, no post call
        self.assertFalse(any("/rest/posts" in c[1] for c in session.calls))

    def test_bad_file_rejected_before_any_upload(self):
        client, session, _ = self.client([])
        with self.assertRaises(M.ImageError) as ctx:
            M.upload_images(client, "tok", "urn:li:organization:1",
                            [{"name": "ok.png", "content": make_image()}, {"name": "doc.pdf", "content": b"%PDF-1.4"}])
        self.assertEqual(ctx.exception.index, 2)
        self.assertEqual(session.calls, [])

    def test_waits_until_available(self):
        client, session, _ = self.client([init_response(1), FakeResponse(201, None),
                                          FakeResponse(200, {"status": "PROCESSING"}),
                                          FakeResponse(200, {"status": "AVAILABLE"})])
        sleeps = []
        M.upload_images(client, "tok", "urn:li:organization:1", [{"name": "a.png", "content": make_image()}],
                        wait_until_available=True, sleep=sleeps.append)
        self.assertEqual(session.calls[2][1], "https://api.linkedin.com/rest/images/urn%3Ali%3Aimage%3AIMG1")
        self.assertEqual(sleeps, [1.5])

    def test_processing_failed(self):
        client, _, _ = self.client([init_response(1), FakeResponse(201, None),
                                    FakeResponse(200, {"status": "PROCESSING_FAILED"})])
        with self.assertRaises(M.ImageError):
            M.upload_images(client, "tok", "urn:li:organization:1", [{"name": "a.png", "content": make_image()}],
                            wait_until_available=True)

    def test_limits(self):
        with self.assertRaises(P.PayloadError):
            P.post_payload("urn:li:organization:1", "x", images=[{"id": f"urn:li:image:{i}"} for i in range(21)])
        with self.assertRaises(P.PayloadError):
            P.post_payload("urn:li:organization:1", "x", images=[{"id": "not-uploaded"}])
        with self.assertRaises(ValueError):
            M.inspect_image(make_image("BMP"))


if __name__ == "__main__":
    unittest.main()


class ApplicationAnswerTests(unittest.TestCase):
    """The apply page's required questions (linkedin/answers.py)."""

    from datetime import date as _date

    TODAY = _date(2026, 12, 23)
    GOOD = {
        "applicant_name": "  Omar   Ali ", "email": "Omar@Example.com", "phone": "+20 100 524 9609",
        "residence": "Sheikh Zayed, Giza", "expected_salary": "25,000", "years_experience": "4.5",
        "notice_period_days": "30",
        "experience": [
            {"company": "Acme", "from_date": "2021-03-01", "to_date": "2023-06-30"},
            {"company": "Nile Pumps", "from_date": "2023-07-01", "is_current": 1},
        ],
    }

    def clean(self, **changes):
        from linkedin_recruitment.linkedin import answers as Q

        return Q.clean({**self.GOOD, **changes}, today=self.TODAY)

    def problems(self, **changes):
        from linkedin_recruitment.linkedin import answers as Q

        with self.assertRaises(Q.AnswerError) as caught:
            self.clean(**changes)
        return [t.format(*a) for t, a in caught.exception.problems]

    def test_good_answers_are_normalised(self):
        from linkedin_recruitment.linkedin import answers as Q

        out = self.clean()
        self.assertEqual(out["applicant_name"], "Omar Ali")
        self.assertEqual(out["email"], "omar@example.com")
        self.assertEqual(out["expected_salary"], 25000)
        self.assertEqual(out["years_experience"], 4.5)
        self.assertEqual(out["notice_period_days"], 30)
        self.assertEqual(out["experience"][1]["to_date"], None)
        self.assertEqual(out["experience"][1]["is_current"], 1)
        self.assertEqual(Q.latest_company(out["experience"]), "Nile Pumps")
        self.assertEqual(Q.company_list(out["experience"]), "Nile Pumps, Acme")

    def test_every_question_is_required(self):
        found = self.problems(applicant_name="", email="", phone="", residence="", expected_salary="",
                              years_experience="", notice_period_days="", experience=[])
        self.assertEqual(len(found), 8)

    def test_zero_years_is_allowed_but_not_zero_salary(self):
        self.assertEqual(self.clean(years_experience="0")["years_experience"], 0)
        self.assertIn("Enter your expected salary as a number.", self.problems(expected_salary="0"))

    def test_one_to_three_companies(self):
        row = {"company": "A", "from_date": "2020-01-01", "to_date": "2021-01-01"}
        self.assertEqual(len(self.clean(experience=[row])["experience"]), 1)
        self.assertIn("Add at most 3 companies.", self.problems(experience=[row] * 4))
        # an untouched empty row does not count as a company
        self.assertIn("Add at least one company you have worked at.",
                      self.problems(experience=[{"company": "", "from_date": "", "to_date": ""}]))

    def test_dates(self):
        self.assertIn("Company 1: enter the end date, or tick Present.",
                      self.problems(experience=[{"company": "A", "from_date": "2020-01-01"}]))
        self.assertIn("Company 1: the end date is before the start date.",
                      self.problems(experience=[{"company": "A", "from_date": "2022-01-01", "to_date": "2021-01-01"}]))
        self.assertIn("Company 1: the start date cannot be in the future.",
                      self.problems(experience=[{"company": "A", "from_date": "2027-01-01", "is_current": 1}]))
        self.assertIn("Company 1: enter the start date.",
                      self.problems(experience=[{"company": "A", "to_date": "2021-01-01"}]))

    def test_notice_period(self):
        self.assertEqual(self.clean(notice_period_days="0")["notice_period_days"], 0)
        message = "Enter your notice period in days (0 if you can start now)."
        for bad in ("-1", "2.5", "400", "abc"):
            self.assertIn(message, self.problems(notice_period_days=bad))
