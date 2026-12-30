#!/usr/bin/env python3
"""Script 1 — Public STM JD Keyword Scraper, 3-PDF Profile Auditor & Copy-Paste Exporter.

Completely independent from script2_live_jobs.py.
Hard constraints:
- ZERO account access (no LinkedIn/Naukri/portal logins, no cookies, no session tokens).
- Public career portals & ATS endpoints only, >=2s rate-limit delay, SHA-256 disk cache.
- Never prints or exports phone numbers into generated reports/copy-paste packs.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from stm_intel.config import load_config
from stm_intel.http_client import CachedRateLimitedClient
from stm_intel.matching import deduplicate_jobs, score_functional_stm_relevance
from stm_intel.nlp_audit import (
    audit_pdf_against_dictionary,
    build_pdf_audit_report,
    build_weighted_keyword_dictionary,
    generate_copy_paste_pack,
)
from stm_intel.pdf_parser import analyze_document_structure, extract_pdf_text
from stm_intel.scrapers import scrape_company

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("script1_profile_audit")


PROFILE_SPECS = [
    ("linkedin", "LinkedIn Profile", "linkedin_profile.pdf"),
    ("naukri", "Naukri Profile", "naukri_profile.pdf"),
    ("resume", "Interview Resume", "resume.pdf"),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scrape public STM JDs and audit candidate PDF profiles.")
    parser.add_argument("--config", default=str(ROOT / "config" / "targets.yaml"))
    parser.add_argument("--profiles-dir", default=str(ROOT / "inputs" / "my_profiles"))
    parser.add_argument("--skip-scrape", action="store_true", help="Reuse existing data/scraped_jds.json corpus.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass HTTP disk cache.")
    parser.add_argument("--max-jd-per-company", type=int, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    cfg = load_config(args.config)
    settings = cfg.get("settings", {})
    max_jd = args.max_jd_per_company or int(settings.get("max_jd_fetches_per_company", 35))

    data_dir = ROOT / "data"
    out_dir = ROOT / "outputs"
    data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    scraped_path = data_dir / "scraped_jds.json"
    jds: list[dict[str, Any]] = []
    portal_statuses: list[dict[str, Any]] = []

    if args.skip_scrape and scraped_path.exists():
        logger.info("Loading cached corpus from %s", scraped_path)
        corpus_payload = json.loads(scraped_path.read_text(encoding="utf-8"))
        jds = corpus_payload.get("jds", [])
        portal_statuses = corpus_payload.get("portal_statuses", [])
    else:
        client = CachedRateLimitedClient(
            cache_dir=data_dir / "cache",
            min_delay_seconds=max(2.0, float(settings.get("min_delay_seconds", 2.0))),
            cache_ttl_hours=float(settings.get("cache_ttl_hours", 12)),
            timeout=int(settings.get("request_timeout_seconds", 20)),
            use_cache=not args.no_cache,
        )
        companies = cfg.get("companies", [])
        logger.info("Starting public corpus scrape across %d target companies (mode=corpus, >=2s delay)", len(companies))
        for company in companies:
            cname = company["name"]
            logger.info("Scraping %s (%s)...", cname, company.get("adapter"))
            rows, status = scrape_company(
                company,
                client,
                cfg,
                mode="corpus",
                max_jd_fetches=max_jd,
            )
            # Keep JDs with real functional STM relevance (or explicit Elsevier/publisher corpus entries)
            kept: list[dict[str, Any]] = []
            for row in rows:
                fscore, signals = score_functional_stm_relevance(row.get("title", ""), row.get("description", ""), cfg)
                if fscore >= 12.0:
                    row["functional_score"] = fscore
                    row["matched_stm_signals"] = signals[:15]
                    kept.append(row)
            status["corpus_jds_kept"] = len(kept)
            portal_statuses.append(status)
            jds.extend(kept)
            logger.info(
                "  -> %s | status=%s | raw=%d | fetched=%d | kept=%d %s",
                cname,
                status["status"],
                status.get("raw_listings", 0),
                status.get("details_fetched", 0),
                len(kept),
                f"| {status['note']}" if status.get("note") else "",
            )

        jds = deduplicate_jobs(jds)
        scraped_payload = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "total_jds": len(jds),
            "http_stats": {
                "live_requests": client.live_requests,
                "cache_hits": client.cache_hits,
                "min_delay_seconds": client.min_delay_seconds,
            },
            "portal_statuses": portal_statuses,
            "jds": jds,
        }
        scraped_path.write_text(json.dumps(scraped_payload, indent=2, ensure_ascii=False), encoding="utf-8")
        logger.info("Saved %d deduplicated STM JDs to %s (live=%d, cache=%d)", len(jds), scraped_path, client.live_requests, client.cache_hits)

    if not jds:
        logger.error("No STM JDs were scraped; check network connectivity or portal availability.")
        return 1

    # 2. NLP Extraction & 4-bucket Weighting (Elsevier 1.5x)
    keyword_dict = build_weighted_keyword_dictionary(jds)
    dict_path = out_dir / "ats_keyword_dictionary.json"
    dict_path.write_text(json.dumps(keyword_dict, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Saved weighted ATS dictionary to %s", dict_path)

    # 3. Parse the 3 attached PDFs & run separate gap audits
    profiles_dir = Path(args.profiles_dir)
    audits: list[dict[str, Any]] = []
    for doc_key, doc_label, file_name in PROFILE_SPECS:
        pdf_path = profiles_dir / file_name
        if not pdf_path.exists():
            logger.warning("Missing PDF: %s — skipping", pdf_path)
            continue
        parsed = extract_pdf_text(pdf_path)
        structure = analyze_document_structure(file_name, parsed["text"])
        audit = audit_pdf_against_dictionary(doc_key, doc_label, parsed, structure, keyword_dict)
        audits.append(audit)
        els_str = f"{audit['elsevier_ats_coverage_pct']:5.1f}%" if audit["elsevier_ats_coverage_pct"] is not None else "  N/A "
        logger.info(
            "Audited %-18s | Overall ATS: %5.1f%% | Elsevier ATS: %s | Missing top terms: %d | Flags: %d",
            doc_label,
            audit["overall_ats_coverage_pct"],
            els_str,
            len(audit["missing_high_priority"]),
            len(structure.get("structural_issues", [])),
        )

    if not audits:
        # The copy-paste pack is still useful without PDFs, but no gap audit can be claimed.
        logger.warning("No PDFs found in %s; writing the copy-paste pack only (no coverage scores or gap list).", profiles_dir)
        empty = {"doc_key": "resume", "missing_high_priority": [], "elsevier_top_missing": []}
        txt_path = out_dir / "profile_optimization_copy_paste.txt"
        txt_path.write_text(
            "NOTE: No profile PDFs were available for this run, so the gap list below is empty.\n\n"
            + generate_copy_paste_pack(keyword_dict, [empty]),
            encoding="utf-8",
        )
        print(f"PDF audit NOT run. Copy-paste pack: {txt_path}")
        return 2

    # Optional note if portfolio_page.pdf exists
    portfolio_pdf = profiles_dir / "portfolio_page.pdf"
    if portfolio_pdf.exists():
        parsed_port = extract_pdf_text(portfolio_pdf)
        struct_port = analyze_document_structure(portfolio_pdf.name, parsed_port["text"])
        port_audit = audit_pdf_against_dictionary("portfolio", "Portfolio Writing Pack", parsed_port, struct_port, keyword_dict)
        p_els = f"{port_audit['elsevier_ats_coverage_pct']:5.1f}%" if port_audit["elsevier_ats_coverage_pct"] is not None else "  N/A "
        logger.info(
            "Bonus check %-14s | Overall ATS: %5.1f%% | Elsevier ATS: %s",
            "Portfolio PDF",
            port_audit["overall_ats_coverage_pct"],
            p_els,
        )

    # 4. Export copy-paste optimization pack (no phone number!)
    copy_paste_text = generate_copy_paste_pack(keyword_dict, audits)
    txt_path = out_dir / "profile_optimization_copy_paste.txt"
    txt_path.write_text(copy_paste_text, encoding="utf-8")

    # 5. Export formatted diagnostic PDF report
    pdf_report_path = out_dir / "profile_audit_report.pdf"
    build_pdf_audit_report(pdf_report_path, keyword_dict, audits, portal_statuses)

    # 6. Print concise console summary
    print("\n" + "=" * 72)
    print("SCRIPT 1 COMPLETE — PROFILE AUDIT SUMMARY")
    print("=" * 72)
    print(f"Corpus JDs analyzed : {keyword_dict['corpus_summary']['total_jds']} "
          f"(Elsevier 1.5x JDs: {keyword_dict['corpus_summary']['elsevier_jds']})")
    print(f"Companies in corpus : {keyword_dict['corpus_summary']['company_breakdown']}")
    print("-" * 72)
    for a in audits:
        els_s = f"{a['elsevier_ats_coverage_pct']:5.1f}%" if a["elsevier_ats_coverage_pct"] is not None else "  N/A "
        print(
            f"• {a['doc_label']:<18} | Overall ATS: {a['overall_ats_coverage_pct']:5.1f}% "
            f"| Elsevier ATS: {els_s} "
            f"| Structural gaps: {len(a['structural_diagnostics']['structural_issues'])}"
        )
    print("-" * 72)
    resume_a = next((a for a in audits if a["doc_key"] == "resume"), audits[0])
    print("Top 12 Missing High-Priority Keywords (vs. Resume):")
    for idx, m in enumerate(resume_a["missing_high_priority"][:12], 1):
        print(f"  {idx:2d}. {m['term']} (All JDs: {m['raw_jd_count']}, Elsevier: {m['elsevier_jd_count']}, Impact: {m['impact_score']})")
    print("-" * 72)
    print("Generated Outputs:")
    print(f"  - {scraped_path}")
    print(f"  - {dict_path}")
    print(f"  - {txt_path}")
    print(f"  - {pdf_report_path}")
    print("=" * 72 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
