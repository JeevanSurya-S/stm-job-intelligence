"""NLP keyword weighting (4 buckets), 3-PDF gap audit, copy-paste pack, and ReportLab PDF report."""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    HRFlowable,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .matching import normalize_text, phrase_present

# Curated 4-bucket STM publishing dictionary measured dynamically against the scraped JD corpus.
BUCKETS: dict[str, list[str]] = {
    "exact_ats_keywords": [
        "journal manager",
        "publishing operations",
        "journal management",
        "journal administration",
        "editorial office",
        "editorial coordinator",
        "peer review",
        "peer review coordinator",
        "peer review management",
        "manuscript tracking",
        "manuscript management",
        "production editor",
        "managing editor",
        "journal production",
        "stm publishing",
        "scholarly publishing",
        "academic publishing",
        "publishing workflow",
        "editorial workflow",
        "production workflow",
        "issue compilation",
        "special issues",
        "open access",
        "article processing charge",
        "apc waivers",
        "publication ethics",
        "research integrity",
        "cope",
        "vendor management",
        "supplier management",
        "stakeholder management",
        "editorial board",
        "author correspondence",
        "reviewer selection",
        "sla management",
        "turnaround time",
        "tat",
        "quality assurance",
        "quality control",
        "metadata validation",
        "metadata management",
        "post-publication",
        "proof corrections",
        "galley proof",
        "copyediting",
        "typesetting",
        "proofreading",
        "embargo",
        "copyright compliance",
        "license compliance",
        "orcid",
        "doi",
    ],
    "tools_systems_standards": [
        "editorial manager",
        "scholarone",
        "evise",
        "elsevier pts",
        "production tracking system",
        "proof central",
        "ew site",
        "jats xml",
        "jats",
        "xml",
        "latex",
        "jira",
        "microsoft excel",
        "excel",
        "powerpoint",
        "microsoft word",
        "adobe acrobat",
        "sharepoint",
        "power bi",
        "smartsheet",
        "salesforce",
        "zendesk",
        "servicenow",
        "journal style sheets",
        "jss",
        "crossref",
        "ithenticate",
        "similarity check",
        "crossmark",
        "orcid",
        "doi",
        "creativecommons",
        "creative commons",
        "cc by",
        "scopus",
        "web of science",
        "pubmed",
        "html",
        "epub",
        "pdf",
        "indesign",
        "3b2",
        "arbortext",
        "kriya",
        "editorial central",
    ],
    "core_domain_skills": [
        "peer review",
        "editorial office management",
        "editorial independence",
        "manuscript screening",
        "technical checks",
        "ethics checks",
        "plagiarism checking",
        "conflict of interest",
        "editorial board liaison",
        "society relations",
        "journal development",
        "commissioning",
        "special issue management",
        "issue scheduling",
        "volume management",
        "production scheduling",
        "typesetting coordination",
        "copyediting coordination",
        "pagination",
        "artwork review",
        "color graphics",
        "supplementary files",
        "author support",
        "editor query resolution",
        "reviewer management",
        "escalation management",
        "exception handling",
        "business continuity",
        "risk management",
        "kpi reporting",
        "data analysis",
        "reporting",
        "process improvement",
        "continuous improvement",
        "automation",
        "ai workflows",
        "team leadership",
        "mentoring",
        "training",
        "onboarding",
        "cross-functional collaboration",
        "global stakeholders",
        "time zone alignment",
    ],
    "vendor_to_client_framing": [
        "portfolio ownership",
        "society partnerships",
        "publisher strategy",
        "journal performance",
        "impact factor",
        "submission growth",
        "turnaround reduction",
        "vendor oversight",
        "supplier performance",
        "service delivery governance",
        "contractual sla",
        "budget management",
        "cost optimization",
        "revenue protection",
        "open access transition",
        "transformative agreements",
        "read and publish",
        "author experience",
        "researcher engagement",
        "publication ethics governance",
        "research integrity investigations",
        "process standardization",
        "operational excellence",
        "change management",
        "root cause analysis",
        "policy compliance",
        "executive reporting",
        "stakeholder alignment",
        "cross-regional operations",
        "editorial strategy",
        "content quality governance",
    ],
}

BUCKET_LABELS = {
    "exact_ats_keywords": "Exact ATS Keywords & Role Phrases",
    "tools_systems_standards": "Tools, Systems & Standards",
    "core_domain_skills": "Core Domain Skill Sets",
    "vendor_to_client_framing": "Vendor-to-Client Framing Terms",
}


