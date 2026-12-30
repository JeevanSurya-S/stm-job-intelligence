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


CERTIFICATIONS_LINES = [
    "• Committee on Publication Ethics (COPE): Introduction to Publication Ethics (Dec 2026)",
    "• Elsevier Researcher Academy: Fundamentals of Peer Review (8h), Fundamentals of Publishing (7.5h), Ethics (4.75h), Open Science (4h), Research Metrics (Dec 2026)",
    "• Clarivate Web of Science Academy: An Introduction to Peer Review, An Introduction to Ethical Publishing Behavior, Good Citation Behavior (Dec 2026)",
]


def generate_resume_variant_a_jm_ops() -> str:
    """Copy-paste resume tailored for Journal Manager / Publishing PM / Production Editor roles."""
    lines = [
        "[FULL NAME]",
        "[CITY, INDIA] | [PHONE] | [EMAIL] | [LINKEDIN_URL]",
        "Portfolio: https://jeevansurya-s.github.io",
        "",
        "TARGET ROLES: Journal Manager | Publishing Project Manager | Production Editor | Publishing Operations",
        "",
        "PROFESSIONAL SUMMARY",
        "Publishing Operations & Journal Administration specialist with 5+ years of STM publishing",
        "experience at TNQ Technologies (TNQTech), managing end-to-end production administration",
        "across 35+ Elsevier STM journals (50+ manuscripts/day; 1,000+/month) inside strict 1–2 day SLAs.",
        "Deep hands-on command of Elsevier PTS, Proof Central (PC), EW Site, Journal Style Sheets (JSS),",
        "XML order generation, APC/OAF workflows, and embargo/license control—paired with daily UK/US",
        "stakeholder management, onboarding leadership, and Team Lead / Manager backup continuity.",
        "",
        "CORE COMPETENCIES",
        "• Portfolio & SLA Governance: 35+ Elsevier STM journals | 50+ manuscripts/day | 1,000+/month |",
        "  1–2 day SLAs | 60-min post-completion TAT | EOD KPI & Journal Performance Reporting",
        "• Platforms & Production: Elsevier PTS | Elsevier EW Site | Proof Central (PC) |",
        "  Journal Style Sheets (JSS) | XML Order Generation | QA/QC | Copyediting & Pagination Coordination",
        "• Compliance & Open Access: Embargo & Release-Hold Control | Copyright & License Control |",
        "  Open Access (OAF) | APC Waivers & Invoice Support | Privacy Removals",
        "• Leadership & Continuity: Stakeholder Management (UK/US JMs, Editors, Authors) |",
        "  Onboarding & Mentoring | Team Lead / Manager Backup | Login Audit Governance | Business Continuity",
        "• Tools: Microsoft Excel | Microsoft Word | Microsoft PowerPoint | Adobe Acrobat",
        "",
        "PROFESSIONAL EXPERIENCE",
        "Senior Associate - Journal Administration | TNQ Technologies (TNQTech) | Sep 2021 – Present",
        "• Portfolio Throughput & SLAs: Administer 35+ Elsevier STM journals handling 50+ manuscripts/day",
        "  (1,000+/month) within 1–2 day SLAs across an 8-member account (25–30 person delivery unit).",
        "• Platform & XML Production Control: Audit 35–40 metadata and structural fields per manuscript",
        "  in Elsevier PTS and EW Site, verify Journal Style Sheets (JSS) compliance, and trigger",
        "  downstream XML order generation for QC, copyediting, graphics, and pagination teams.",
        "• Proofing & 60-Minute Turnaround: Manage author/editor proof corrections via Proof Central (PC)",
        "  and email requests, closing internal post-completion requests within a 60-min post-completion TAT.",
        "• Embargo, License & APC/OAF Governance: Enforce embargo, release-hold, copyright, and license",
        "  control checks prior to release; resolve APC waivers, member discounts, invoices, and Open Access",
        "  (OAF) queries with accuracy and policy adherence.",
        "• Stakeholder Management & Leadership: Lead daily stakeholder management with UK/US Elsevier",
        "  Journal Managers, academic editors, and authors; lead onboarding, mentoring, and live task",
        "  approval for new associates while serving as backup to the Team Lead and Manager.",
        "• Shift Cut-Offs & Continuity: Sustained 2.5+ years of UK/US night-shift alignment meeting",
        "  4:30 AM IST cut-offs; supported business continuity via alternate-hub deployment (Coimbatore).",
        "",
        "RECOGNITION",
        "• 5-Year Long Service Award (Dec 2026) | Star Performer Award — #1 Associate (May 2023)",
        "",
        "CERTIFICATIONS & TRAINING",
        *CERTIFICATIONS_LINES,
        "",
        "EDUCATION & LOGISTICS",
        "• MBA, Business Administration (Pursuing, 2026–2028) — Madurai Kamaraj University",
        "• BCA, Computer Science — Madurai Kamaraj University",
        "• Notice Period: 2 Months | Open to Remote, Hybrid, and Onsite roles across India",
        "",
    ]
    return "\n".join(lines)


