#!/usr/bin/env python3
"""Script 2 — Active STM Job Openings Scraper & PWA Data Exporter.

Completely independent from script1_profile_audit.py.
Hard constraints:
- ZERO account access (no logins, no cookies, no session tokens, no auto-applying).
- Public career portals & ATS endpoints only, >=2s rate-limit delay, SHA-256 disk cache.
- Active-only filtering + deduplication by (company, normalized_title, location).
- Gracefully uses inputs/my_profiles/resume.pdf locally OR sanitized fallback profile in GitHub Actions.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from stm_intel.config import load_config
from stm_intel.http_client import CachedRateLimitedClient
from stm_intel.matching import (
    classify_location,
    deduplicate_jobs,
    is_closed_or_expired,
    is_excluded_role,
    normalize_text,
    score_job_against_candidate,
)
from stm_intel.pdf_parser import extract_pdf_text
from stm_intel.scrapers import scrape_company

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("script2_live_jobs")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape active India STM publishing openings and export JSON/CSV.")
    parser.add_argument("--config", default=str(ROOT / "config" / "targets.yaml"))
    parser.add_argument("--resume", default=str(ROOT / "inputs" / "my_profiles" / "resume.pdf"))
    parser.add_argument("--no-cache", action="store_true", help="Force fresh network requests.")
    parser.add_argument("--listing-ttl-hours", type=float, default=None, help="Cache lifetime for listing pages.")
    parser.add_argument("--max-jd-per-company", type=int, default=None)
    parser.add_argument("--min-match-score", type=int, default=18, help="Drop ultra-low-relevance noise.")
    return parser.parse_args()


def load_candidate_context(resume_path: Path, cfg: dict[str, Any]) -> tuple[list[str], str, str]:
    """Load candidate terms from resume.pdf when available, else sanitized YAML baseline."""
    fallback = cfg.get("fallback_candidate_profile", {})
    base_skills = [str(s).lower() for s in fallback.get("skills", [])]
    if resume_path.exists():
        try:
            parsed = extract_pdf_text(resume_path)
            text_norm = normalize_text(parsed["text"])
            logger.info("Using local resume PDF for candidate scoring: %s (%d words)", resume_path.name, parsed["word_count"])
            return base_skills, text_norm, "resume.pdf"
        except Exception as exc:
            logger.warning("Failed parsing %s (%s); falling back to config profile", resume_path, exc)

    logger.info("Resume PDF not present; using sanitized fallback_candidate_profile from targets.yaml (CI-safe)")
    synthetic_text = normalize_text(" ".join([
        fallback.get("current_title", ""),
        " ".join(fallback.get("target_roles", [])),
        " ".join(base_skills),
    ]))
    return base_skills, synthetic_text, "config_fallback"


def clean_city_label(location: str) -> str:
    low = (location or "").lower()
    mapping = [
        ("chennai", "Chennai"),
        ("puducherry", "Puducherry"),
        ("pondicherry", "Puducherry"),
        ("madurai", "Madurai"),
        ("bengaluru", "Bengaluru"),
        ("bangalore", "Bengaluru"),
        ("pune", "Pune"),
        ("noida", "Noida"),
        ("gurugram", "Gurugram"),
        ("gurgaon", "Gurugram"),
        ("hyderabad", "Hyderabad"),
        ("mumbai", "Mumbai"),
        ("delhi", "Delhi/NCR"),
        ("coimbatore", "Coimbatore"),
        ("remote", "Remote"),
    ]
    matched: list[str] = []
    for needle, label in mapping:
        if needle in low and label not in matched:
            matched.append(label)
    return ", ".join(matched) if matched else (location.strip() or "India")


def build_summary_snippet(desc: str, max_len: int = 240) -> str:
    clean = " ".join((desc or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rsplit(" ", 1)[0] + "…"


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    settings = cfg.get("settings", {})
    max_jd = args.max_jd_per_company or int(settings.get("max_live_jd_fetches_per_company", 45))
    max_age = settings.get("max_posting_age_days", 120)

    candidate_terms, candidate_text_norm, profile_source = load_candidate_context(Path(args.resume), cfg)

    client = CachedRateLimitedClient(
        cache_dir=ROOT / "data" / "cache",
        min_delay_seconds=max(2.0, float(settings.get("min_delay_seconds", 2.0))),
        cache_ttl_hours=(
            args.listing_ttl_hours if args.listing_ttl_hours is not None
            else float(settings.get("cache_ttl_hours", 12))
        ),
        timeout=int(settings.get("request_timeout_seconds", 20)),
        use_cache=not args.no_cache,
    )

    all_jobs: list[dict[str, Any]] = []
    portal_statuses: list[dict[str, Any]] = []
    companies = cfg.get("companies", [])

    logger.info("Scraping active India STM openings across %d companies (mode=live, >=2s delay)", len(companies))
    for company in companies:
        cname = company["name"]
        rows, status = scrape_company(
            company,
            client,
            cfg,
            mode="live",
            max_jd_fetches=max_jd,
        )
        scored_rows: list[dict[str, Any]] = []
        for row in rows:
            title = row.get("title", "")
            desc = row.get("description", "")
            if is_excluded_role(title, desc, cfg):
                continue
            if is_closed_or_expired(title, desc, row.get("age_days"), max_age):
                continue
            loc_ok, work_mode = classify_location(row.get("location", ""), desc, cfg)
            if not loc_ok:
                continue

            score_info = score_job_against_candidate(row, candidate_terms, candidate_text_norm, cfg)
            # Require genuine functional STM signal (functional_score >= 10) unless role matches strong title archetype
            if score_info["functional_score"] < 10.0 or score_info["match_score"] < args.min_match_score:
                continue

            age_days = row.get("age_days")
            posted_age = (
                "Today" if age_days == 0 else
                "1 day ago" if age_days == 1 else
                f"{age_days} days ago" if age_days is not None else
                (row.get("posted_raw") or "Listed live")
            )

            # Check if Macmillan role surfaced via Springer Nature group portal
            display_company = row["company"]
            if row.get("department") == "Macmillan / Springer Nature":
                display_company = "Springer Nature (Macmillan)"

            scored_rows.append({
                "company": display_company,
                "base_company": row["company"],
                "side": row["side"],
                "tier": row["tier"],
                "title": title,
                "location": row.get("location", "India"),
                "city_bucket": clean_city_label(row.get("location", "")),
                "work_mode": work_mode,
                "posted_date": row.get("posted_date"),
                "posted_age": posted_age,
                "age_days": age_days,
                "apply_url": row.get("apply_url", ""),
                "department": row.get("department", ""),
                "match_score": score_info["match_score"],
                "functional_score": score_info["functional_score"],
                "candidate_overlap_pct": score_info["candidate_overlap_pct"],
                "top_matched_keywords": score_info["top_matched_keywords"],
                "missing_keywords": score_info["missing_keywords"],
                "summary": build_summary_snippet(desc, 220),
                "description": desc,
                "source_adapter": row.get("source_adapter", ""),
            })

        status["live_matches"] = len(scored_rows)
        portal_statuses.append(status)
        all_jobs.extend(scored_rows)
        logger.info(
            "  -> %-26s | status=%-14s | raw=%3d | live_matches=%2d %s",
            cname,
            status["status"],
            status.get("raw_listings", 0),
            len(scored_rows),
            f"| {status['note'][:80]}" if status.get("note") else "",
        )

    # Deduplicate by (company, normalized_title, location) and sort by Match Score desc, then newest
    deduped = deduplicate_jobs(all_jobs)
    deduped.sort(
        key=lambda j: (
            -int(j.get("match_score", 0)),
            j.get("age_days") if j.get("age_days") is not None else 9999,
            j.get("company", ""),
            j.get("title", ""),
        )
    )

    # Strip full JD body from PWA JSON so mobile payload stays super fast & small
    pwa_jobs = []
    for j in deduped:
        item = {k: v for k, v in j.items() if k != "description"}
        pwa_jobs.append(item)

    now_iso = datetime.now(timezone.utc).isoformat()
    counts_by_company = Counter(j["company"] for j in pwa_jobs)
    counts_by_side = Counter(j["side"] for j in pwa_jobs)

    docs_data_dir = ROOT / "docs" / "data"
    out_dir = ROOT / "outputs"
    docs_data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = docs_data_dir / "active_jobs.json"
    payload = {
        "last_updated": now_iso,
        "profile_source": profile_source,
        "total_active_jobs": len(pwa_jobs),
        "publisher_count": counts_by_side.get("Client Publisher", 0),
        "vendor_count": counts_by_side.get("Vendor", 0),
        "counts_by_company": dict(sorted(counts_by_company.items())),
        "http_stats": {
            "live_requests": client.live_requests,
            "cache_hits": client.cache_hits,
            "min_delay_seconds": client.min_delay_seconds,
        },
        "portal_statuses": [
            {
                "company": s["company"],
                "side": s["side"],
                "adapter": s["adapter"],
                "status": s["status"],
                "portal_url": s["portal_url"],
                "raw_listings": s.get("raw_listings", 0),
                "live_matches": s.get("live_matches", 0),
                "note": s.get("note", ""),
            }
            for s in portal_statuses
        ],
        "jobs": pwa_jobs,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = out_dir / "active_jobs.csv"
    csv_fields = [
        "company", "side", "tier", "title", "location", "city_bucket", "work_mode",
        "posted_date", "posted_age", "match_score", "functional_score",
        "candidate_overlap_pct", "top_matched_keywords", "missing_keywords", "apply_url",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=csv_fields)
        writer.writeheader()
        for j in pwa_jobs:
            row = {k: j.get(k, "") for k in csv_fields}
            row["top_matched_keywords"] = "; ".join(j.get("top_matched_keywords", []))
            row["missing_keywords"] = "; ".join(j.get("missing_keywords", []))
            writer.writerow(row)

    print("\n" + "=" * 72)
    print("SCRIPT 2 COMPLETE — LIVE ACTIVE JOBS SUMMARY")
    print("=" * 72)
    print(f"Total active matching jobs : {len(pwa_jobs)} "
          f"(Client Publishers: {payload['publisher_count']} | Vendors: {payload['vendor_count']})")
    print(f"Scoring source             : {profile_source}")
    print("-" * 72)
    print("Per-Company Breakdown:")
    for s in portal_statuses:
        print(f"  • {s['company']:<26} | {s['status']:<14} | raw={s.get('raw_listings', 0):3d} | matched={s.get('live_matches', 0):2d}")
    print("-" * 72)
    print("Top 10 Matches:")
    for i, j in enumerate(pwa_jobs[:10], 1):
        print(f"  {i:2d}. [{j['match_score']:2d}%] {j['company']} — {j['title']} ({j['city_bucket']} | {j['posted_age']})")
    print("-" * 72)
    print(f"Generated Outputs:\n  - {json_path}\n  - {csv_path}")
    print("=" * 72 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
