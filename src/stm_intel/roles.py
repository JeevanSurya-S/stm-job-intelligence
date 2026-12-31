"""The two target roles: title matching, keyword vocabulary, cumulative history."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

ROLE_LABELS = {"journal_manager": "Journal Manager", "peer_review": "Peer Review Coordinator"}

ROLE_TITLES = {
    "peer_review": re.compile(r"peer[\s-]*review|editorial (office )?coordinator|editorial office", re.I),
    "journal_manager": re.compile(
        r"journals? (production )?manager|manager\W+journals?|journals? (operations|administrat\w+)|publishing operations", re.I
    ),
}
NOT_TARGET = re.compile(r"director|sales|marketing|commercial|account manager|publisher\b", re.I)

# Keyword label -> pattern searched in job ad text
VOCAB = {
    label: re.compile(pattern, re.I)
    for label, pattern in {
        "Peer Review": r"peer[\s-]*review",
        "Journal Operations": r"journal operations",
        "Publishing Operations": r"publishing operations",
        "Production Workflow": r"production (workflow|schedule|process)",
        "Manuscript Screening": r"manuscript (screening|check|intake)|screening manuscripts",
        "Manuscript Tracking": r"manuscript tracking|track(ing)? (of )?manuscripts|workflow tracking",
        "Reviewer Management": r"reviewer (assignment|database|reminder|invitation|management)",
        "Stakeholder Management": r"stakeholder (management|liaison|communication)",
        "Author & Editor Communication": r"(author|editor)s?( and |/| & )(author|editor)|author (queries|communication)|editor relations",
        "Customer Service": r"customer (service|satisfaction|focus)",
        "Vendor Management": r"vendor (management|coordination)",
        "SLA / TAT Compliance": r"\bSLAs?\b|\bTAT\b|turnaround|service[\s-]level",
        "KPI Reporting": r"\bKPIs?\b|status report|progress report",
        "Process Improvement": r"process improvement|continuous improvement",
        "Quality Assurance": r"quality (assurance|control)",
        "Escalation Handling": r"escalat",
        "SOPs": r"\bSOPs?\b|standard operating",
        "Mentoring & Training": r"mentor|training new|train new",
        "Publication Ethics": r"publication ethics|\bCOPE\b",
        "Copyediting & Typesetting": r"copy[\s-]?edit|typeset",
        "Project Management": r"project management",
        "Microsoft Office": r"microsoft office|ms office|\bexcel\b",
        "Agile": r"\bagile\b",
        "ScholarOne": r"scholar[\s-]?one",
        "Editorial Manager": r"editorial manager",
        "SAGE Track": r"sage track",
        "Commissioning": r"commissioning",
        "Editorial Board": r"editorial board",
        "LaTeX": r"\blatex\b",
    }.items()
}


def target_role(title: str) -> str | None:
    if NOT_TARGET.search(title or ""):
        return None
    for role, pattern in ROLE_TITLES.items():
        if pattern.search(title or ""):
            return role
    return None


def extract_keywords(text: str) -> list[str]:
    return [label for label, pattern in VOCAB.items() if pattern.search(text or "")]


def update_history(path: str | Path, jobs: list[dict[str, Any]], today: str) -> int:
    """Accumulate title + keyword labels (never ad text) for target-role openings. Returns new entries."""
    path = Path(path)
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        history = {}
    added = 0
    for job in jobs:
        role, url = target_role(job.get("title", "")), job.get("apply_url", "")
        if not role or not url:
            continue
        old = history.get(url)
        keywords = sorted(set(extract_keywords(job.get("description", ""))) | set((old or {}).get("keywords", [])))
        added += old is None
        history[url] = {
            "role": role,
            "title": job.get("title", ""),
            "company": job.get("company", ""),
            "first_seen": (old or {}).get("first_seen", today),
            "keywords": keywords,
        }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return added


QUARANTINED = {"ScholarOne", "Editorial Manager", "SAGE Track", "Commissioning", "Editorial Board", "LaTeX"}


def keyword_report(postings: list[dict[str, Any]], history_path: str | Path, resume_text: str) -> str:
    """Rank titles and keywords per role, split by whether the resume already supports them."""
    try:
        history = list(json.loads(Path(history_path).read_text(encoding="utf-8")).values())
    except (OSError, ValueError):
        history = []
    out = ["RECRUITER KEYWORDS - counts are job ads naming the term, not recruiter search volume", ""]
    for role, label in ROLE_LABELS.items():
        ads = [a for a in [*postings, *history] if a["role"] == role]
        titles = sorted({f'{a["title"]} ({a["company"]})' for a in ads})
        counts = {k: sum(k in a["keywords"] for a in ads) for k in VOCAB}
        ranked = sorted((k for k in counts if counts[k]), key=lambda k: (-counts[k], k))
        groups = {
            "ON YOUR RESUME - keep in headline, About, skills": [k for k in ranked if k not in QUARANTINED and VOCAB[k].search(resume_text)],
            "NOT ON YOUR RESUME - add only if it is true of your work": [k for k in ranked if k not in QUARANTINED and not VOCAB[k].search(resume_text)],
            "DO NOT ADD UNLESS VERIFIED": [k for k in ranked if k in QUARANTINED],
        }
        out += [f"=== {label.upper()} ({len(ads)} ads) ===", "Titles seen:", *[f"  {t}" for t in titles]]
        for heading, keys in groups.items():
            out += ["", f"{heading}:", *[f"  {k} ({counts[k]}/{len(ads)})" for k in keys]]
        out.append("")
    return "\n".join(out)
