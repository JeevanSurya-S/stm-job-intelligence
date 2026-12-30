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

    # All 9 defendable operational terms present in copy-paste section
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
    ]:
        assert ok_term in copy_low, f"Missing defendable term in copy-paste section: {ok_term}"

    # Pre-acceptance/academic terms strictly excluded from copy-paste blocks & listed in DO NOT ADD
    for bad_term in ["commissioning", "editorial board", "peer review"]:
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
    assert len(jobs) == 2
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
                "title": "Senior Data Discovery and Enrichment Expert I",
                "location": "Chennai, India",
                "summary": "STM metadata and data discovery.",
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
    assert preserved[0]["title"] == "Senior Data Discovery and Enrichment Expert I"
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
