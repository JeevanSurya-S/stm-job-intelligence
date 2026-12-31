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
import re
import shutil
import sys
import time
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
    build_resume_pdf,
    build_weighted_keyword_dictionary,
)
import yaml
from stm_intel.private import profile_text
from stm_intel.roles import keyword_report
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
    parser.add_argument("--wide-scrape", action="store_true", help="Harvest public job boards via optional python-jobspy.")
    parser.add_argument("--no-cache", action="store_true", help="Bypass HTTP disk cache.")
    parser.add_argument("--max-jd-per-company", type=int, default=None)
    return parser.parse_args()


def generate_resume_variant_a_jm_ops() -> str:
    return profile_text().generate_resume_variant_a_jm_ops()


def generate_resume_variant_b_peer_review() -> str:
    return profile_text().generate_resume_variant_b_peer_review()


def expand_jss(text: str) -> str:
    return re.sub(r"\bJSS\b", "Journal Style Sheets (JSS)", text, count=1)


def write_resume_variants(out_dir: Path) -> tuple[Path, Path]:
    """Write both local .gitignore'd dual-track resume variants to outputs/."""
    out_dir.mkdir(parents=True, exist_ok=True)
    var_a_path = out_dir / "resume_variant_a_jm_ops.txt"
    var_b_path = out_dir / "resume_variant_b_peer_review.txt"
    var_a_path.write_text(expand_jss(generate_resume_variant_a_jm_ops()), encoding="utf-8")
    var_b_path.write_text(expand_jss(generate_resume_variant_b_peer_review()), encoding="utf-8")
    return var_a_path, var_b_path


# --- Wide multi-board harvester (optional python-jobspy, local use only) ---
WIDE_BOARDS = ["linkedin", "indeed", "glassdoor", "naukri", "google", "bayt"]
WIDE_CITIES = ["Chennai, India", "Noida, India", "Bengaluru, India"]
WIDE_QUERIES = {
    "jm_pm": ["Journal Manager", "Production Editor", "Editorial Project Manager",
              "Publishing Operations", "Journal Operations", "Project Editor"],
    "peer_review": ["Peer Review Coordinator", "Editorial Coordinator", "Editorial Office",
                    "Editorial Associate", "Manuscript Coordinator", "Research Integrity"],
}
TRACK_TITLES = {
    "jm_pm": r"journals? (?:project )?manager|journal publishing manager|production editor|editorial project manager|publishing operations|journal operations|project editor",
    "peer_review": r"peer[\s\-]review|editorial (?:coordinator|office|associate)|manuscript coordinator|research integrity",
}
REJECT_TITLE = (
    r"\b(?:general manager|copy[\s\-]?edit(?:or|ing)|pre[\s\-]?editing|language editor|proof[\s\-]?read(?:er|ing)|"
    r"pagination|latex|typesett(?:er|ing)|quality controller|qc|qa|test engineer|ph\.?d|m\.d\.|md|"
    r"(?:it|ai|software) project manager|data analytics|product manager|marketing|sales|finance|hr|"
    r"human resources|intern(?:ship)?|fresher|trainee)\b"
)
STRONG_SIGNALS = ["journal", "journals", "manuscript", "manuscripts", "peer review", "publishing", "issn", "doi", "open access", "typesetting"]
OTHER_SIGNALS = ["editorial", "author", "authors", "proof", "proofs", "production", "xml", "apc"]


def classify_wide_role(title: str, description: str, company: str = "") -> str | None:
    """Return the track only if BOTH title and JD body look like STM publishing work."""
    t = " ".join((title or "").lower().split())
    d = " ".join((description or "").lower().split())
    if re.search(REJECT_TITLE, t):
        return None
    if re.search(r"\beditor\b", t) and "production editor" not in t and "project editor" not in t:
        if re.search(r"\b(?:nature|lancet|cureus)\b", f"{t} {(company or '').lower()}") or re.search(r"\b(?:ph\.?d|postdoc\w*)\b", d):
            return None
    track = next((k for k, pat in TRACK_TITLES.items() if re.search(pat, t)), None)
    if not track:
        return None
    has = lambda term: re.search(rf"\b{re.escape(term)}\b", d) is not None
    strong = sum(has(x) for x in STRONG_SIGNALS)
    other = sum(has(x) for x in OTHER_SIGNALS)
    # One generic word like "production" is not enough (film, factory and software roles use it)
    return track if strong >= 1 and strong + other >= 2 else None


def wide_key(jd: dict[str, Any]) -> tuple[str, str, str]:
    norm = lambda v: re.sub(r"[^a-z0-9]+", " ", str(v or "").lower()).strip()
    return norm(jd.get("company")), norm(jd.get("title")), norm(jd.get("location"))