def build_weighted_keyword_dictionary(jds: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute weighted frequencies across scraped JDs (Elsevier weighted 1.5x)."""
    total_jds = len(jds)
    elsevier_jds = [j for j in jds if "elsevier" in j.get("company", "").lower()]
    total_weight = sum(float(j.get("company_weight", 1.0)) for j in jds) or 1.0
    elsevier_weight_total = len(elsevier_jds) or 1

    bucket_results: dict[str, list[dict[str, Any]]] = {}
    all_terms_map: dict[str, dict[str, Any]] = {}

    # Also mine recurring bigrams/trigrams from real JDs for extra empirical signal
    ngram_counts: Counter[str] = Counter()
    stopwords = {
        "the", "and", "for", "with", "that", "this", "will", "from", "your", "our", "are",
        "you", "have", "has", "not", "but", "all", "can", "who", "work", "team", "role",
        "experience", "ability", "strong", "skills", "knowledge", "including", "within",
        "support", "working", "ensure", "related", "other", "such", "more", "about", "as",
        "in", "on", "to", "of", "a", "an", "is", "be", "or", "by", "at", "we", "they",
        "their", "its", "into", "across", "high", "level", "new", "make", "both", "well",
        "plus", "may", "must", "should", "global", "position", "company", "please", "job",
        "opportunity", "equal", "employer", "diversity", "benefits", "apply", "years",
    }

    for jd in jds:
        w = float(jd.get("company_weight", 1.0))
        tokens = re.findall(r"[a-z][a-z\-]{2,}", normalize_text(jd.get("title", "") + " " + jd.get("description", "")))
        for n in (2, 3):
            for i in range(len(tokens) - n + 1):
                gram = tokens[i : i + n]
                if any(t in stopwords for t in gram):
                    continue
                phrase = " ".join(gram)
                if any(
                    anchor in phrase
                    for anchor in (
                        "journal", "editorial", "peer", "review", "manuscript", "publish",
                        "production", "open", "access", "author", "research", "integrity",
                        "ethics", "xml", "metadata", "vendor", "sla", "society", "issue",
                        "content", "academic", "scholarly", "workflow", "stakeholder",
                    )
                ):
                    ngram_counts[phrase] += w

    for bucket, terms in BUCKETS.items():
        entries: list[dict[str, Any]] = []
        seen_terms: set[str] = set()
        for term in terms:
            tl = term.lower()
            if tl in seen_terms:
                continue
            seen_terms.add(tl)

            weighted_docs = 0.0
            raw_docs = 0
            els_docs = 0
            total_occurrences = 0
            companies_hit: set[str] = set()

            for jd in jds:
                w = float(jd.get("company_weight", 1.0))
                txt = normalize_text(f"{jd.get('title', '')} {jd.get('description', '')}")
                if phrase_present(tl, txt):
                    weighted_docs += w
                    raw_docs += 1
                    companies_hit.add(jd.get("company", ""))
                    occ = len(re.findall(rf"(?<![a-z0-9]){re.escape(tl)}(?![a-z0-9])", txt))
                    total_occurrences += max(1, occ)
                    if "elsevier" in jd.get("company", "").lower():
                        els_docs += 1

            # Combine document frequency with slight baseline relevance so curated Elsevier/STM terms stay ordered cleanly
            df_pct = round((raw_docs / max(1, total_jds)) * 100.0, 1)
            els_pct = round((els_docs / elsevier_weight_total) * 100.0, 1)
            impact_score = round((weighted_docs / total_weight) * 100.0 + math.log1p(total_occurrences) * 1.5, 2)

            entry = {
                "term": term,
                "bucket": bucket,
                "raw_jd_count": raw_docs,
                "weighted_jd_score": round(weighted_docs, 2),
                "total_occurrences": total_occurrences,
                "df_percent": df_pct,
                "elsevier_jd_count": els_docs,
                "elsevier_percent": els_pct,
                "impact_score": impact_score,
                "companies": sorted(companies_hit),
            }
            entries.append(entry)
            if tl not in all_terms_map or impact_score > all_terms_map[tl]["impact_score"]:
                all_terms_map[tl] = entry

        entries.sort(key=lambda x: (-x["impact_score"], -x["elsevier_jd_count"], -x["raw_jd_count"], x["term"]))
        bucket_results[bucket] = entries

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "corpus_summary": {
            "total_jds": total_jds,
            "elsevier_jds": len(elsevier_jds),
            "company_breakdown": dict(Counter(j.get("company", "Unknown") for j in jds)),
        },
        "buckets": bucket_results,
        "empirical_top_phrases": [
            {"phrase": p, "weighted_count": round(c, 2)} for p, c in ngram_counts.most_common(40)
        ],
        "ranked_master_terms": sorted(
            all_terms_map.values(),
            key=lambda x: (-x["impact_score"], -x["elsevier_jd_count"], x["term"]),
        ),
    }


def audit_pdf_against_dictionary(
    doc_key: str,
    doc_label: str,
    parsed_pdf: dict[str, Any],
    structure: dict[str, Any],
    keyword_dict: dict[str, Any],
) -> dict[str, Any]:
    """Compare a single parsed PDF against weighted corpus terms (overall & Elsevier-specific)."""
    text_norm = normalize_text(parsed_pdf.get("text", ""))
    master = keyword_dict.get("ranked_master_terms", [])

    # Score against terms that ACTUALLY appeared in >= 1 scraped JD (real market benchmark)
    market_terms = [t for t in master if t["raw_jd_count"] > 0]
    if not market_terms:
        market_terms = master

    elsevier_terms = [t for t in master if t["elsevier_jd_count"] > 0]

    total_w = sum(max(0.5, t["impact_score"]) for t in market_terms) or 1.0
    hit_w = 0.0
    matched: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []

    for t in market_terms:
        w = max(0.5, t["impact_score"])
        if phrase_present(t["term"], text_norm):
            hit_w += w
            matched.append(t)
        else:
            missing.append(t)

    els_total_w = sum(max(0.5, t["elsevier_percent"]) for t in elsevier_terms) or 1.0
    els_hit_w = sum(max(0.5, t["elsevier_percent"]) for t in elsevier_terms if phrase_present(t["term"], text_norm))
    els_missing = [t for t in elsevier_terms if not phrase_present(t["term"], text_norm)]

    overall_pct = round((hit_w / total_w) * 100.0, 1)
    elsevier_pct = round((els_hit_w / els_total_w) * 100.0, 1) if elsevier_terms else None

    # Bucket-level coverage
    bucket_cov: dict[str, dict[str, Any]] = {}
    for b_key, items in keyword_dict.get("buckets", {}).items():
        active = [x for x in items if x["raw_jd_count"] > 0] or items
        hits = [x["term"] for x in active if phrase_present(x["term"], text_norm)]
        misses = [x["term"] for x in active if not phrase_present(x["term"], text_norm)]
        bucket_cov[b_key] = {
            "label": BUCKET_LABELS[b_key],
            "matched_count": len(hits),
            "total_count": len(active),
            "coverage_pct": round((len(hits) / max(1, len(active))) * 100.0, 1),
            "top_missing": misses[:10],
        }

    # Detect weak / vendor-centric phrasing flags
    weak_flags: list[str] = []
    vendor_hits = structure.get("vendor_heavy_hits", {})
    if vendor_hits.get("associate", 0) >= 3:
        weak_flags.append(
            "Heavy 'Associate' repetition signals execution-tier vendor level; balance with ownership verbs ('Administered 35+ journal portfolio', 'Governed SLA compliance', 'Partnered with UK/US Journal Managers')."
        )
    if vendor_hits.get("raw manuscript", 0) > 0:
        weak_flags.append(
            "'Raw manuscript' is vendor-internal production jargon — pair with publisher-side terms like 'manuscript intake & technical compliance check'."
        )
    if vendor_hits.get("login audit", 0) > 0:
        weak_flags.append(
            "'Audit all 8 team logins' sounds like shift-supervision tracking; reframe to 'Service-delivery queue governance & pre-cut-off SLA assurance across 8-member account'."
        )
    if vendor_hits.get("night shift", 0) > 0:
        weak_flags.append(
            "Mentioning 'night shifts' prominently can anchor recruiters to BPO/support bands — frame as 'UK/US/EU time-zone aligned global stakeholder operations (2.5+ years)'."
        )
    if vendor_hits.get("ew site", 0) > 0:
        weak_flags.append(
            "'EW Site' is an internal Elsevier vendor shorthand — always spell out context ('Elsevier Editorial/Production workflow portals') alongside PTS."
        )
    if not phrase_present("peer review", text_norm):
        weak_flags.append(
            "No mention of 'peer review' anywhere in the document — client-side publisher ATS queries almost universally include 'peer review' or 'editorial office'."
        )

    return {
        "doc_key": doc_key,
        "doc_label": doc_label,
        "file_name": parsed_pdf.get("file_name", ""),
        "pages": parsed_pdf.get("pages", 0),
        "word_count": parsed_pdf.get("word_count", 0),
        "overall_ats_coverage_pct": overall_pct,
        "elsevier_ats_coverage_pct": elsevier_pct,
        "matched_count": len(matched),
        "evaluated_market_terms": len(market_terms),
        "missing_high_priority": [
            {
                "term": t["term"],
                "bucket": BUCKET_LABELS[t["bucket"]],
                "impact_score": t["impact_score"],
                "raw_jd_count": t["raw_jd_count"],
                "elsevier_jd_count": t["elsevier_jd_count"],
                "df_percent": t["df_percent"],
            }
            for t in missing[:25]
        ],
        "elsevier_top_missing": [
            {
                "term": t["term"],
                "elsevier_jd_count": t["elsevier_jd_count"],
                "elsevier_percent": t["elsevier_percent"],
            }
            for t in sorted(els_missing, key=lambda x: (-x["elsevier_jd_count"], -x["impact_score"]))[:15]
        ],
        "bucket_coverage": bucket_cov,
        "weak_or_vendor_centric_flags": weak_flags,
        "structural_diagnostics": structure,
    }


def _fit_chars(text: str, max_chars: int) -> str:
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_chars:
        return clean
    cut = clean[: max_chars - 3].rsplit("|", 1)[0].strip()
    if len(cut) < max_chars * 0.6:
        cut = clean[:max_chars].rsplit(" ", 1)[0].strip()
    return cut


# Pre-acceptance / academic / unverified tool terms that must NEVER appear in copy-paste blocks.
UNVERIFIED_PREACCEPTANCE_TERMS = [
    "commissioning",
    "editorial board",
    "peer review management",
    "peer review coordinator",
    "reviewer selection",
    "editorial board liaison",
    "editorial independence",
    "society partnerships",
    "society relations",
    "plagiarism checking",
    "research integrity investigations",
    "editorial manager",
    "scholarone",
    "evise",
    "ithenticate",
    "similarity check",
    "latex",
]

# Verified operational / production terms safe to defend in interviews and copy-paste blocks.
DEFENDABLE_OPERATIONAL_TERMS = [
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
]


def generate_copy_paste_pack(
    keyword_dict: dict[str, Any],
    audits: list[dict[str, Any]],
) -> str:
    """Create plain-text copy-paste pack separating defendable vs unverified terms."""
    resume_audit = next((a for a in audits if a["doc_key"] == "resume"), audits[0])
    top_missing_terms = [m["term"] for m in resume_audit["missing_high_priority"][:25]]
    els_missing_terms = [m["term"] for m in resume_audit["elsevier_top_missing"][:15]]

    li_headline = _fit_chars(
        "Journal Administration & Publishing Operations | 5+ Yrs STM & Scholarly Publishing | 35+ Elsevier Journals · 1,000+ MS/Mo | Elsevier PTS, Proof Central, Open Access, Metadata QA & SLA | Stakeholder Management",
        220,
    )
    li_headline_alt = _fit_chars(
        "Journal Administration -> Journal Management & Production Editor | STM Publishing Ops | 35+ Elsevier Journals | Operational Excellence, Continuous Improvement & 1–2 Day SLAs | UK/US Stakeholders",
        220,
    )

    naukri_headline = _fit_chars(
        "Journal Management, Publishing Operations & Production Editor | 5+ Yrs STM & Scholarly Publishing | 35+ Elsevier Journals | Elsevier PTS, Proof Central, JSS, XML, Open Access, SLA, Data Analysis | Stakeholder Mgmt | Chennai/Remote | 2 Mo",
        250,
    )

    # Top 50 ranked LinkedIn skills — 100% defendable operational/production skills only
    top50_skills = [
        "Publishing Operations",
        "Journal Management",
        "Journal Administration",
        "STM Publishing",
        "Scholarly Publishing",
        "Stakeholder Management",
        "Service-Level Agreements (SLA)",
        "Elsevier PTS (Production Tracking System)",
        "Proof Central",
        "Metadata Management",
        "Metadata Validation",
        "JSS",
        "Open Access Workflows",
        "Article Processing Charges (APC)",
        "Production Editor Workflows",
        "Journal Production Workflows",
        "Production Coordination",
        "Operational Excellence",
        "Continuous Improvement",
        "Process Improvement",
        "Journal Performance Tracking",
        "Data Analysis",
        "Onboarding & Mentoring",
        "Manuscript Management",
        "Embargo & Release-Hold Compliance",
        "Copyright & License Compliance",
        "Quality Assurance (QA)",
        "Quality Control (QC)",
        "Author & Editor Support",
        "XML Workflows",
        "Escalation Management",
        "Portfolio Management",
        "Team Leadership",
        "Cross-Functional Coordination",
        "Issue & Volume Mapping",
        "Copyediting Coordination",
        "Graphics & Color-Charge Verification",
        "Post-Publication Support",
        "Editorial Office Support",
        "SLA & KPI Reporting",
        "Standard Operating Procedures (SOP)",
        "Business Continuity Planning",
        "UK/US Time-Zone Operations",
        "Document Management",
        "Process Standardization",
        "Data Validation",
        "Microsoft Excel",
        "Microsoft Word",
        "Microsoft PowerPoint",
        "Adobe Acrobat",
    ]

    naukri_key_skills = [
        "Journal Management",
        "Publishing Operations",
        "Journal Administration",
        "STM Publishing",
        "Scholarly Publishing",
        "Production Editor",
        "Stakeholder Management",
        "Elsevier PTS",
        "Production Tracking System",
        "Proof Central",
        "Elsevier EW Site",
        "JSS",
        "Manuscript Management",
        "Metadata Management",
        "Metadata Validation",
        "SLA Management",
        "Service Level Agreement",
        "TAT Management",
        "Open Access",
        "APC Waivers",
        "Quality Assurance",
        "Quality Control",
        "QA",
        "QC",
        "Operational Excellence",
        "Continuous Improvement",
        "Process Improvement",
        "Journal Performance",
        "Data Analysis",
        "Onboarding",
        "Mentoring",
        "Embargo Management",
        "Release Hold",
        "Copyright Compliance",
        "License Compliance",
        "Journal Production",
        "Production Coordination",
        "Editorial Coordination",
        "Author Support",
        "Editor Query Resolution",
        "Escalation Management",
        "XML Workflows",
        "Post-Publication",
        "Issue Mapping",
        "Color Graphics",
        "Copyediting Coordination",
        "Proof Corrections",
        "Team Leadership",
        "Microsoft Excel",
    ]

    # Build strict UNVERIFIED list (keeping unverified external tools & pre-acceptance duties isolated)
    unverified_set = {t.lower() for t in UNVERIFIED_PREACCEPTANCE_TERMS}
    verify_candidates = [
        "scholarone",
        "editorial manager",
        "commissioning",
        "editorial board",
        "latex",
    ]
    for t in els_missing_terms + top_missing_terms:
        tl = t.lower()
        if tl in unverified_set and tl not in verify_candidates:
            verify_candidates.append(tl)

    defendable_lower = {t.lower() for t in DEFENDABLE_OPERATIONAL_TERMS}
    missing_defendable_rows = [
        m for m in resume_audit["missing_high_priority"]
        if m["term"].lower() not in unverified_set
    ]
    missing_unverified_rows = [
        m for m in resume_audit["missing_high_priority"]
        if m["term"].lower() in unverified_set
    ]

    # Ensure key academic/pre-acceptance terms always appear in the DO NOT ADD list with counts if present
    lookup_master = {t["term"].lower(): t for t in keyword_dict.get("ranked_master_terms", [])}
    do_not_add_rows: list[str] = []
    seen_dna: set[str] = set()
    for term in verify_candidates:
        tl = term.lower()
        if tl in seen_dna or tl in defendable_lower:
            continue
        seen_dna.add(tl)
        meta = lookup_master.get(tl)
        if meta:
            do_not_add_rows.append(
                f"  - {term}  [Seen in {meta['raw_jd_count']} JDs | Elsevier: {meta['elsevier_jd_count']} JDs — pre-acceptance/academic or unverified tool]"
            )
        else:
            do_not_add_rows.append(
                f"  - {term}  [Pre-acceptance/academic or unverified tool]"
            )

    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        "================================================================================",
        "STM PUBLISHING PROFILE OPTIMIZATION — COPY-PASTE PACK (OPERATIONAL / VERIFIED)",
        f"Generated: {now_str} | Corpus: {keyword_dict['corpus_summary']['total_jds']} live JDs "
        f"({keyword_dict['corpus_summary']['elsevier_jds']} Elsevier, 1.5x weighted)",
        "PRIVACY NOTE: Phone number intentionally omitted. All copy-paste blocks below",
        "use ONLY defendable operational/production experience (35+ Elsevier journals,",
        "50+ MS/day, 1,000+ MS/month, 1–2 day SLAs, 60-min closed-task turnaround, 8-member account).",
        "Pre-acceptance/academic terms are strictly isolated at the bottom of this file.",
        "================================================================================",
        "",
        "--------------------------------------------------------------------------------",
        "1. LINKEDIN HEADLINE (MAX 220 CHARS)",
        "--------------------------------------------------------------------------------",
        f"Option A ({len(li_headline)}/220 chars — Publisher-Side Target Framing):",
        li_headline,
        "",
        f"Option B ({len(li_headline_alt)}/220 chars — Transition Framing):",
        li_headline_alt,
        "",
        "--------------------------------------------------------------------------------",
        "2. LINKEDIN ABOUT SECTION",
        "--------------------------------------------------------------------------------",
        "Publishing Operations & Journal Administration specialist with 5+ years in STM and",
        "scholarly publishing at TNQ Technologies (a Lumina Datamatics company), managing",
        "end-to-end production administration across 35+ Elsevier journals (50+ manuscripts/day;",
        "1,000+ monthly) inside strict 1–2 day SLAs.",
        "",
        "Every day, I drive stakeholder management with UK/US Elsevier Journal Managers,",
        "editors, and authors—bridging journal performance tracking, open access/APC",
        "compliance, metadata integrity, and downstream production delivery. As Senior",
        "Administrator on an 8-member account (25–30 person delivery unit) and backup to",
        "the Team Lead and Manager, I pair Elsevier platform depth with operational excellence.",
        "",
        "CORE IMPACT & OWNERSHIP",
        "• Portfolio & SLA Governance: Administer 35+ Elsevier STM journals in Elsevier PTS",
        "  and EW Site, auditing 35–40 metadata and structural fields per manuscript, ensuring",
        "  Journal Style Sheet (JSS) adherence, and triggering XML order generation for QC.",
        "• Proof & Post-Completion Delivery: Manage author and editor proof corrections in",
        "  Proof Central (including email-based corrections) and close internal post-completion",
        "  requests (pagination, graphics, copyediting, QC, XML) within a 60-minute turnaround.",
        "• Compliance & Open Access Support: Own embargo, release-hold, copyright, and license",
        "  decisions at intake; resolve author/editor queries covering APC waivers, invoices,",
        "  member discounts, privacy removals, and affiliation updates.",
        "• Data Analysis & Continuous Improvement: Use Excel-based queue tracking, EOD KPI",
        "  reporting, and data analysis to protect journal performance, eliminate repeat",
        "  exceptions, and support process improvement across 35+ titles.",
        "• Onboarding & Continuity: Lead onboarding and mentoring for new team members, approve",
        "  live tasks, oversee pre-cut-off delivery readiness (4:30 AM IST UK/EU cut-off), and",
        "  support business continuity via alternate-hub deployment to Coimbatore.",
        "",
        "RECOGNITION & EDUCATION",
        "Long Service Award (5 Years, Dec 2026) | Star Performer Award (#1 Associate, May 2023)",
        "MBA, Business Administration (Pursuing, 2026–2028) & BCA, Computer Science —",
        "Madurai Kamaraj University",
        "",
        "Portfolio: https://jeevansurya-s.github.io",
        "",
        "--------------------------------------------------------------------------------",
        "3. LINKEDIN SKILLS LIST (TOP 50 RANKED — VERIFIED OPERATIONAL — PIN FIRST 3)",
        "--------------------------------------------------------------------------------",
    ]
    for i, skill in enumerate(top50_skills, 1):
        pin = "  [PIN]" if i <= 3 else ""
        lines.append(f"{i:2d}. {skill}{pin}")

    lines.extend([
        "",
        "--------------------------------------------------------------------------------",
        "4. EXPERIENCE BULLET UPGRADES (VENDOR-TO-CLIENT REFRAME — FACTUAL, NO PADDING)",
        "--------------------------------------------------------------------------------",
        "1) Portfolio & Throughput:",
        "   - Govern end-to-end production administration for a 35+ Elsevier STM journal",
        "     portfolio (50+ manuscripts/day; 1,000+/month) against 1–2 day contractual SLAs,",
        "     maintaining metadata integrity across 35–40 structural fields per article in",
        "     Elsevier PTS and triggering XML conversion orders for downstream QC.",
        "",
        "2) Stakeholder Management & Open Access:",
        "   - Drive daily stakeholder management with UK/US Elsevier Journal Managers, academic",
        "     editors, and corresponding authors—resolving editorial queries, missing assets,",
        "     APC waivers, member discounts, invoices, and Open Access (OAF) inquiries.",
        "",
        "3) Compliance & Policy:",
        "   - Enforce publisher policy compliance prior to production release by executing",
        "     embargo, release-hold, copyright, license, and special-instruction controls.",
        "",
        "4) Continuous Improvement & Data Analysis:",
        "   - Track daily queue aging, journal performance SLAs, and recurring exception trends",
        "     using Excel-based data analysis and EOD KPI reports to drive process improvement",
        "     and operational excellence across the 8-member account.",
        "",
        "5) Onboarding & Cut-Off Governance (replaces 'audited 8 team logins' / 'night shifts'):",
        "   - Lead onboarding, mentoring, and live task approval for incoming team members.",
        "   - Across 2.5+ years of UK/US/EU time-zone aligned operations, governed pre-cut-off",
        "     delivery readiness (4:30 AM IST) across an 8-member account (25–30 person unit).",
        "",
        "6) Metric Placeholder To Fill From Your Real Records (DO NOT GUESS):",
        "   - [FILL ACTUAL %] e.g. 'Sustained ___% on-time SLA adherence and ___% first-pass",
        "     metadata accuracy across 1,000+ monthly manuscripts.'",
        "",
        "--------------------------------------------------------------------------------",
        f"5. NAUKRI RESUME HEADLINE ({len(naukri_headline)}/250 CHARS)",
        "--------------------------------------------------------------------------------",
        naukri_headline,
        "",
        "--------------------------------------------------------------------------------",
        "6. NAUKRI KEY SKILLS (50 COMMA-SEPARATED OPERATIONAL ATS TERMS — MAX CAP)",
        "--------------------------------------------------------------------------------",
        ", ".join(naukri_key_skills),
        "",
        "--------------------------------------------------------------------------------",
        "7. NAUKRI PROFILE SUMMARY",
        "--------------------------------------------------------------------------------",
        "Journal Management, Publishing Operations & Production Editor candidate with 5+ years",
        "in STM and scholarly publishing at TNQ Technologies (TNQTech, a Lumina Datamatics",
        "company), overseeing 35+ Elsevier journals (50+ manuscripts/day; 1,000+/month) within",
        "1–2 day SLAs and 60-minute turnaround on closed-task requests. Star Performer Award",
        "(#1 Associate, 2023) & 5-Year Long Service Award (Dec 2026).",
        "- Platforms & Production: Elsevier PTS, EW Site, Proof Central, XML order generation,",
        "  JSS, issue mapping, pagination & copyediting coordination.",
        "- Governance & Quality: 35–40 metadata fields audited per manuscript; embargo,",
        "  release-hold, copyright, license, APC waiver & Open Access (OAF) query resolution.",
        "- Operations & Leadership: Stakeholder management (UK/US Journal Managers, editors,",
        "  authors), onboarding & mentoring, data analysis, journal performance EOD reporting,",
        "  process improvement, continuous improvement, and operational excellence.",
        "Education: BCA (Computer Science); MBA (Business Administration, pursuing 2026–2028).",
        "Notice Period: 2 Months | Open to Remote, Hybrid, or Onsite roles.",
        "",
        "--------------------------------------------------------------------------------",
        "8. RESUME CORE COMPETENCIES & ATS KEYWORD BANK (VERIFIED OPERATIONAL ONLY)",
        "--------------------------------------------------------------------------------",
        "• Journal & Publishing Operations: Journal Portfolio Management | Publishing",
        "  Operations | Journal Administration | Scholarly Publishing | Production Editor",
        "  Workflows | Editorial Office Support | Issue & Volume Mapping | SLA & TAT Governance",
        "• Continuous Improvement & Analytics: Operational Excellence | Continuous Improvement |",
        "  Process Improvement | Journal Performance Tracking | Data Analysis | EOD KPI",
        "  Reporting | Root Cause Analysis | Business Continuity | SOP & Policy Compliance",
        "• Production, Proofs & Metadata: Journal Production Workflows | Metadata Auditing",
        "  (35–40 Fields) | QA / QC | Proof Central Corrections | XML Order Triggers |",
        "  JSS | Copyediting & Pagination Coordination | Color Graphics",
        "• Open Access & Compliance: Embargo & Release-Hold Control | Copyright & License",
        "  Compliance | Open Access (OAF) Queries | APC Waivers & Invoices | Privacy Removals",
        "• Stakeholder & Team Leadership: Stakeholder Management (UK/US Journal Managers,",
        "  Editors & Authors) | Escalation Resolution | Onboarding & Mentoring | Live Task",
        "  Approval | Cross-Functional Coordination",
        "• Platforms & Tools: Elsevier Production Tracking System (PTS) | Elsevier EW Site |",
        "  Proof Central (PC) | Microsoft Excel, Word & PowerPoint | Adobe Acrobat",
        "",
        "--------------------------------------------------------------------------------",
        "9. CERTIFICATIONS & TRAINING (FORMAL COURSEWORK — SEPARATE FROM HANDS-ON WORK)",
        "--------------------------------------------------------------------------------",
        "• Committee on Publication Ethics (COPE): Introduction to Publication Ethics (Dec 2026)",
        "• Elsevier Researcher Academy: Fundamentals of Peer Review (8h), Fundamentals of Publishing (7.5h), Ethics (4.75h), Open Science (4h), Research Metrics (Dec 2026)",
        "• Clarivate Web of Science Academy: An Introduction to Peer Review, An Introduction to Ethical Publishing Behavior, Good Citation Behavior (Dec 2026)",
        "",
        "================================================================================",
        "MISSING DEFENDABLE OPERATIONAL KEYWORDS DETECTED IN LIVE JDs",
        "================================================================================",
    ])
    for i, m in enumerate(missing_defendable_rows[:12], 1):
        lines.append(
            f"{i:2d}. {m['term']}  [Bucket: {m['bucket']} | Seen in {m['raw_jd_count']} JDs | Elsevier: {m['elsevier_jd_count']} JDs]"
        )

    lines.extend([
        "",
        "================================================================================",
        "DO NOT ADD UNLESS VERIFIED",
        "================================================================================",
        "These pre-acceptance, academic, or external-platform keywords appeared in scraped",
        "publisher JDs, so they are tracked for interview prep / learning ONLY. Do NOT copy",
        "them into your LinkedIn, Naukri, or Resume unless you have hands-on experience you",
        "can verify under interview questioning:",
        "",
    ])
    lines.extend(do_not_add_rows)
    if missing_unverified_rows:
        lines.append("")
        lines.append("Additional unverified JD gaps:")
        for m in missing_unverified_rows[:10]:
            if m["term"].lower() not in seen_dna:
                lines.append(
                    f"  - {m['term']}  [Seen in {m['raw_jd_count']} JDs | Elsevier: {m['elsevier_jd_count']} JDs]"
                )

    lines.append("")
    return "\n".join(lines)


def build_pdf_audit_report(
    output_path: str | Path,
    keyword_dict: dict[str, Any],
    audits: list[dict[str, Any]],
    portal_statuses: list[dict[str, Any]],
) -> None:
    """Render a clean, executive ReportLab diagnostic PDF."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(out),
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=12 * mm,
        title="STM Publishing Profile Audit Report",
    )

    styles = getSampleStyleSheet()
    ink = colors.HexColor("#0F172A")
    teal = colors.HexColor("#0F766E")
    slate = colors.HexColor("#475569")
    soft_bg = colors.HexColor("#F1F5F9")
    accent_bg = colors.HexColor("#CCFBF1")
    border_col = colors.HexColor("#CBD5E1")

    h1 = ParagraphStyle("H1", parent=styles["Heading1"], fontSize=17, textColor=ink, spaceAfter=3)
    subtitle = ParagraphStyle("Sub", parent=styles["Normal"], fontSize=9, textColor=slate, spaceAfter=8)
    h2 = ParagraphStyle("H2", parent=styles["Heading2"], fontSize=12, textColor=teal, spaceBefore=9, spaceAfter=4)
    h3 = ParagraphStyle("H3", parent=styles["Heading3"], fontSize=10, textColor=ink, spaceBefore=7, spaceAfter=2.5)
    body = ParagraphStyle("Body", parent=styles["Normal"], fontSize=8.4, leading=11.6, textColor=ink, spaceAfter=2)
    bullet = ParagraphStyle("Bullet", parent=body, leftIndent=11, bulletIndent=3, spaceAfter=2)
    small = ParagraphStyle("Small", parent=styles["Normal"], fontSize=7.5, leading=10, textColor=slate)

    elems: list[Any] = []
    cs = keyword_dict.get("corpus_summary", {})
    now_str = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")

    elems.append(Paragraph("STM Publishing ATS &amp; Profile Diagnostic Report", h1))
    elems.append(
        Paragraph(
            f"Generated {now_str} &nbsp;|&nbsp; Corpus: <b>{cs.get('total_jds', 0)}</b> public STM JDs "
            f"(<b>{cs.get('elsevier_jds', 0)}</b> Elsevier JDs, weighted 1.5x) &nbsp;|&nbsp; Privacy: Phone numbers redacted",
            subtitle,
        )
    )
    elems.append(HRFlowable(width="100%", thickness=1, color=teal, spaceAfter=6))

    # 1. Executive Scorecard Table
    elems.append(Paragraph("1. Executive ATS Coverage Scorecard", h2))
    rows = [["Document", "Pages / Words", "Overall ATS %", "Elsevier ATS %", "Terms Matched", "Structural Flags"]]
    for a in audits:
        els_disp = f"{a['elsevier_ats_coverage_pct']}%" if a["elsevier_ats_coverage_pct"] is not None else "N/A"
        rows.append([
            Paragraph(f"<b>{a['doc_label']}</b><br/><font size=7 color='#64748B'>{a['file_name']}</font>", body),
            f"{a['pages']}p / {a['word_count']}w",
            f"{a['overall_ats_coverage_pct']}%",
            els_disp,
            f"{a['matched_count']} / {a['evaluated_market_terms']}",
            str(len(a["structural_diagnostics"].get("structural_issues", []))),
        ])
    t = Table(rows, colWidths=[58 * mm, 24 * mm, 24 * mm, 26 * mm, 26 * mm, 24 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ink),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
        ("GRID", (0, 0), (-1, -1), 0.4, border_col),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    elems.append(t)
    elems.append(Spacer(1, 4))

    # 2. 4-Bucket Coverage Comparison
    elems.append(Paragraph("2. Coverage by Functional Keyword Bucket", h2))
    b_rows = [["Keyword Bucket"] + [a["doc_label"] for a in audits]]
    for b_key, b_label in BUCKET_LABELS.items():
        b_rows.append(
            [b_label]
            + [
                f"{a['bucket_coverage'][b_key]['coverage_pct']}% ({a['bucket_coverage'][b_key]['matched_count']}/{a['bucket_coverage'][b_key]['total_count']})"
                for a in audits
            ]
        )
    bt = Table(b_rows, colWidths=[64 * mm] + [int(118 / max(1, len(audits))) * mm] * len(audits), repeatRows=1)
    bt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), teal),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.9),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
        ("GRID", (0, 0), (-1, -1), 0.4, border_col),
        ("TOPPADDING", (0, 0), (-1, -1), 3.8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3.8),
    ]))
    elems.append(bt)

    # 3. Top Missing Weighted Keywords (Market + Elsevier)
    elems.append(Paragraph("3. Top 15 Missing High-Impact Keywords (Resume Benchmark)", h2))
    resume_a = next((a for a in audits if a["doc_key"] == "resume"), audits[0])
    miss_rows = [["#", "Keyword / Phrase", "Bucket", "All JDs", "Elsevier JDs", "Impact"]]
    for idx, m in enumerate(resume_a["missing_high_priority"][:15], 1):
        miss_rows.append([
            str(idx),
            m["term"],
            m["bucket"].replace(" & Role Phrases", "").replace(" Skill Sets", ""),
            f"{m['raw_jd_count']} ({m['df_percent']}%)",
            str(m["elsevier_jd_count"]),
            f"{m['impact_score']:.1f}",
        ])
    mt = Table(miss_rows, colWidths=[8 * mm, 48 * mm, 54 * mm, 26 * mm, 25 * mm, 21 * mm], repeatRows=1)
    mt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ink),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.6),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (3, 0), (-1, -1), "CENTER"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
        ("GRID", (0, 0), (-1, -1), 0.4, border_col),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    elems.append(mt)

    elems.append(PageBreak())

    # 4. Per-Document Detailed Diagnostics
    elems.append(Paragraph("4. Document-by-Document Diagnostics &amp; Vendor-to-Client Gaps", h2))
    for a in audits:
        elems.append(Paragraph(f"{a['doc_label']} ({a['file_name']})", h3))
        st = a["structural_diagnostics"]
        els_disp = f"{a['elsevier_ats_coverage_pct']}%" if a["elsevier_ats_coverage_pct"] is not None else "N/A"
        elems.append(
            Paragraph(
                f"Overall ATS: <b>{a['overall_ats_coverage_pct']}%</b> &nbsp;|&nbsp; "
                f"Elsevier ATS: <b>{els_disp}</b> &nbsp;|&nbsp; "
                f"Quantified metrics: <b>{st.get('quantified_metrics_count', 0)}</b> &nbsp;|&nbsp; "
                f"% KPIs: <b>{st.get('percentage_metrics_count', 0)}</b> &nbsp;|&nbsp; "
                f"SLA/TAT mentions: <b>{st.get('sla_mentions_count', 0)}</b>",
                small,
            )
        )
        elems.append(Paragraph("<b>Weak / Vendor-Centric Phrasing Flags:</b>", body))
        for flag in a["weak_or_vendor_centric_flags"] or ["No major vendor-jargon traps detected."]:
            elems.append(Paragraph(f"• {flag}", bullet))
        elems.append(Paragraph("<b>Structural Gaps:</b>", body))
        for iss in st.get("structural_issues", []) or ["No structural gaps flagged."]:
            elems.append(Paragraph(f"• {iss}", bullet))
        els_m = ", ".join(x["term"] for x in a["elsevier_top_missing"][:10])
        if els_m:
            elems.append(Paragraph(f"<b>Top Missing Elsevier Terms:</b> <font color='#B45309'>{els_m}</font>", body))
        elems.append(Spacer(1, 5))

    # 5. Prioritized Action Plan
    elems.append(Paragraph("5. Prioritized Vendor-to-Client Action Plan", h2))
    actions = [
        "<b>Priority 1 — Add % SLA &amp; Quality Outcomes (Verified Only):</b> Pair '50+ MS/day' and '1–2 day SLAs' with real adherence/accuracy percentages pulled from your TNQ EOD logs (never guess numbers).",
        "<b>Priority 2 — Bridge the Peer Review &amp; Editorial Office Vocabulary Gap:</b> In summaries and interview prep, clarify your upstream interface with Journal Managers, editors, and peer-review teams—and consider free COPE / ALPSP / Elsevier Researcher Academy modules before adding 'COPE' or 'Editorial Manager' to skills.",
        "<b>Priority 3 — Reframe Vendor Tasks into Publisher Governance:</b> Replace 'audit all 8 team logins' and 'night shifts' with 'pre-cut-off delivery queue governance (4:30 AM IST)' and 'UK/US/EU time-zone aligned global operations'.",
        "<b>Priority 4 — Max Out Naukri &amp; LinkedIn Search Slots:</b> Expand Naukri Headline closer to 250 chars, populate all 50 Naukri Key Skills (using the copy-paste pack), and grow LinkedIn Skills from 31 to 50 ranked terms.",
        "<b>Priority 5 — Protect Privacy on Public GitHub:</b> Keep the NO-phone resume on GitHub Pages/LinkedIn Featured, and keep inputs/my_profiles/ gitignored.",
    ]
    for act in actions:
        elems.append(Paragraph(f"• {act}", bullet))

    # 6. Portal Scrape Telemetry
    elems.append(Paragraph("6. Public Career Portal Crawl Telemetry", h2))
    p_rows = [["Company", "Side", "Adapter", "Status", "Raw / Fetched", "Notes"]]
    for ps in portal_statuses:
        p_rows.append([
            ps.get("company", ""),
            ps.get("side", ""),
            ps.get("adapter", ""),
            ps.get("status", ""),
            f"{ps.get('raw_listings', 0)} / {ps.get('details_fetched', 0)}",
            Paragraph((ps.get("note") or "")[:110], small),
        ])
    pt = Table(p_rows, colWidths=[34 * mm, 24 * mm, 24 * mm, 20 * mm, 20 * mm, 56 * mm], repeatRows=1)
    pt.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), accent_bg),
        ("TEXTCOLOR", (0, 0), (-1, 0), ink),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.2),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, soft_bg]),
        ("GRID", (0, 0), (-1, -1), 0.35, border_col),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    elems.append(pt)

    doc.build(elems)