def generate_resume_variant_b_peer_review() -> str:
    """Strictly truthful copy-paste resume tailored for Peer Review Coordinator / Editorial Office / JEO roles.

    NEVER claims unverified external platforms or pre-acceptance duties.
    """
    lines = [
        "[FULL NAME]",
        "[CITY, INDIA] | [PHONE] | [EMAIL] | [LINKEDIN_URL]",
        "Portfolio: https://jeevansurya-s.github.io",
        "",
        "TARGET ROLES: Peer Review Coordinator | Editorial Office Coordinator | Journal Editorial Office (JEO)",
        "",
        "PROFESSIONAL SUMMARY",
        "Detail-driven STM Editorial & Journal Operations specialist with 5+ years of experience at",
        "TNQ Technologies (TNQTech), delivering high-volume daily UK/US editor/author/JM correspondence,",
        "editorial query resolution, compliance/embargo/copyright screening, metadata validation,",
        "escalation resolution, and strict SLA/TAT governance across 35+ Elsevier STM journals",
        "(50+ manuscripts/day; 1,000+/month). Supplemented by formal Dec 2026 certified training in",
        "COPE Publication Ethics, Elsevier Fundamentals of Peer Review, and Clarivate Peer Review &",
        "Ethical Publishing Behavior (coursework credentials, separate from post-acceptance production duties).",
        "",
        "CORE COMPETENCIES",
        "• Editorial Office Correspondence: Daily UK/US editor/author/JM correspondence |",
        "  Editorial query resolution | Author & Editor Support | Missing-asset & Correction Follow-up",
        "• Screening & Compliance: Compliance/embargo/copyright screening | Release-hold & License Checks |",
        "  Metadata validation (35–40 fields/manuscript) | Privacy Removals | APC & Open Access (OAF) Support",
        "• SLA/TAT & Escalation Governance: Strict SLA/TAT governance (1–2 day SLAs; 60-min post-completion",
        "  turnaround) | Escalation resolution | Queue Prioritization | EOD KPI Reporting | Audit Readiness",
        "• Platforms & Tools: Elsevier PTS | Elsevier EW Site | Proof Central (PC) |",
        "  Journal Style Sheets (JSS) | Microsoft Excel, Word & PowerPoint | Adobe Acrobat",
        "• Certified Training Areas: Publication Ethics (COPE) | Open Science | Research Metrics |",
        "  Peer Review (Certified Training)",
        "• Team Collaboration: Onboarding & Mentoring | SOP Compliance | Live Task Approval |",
        "  Cross-Functional Coordination | Business Continuity",
        "",
        "PROFESSIONAL EXPERIENCE",
        "Senior Associate - Journal Administration | TNQ Technologies (TNQTech) | Sep 2021 – Present",
        "• Daily UK/US Correspondence & Query Resolution: Manage daily UK/US editor/author/JM correspondence",
        "  for 35+ Elsevier STM journals, delivering clear, policy-aligned editorial query resolution on",
        "  manuscript status, proof corrections, missing files, affiliations, and Open Access (OAF)/APC items.",
        "• Compliance, Embargo & Copyright Screening: Perform structured compliance/embargo/copyright",
        "  screening and release-hold checks at intake to prevent premature publication and uphold",
        "  publisher licensing requirements before manuscripts progress downstream.",
        "• High-Accuracy Metadata Validation: Execute metadata validation across 35–40 structural and",
        "  bibliographic fields per manuscript (50+ manuscripts/day; 1,000+/month) against Journal Style",
        "  Sheets (JSS) in Elsevier PTS and EW Site, catching discrepancies prior to proof release.",
        "• Escalation Resolution & SLA/TAT Governance: Own urgent escalation resolution with cross-functional",
        "  teams and maintain strict SLA/TAT governance—meeting 1–2 day turnaround targets, 60-minute",
        "  post-completion internal request closure, and 4:30 AM IST cut-offs across 2.5+ years of UK/US shifts.",
        "• Proof Central & Editorial Tracking: Coordinate author and editor proof corrections via Proof Central",
        "  (PC) and email correspondence, ensuring complete documentation and audit trail accuracy.",
        "• Quality Coaching & Continuity: Support onboarding, mentoring, and live task review on an 8-member",
        "  account (25–30 person delivery unit); acted as Team Lead/Manager backup and maintained continuity",
        "  during alternate-hub deployment to Coimbatore.",
        "",
        "RECOGNITION",
        "• 5-Year Long Service Award (Dec 2026) | Star Performer Award — #1 Associate (May 2023)",
        "",
        "CERTIFICATIONS & TRAINING",
        *CERTIFICATIONS_LINES,
        "",
        "EDUCATION & LOGISTICS",
        "• MBA, Business Administration (Pursuing, 2026–2028) — Madurai Kamaraj University",
        "• BCA, Computer Science — Madurai Kamaraj University",
        "• Notice Period: 2 Months | Open to Remote, Hybrid, and Onsite roles across India",
        "",
    ]
    return "\n".join(lines)


def write_resume_variants(out_dir: Path) -> tuple[Path, Path]:
    """Write both local .gitignore'd dual-track resume variants to outputs/."""
    out_dir.mkdir(parents=True, exist_ok=True)
    var_a_path = out_dir / "resume_variant_a_jm_ops.txt"
    var_b_path = out_dir / "resume_variant_b_peer_review.txt"
    var_a_path.write_text(generate_resume_variant_a_jm_ops(), encoding="utf-8")
    var_b_path.write_text(generate_resume_variant_b_peer_review(), encoding="utf-8")
    return var_a_path, var_b_path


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

    # Always write dual-track resume variants locally (.gitignore'd)
    var_a_path, var_b_path = write_resume_variants(out_dir)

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
        print(f"Resume variants: {var_a_path}, {var_b_path}")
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
    print(f"  - {var_a_path}")
    print(f"  - {var_b_path}")
    print(f"  - {pdf_report_path}")
    print("=" * 72 + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