def wide_scrape(delay_seconds: float = 3.0) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Query public boards without login or proxies. A board that keeps failing is dropped."""
    try:
        from jobspy import scrape_jobs
    except ImportError:
        logger.warning("python-jobspy not installed (pip install python-jobspy); skipping wide scrape.")
        return [], {}

    found: dict[tuple[str, str, str], dict[str, Any]] = {}
    stats = {b: {"raw": 0, "accepted": 0, "errors": 0, "stopped": False} for b in WIDE_BOARDS}
    queries = [q for qs in WIDE_QUERIES.values() for q in qs]
    for board in WIDE_BOARDS:
        failures = 0
        locations = WIDE_CITIES if board in ("naukri", "glassdoor") else ["India"]
        for query, location in ((q, loc) for q in queries for loc in locations):
            if failures >= 3:
                stats[board]["stopped"] = True
                break
            time.sleep(max(2.0, delay_seconds))
            try:
                kwargs: dict[str, Any] = dict(
                    site_name=[board], search_term=query, location=location,
                    country_indeed="India", results_wanted=25, verbose=0,
                )
                if board == "google":
                    kwargs["google_search_term"] = f"{query} jobs in {location}"
                if board == "linkedin":
                    kwargs["linkedin_fetch_description"] = True
                frame = scrape_jobs(**kwargs)
            except Exception as exc:  # boards block or change often; never fatal
                failures += 1
                stats[board]["errors"] += 1
                logger.warning("[%s] %s / %s failed: %s", board, query, location, str(exc)[:120])
                continue
            if frame is None or len(frame) == 0:
                failures += 1  # jobspy often swallows blocks and returns nothing
                continue
            failures = 0
            for rec in frame.to_dict("records"):
                stats[board]["raw"] += 1
                val = lambda k: rec.get(k) if isinstance(rec.get(k), str) else ""
                track = classify_wide_role(val("title"), val("description"), val("company"))
                if not track:
                    continue
                job = {
                    "company": val("company"), "title": val("title"), "location": val("location"),
                    "description": val("description"), "apply_url": val("job_url"),
                    "track": track, "board": board, "company_weight": 1.0,
                }
                if wide_key(job) not in found:
                    found[wide_key(job)] = job
                    stats[board]["accepted"] += 1
        logger.info("Board %-9s raw=%d accepted=%d errors=%d%s", board, stats[board]["raw"],
                    stats[board]["accepted"], stats[board]["errors"],
                    " (stopped after 3 empty/failed calls)" if stats[board]["stopped"] else "")
    return list(found.values()), stats


def load_contact(profiles_dir: Path) -> dict[str, str]:
    """Optional gitignored inputs/my_profiles/contact.txt with 'phone: ...' style lines."""
    path = profiles_dir / "contact.txt"
    if not path.exists():
        return {}
    pairs = (ln.split(":", 1) for ln in path.read_text(encoding="utf-8").splitlines() if ":" in ln)
    return {k.strip().lower(): v.strip() for k, v in pairs}


def build_local_resumes(out_dir: Path, profiles_dir: Path, var_a: Path, var_b: Path) -> list[Path]:
    """Render both ATS PDFs; install Variant A as resume.pdf without destroying a real one."""
    facts = load_config().get("fallback_candidate_profile", {})
    defaults = {k: facts[k] for k in ("name", "city") if facts.get(k)}
    contact = {**defaults, **load_contact(profiles_dir)}
    pdf_a = build_resume_pdf(var_a.read_text(encoding="utf-8"), out_dir / "Jeevan_Surya_Resume_JM_Ops.pdf", contact)
    pdf_b = build_resume_pdf(var_b.read_text(encoding="utf-8"), out_dir / "Jeevan_Surya_Resume_Peer_Review.pdf", contact)
    profiles_dir.mkdir(parents=True, exist_ok=True)
    target = profiles_dir / "resume.pdf"
    if target.exists() and not (contact.get("phone") and contact.get("email")):
        logger.warning("Keeping your existing resume.pdf: add phone and email to inputs/my_profiles/contact.txt to replace it.")
    else:
        backup = profiles_dir / "resume.original.pdf"
        if target.exists() and not backup.exists():
            shutil.copy2(target, backup)
        shutil.copy2(pdf_a, target)
    return [pdf_a, pdf_b]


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

    if (args.skip_scrape or args.wide_scrape) and scraped_path.exists():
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

    # Merge locally harvested board JDs (gitignored: descriptions can contain recruiter contacts)
    wide_path = data_dir / "wide_jds.json"
    board_stats: dict[str, dict[str, Any]] = {}
    wide_jds: list[dict[str, Any]] = []
    if args.wide_scrape:
        wide_jds, board_stats = wide_scrape()
        if wide_jds:
            wide_path.write_text(json.dumps(wide_jds, indent=2, ensure_ascii=False), encoding="utf-8")
    if not wide_jds and wide_path.exists():
        wide_jds = json.loads(wide_path.read_text(encoding="utf-8"))
    for jd in jds:
        jd.setdefault("track", classify_wide_role(jd.get("title", ""), jd.get("description", ""), jd.get("company", "")))
    merged = {wide_key(j): j for j in [*wide_jds, *jds]}
    jds = list(merged.values())
    if args.wide_scrape:
        print("JDs per board (raw / accepted): " + (", ".join(
            f"{b}={s['raw']}/{s['accepted']}" for b, s in board_stats.items()) or "jobspy unavailable"))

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
    update_paths = profile_text().generate_update_files(
        out_dir, jds, cfg,
        var_a_path.read_text(encoding="utf-8"), var_b_path.read_text(encoding="utf-8"),
    )
    resume_pdfs = build_local_resumes(out_dir, profiles_dir, var_a_path, var_b_path)
    postings = yaml.safe_load((ROOT / "config" / "role_postings.yaml").read_text(encoding="utf-8"))
    resume_text = var_a_path.read_text(encoding="utf-8") + var_b_path.read_text(encoding="utf-8")
    (out_dir / "recruiter_keywords.txt").write_text(
        keyword_report(postings, ROOT / "data" / "role_history.json", resume_text), encoding="utf-8"
    )
    for path in (*update_paths, *resume_pdfs):
        print(f"  {path.stat().st_size:>7} bytes  {path}")
    # Audit the resume.pdf that is now in place (LinkedIn/Naukri only if exported locally)
    if not any(a["doc_key"] == "resume" for a in audits):
        parsed = extract_pdf_text(profiles_dir / "resume.pdf")
        audits.append(audit_pdf_against_dictionary(
            "resume", "Interview Resume", parsed,
            analyze_document_structure("resume.pdf", parsed["text"]), keyword_dict,
        ))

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
    copy_paste_text = profile_text().generate_copy_paste_pack(keyword_dict, audits)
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