# ---------------------------------------------------------------------------
# Standalone copy-paste packs (update_*.txt) and ATS resume PDFs
# ---------------------------------------------------------------------------

QUARANTINE_HEADING = "DO NOT ADD UNLESS VERIFIED"
QUARANTINED_TERMS = ["ScholarOne", "Editorial Manager", "commissioning", "editorial board", "LaTeX"]

# label -> phrases counted in JDs. Every label is verified experience or completed coursework.
VERIFIED_SKILLS: dict[str, tuple[str, ...]] = {
    "Publishing Operations": ("publishing operations",),
    "Journal Management": ("journal management", "journal manager"),
    "Journal Administration": ("journal administration", "journal administrator"),
    "Production Editor Workflows": ("production editor", "production editing"),
    "Journal Production": ("journal production", "production workflow"),
    "Stakeholder Management": ("stakeholder management", "stakeholders"),
    "STM Publishing": ("stm publishing", "stm"),
    "Scholarly Publishing": ("scholarly publishing", "academic publishing"),
    "Peer Review (Certified Training)": ("peer review",),
    "Publication Ethics (COPE Training)": ("publication ethics", "cope"),
    "Open Science": ("open science",),
    "Research Metrics": ("research metrics", "impact factor"),
    "Research Integrity": ("research integrity",),
    "Open Access": ("open access",),
    "Elsevier PTS": ("elsevier pts", "production tracking system"),
    "Proof Central": ("proof central",),
    "JSS": ("jss", "journal style sheets"),
    "XML / JATS Order Generation": ("xml", "jats"),
    "Metadata Validation": ("metadata validation", "metadata"),
    "Metadata Management": ("metadata management", "metadata"),
    "SLA Management": ("sla", "service level agreement"),
    "TAT Management": ("tat", "turnaround"),
    "Quality Assurance": ("quality assurance", "qa"),
    "Quality Control": ("quality control",),
    "Process Improvement": ("process improvement",),
    "Continuous Improvement": ("continuous improvement",),
    "Operational Excellence": ("operational excellence",),
    "Journal Performance": ("journal performance",),
    "Data Analysis": ("data analysis",),
    "Onboarding": ("onboarding",),
    "Mentoring": ("mentoring",),
    "Team Leadership": ("team leadership",),
    "Escalation Management": ("escalation", "escalations"),
    "Author Support": ("author support", "authors"),
    "Editor Support": ("editor support", "editors"),
    "Editorial Coordination": ("editorial coordination", "editorial coordinator"),
    "Manuscript Management": ("manuscript management", "manuscripts", "manuscript"),
    "Copyediting Coordination": ("copyediting",),
    "Typesetting Coordination": ("typesetting",),
    "Pagination Coordination": ("pagination",),
    "Proofing": ("proofing", "proofs", "proofreading"),
    "Embargo Management": ("embargo",),
    "Copyright Compliance": ("copyright",),
    "License Compliance": ("license", "licensing"),
    "APC / OAF Billing Checks": ("apc", "article processing charge"),
    "Cross-Functional Collaboration": ("cross-functional",),
    "Business Continuity": ("business continuity",),
    "SOP Compliance": ("sop", "standard operating procedures"),
    "Microsoft Excel": ("excel",),
    "Microsoft Word": ("microsoft word",),
}


