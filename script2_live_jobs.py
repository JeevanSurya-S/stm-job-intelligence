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
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from stm_intel.roles import target_role, update_history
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
    parser.add_argument("--min-match-score", type=int, default=None, help="Drop low-relevance matches (defaults to config settings.min_match_score).")
    return parser.parse_args()


def load_candidate_context(resume_path: Path, cfg: dict[str, Any]) -> tuple[list[str], str, str]:
    """Load candidate terms from resume.pdf when available, else sanitized YAML baseline."""
    fallback = cfg.get("fallback_candidate_profile", {})
    cert_entries = [str(c) for c in (fallback.get("certifications") or [])]
    cert_terms = [
        t
        for t in ("cope", "publication ethics", "open science", "research metrics", "peer review", "certified peer reviewer")
        if any(t in c.lower() for c in cert_entries)
    ]
    # Index every individual course name ("Issuer: Course (8h), Course (Dec 2026)")
    for entry in cert_entries:
        courses = entry.split(": ", 1)[-1]
        cert_terms.extend(
            re.sub(r"\s*\([^)]*\)", "", course).strip().lower()
            for course in courses.split(", ")
        )
    raw_terms = [
        *(str(s).lower() for s in fallback.get("skills", [])),
        *(str(s).lower() for s in fallback.get("verified_systems", [])),
        *cert_terms,
    ]
    base_skills = list(dict.fromkeys(raw_terms))
    if resume_path.exists():
        try:
            parsed = extract_pdf_text(resume_path)
            text_norm = normalize_text(" ".join([parsed["text"], *cert_entries]))
            logger.info("Using local resume PDF for candidate scoring: %s (%d words + %d certs)", resume_path.name, parsed["word_count"], len(cert_entries))
            return base_skills, text_norm, "resume.pdf"
        except Exception as exc:
            logger.warning("Failed parsing %s (%s); falling back to config profile", resume_path, exc)

    logger.info("Resume PDF not present; using sanitized fallback_candidate_profile from targets.yaml (CI-safe)")
    synthetic_text = normalize_text(" ".join([
        fallback.get("current_title", ""),
        " ".join(fallback.get("target_roles", [])),
        " ".join(base_skills),
        " ".join(cert_entries),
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
        ("dehradun", "Dehradun"),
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


FALLBACK_STATUSES = {"blocked", "http_429", "error", "timeout", "partial"}


def load_previous_snapshot(json_path: Path) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], str | None, int]:
    """Load existing active_jobs.json grouped by base_company for graceful degradation."""
    if not json_path.exists():
        return {}, {}, None, 0
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not parse prior snapshot %s: %s", json_path, exc)
        return {}, {}, None, 0

    prior_updated = data.get("last_updated")
    grouped: dict[str, list[dict[str, Any]]] = {}
    last_ok_by_co: dict[str, str] = {}

    for ps in (data.get("portal_health") or data.get("portal_statuses") or []):
        co_name = str(ps.get("company") or "").strip()
        ts = ps.get("last_successful_fetch")
        if co_name and ts:
            last_ok_by_co[co_name] = str(ts)

    prior_jobs = data.get("jobs") or []
    for j in prior_jobs:
        base_co = str(j.get("base_company") or j.get("company") or "").strip()
        if base_co.startswith("Springer Nature"):
            base_co = "Springer Nature"
        if not base_co:
            continue
        grouped.setdefault(base_co, []).append(j)
        if base_co not in last_ok_by_co:
            ts = j.get("last_successful_fetch") or prior_updated
            if ts:
                last_ok_by_co[base_co] = str(ts)

    # Also backfill clean ok companies from prior run if they had no jobs yet
    for ps in (data.get("portal_health") or data.get("portal_statuses") or []):
        co_name = str(ps.get("company") or "").strip()
        if co_name and co_name not in last_ok_by_co and ps.get("status") == "ok" and prior_updated:
            last_ok_by_co[co_name] = str(prior_updated)

    return grouped, last_ok_by_co, prior_updated, len(prior_jobs)


def reconcile_company_snapshot(
    company_name: str,
    fresh_rows: list[dict[str, Any]],
    status: dict[str, Any],
    prior_jobs: list[dict[str, Any]],
    prior_last_ok: str | None,
    now_iso: str,
    cfg: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Replace company jobs on clean HTTP 200 fetch; preserve prior jobs as stale on 429/block/partial/error."""
    raw_status = str(status.get("status") or "unknown").lower()
    note_low = str(status.get("note") or "").lower()
    is_rate_limited_or_partial = (
        raw_status in FALLBACK_STATUSES
        or "429" in note_low
        or "partial fetch" in note_low
    )

    if not is_rate_limited_or_partial and raw_status == "ok":
        stamped = [{**row, "stale": False, "last_successful_fetch": now_iso} for row in fresh_rows]
        status["fallback_used"] = False
        status["preserved_stale_count"] = 0
        status["last_successful_fetch"] = now_iso
        status["live_matches"] = len(stamped)
        return stamped, status

    if raw_status == "no_public_feed":
        status["fallback_used"] = False
        status["preserved_stale_count"] = 0
        status["last_successful_fetch"] = prior_last_ok
        status["live_matches"] = 0
        return [], status

    # Graceful fallback for blocked / http_429 / error / timeout / partial
    fresh_stamped = [{**row, "stale": False, "last_successful_fetch": now_iso} for row in fresh_rows]
    fresh_urls = {str(r.get("apply_url") or "").strip() for r in fresh_stamped if r.get("apply_url")}

    preserved: list[dict[str, Any]] = []
    for old in prior_jobs:
        url = str(old.get("apply_url") or "").strip()
        if url and url in fresh_urls:
            continue
        # Respect current hard negative/location filters so old scientific/marketing/data-curation leaks aren't resurrected
        if is_excluded_role(old.get("title", ""), old.get("summary", ""), cfg):
            continue
        loc_ok, _ = classify_location(old.get("location", ""), old.get("summary", ""), cfg)
        if not loc_ok:
            continue
        max_age = cfg.get("settings", {}).get("max_posting_age_days", 60)
        if is_closed_or_expired(old.get("title", ""), old.get("summary", ""), old.get("age_days"), max_age):
            continue
        preserved.append({
            **old,
            "stale": True,
            "last_successful_fetch": old.get("last_successful_fetch") or prior_last_ok,
        })

    combined = fresh_stamped + preserved
    status["fallback_used"] = len(preserved) > 0
    status["preserved_stale_count"] = len(preserved)
    status["last_successful_fetch"] = now_iso if fresh_stamped else prior_last_ok
    status["live_matches"] = len(fresh_stamped)
    if preserved:
        suffix = f"Preserved {len(preserved)} cached listing(s) from {prior_last_ok or 'prior snapshot'}"
        status["note"] = f"{status.get('note', '').strip()} | {suffix}".strip(" |")
        logger.warning("[%s] %s (%s)", company_name, suffix, raw_status)
    return combined, status


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    settings = cfg.get("settings", {})
    max_jd = args.max_jd_per_company or int(settings.get("max_live_jd_fetches_per_company", 45))
    max_age = settings.get("max_posting_age_days", 120)
    min_match_score = (
        args.min_match_score if args.min_match_score is not None
        else int(settings.get("min_match_score", 45))
    )
    min_functional_score = float(settings.get("min_functional_score", 25.0))

    docs_data_dir = ROOT / "docs" / "data"
    out_dir = ROOT / "outputs"
    json_path = docs_data_dir / "active_jobs.json"
    prior_by_co, prior_last_ok, prior_updated, prior_total_jobs = load_previous_snapshot(json_path)
    if prior_total_jobs:
        logger.info("Loaded prior snapshot: %d jobs across %d companies", prior_total_jobs, len(prior_by_co))

    candidate_terms, candidate_text_norm, profile_source = load_candidate_context(Path(args.resume), cfg)
    now_iso = datetime.now(timezone.utc).isoformat()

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

    logger.info(
        "Scraping active India STM openings across %d companies (mode=live, min_match=%d%%, min_func=%.1f)",
        len(companies),
        min_match_score,
        min_functional_score,
    )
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
            # Enforce strict post-acceptance STM relevance & match thresholds
            if not row.get("title_only") and (
                score_info["functional_score"] < min_functional_score or score_info["match_score"] < min_match_score
            ):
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
                "track": score_info["track"],
                "track_label": score_info["track_label"],
                "age_decay": score_info["age_decay"],
                "top_matched_keywords": score_info["top_matched_keywords"],
                "missing_keywords": score_info["missing_keywords"],
                "summary": (
                    "Description not read (portal rate limit). Open the link to check the role."
                    if row.get("title_only") else build_summary_snippet(desc, 220)
                ),
                "target_role": target_role(title),
                "description": desc,
                "source_adapter": row.get("source_adapter", ""),
            })

        status["careers_url"] = company.get("careers_url") or status.get("careers_url") or status.get("portal_url", "")
        status["tier"] = int(company.get("tier", status.get("tier", 2)))
        reconciled_rows, status = reconcile_company_snapshot(
            cname,
            scored_rows,
            status,
            prior_by_co.get(cname, []),
            prior_last_ok.get(cname) or prior_updated,
            now_iso,
            cfg,
        )
        portal_statuses.append(status)
        all_jobs.extend(reconciled_rows)
        logger.info(
            "  -> %-28s | status=%-14s | raw=%3d | fresh=%2d | cached=%2d %s",
            cname,
            status["status"],
            status.get("raw_listings", 0),
            status.get("live_matches", 0),
            status.get("preserved_stale_count", 0),
            f"| {status['note'][:90]}" if status.get("note") else "",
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

    added = update_history(ROOT / "data" / "role_history.json", deduped, now_iso[:10])
    logger.info("Target-role history: %d new openings", added)

    # Strip full JD body from PWA JSON so mobile payload stays super fast & small
    pwa_jobs = []
    for j in deduped:
        item = {k: v for k, v in j.items() if k != "description"}
        pwa_jobs.append(item)

    # Global Empty-Feed Guard: never overwrite a populated feed with 0 total jobs
    if len(pwa_jobs) == 0 and prior_total_jobs > 0:
        logger.error(
            "ABORT: Global empty-feed guard triggered (0 live+cached jobs vs %d in prior %s). "
            "Refusing to overwrite active_jobs.json.",
            prior_total_jobs,
            json_path,
        )
        return 1

    counts_by_company = Counter(j["company"] for j in pwa_jobs)
    counts_by_side = Counter(j["side"] for j in pwa_jobs)
    counts_by_track = Counter(j.get("track", "jm_pm") for j in pwa_jobs)
    stale_count = sum(1 for j in pwa_jobs if j.get("stale"))

    docs_data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    portal_health = [
        {
            "company": s["company"],
            "side": s["side"],
            "tier": int(s.get("tier", 2)),
            "adapter": s["adapter"],
            "status": s["status"],
            "portal_url": s["portal_url"],
            "careers_url": s.get("careers_url") or s["portal_url"],
            "raw_listings": s.get("raw_listings", 0),
            "live_matches": s.get("live_matches", 0),
            "preserved_stale_count": s.get("preserved_stale_count", 0),
            "fallback_used": bool(s.get("fallback_used", False)),
            "last_successful_fetch": s.get("last_successful_fetch"),
            "note": s.get("note", ""),
        }
        for s in portal_statuses
    ]

    payload = {
        "last_updated": now_iso,
        "profile_source": profile_source,
        "min_match_score": min_match_score,
        "min_functional_score": min_functional_score,
        "max_posting_age_days": max_age,
        "total_active_jobs": len(pwa_jobs),
        "stale_jobs_count": stale_count,
        "jm_pm_count": counts_by_track.get("jm_pm", 0),
        "peer_review_count": counts_by_track.get("peer_review", 0),
        "publisher_count": counts_by_side.get("Client Publisher", 0),
        "vendor_count": counts_by_side.get("Vendor", 0),
        "counts_by_track": {
            "jm_pm": counts_by_track.get("jm_pm", 0),
            "peer_review": counts_by_track.get("peer_review", 0),
        },
        "counts_by_company": dict(sorted(counts_by_company.items())),
        "http_stats": {
            "live_requests": client.live_requests,
            "cache_hits": client.cache_hits,
            "min_delay_seconds": client.min_delay_seconds,
        },
        "portal_health": portal_health,
        "portal_statuses": portal_health,
        "jobs": pwa_jobs,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = out_dir / "active_jobs.csv"
    csv_fields = [
        "company", "side", "tier", "track", "track_label", "title", "location", "city_bucket", "work_mode",
        "posted_date", "posted_age", "match_score", "functional_score",
        "candidate_overlap_pct", "age_decay", "stale", "last_successful_fetch",
        "top_matched_keywords", "missing_keywords", "apply_url",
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
          f"(JM & PM: {payload['jm_pm_count']} | Peer Review: {payload['peer_review_count']} "
          f"| Publishers: {payload['publisher_count']} | Vendors: {payload['vendor_count']} | Cached/Stale: {stale_count})")
    print(f"Scoring source             : {profile_source} (max_age={max_age}d, min_match={min_match_score}%)")
    print("-" * 72)
    print("Per-Company Breakdown:")
    for s in portal_statuses:
        fb = " [FALLBACK]" if s.get("fallback_used") else ""
        print(
            f"  • {s['company']:<29} | {s['status']:<14} | raw={s.get('raw_listings', 0):3d} "
            f"| fresh={s.get('live_matches', 0):2d} | cached={s.get('preserved_stale_count', 0):2d}{fb}"
        )
    print("-" * 72)
    print("Top 10 Matches:")
    for i, j in enumerate(pwa_jobs[:10], 1):
        tag = " [CACHED]" if j.get("stale") else ""
        trk = "JM/PM" if j.get("track") == "jm_pm" else "PR/EO"
        print(f"  {i:2d}. [{j['match_score']:2d}% | {trk}] {j['company']} — {j['title']} ({j['city_bucket']} | {j['posted_age']}){tag}")
    print("-" * 72)
    print(f"Generated Outputs:\n  - {json_path}\n  - {csv_path}")
    print("=" * 72 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
