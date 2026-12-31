"""Unit tests for STM Publishing Job Intelligence toolkit."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from stm_intel.config import load_config
from stm_intel.http_client import CachedRateLimitedClient, looks_like_bot_challenge
from stm_intel.matching import (
    classify_location,
    deduplicate_jobs,
    is_closed_or_expired,
    is_excluded_role,
    parse_posted_date,
    score_functional_stm_relevance,
    score_job_against_candidate,
)
from stm_intel.pdf_parser import redact_pii


CFG = load_config(ROOT / "config" / "targets.yaml")


def test_negative_filters_exclude_non_stm_roles() -> None:
    assert is_excluded_role("Senior Java Software Engineer", "Build backend APIs", CFG)
    assert is_excluded_role("Trainee - Operations - Fresher", "STM journal workflow", CFG)
    assert is_excluded_role("Accounts Payable Executive", "Invoice processing", CFG)
    assert is_excluded_role("Medical Writer", "Clinical study reports", CFG)
    assert is_excluded_role("Quality Test Engineer III", "QA quality assurance testing", CFG)
    assert is_excluded_role("Product manager II", "Identity and access software products", CFG)
    # Allowed exception: medical writer explicitly in journal operations
    assert is_excluded_role("Medical Writer - Journal Operations", "Runs peer review and journal operations", CFG) is None
    # Legitimate STM roles pass
    assert is_excluded_role("Journal Manager", "Manage Elsevier STM journals and peer review", CFG) is None
    assert is_excluded_role("Publishing Operations Specialist", "Work on Editorial Manager", CFG) is None


def test_location_classification_india_only() -> None:
    ok, mode = classify_location("Chennai, Tamil Nadu, India", "Hybrid work model", CFG)
    assert ok is True and mode == "Hybrid"

    ok2, mode2 = classify_location("Remote - India", "Work from home", CFG)
    assert ok2 is True and mode2 == "Remote"

    ok3, _ = classify_location("Exeter, United Kingdom", "London or Exeter hybrid", CFG)
    assert ok3 is False

    ok4, _ = classify_location("Paranaque, Philippines", "Manila office", CFG)
    assert ok4 is False

    ok5, _ = classify_location("Puducherry", "On-site", CFG)
    assert ok5 is True

    ok6, _ = classify_location("Indianapolis, Indiana", "Global Commercial Strategy", CFG)
    assert ok6 is False


def test_posted_date_and_expiry() -> None:
    date_str, age = parse_posted_date("Posted 3 Days Ago")
    assert date_str is not None and age == 3

    date_today, age_today = parse_posted_date("Posted Today")
    assert date_today is not None and age_today == 0

    assert is_closed_or_expired("Journal Manager", "This position has been filled.", 5, 120) is True
    assert is_closed_or_expired("Journal Manager", "Open role", 150, 120) is True
    assert is_closed_or_expired("Journal Manager", "Open role", 10, 120) is False


def test_functional_matching_handles_nonstandard_titles() -> None:
    # Non-standard internal title but unmistakably STM journal ops duties
    score, signals = score_functional_stm_relevance(
        "Specialist II — Content Delivery (REQ-4821)",
        "Coordinate peer review management in Editorial Manager and ScholarOne, track SLA/TAT "
        "targets, JATS XML conversion, open access APC waivers, COPE publication ethics, and vendor management.",
        CFG,
    )
    assert score >= 60.0
    assert "peer review" in signals
    assert "editorial manager" in signals


def test_candidate_scoring_and_deduplication() -> None:
    job = {
        "company": "Elsevier",
        "company_weight": 1.5,
        "title": "Journal Manager",
        "location": "Chennai, India",
        "description": "Manage peer review, open access, Editorial Manager, Elsevier PTS, SLA, metadata, vendor management.",
    }
    res = score_job_against_candidate(
        job,
        ["elsevier pts", "sla", "metadata", "open access"],
        "elsevier pts proof central sla metadata open access journal administration stm publishing",
        CFG,
    )
    assert 40 <= res["match_score"] <= 100
    assert "open access" in res["top_matched_keywords"]
    assert "editorial manager" in res["missing_keywords"]

    dup = deduplicate_jobs([
        {**job, "title": "Journal Manager", "match_score": 70},
        {**job, "title": "journal-manager!", "match_score": 82},
    ])
    assert len(dup) == 1
    assert dup[0]["match_score"] == 82


def test_pii_redaction_strips_phone_numbers() -> None:
    sample = "Chennai | +91 98765 43210 | example.user@icloud.com"
    cleaned = redact_pii(sample)
    assert "98765" not in cleaned
    assert "[PHONE REDACTED]" in cleaned
    assert "example.user@icloud.com" in cleaned


def test_bot_challenge_detection() -> None:
    assert looks_like_bot_challenge(403, "Forbidden") is not None
    assert looks_like_bot_challenge(429, "Too many requests") is not None
    assert looks_like_bot_challenge(200, '<meta http-equiv="refresh" content="0;/.well-known/sgcaptcha/">') is not None
    assert looks_like_bot_challenge(200, "<html><body>Normal careers page</body></html>") is None


def test_http_client_enforces_min_2s_and_cache(tmp_path: Path) -> None:
    client = CachedRateLimitedClient(cache_dir=tmp_path, min_delay_seconds=0.5)
    assert client.min_delay_seconds >= 2.0
    path = client._cache_key("GET", "https://example.com/jobs")
    client._write_cache(path, "https://example.com/jobs", 200, "hello", "text/plain")
    t0 = time.monotonic()
    _, body, _ = client.request("GET", "https://example.com/jobs")
    assert body == "hello"
    assert client.cache_hits == 1
    assert client.live_requests == 0
    assert (time.monotonic() - t0) < 0.5


def test_wiley_workday_has_elevated_delay_and_backoff(tmp_path: Path) -> None:
    client = CachedRateLimitedClient(cache_dir=tmp_path, min_delay_seconds=2.0)
    bucket, delay = client._rate_bucket("https://wiley.wd1.myworkdayjobs.com/wday/cxs/wiley/wiley_careers/jobs")
    assert bucket == "myworkdayjobs.com"
    assert delay >= 8.0
    schedule = client._retry_schedule("https://wiley.wd1.myworkdayjobs.com/wday/cxs/wiley/wiley_careers/jobs")
    assert len(schedule) >= 3 and schedule[0] >= 15.0


def test_scientific_editor_roles_excluded_and_operational_roles_boosted() -> None:
    # Nature Communications / The Lancet / Cureus / discipline PhD/MD roles MUST be excluded
    assert is_excluded_role(
        "Associate or Senior Editor (Materials Science), Nature Communications",
        "We require a PhD in materials science and postdoc experience.",
        CFG,
    )
    assert is_excluded_role(
        "Editor-in-Chief, The Lancet Dermatology",
        "MD or PhD in dermatology required.",
        CFG,
    )
    assert is_excluded_role(
        "Senior Editor, The Lancet Dermatology",
        "Clinical research background, MD/PhD preferred.",
        CFG,
    )
    assert is_excluded_role(
        "Associate or Senior Editor (Computer Science)",
        "PhD in computer science or engineering.",
        CFG,
    )
    assert is_excluded_role(
        "Senior Editor or Associate Editor",
        "Springer Nature Cureus journals. PhD in life sciences required.",
        CFG,
    )

    # Operational publishing roles MUST pass cleanly
    for role in [
        "Journal Manager",
        "Journals Project Manager",
        "Production Editor",
        "Peer Review Coordinator",
        "Editorial Coordinator",
        "Manuscript Coordinator",
        "Publishing Operations Manager",
        "Editorial Office Manager",
    ]:
        assert is_excluded_role(role, "Coordinate STM journal workflows and SLAs.", CFG) is None

    # Operational publishing role MUST outscore a generic borderline Associate Editor role
    cand_text = "journal management production editor publishing operations elsevier pts sla metadata open access"
    ops_score = score_job_against_candidate(
        {
            "company": "Elsevier",
            "company_weight": 1.5,
            "title": "Production Editor",
            "description": "Journal production workflow, open access, metadata, SLA, copyediting coordination.",
        },
        ["elsevier pts", "open access", "metadata", "sla"],
        cand_text,
        CFG,
    )["match_score"]
    gen_editor_score = score_job_against_candidate(
        {
            "company": "Elsevier",
            "company_weight": 1.5,
            "title": "Associate Editor",
            "description": "Support journal publishing and manuscript quality.",
        },
        ["elsevier pts", "open access", "metadata", "sla"],
        cand_text,
        CFG,
    )["match_score"]
    assert ops_score > gen_editor_score


def test_copy_paste_pack_isolates_unverified_terms() -> None:
    from stm_intel.nlp_audit import generate_copy_paste_pack

    fake_dict = {
        "corpus_summary": {"total_jds": 10, "elsevier_jds": 4},
        "ranked_master_terms": [
            {"term": "peer review", "raw_jd_count": 6, "elsevier_jd_count": 3},
            {"term": "commissioning", "raw_jd_count": 4, "elsevier_jd_count": 2},
            {"term": "editorial board", "raw_jd_count": 3, "elsevier_jd_count": 1},
        ],
    }
    fake_audit = {
        "doc_key": "resume",
        "missing_high_priority": [
            {"term": "peer review", "bucket": "Core", "raw_jd_count": 6, "elsevier_jd_count": 3},
            {"term": "commissioning", "bucket": "Core", "raw_jd_count": 4, "elsevier_jd_count": 2},
            {"term": "editorial board", "bucket": "Core", "raw_jd_count": 3, "elsevier_jd_count": 1},
            {"term": "stakeholder management", "bucket": "Core", "raw_jd_count": 5, "elsevier_jd_count": 2},
        ],
        "elsevier_top_missing": [
            {"term": "peer review", "elsevier_jd_count": 3, "elsevier_percent": 75.0},
            {"term": "commissioning", "elsevier_jd_count": 2, "elsevier_percent": 50.0},
        ],
    }
    text = generate_copy_paste_pack(fake_dict, [fake_audit])
    assert "DO NOT ADD UNLESS VERIFIED" in text
    copy_section, do_not_add_section = text.split("DO NOT ADD UNLESS VERIFIED", 1)
    copy_low = copy_section.lower()
    dna_low = do_not_add_section.lower()

    # All defendable operational + certified training terms present in copy-paste section
    for ok_term in [
        "stakeholder management",
        "onboarding",
        "process improvement",
        "continuous improvement",
        "scholarly publishing",
        "production editor",
        "operational excellence",
        "journal performance",
        "data analysis",
        "cope",
        "publication ethics",
        "open science",
        "research metrics",
        "peer review",
    ]:
        assert ok_term in copy_low, f"Missing verified term in copy-paste section: {ok_term}"
    assert "certifications & training" in copy_low

    # Unverified external tools & pre-acceptance duties strictly excluded from copy-paste blocks & listed in DO NOT ADD
    for bad_term in [
        "scholarone",
        "editorial manager",
        "commissioning",
        "editorial board",
        "latex",
    ]:
        assert bad_term not in copy_low, f"Unverified term leaked into copy-paste section: {bad_term}"
        assert bad_term in dna_low, f"Unverified term missing from DO NOT ADD section: {bad_term}"


def test_workday_keeps_going_after_one_rate_limited_detail(monkeypatch) -> None:
    from stm_intel import scrapers
    from stm_intel.http_client import BlockedPortalError

    monkeypatch.setattr(scrapers.time, "sleep", lambda _s: None)
    postings = [
        {"externalPath": f"/job/{i}", "title": "Journal Manager", "locationsText": "Chennai, India"}
        for i in range(3)
    ]

    class FakeClient:
        def post_json(self, *_a, **_k):
            return {"jobPostings": postings, "total": len(postings)}

        def get_json(self, url, **_k):
            if url.endswith("/job/0"):
                raise BlockedPortalError(f"HTTP 429 rate limited at {url}")
            return {"jobPostingInfo": {"title": "Journal Manager", "location": "Chennai, India"}}

    company = next(c for c in CFG["companies"] if c["name"] == "Wiley")
    jobs, status = scrapers.scrape_workday_cxs(company, FakeClient(), CFG)
    assert len(jobs) == 3 and [bool(j.get("title_only")) for j in jobs].count(True) == 1
    assert status["status"] == "partial"


def test_snapshot_preservation_on_http_429_and_clean_ok_replacement(tmp_path: Path) -> None:
    import json
    import importlib.util

    spec = importlib.util.spec_from_file_location("script2_mod", ROOT / "script2_live_jobs.py")
    assert spec and spec.loader
    s2 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s2)

    prior_ts = "2026-12-29T15:54:00+00:00"
    now_ts = "2026-12-30T15:30:00+00:00"
    prior_file = tmp_path / "active_jobs.json"
    prior_file.write_text(json.dumps({
        "last_updated": prior_ts,
        "portal_statuses": [
            {"company": "Elsevier", "status": "ok", "last_successful_fetch": prior_ts},
        ],
        "jobs": [
            {
                "company": "Elsevier",
                "base_company": "Elsevier",
                "side": "Client Publisher",
                "title": "Production Editor",
                "location": "Chennai, India",
                "summary": "STM journal production workflow, Proof Central, XML, and SLA management.",
                "apply_url": "https://relx.wd3.myworkdayjobs.com/ElsevierJobs/job/Chennai/R121092",
                "stale": False,
                "last_successful_fetch": prior_ts,
            },
            {
                "company": "Elsevier",
                "base_company": "Elsevier",
                "side": "Client Publisher",
                "title": "Demand Generation Manager, AI & DA",
                "location": "Pune, India",
                "summary": "Marketing pipeline campaigns.",
                "apply_url": "https://example.com/marketing",
            },
        ],
    }), encoding="utf-8")

    grouped, last_ok, prior_updated, total = s2.load_previous_snapshot(prior_file)
    assert total == 2
    assert last_ok["Elsevier"] == prior_ts

    # On HTTP 429, valid prior job is preserved with stale=True; excluded marketing job is pruned
    preserved, st = s2.reconcile_company_snapshot(
        "Elsevier",
        [],
        {"company": "Elsevier", "status": "http_429", "note": "HTTP 429 rate limited"},
        grouped["Elsevier"],
        last_ok.get("Elsevier") or prior_updated,
        now_ts,
        CFG,
    )
    assert len(preserved) == 1
    assert preserved[0]["title"] == "Production Editor"
    assert preserved[0]["stale"] is True
    assert preserved[0]["last_successful_fetch"] == prior_ts
    assert st["fallback_used"] is True
    assert st["preserved_stale_count"] == 1
    assert st["live_matches"] == 0

    # On clean HTTP 200 ok, prior jobs are replaced cleanly with stale=False
    fresh = [{
        "company": "Elsevier",
        "base_company": "Elsevier",
        "side": "Client Publisher",
        "title": "Journal Manager",
        "location": "Chennai, India",
        "summary": "Manage journals.",
        "apply_url": "https://relx.wd3.myworkdayjobs.com/ElsevierJobs/job/Chennai/JM1",
    }]
    replaced, st_ok = s2.reconcile_company_snapshot(
        "Elsevier",
        fresh,
        {"company": "Elsevier", "status": "ok", "note": ""},
        grouped["Elsevier"],
        last_ok.get("Elsevier") or prior_updated,
        now_ts,
        CFG,
    )
    assert len(replaced) == 1
    assert replaced[0]["title"] == "Journal Manager"
    assert replaced[0]["stale"] is False
    assert replaced[0]["last_successful_fetch"] == now_ts
    assert st_ok["fallback_used"] is False
    assert st_ok["preserved_stale_count"] == 0


def test_scripts_strictly_decoupled_and_marketing_excluded() -> None:
    import ast

    def imported_names(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        return names

    assert "script2_live_jobs" not in imported_names(ROOT / "script1_profile_audit.py")
    assert "script1_profile_audit" not in imported_names(ROOT / "script2_live_jobs.py")
    assert is_excluded_role("Demand Generation Manager, AI & DA", "Research journals marketing", CFG)


def test_two_equal_priority_tracks_and_generic_pm_guardrail() -> None:
    from stm_intel.matching import classify_track

    cand_text = (
        "senior associate journal administration publishing operations journal operations "
        "production editor production coordinator editorial coordinator content operations "
        "peer review editorial office scholarone editorial manager elsevier pts proof central "
        "xml jss metadata sla tat apc open access embargo copyright"
    )
    cand_terms = [s.lower() for s in CFG["fallback_candidate_profile"]["skills"]]

    jm_roles = [
        "Journal Manager",
        "Editorial Project Manager",
        "Project Editor",
        "Project Manager – Books & Journals",
    ]
    for title in jm_roles:
        assert is_excluded_role(title, "Manage STM journals, schedules, proofs, and SLAs.", CFG) is None, title
        track_key, track_label = classify_track(title, "Manage STM journals and production.", CFG)
        assert track_key == "jm_pm", f"{title} misclassified as {track_key}"
        assert "JM" in track_label
        scored = score_job_against_candidate(
            {
                "company": "Elsevier",
                "company_weight": 1.5,
                "title": title,
                "age_days": 5,
                "description": "Manage STM journal schedules, production, metadata, open access, and SLA.",
            },
            cand_terms,
            cand_text,
            CFG,
        )
        assert scored["track"] == "jm_pm"
        assert scored["operational_boost"] == 18.0
        assert scored["age_decay"] == 0.0
        assert scored.get("pre_acceptance_penalty", 0.0) == 0.0

    pr_roles = [
        "Peer Review Coordinator",
        "Peer Review Associate",
        "Peer Review Advisor",
        "Editor - Content Review",
    ]
    for title in pr_roles:
        assert is_excluded_role(title, "Coordinate peer review workflows in Editorial Manager and ScholarOne.", CFG) is None, title
        track_key, track_label = classify_track(title, "Manage peer review and editorial office duties.", CFG)
        assert track_key == "peer_review", f"{title} misclassified as {track_key}"
        assert "Peer Review" in track_label
        scored = score_job_against_candidate(
            {
                "company": "Elsevier",
                "company_weight": 1.5,
                "title": title,
                "age_days": 5,
                "description": "Manage peer review in ScholarOne and Editorial Manager, reviewer selection, manuscript triage, SLA, TAT.",
            },
            cand_terms,
            cand_text,
            CFG,
        )
        assert scored["track"] == "peer_review"
        assert scored["operational_boost"] == 18.0
        assert scored["age_decay"] == 0.0
        assert scored.get("pre_acceptance_penalty", 0.0) == 0.0

    # Generic Project Manager guardrail: reject non-STM, accept STM publishing JD
    assert is_excluded_role("Project Manager", "Lead Agile SaaS software delivery sprints and cloud migrations.", CFG)
    assert is_excluded_role("Project Manager", "Manage STM journal manuscript production, typesetting, and proofs.", CFG) is None


def test_vendor_floor_craft_and_it_ai_pm_exclusions() -> None:
    excluded_titles = [
        "Copy Editor",
        "Hiring Copy Editors",
        "Copy Editing",
        "REQ-1029-Copy Editing",
        "Language Editor",
        "Language Editors",
        "Proof reading",
        "Proofreaders",
        "Typesetters",
        "REQ_1535 - Latex Pagination",
        "Hiring Quality Controller",
        "0547-QC-DLF",
        "REQ-1018-QC",
        "Junior Executive",
        "Technical Project Manager - AI & ML",
        "Project Manager, Data Analytics",
        "IT Project Manager",
    ]
    for title in excluded_titles:
        reason = is_excluded_role(title, "STM journals publishing workflow with SLA and XML.", CFG)
        assert reason is not None, f"Expected exclusion for: {title}"


def test_posting_age_cutoff_and_decay() -> None:
    oup_date, oup_age = parse_posted_date("Fri Dec 04 00:00:00 UTC 2026")
    assert oup_date == "2026-12-04" and isinstance(oup_age, int)

    assert is_closed_or_expired("Journal Manager", "Open role", 61, 60) is True
    assert is_closed_or_expired("Journal Manager", "Open role", 100, 60) is True
    assert is_closed_or_expired("Journal Manager", "Open role", 71, 60) is True
    assert is_closed_or_expired("Journal Manager", "Open role", 60, 60) is False

    cand_terms = [s.lower() for s in CFG["fallback_candidate_profile"]["skills"]]
    cand_text = "journal management elsevier pts proof central sla metadata open access"
    base_job = {
        "company": "Elsevier",
        "company_weight": 1.5,
        "title": "Journal Manager",
        "description": "Manage STM journals, Elsevier PTS, metadata, open access, and SLA.",
    }
    fresh = score_job_against_candidate({**base_job, "age_days": 10}, cand_terms, cand_text, CFG)
    aging = score_job_against_candidate({**base_job, "age_days": 45}, cand_terms, cand_text, CFG)
    assert fresh["age_decay"] == 0.0
    assert aging["age_decay"] == 10.0
    assert fresh["match_score"] - aging["match_score"] == 10


def test_workday_targeted_search_text_limit_and_additional_locations(monkeypatch) -> None:
    from datetime import datetime, timezone
    from stm_intel import scrapers

    monkeypatch.setattr(scrapers.time, "sleep", lambda _s: None)
    posted_payloads: list[dict] = []
    today_iso = datetime.now(timezone.utc).date().isoformat()

    class FakeClient:
        def post_json(self, _url, payload, **_k):
            posted_payloads.append(dict(payload))
            return {
                "jobPostings": [{
                    "externalPath": "/job/Multi/JM-1",
                    "title": "Journal Manager",
                    "locationsText": "2 Locations",
                    "postedOn": "Posted 2 Days Ago",
                }],
                "total": 1,
            }

        def get_json(self, _url, **_k):
            return {
                "jobPostingInfo": {
                    "title": "Journal Manager",
                    "location": "London, United Kingdom",
                    "additionalLocations": ["Dehradun, India"],
                    "startDate": today_iso,
                    "jobDescription": "<p>Manage STM journals, peer review, and SLAs.</p>",
                    "externalUrl": "https://example.wd3.myworkdayjobs.com/job/JM-1",
                }
            }

    company = next(c for c in CFG["companies"] if c["name"] == "Elsevier")
    jobs, status = scrapers.scrape_workday_cxs(company, FakeClient(), CFG)
    expected_queries = {
        "Journal Manager",
        "Editorial Project Manager",
        "Production Editor",
        "Publishing Operations",
        "Peer Review",
        "Editorial Coordinator",
        "Editorial Associate",
    }
    assert posted_payloads, "Expected Workday POST payloads"
    assert all(p["limit"] == 20 for p in posted_payloads)
    seen_queries = {p["searchText"] for p in posted_payloads}
    assert expected_queries.issubset(seen_queries)
    assert status["raw_listings"] == 1
    assert status["details_fetched"] == 1
    assert len(jobs) == 1
    assert "Dehradun" in jobs[0]["location"]
    assert jobs[0]["posted_date"] == today_iso
    assert jobs[0]["age_days"] == 0


def test_notify_scrape_diffing_and_graceful_noop(tmp_path: Path, monkeypatch, capsys) -> None:
    import json
    import importlib.util

    spec = importlib.util.spec_from_file_location("notify_mod", ROOT / "scripts" / "notify_scrape.py")
    assert spec and spec.loader
    notifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(notifier)

    prev = {
        "jobs": [
            {"company": "TNQ Technologies", "title": "Journal Manager", "location": "Chennai", "apply_url": "https://example.com/1", "match_score": 70, "track": "jm_pm"},
        ]
    }
    curr_with_new = {
        "jobs": [
            {"company": "TNQ Technologies", "title": "Journal Manager", "location": "Chennai", "apply_url": "https://example.com/1", "match_score": 70, "track": "jm_pm"},
            {"company": "Elsevier", "title": "Peer Review Coordinator", "location": "Chennai", "apply_url": "https://example.com/2", "match_score": 88, "track": "peer_review"},
        ]
    }
    diff_new = notifier.compute_diff_summary(curr_with_new, prev)
    assert diff_new["total_active"] == 2
    assert diff_new["jm_pm_count"] == 1
    assert diff_new["peer_review_count"] == 1
    assert diff_new["new_count"] == 1
    assert diff_new["top_new"]["title"] == "Peer Review Coordinator"
    assert diff_new["priority"] == "high"

    diff_same = notifier.compute_diff_summary(prev, prev)
    assert diff_same["new_count"] == 0
    assert diff_same["priority"] == "default"

    curr_path = tmp_path / "curr.json"
    prev_path = tmp_path / "prev.json"
    curr_path.write_text(json.dumps(curr_with_new), encoding="utf-8")
    prev_path.write_text(json.dumps(prev), encoding="utf-8")
    for var in ["NTFY_TOPIC", "VAPID_PRIVATE_KEY", "VAPID_SUBJECT", "PWA_PUSH_SUBSCRIPTION"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(
        sys,
        "argv",
        ["notify_scrape.py", "--current", str(curr_path), "--previous", str(prev_path)],
    )
    rc = notifier.main()
    assert rc == 0
    assert "Notifications skipped: no secrets configured" in capsys.readouterr().out


def test_fallback_candidate_profile_locked_facts_and_zero_pii() -> None:
    import json
    import re

    fb = CFG["fallback_candidate_profile"]
    assert fb["current_title"] == "Senior Associate - Journal Administration"
    assert fb["employer"] == "TNQTech"
    assert fb["experience_years"] == 5
    assert fb["notice_period"] == "2 months"
    for role in ["Journal Manager", "Editorial Project Manager", "Production Editor", "Peer Review Coordinator", "Peer Review Associate", "Peer Review Advisor"]:
        assert role in fb["target_roles"], f"Missing target role: {role}"
    assert any("BCA" in e for e in fb["education"])
    assert any("MBA" in e for e in fb["education"])
    assert "35+" in fb["verified_metrics"]["journals_managed"]
    assert "1,000+" in fb["verified_metrics"]["monthly_throughput"]
    assert "60-minute" in fb["verified_metrics"]["closed_task_turnaround"]
    for sys_name in ["Elsevier PTS", "Proof Central", "JSS", "XML Order Generation"]:
        assert sys_name in fb["verified_systems"]
    certs = fb.get("certifications") or []
    assert len(certs) == 3
    certs_joined = " ".join(certs).lower()
    for expected in ["certified peer reviewer course", "cope", "elsevier researcher academy", "clarivate web of science academy", "fundamentals of peer review", "open science", "research metrics"]:
        assert expected in certs_joined
    assert "http" not in certs_joined

    # Ensure zero PII (phone numbers, personal emails, WhatsApp links) in targets.yaml
    raw_yaml = (ROOT / "config" / "targets.yaml").read_text(encoding="utf-8")
    assert not re.search(r"\bwa\.me\b", raw_yaml, flags=re.I)
    assert not re.search(r"[\w.+-]+@(?:gmail|icloud|yahoo|outlook|hotmail)\.\w+", raw_yaml, flags=re.I)
    phone_hits = [
        m.group(0)
        for m in re.finditer(r"(?:\+\d{1,3}[\s\-]?)?(?:\(\d{2,5}\)[\s\-]?)?\d{3,5}(?:[\s\-]?\d{3,5}){1,2}", raw_yaml)
        if 10 <= sum(c.isdigit() for c in m.group(0)) <= 13
    ]
    assert not phone_hits, f"Unexpected phone-like digits in targets.yaml: {phone_hits}"
    # Also ensure fallback JSON serialization doesn't leak email or phone
    fb_str = json.dumps(fb)
    assert "@" not in fb_str
    assert not re.search(r"\d{10,}", fb_str)


def test_generic_data_curation_roles_excluded_unless_stm_production() -> None:
    assert is_excluded_role(
        "Subject Matter Expert – Data Curation (CSD)",
        "Improve data quality and research metadata accuracy for AI initiatives.",
        CFG,
    )
    assert is_excluded_role(
        "Senior Data Discovery and Enrichment Expert I",
        "AI Evaluation, DDE, Clinical Health data pipelines and QA.",
        CFG,
    )
    assert is_excluded_role(
        "Data Discovery and Enrichment Expert II",
        "Life Science Knowledge Strategy and ontology tagging.",
        CFG,
    )
    assert is_excluded_role(
        "Sr. Data Research Analyst II",
        "Own end-to-end data curation initiatives and analytics.",
        CFG,
    )
    # Allowed ONLY if JD explicitly requires STM journal/manuscript production workflows
    assert is_excluded_role(
        "Data Curation Specialist – Journals",
        "Own manuscript production workflow, Elsevier PTS, Proof Central, and JATS XML orders.",
        CFG,
    ) is None


def test_all_targets_have_verified_careers_url_and_strict_thresholds() -> None:
    companies = CFG["companies"]
    assert len(companies) == 28
    names = [c["name"] for c in companies]
    assert len(names) == len(set(names)), "Duplicate company names in targets.yaml"

    tier1 = [c for c in companies if int(c["tier"]) == 1]
    tier2 = [c for c in companies if int(c["tier"]) == 2]
    assert len(tier1) == 11
    assert len(tier2) == 17

    for added in ["MPS Limited", "Aptara", "Lumina Datamatics"]:
        assert added in names, f"Missing newly added vendor: {added}"

    for c in companies:
        url = str(c.get("careers_url") or "")
        assert url.startswith("https://"), f"Missing https careers_url for {c['name']}"

    assert int(CFG["settings"]["max_posting_age_days"]) == 60
    assert int(CFG["settings"]["min_match_score"]) >= 45
    assert float(CFG["settings"]["min_functional_score"]) >= 25.0


def test_dual_track_resume_variants_generated_and_truthful(tmp_path: Path) -> None:
    import importlib.util
    import re
    import subprocess

    spec = importlib.util.spec_from_file_location("script1_mod", ROOT / "script1_profile_audit.py")
    assert spec and spec.loader
    s1 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(s1)

    var_a_path, var_b_path = s1.write_resume_variants(tmp_path)
    assert var_a_path.name == "resume_variant_a_jm_ops.txt"
    assert var_b_path.name == "resume_variant_b_peer_review.txt"
    assert var_a_path.exists() and var_b_path.exists()

    text_a = var_a_path.read_text(encoding="utf-8")
    text_b = var_b_path.read_text(encoding="utf-8")
    low_a = text_a.lower()
    low_b = text_b.lower()

    # Compact 3-line CERTIFICATIONS & TRAINING block in both variants (above EDUCATION)
    for label, txt in [("Variant A", text_a), ("Variant B", text_b)]:
        assert "CERTIFICATIONS & TRAINING" in txt, f"Missing CERTIFICATIONS & TRAINING in {label}"
        assert txt.index("CERTIFICATIONS & TRAINING") < txt.index("EDUCATION"), f"Cert block must appear above EDUCATION in {label}"
        cert_section = txt.split("CERTIFICATIONS & TRAINING\n", 1)[1].split("\n\nEDUCATION", 1)[0]
        cert_lines = [ln for ln in cert_section.splitlines() if ln.strip()]
        assert len(cert_lines) == 3, f"Expected 3 grouped cert lines in {label}, got {len(cert_lines)}"
        assert "Committee on Publication Ethics (COPE)" in cert_section
        assert "Elsevier Researcher Academy" in cert_section
        assert "Clarivate Web of Science Academy" in cert_section

    # Variant A (JM / Publishing PM / Production Editor) key verified signals
    for phrase in [
        "35+ elsevier stm journals",
        "50+ manuscripts/day",
        "1,000+/month",
        "1–2 day slas",
        "60-min post-completion tat",
        "elsevier pts",
        "proof central",
        "jss",
        "xml order generation",
        "apc",
        "oaf",
        "embargo",
        "license control",
        "stakeholder management",
        "onboarding",
        "backup",
    ]:
        assert phrase in low_a, f"Missing expected Variant A phrase: {phrase}"

    # Variant B (Peer Review Coordinator / Editorial Office / JEO) truthful strengths
    for phrase in [
        "uk/us editor/author/jm correspondence",
        "editorial query resolution",
        "compliance/embargo/copyright screening",
        "metadata validation",
        "escalation resolution",
        "sla/tat governance",
    ]:
        assert phrase in low_b, f"Missing expected Variant B phrase: {phrase}"

    # Variant B MUST NEVER claim or inject unverified external platforms or pre-acceptance duties
    for forbidden in ["scholarone", "editorial manager", "commissioning", "editorial board"]:
        assert forbidden not in low_b, f"Unverified term leaked into Variant B: {forbidden}"

    # Zero real PII (no emails or 10+ digit phone numbers) in either generated variant
    for name, body in [("Variant A", text_a), ("Variant B", text_b)]:
        assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", body), f"Email found in {name}"
        assert not re.search(r"\b(?:wa\.me|whatsapp\.com)\b", body, flags=re.I), f"WhatsApp found in {name}"
        assert not re.search(r"\d{10,}", body), f"Long digit sequence found in {name}"

    # Both output paths must be .gitignore'd
    for rel in [
        "outputs/resume_variant_a_jm_ops.txt",
        "outputs/resume_variant_b_peer_review.txt",
        "outputs/profile_optimization_copy_paste.txt",
        "outputs/profile_audit_report.pdf",
    ]:
        rc = subprocess.run(["git", "check-ignore", "-q", rel], cwd=str(ROOT)).returncode
        assert rc == 0, f"Expected {rel} to be .gitignore'd"


def test_pwa_sw_v8_and_iphone17_controls() -> None:
    sw = (ROOT / "docs" / "sw.js").read_text(encoding="utf-8")
    assert 'CACHE_NAME = "stm-jobs-pwa-v8"' in sw
    assert 'addEventListener("push"' in sw
    assert 'addEventListener("notificationclick"' in sw

    html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    assert 'viewport-fit=cover' in html
    assert 'black-translucent' in html
    for required_id in [
        "new-jobs-banner",
        "btn-show-new",
        "btn-mark-seen",
        "filter-status",
        "pipeline-summary-text",
        "dialog-backup",
        "btn-export-tracker",
        "btn-import-tracker",
        "toast-region",
    ]:
        assert f'id="{required_id}"' in html, f"Missing element id={required_id} in docs/index.html"


def _load_script1():
    import importlib.util

    spec = importlib.util.spec_from_file_location("script1_wide", ROOT / "script1_profile_audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_update_packs_and_resume_pdfs_are_complete_and_quarantined(tmp_path: Path) -> None:
    import re
    import subprocess

    from stm_intel.nlp_audit import generate_update_files, parse_certifications
    from stm_intel.pdf_parser import extract_pdf_text

    s1 = _load_script1()
    var_a, var_b = s1.write_resume_variants(tmp_path)
    jds = [{"company": "Elsevier", "title": "Journal Manager", "description": "peer review, ScholarOne, LaTeX, open access", "track": "jm_pm"}]
    paths = generate_update_files(tmp_path, jds, CFG, var_a.read_text(), var_b.read_text())
    assert [p.name for p in paths] == ["update_linkedin.txt", "update_naukri.txt", "update_github_portfolio.txt", "update_resume.txt"]
    assert len(parse_certifications(CFG)) == 10

    banned = ["scholarone", "editorial manager", "commissioning", "editorial board", "latex"]
    for path in paths:
        text = path.read_text()
        live, dna = text.split("DO NOT ADD UNLESS VERIFIED")
        assert "Certified Peer Reviewer Course" in live
        for term in banned:
            assert term not in live.lower() and term in dna.lower(), (path.name, term)
    for title, limit, path in (("HEADLINE (", 220, paths[0]), ("RESUME HEADLINE (", 250, paths[1])):
        headline = path.read_text().split(title, 1)[1].split("\n")[2]
        assert 0 < len(headline) <= limit

    for variant in (var_a, var_b):
        assert "Certified Peer Reviewer Course" in variant.read_text()
    pdfs = s1.build_local_resumes(tmp_path, tmp_path / "profiles", var_a, var_b)
    for pdf in pdfs:
        low = " ".join(extract_pdf_text(pdf)["text"].split()).lower()
        assert "certified peer reviewer course" in low
        assert "[full name]" not in low and "[phone]" not in low
        assert not any(term in low for term in banned)

    for rel in ["outputs/update_linkedin.txt", "outputs/Jeevan_Surya_Resume_JM_Ops.pdf",
                "inputs/my_profiles/contact.txt", "data/wide_jds.json"]:
        assert subprocess.run(["git", "check-ignore", "-q", rel], cwd=str(ROOT)).returncode == 0, rel


def test_existing_resume_is_not_overwritten_without_contact_details(tmp_path: Path) -> None:
    s1 = _load_script1()
    var_a, var_b = s1.write_resume_variants(tmp_path)
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "resume.pdf").write_bytes(b"real resume")
    s1.build_local_resumes(tmp_path, profiles, var_a, var_b)
    assert (profiles / "resume.pdf").read_bytes() == b"real resume"


def test_wide_scrape_dual_layer_filter() -> None:
    s1 = _load_script1()
    body = "Manage journal manuscripts, peer review and production schedules with authors."
    assert s1.classify_wide_role("Journal Manager", body) == "jm_pm"
    assert s1.classify_wide_role("Peer Review Coordinator", body) == "peer_review"
    for title in ["General Manager", "Copy Editor", "Copy Editing Lead", "Pre-editing Associate",
                  "Language Editor", "Proofreader", "LaTeX Pagination", "Typesetter", "Quality Controller",
                  "IT Project Manager", "Product Manager", "Editorial Intern"]:
        assert s1.classify_wide_role(title, body) is None, title
    assert s1.classify_wide_role("Production Editor", "Video production for a film studio.") is None
    assert s1.classify_wide_role("Project Editor", "PhD required. Edit journal manuscripts.", "Nature") == "jm_pm"


def test_target_role_matching_and_history(tmp_path):
    from stm_intel.roles import keyword_report, target_role, update_history

    assert target_role("Journal Manager-1026-CHN") == "journal_manager"
    assert target_role("Project Manager, Journals") == "journal_manager"
    assert target_role("Senior Editorial Coordinator") == "peer_review"
    assert target_role("Publishing Director, Journals") is None
    assert target_role("Journal Sales Manager") is None

    path = tmp_path / "history.json"
    job = {"title": "Peer Review Coordinator", "company": "X", "apply_url": "u", "description": "ScholarOne and SLAs secret text"}
    assert update_history(path, [job], "2026-12-31") == 1
    assert update_history(path, [{**job, "description": ""}], "2027-01-01") == 0
    saved = path.read_text()
    assert "secret text" not in saved and "ScholarOne" in saved and "2026-12-31" in saved

    report = keyword_report([], path, "SLAs peer review")
    assert report.index("ScholarOne") > report.index("DO NOT ADD UNLESS VERIFIED", report.index("PEER REVIEW"))


def test_rate_limited_target_roles_stay_visible(monkeypatch):
    from stm_intel import scrapers
    from stm_intel.http_client import BlockedPortalError

    class Limited:
        def post_json(self, *a, **k):
            return {"total": 2, "jobPostings": [
                {"title": "Journal Manager", "externalPath": "/job/a", "locationsText": "Chennai, India", "postedOn": "Posted Today"},
                {"title": "Editorial Project Manager", "externalPath": "/job/b", "locationsText": "Chennai, India", "postedOn": "Posted Today"},
            ]}

        def get_json(self, *a, **k):
            raise BlockedPortalError("HTTP 429")

    monkeypatch.setattr(scrapers.time, "sleep", lambda s: None)
    cfg = load_config(ROOT / "config" / "targets.yaml")
    company = next(c for c in cfg["companies"] if c["name"] == "Elsevier")
    jobs, status = scrapers.scrape_workday_cxs(company, Limited(), cfg)
    assert [j["title"] for j in jobs] == ["Journal Manager"]
    assert jobs[0]["title_only"] and status["status"] == "partial"