def parse_certifications(cfg: dict[str, Any]) -> list[tuple[str, str]]:
    """Expand grouped YAML certification lines into (issuer, course) pairs."""
    pairs: list[tuple[str, str]] = []
    for entry in cfg.get("fallback_candidate_profile", {}).get("certifications", []):
        issuer, courses = entry.split(": ", 1)
        courses = re.sub(r"\s*\(Dec 2026\)\s*$", "", courses)
        pairs.extend((issuer, course.strip()) for course in courses.split(", "))
    return pairs


def rank_verified_skills(jds: list[dict[str, Any]], tier_of: dict[str, int]) -> list[dict[str, Any]]:
    """Count JDs mentioning each verified skill, split by tier and role track."""
    rows = [
        {"skill": label, "total": 0, "tier1": 0, "tier2": 0, "jm_pm": 0, "peer_review": 0}
        for label in VERIFIED_SKILLS
    ]
    for jd in jds:
        text = normalize_text(f"{jd.get('title', '')} {jd.get('description', '')}")
        tier = tier_of.get(str(jd.get("company", "")).lower())
        for row in rows:
            if any(phrase_present(p, text) for p in VERIFIED_SKILLS[row["skill"]]):
                row["total"] += 1
                if tier in (1, 2):
                    row[f"tier{tier}"] += 1
                if jd.get("track") in ("jm_pm", "peer_review"):
                    row[jd["track"]] += 1
    rows.sort(key=lambda r: -r["total"])  # stable: ties keep the curated order
    return rows


