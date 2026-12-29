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