def _quarantine_block() -> list[str]:
    return [
        "",
        "=" * 72,
        QUARANTINE_HEADING,
        "=" * 72,
        "No hands-on experience is on record for these. Certificates show training,",
        "not use of the system or ownership of the duty. Do not paste them anywhere.",
        *(f"  - {term}" for term in QUARANTINED_TERMS),
        "",
    ]


def _section(title: str, *body: str) -> list[str]:
    return ["", "-" * 72, title, "-" * 72, *body]


def generate_update_files(
    out_dir: str | Path,
    jds: list[dict[str, Any]],
    cfg: dict[str, Any],
    resume_a: str,
    resume_b: str,
) -> list[Path]:
    """Write update_linkedin/naukri/github_portfolio/resume.txt (all gitignored)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    tier_of = {str(c["name"]).lower(): int(c["tier"]) for c in cfg.get("companies", [])}
    ranked = rank_verified_skills(jds, tier_of)
    skills = [r["skill"] for r in ranked]
    certs = parse_certifications(cfg)
    grouped = list(cfg.get("fallback_candidate_profile", {}).get("certifications", []))

    li_head = (
        "Journal Administration & Publishing Operations | Journal Manager Coordination | "
        "Production Editor Workflows | Peer Review Coordinator Focus (Certified Training) | "
        "Elsevier PTS | 35+ STM Journals"
    )
    nk_head = (
        "Journal Administration & Publishing Operations | 5+ Yrs STM | Journal Manager Coordination | "
        "Production Editor Workflows | Elsevier PTS | Proof Central | XML/JATS | Metadata | SLA | "
        "Open Access | Certified Peer Reviewer Course | COPE Ethics"
    )
    assert len(li_head) <= 220 and len(nk_head) <= 250

    about = [
        "I work in STM journal operations at TNQTech, where for 5+ years I have supported",
        "35+ Elsevier journals: 50+ manuscripts a day (1,000+ a month), 1-2 day SLAs and a",
        "60-minute turnaround on post-completion requests.",
        "",
        "My day covers Elsevier PTS and Proof Central, JSS, XML/JATS order generation,",
        "metadata validation, APC/OAF billing checks, embargo and licence/copyright",
        "compliance, and correspondence with UK/US Journal Managers, editors and authors.",
        "I also resolve escalations, onboard new joiners and provide team backup.",
        "",
        "Alongside this work I completed 10 courses in December 2026 on peer review,",
        "publishing and publication ethics (COPE, Elsevier Researcher Academy, Clarivate),",
        "including the Certified Peer Reviewer Course. These are training credentials and",
        "complement my post-acceptance production experience.",
    ]
    bullets = [
        "- Supported journal production for 35+ Elsevier STM journals: 50+ manuscripts/day",
        "  (1,000+/month) within 1-2 day SLAs.",
        "- Validated metadata and generated XML/JATS orders in Elsevier PTS; checked JSS compliance.",
        "- Handled proof corrections in Proof Central and closed post-completion requests in 60 minutes.",
        "- Ran embargo, licence/copyright and APC/OAF billing checks before release.",
        "- Managed stakeholder correspondence with UK/US Journal Managers, editors and authors,",
        "  including escalation resolution.",
        "- Onboarded new hires and provided team backup.",
    ]
    tools = "Elsevier PTS, Proof Central, JSS, XML/JATS, Metadata Validation, MS Excel"
    cert_list = [f"{i:2d}. {course} | Issuer: {issuer} | Issue date: Dec 2026" for i, (issuer, course) in enumerate(certs, 1)]

    linkedin = [
        "LINKEDIN UPDATE PACK",
        *_section(f"HEADLINE ({len(li_head)}/220)", li_head),
        *_section("CURRENT TITLE (keep your real title)", "Senior Associate - Journal Administration | TNQTech"),
        *_section("ABOUT", *about),
        *_section("EXPERIENCE BULLETS", *bullets),
        *_section(f"SKILLS ({len(skills)}, ordered by JD frequency)", *(f"{i:2d}. {s}" for i, s in enumerate(skills, 1))),
        *_section("LICENSES & CERTIFICATIONS (add each one)", *cert_list),
        *_section(
            "RECRUITER CHECKLIST",
            "[ ] Location set to Chennai; add preferred job locations.",
            "[ ] Open to Work: choose 'Recruiters only'. LinkedIn cannot guarantee your",
            "    employer's own recruiters will not see it.",
            "[ ] Turn off 'share profile updates with your network' before editing.",
        ),
        *_quarantine_block(),
    ]
    key_skills = skills[:30]
    naukri = [
        "NAUKRI UPDATE PACK",
        *_section(f"RESUME HEADLINE ({len(nk_head)}/250)", nk_head),
        *_section("KEY SKILLS (30, highest JD frequency first)", ", ".join(key_skills)),
        *_section("PROFILE SUMMARY", *about),
        *_section("IT / PUBLISHING TOOLS", tools),
        *_section("CERTIFICATIONS", *grouped),
        *_section(
            "RESDEX FIELD CHECKLIST",
            "[ ] Experience: exact years and months (Sep 2021 to Dec 2026 = 5 years 3 months).",
            "[ ] Current and expected CTC: fill in your real figures.",
            "[ ] Locations: Chennai, Puducherry, Bengaluru, Noida, Delhi-NCR, Madurai, Remote.",
            "[ ] Profile completeness 100%.",
            "[ ] Refresh the profile every fortnight.",
            "[ ] Block your current employer in profile visibility settings.",
        ),
        *_quarantine_block(),
    ]
    by_issuer: list[str] = []
    for issuer in dict.fromkeys(i for i, _ in certs):
        by_issuer += [issuer, *(f"  - {course} (Dec 2026)" for i, course in certs if i == issuer)]
    meta_desc = "S. Jeevan Surya: STM journal and publishing operations, Elsevier PTS, production workflows, peer review and publication ethics training."
    portfolio = [
        "GITHUB PORTFOLIO UPDATE PACK (jeevansurya-s.github.io)",
        *_section("HERO", "Title: Journal Administration & Publishing Operations",
                  "Tagline: 5+ years keeping STM journal production accurate and on time."),
        *_section("ABOUT OVERVIEW", *about),
        *_section("CORE COMPETENCIES & TOOLS", " | ".join(skills[:24]), tools),
        *_section("EXPERIENCE & IMPACT", "35+ journals | 1,000+ manuscripts/month | 1-2 day SLAs | 60-minute post-completion TAT", *bullets),
        *_section("CERTIFICATIONS", *by_issuer),
        *_section(
            "HTML META TAGS",
            f'<meta name="description" content="{meta_desc}">',
            f'<meta name="keywords" content="{", ".join(skills[:20])}">',
        ),
        *_quarantine_block(),
    ]
    matrix = [f"{'Keyword':<36}{'All':>5}{'T1':>5}{'T2':>5}{'JM/PM':>7}{'PeerRev':>9}"]
    matrix += [
        f"{r['skill']:<36}{r['total']:>5}{r['tier1']:>5}{r['tier2']:>5}{r['jm_pm']:>7}{r['peer_review']:>9}"
        for r in ranked[:30]
    ]
    resume = [
        "RESUME UPDATE PACK",
        *_section(f"MASTER KEYWORD MATRIX (top 30; JD hit counts from {len(jds)} JDs)", *matrix),
        *_section("TRACK A: JOURNAL MANAGER / PUBLISHING OPS / PRODUCTION EDITOR", resume_a),
        *_section("TRACK B: PEER REVIEW COORDINATOR / EDITORIAL OFFICE / JEO", resume_b),
        *_quarantine_block(),
    ]

    paths = []
    for name, lines in (
        ("update_linkedin.txt", linkedin),
        ("update_naukri.txt", naukri),
        ("update_github_portfolio.txt", portfolio),
        ("update_resume.txt", resume),
    ):
        path = out / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def build_resume_pdf(text: str, output_path: str | Path, contact: dict[str, str] | None = None) -> Path:
    """Single-column, table-free ATS PDF from a resume variant. Contact data comes only from a local file."""
    contact = contact or {}
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    styles = getSampleStyleSheet()
    name_st = ParagraphStyle("N", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=14, leading=17)
    head_st = ParagraphStyle("H", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10.5, leading=13, spaceBefore=5, spaceAfter=2)
    body_st = ParagraphStyle("B", parent=styles["Normal"], fontName="Helvetica", fontSize=10, leading=11.8)
    bullet_st = ParagraphStyle("L", parent=body_st, leftIndent=10, firstLineIndent=-10)

    # Join hard-wrapped lines back into paragraphs
    blocks: list[str] = []
    joinable = False
    for line in text.splitlines()[2:]:  # drop the [FULL NAME] / contact placeholder lines
        stripped = line.strip()
        if not stripped:
            joinable = False
        elif stripped.startswith("Senior Associate") or stripped.isupper() or stripped.startswith(("•", "Portfolio:", "TARGET ROLES")):
            blocks.append(stripped)
            joinable = not stripped.isupper() and stripped.startswith("•")
        elif joinable:
            blocks[-1] += " " + stripped
        else:
            blocks.append(stripped)
            joinable = True

    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    contact_line = " | ".join(
        v for v in (contact.get("city") or "Chennai, India", contact.get("phone"), contact.get("email"), contact.get("linkedin")) if v
    )
    name = contact.get("name") or "S. Jeevan Surya"
    story: list[Any] = [Paragraph(esc(name), name_st), Paragraph(esc(contact_line), body_st)]
    for block in blocks:
        style = head_st if block.isupper() else bullet_st if block.startswith("•") else body_st
        story.append(Paragraph(esc(block), style))
    SimpleDocTemplate(
        str(out), pagesize=A4, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=10 * mm,
        bottomMargin=10 * mm, title=f"{name} - Resume", author=name,
    ).build(story)
    return out
