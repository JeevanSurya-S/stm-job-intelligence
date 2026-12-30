"""Functional STM publishing role matching, location filtering, and scoring."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def normalize_title(title: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", " ", (title or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_scientific_editor_role(title_norm: str, desc_norm: str, cfg: dict[str, Any]) -> str | None:
    """Detect PhD/MD scientific editorial roles (Nature, Lancet, Cell, Cureus, research disciplines)."""
    sci_cfg = cfg.get("scientific_editor_exclusion") or {}
    title_pats = sci_cfg.get("title_patterns") or []
    exemptions = [e.lower() for e in (sci_cfg.get("operational_exemptions") or [])]

    if not any(re.search(pat, title_norm, flags=re.I) for pat in title_pats):
        return None
    if any(phrase_present(ex, title_norm) for ex in exemptions):
        return None

    for pat in sci_cfg.get("title_markers") or []:
        if re.search(pat, title_norm, flags=re.I):
            return f"Excluded PhD/MD scientific editorial role (title marker: {pat})"

    for pat in sci_cfg.get("description_markers") or []:
        if re.search(pat, desc_norm, flags=re.I):
            return f"Excluded PhD/MD scientific editorial role (JD marker: {pat})"

    return None


def _is_generic_data_role(title_norm: str, desc_norm: str, cfg: dict[str, Any]) -> str | None:
    """Exclude generic data-curation/discovery/enrichment roles unless STM production workflow is explicit."""
    dc_cfg = cfg.get("data_curation_exclusion") or {}
    title_pats = dc_cfg.get("title_patterns") or []
    exemptions = [e.lower() for e in (dc_cfg.get("production_exemptions") or [])]

    matched_pat = next((pat for pat in title_pats if re.search(pat, title_norm, flags=re.I)), None)
    if not matched_pat:
        return None
    if any(phrase_present(ex, desc_norm) or phrase_present(ex, title_norm) for ex in exemptions):
        return None
    return f"Excluded generic data-curation/discovery role (pattern: {matched_pat})"


def is_excluded_role(title: str, description: str, cfg: dict[str, Any]) -> str | None:
    """Apply hard negative filters. Returns matched reason or None."""
    title_norm = normalize_text(title)
    desc_norm = normalize_text(description)
    patterns = cfg.get("negative_title_patterns", [])

    for pat in patterns:
        if re.search(pat, title_norm, flags=re.I):
            # Allow medical writer ONLY if title/JD is explicitly journal operations
            if "medical writer" in pat or "scientific writer" in pat:
                if "journal operations" in f"{title_norm} {desc_norm}":
                    continue
            return f"Excluded by negative title filter: {pat}"

    # Check common non-publishing abbreviations in titles
    if re.search(r"\b(?:b\.?tech|mern|react|angular|node\.?js|android|ios|dotnet|\.net|sql)\b", title_norm):
        return "Excluded non-STM software technology role"

    # Exclude generic data-curation/discovery/enrichment roles unless STM production is explicit
    data_reason = _is_generic_data_role(title_norm, desc_norm, cfg)
    if data_reason:
        return data_reason

    # Exclude PhD/MD scientific editorial positions (Editor-in-Chief, Associate/Senior/Deputy/Scientific Editor)
    sci_reason = _is_scientific_editor_role(title_norm, desc_norm, cfg)
    if sci_reason:
        return sci_reason

    return None


def classify_location(location: str, description: str, cfg: dict[str, Any]) -> tuple[bool, str]:
    """Determine if a job matches target India locations / Remote / Hybrid."""
    loc_cfg = cfg.get("target_locations", {})
    cities = [c.lower() for c in loc_cfg.get("cities", [])]
    modes = [m.lower() for m in loc_cfg.get("work_modes", [])]

    loc_low = normalize_text(location)
    desc_head = normalize_text(description[:600])

    # Explicit India match (word boundary so "Indiana" / "Indianapolis, IN" are excluded)
    if (
        re.search(r"\bindia\b", loc_low)
        or re.search(r"\bind[-_]\w+", loc_low)
        or "(in)" in loc_low
    ) and "indiana" not in loc_low and "indianapolis" not in loc_low:
        return True, _detect_mode(loc_low, desc_head)

    # Check target Indian cities explicitly
    for city in cities:
        if re.search(rf"\b{re.escape(city)}\b", loc_low):
            return True, _detect_mode(loc_low, desc_head)

    # Check generic Indian city hints in header if location says Remote/Multiple/Virtual
    if any(m in loc_low for m in modes) or "locations" in loc_low or loc_low in ("", "remote", "global", "anywhere"):
        if re.search(r"\bindia\b", desc_head) or any(re.search(rf"\b{re.escape(c)}\b", desc_head) for c in cities):
            return True, _detect_mode(loc_low, desc_head)
        # "Remote" with another country explicitly listed should NOT count as India
        foreign_markers = (
            "united states", "usa", "u.s.", "united kingdom", "uk", "london", "oxford",
            "germany", "berlin", "heidelberg", "netherlands", "amsterdam", "philippines",
            "manila", "china", "beijing", "shanghai", "brazil", "mexico", "canada",
            "australia", "spain", "france", "italy", "poland", "hungary", "japan", "singapore",
            "new york", "boston", "hoboken", "thousand oaks", "pennsylvania", "cambridge, uk",
            "jersey", "south africa", "nigeria", "egypt", "ireland", "switzerland", "europe",
        )
        if any(fm in loc_low for fm in foreign_markers):
            return False, "Non-India"

    # Reject non-India locations
    return False, "Non-India"


def _detect_mode(loc_low: str, desc_head: str) -> str:
    combined = f"{loc_low} {desc_head}"
    if "hybrid" in combined:
        return "Hybrid"
    if "remote" in combined or "work from home" in combined or "wfh" in combined:
        return "Remote"
    return "Onsite/Unspecified"


def parse_posted_date(raw_date: str | None) -> tuple[str | None, int | None]:
    """Parse Workday relative strings ('Posted 3 Days Ago'), ISO dates, or RFC-2822 dates."""
    if not raw_date:
        return None, None
    s = raw_date.strip()
    now = datetime.now(timezone.utc)

    # Workday relative strings: "Posted Today", "Posted Yesterday", "Posted 5 Days Ago", "Posted 30+ Days Ago"
    low = s.lower()
    if "today" in low or "just posted" in low:
        return now.date().isoformat(), 0
    if "yesterday" in low:
        return (now - timedelta(days=1)).date().isoformat(), 1
    m = re.search(r"(\d+)\+?\s*day", low)
    if m:
        days = int(m.group(1))
        return (now - timedelta(days=days)).date().isoformat(), days

    # ISO / YYYY-MM-DD / standard formats
    for fmt in (
        "%Y-%m-%d",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%d %b %Y",
        "%B %d, %Y",
        "%d-%m-%Y",
    ):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            age = max(0, (now - dt).days)
            return dt.date().isoformat(), age
        except ValueError:
            continue

    # Embedded YYYY-MM-DD
    iso_m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if iso_m:
        try:
            dt = datetime.strptime(iso_m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return dt.date().isoformat(), max(0, (now - dt).days)
        except ValueError:
            pass

    return s, None


def is_closed_or_expired(title: str, description: str, age_days: int | None, max_age_days: int | None) -> bool:
    """Filter out expired, closed, filled, or archived postings."""
    combined = normalize_text(f"{title} {description[:500]}")
    closed_markers = (
        "this position has been filled",
        "no longer accepting applications",
        "job has expired",
        "posting has closed",
        "position is closed",
        "archived job",
        "role has been filled",
        "application deadline has passed",
    )
    if any(m in combined for m in closed_markers):
        return True
    if max_age_days is not None and age_days is not None and age_days > max_age_days:
        return True
    return False


def phrase_present(phrase: str, text_norm: str) -> bool:
    p = phrase.lower().strip()
    if not p:
        return False
    # Word boundary match for short acronyms to avoid matching 'sla' inside 'translate'
    if len(p) <= 4 and p.isalpha():
        return re.search(rf"\b{re.escape(p)}\b", text_norm) is not None
    return re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", text_norm) is not None


def score_functional_stm_relevance(title: str, description: str, cfg: dict[str, Any]) -> tuple[float, list[str]]:
    """Compute functional STM publishing relevance (0-100) ignoring strict title matching."""
    title_norm = normalize_text(title)
    desc_norm = normalize_text(description)
    combined = f"{title_norm} {desc_norm}"

    archetypes = cfg.get("role_archetypes", [])
    signals = cfg.get("functional_inclusion_signals", [])

    raw = 0.0
    matched: list[str] = []

    for item in archetypes:
        p = item["phrase"]
        w = float(item["weight"])
        if phrase_present(p, title_norm):
            raw += w * 1.4
            matched.append(p)
        elif phrase_present(p, desc_norm):
            raw += w * 0.65
            matched.append(p)

    for item in signals:
        p = item["phrase"]
        w = float(item["weight"])
        if phrase_present(p, title_norm):
            raw += w * 1.2
            matched.append(p)
        elif phrase_present(p, desc_norm):
            raw += w
            matched.append(p)

    # Deduplicate keeping order
    seen: set[str] = set()
    unique_matched: list[str] = []
    for m in matched:
        if m not in seen:
            seen.add(m)
            unique_matched.append(m)

    # Normalize gently: ~55 raw points represents strong multi-signal STM fit
    score = min(100.0, round((raw / 60.0) * 100.0, 1))
    return score, unique_matched


def score_job_against_candidate(
    job: dict[str, Any],
    candidate_terms: list[str],
    candidate_text_norm: str,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """Score a live job 0-100 against BOTH functional STM taxonomy and candidate resume/profile."""
    title = job.get("title", "")
    desc = job.get("description", "")
    jd_norm = normalize_text(f"{title} {desc}")
    company_weight = float(job.get("company_weight", 1.0))

    func_score, stm_signals = score_functional_stm_relevance(title, desc, cfg)

    # Extract JD-relevant keywords from the STM taxonomy + curated extended terms
    taxonomy_terms = sorted(
        {
            *(x["phrase"].lower() for x in cfg.get("role_archetypes", [])),
            *(x["phrase"].lower() for x in cfg.get("functional_inclusion_signals", [])),
            *(t.lower() for t in candidate_terms),
            "editorial manager", "scholarone", "evise", "jats xml", "latex", "jira",
            "open access", "cope", "publication ethics", "research integrity",
            "vendor management", "stakeholder management", "peer review",
            "manuscript", "typesetting", "copyediting", "proofreading",
            "metadata", "doi", "orcid", "sla", "excel", "powerpoint",
            "journal management", "publishing operations", "production workflow",
            "editorial office", "issue compilation", "apc", "special issues",
        }
    )

    jd_present = [t for t in taxonomy_terms if phrase_present(t, jd_norm)]
    matched_kw = [t for t in jd_present if phrase_present(t, candidate_text_norm)]
    missing_kw = [t for t in jd_present if not phrase_present(t, candidate_text_norm)]

    # Remove overly generic single-word stems from both display and overlap ratio for truthfulness
    noisy = {"volume", "scientific", "researcher", "society"}
    jd_filtered = [t for t in jd_present if t not in noisy]
    matched_display = [k for k in matched_kw if k not in noisy]
    missing_display = [k for k in missing_kw if k not in noisy]

    if jd_filtered:
        overlap_ratio = len(matched_display) / len(jd_filtered)
    else:
        overlap_ratio = 0.0

    # Blend functional relevance (45%) + candidate overlap (30%) + company priority boost (up to 15 pts)
    # + operational publishing role bonus (+18 pts) - residual scientific editor penalty (-35 pts)
    # - pure pre-acceptance penalty (-22 pts)
    title_norm = normalize_text(title)
    desc_norm = normalize_text(desc)
    ops_phrases = [p.lower() for p in (cfg.get("operational_role_boost_phrases") or [])]
    ops_boost = 18.0 if any(phrase_present(p, title_norm) for p in ops_phrases) else (
        8.0 if any(phrase_present(p, desc_norm) for p in ops_phrases[:10]) else 0.0
    )

    pre_acceptance_markers = (
        "scholarone",
        "editorial manager",
        "commissioning",
        "editorial board",
        "peer review coordinator",
        "peer review associate",
        "peer review",
    )
    post_acceptance_markers = (
        "elsevier pts",
        "production tracking system",
        "proof central",
        "ew site",
        "journal style sheets",
        "journal style",
        "jss",
        "xml",
        "jats",
        "metadata",
        "sla",
        "tat",
        "apc",
        "open access",
        "embargo",
        "release-hold",
        "copyright",
        "copyediting",
        "copy editing",
        "typesetting",
        "pagination",
        "qa",
        "qc",
        "quality assurance",
        "quality control",
        "production editor",
        "production coordinator",
        "production workflow",
        "journal production",
        "publishing operations",
        "journal operations",
        "journal administration",
        "journal administrator",
        "content operations",
        "journal manager",
    )
    has_pre_acceptance = any(phrase_present(p, jd_norm) for p in pre_acceptance_markers)
    post_acceptance_hits = sum(1 for p in post_acceptance_markers if phrase_present(p, jd_norm))
    title_is_pure_pre_acceptance = any(
        phrase_present(p, title_norm)
        for p in ("peer review coordinator", "peer review associate", "commissioning editor", "editorial board manager")
    ) and not any(
        phrase_present(p, title_norm)
        for p in ("production", "publishing operations", "journal operations", "content operations", "journal administration", "journal manager")
    )

    pre_acceptance_penalty = 0.0
    if title_is_pure_pre_acceptance:
        ops_boost = 0.0
        pre_acceptance_penalty = 22.0 if post_acceptance_hits < 3 else 8.0
    elif has_pre_acceptance and post_acceptance_hits < 2:
        ops_boost = 0.0
        pre_acceptance_penalty = 22.0

    sci_cfg = cfg.get("scientific_editor_exclusion") or {}
    sci_penalty = 0.0
    if any(re.search(pat, title_norm, flags=re.I) for pat in (sci_cfg.get("title_patterns") or [])):
        if not any(phrase_present(p, title_norm) for p in ops_phrases):
            sci_penalty = float(sci_cfg.get("penalty_points", 35.0))

    priority_bonus = 15.0 if company_weight >= 1.4 else (10.0 if company_weight >= 1.2 else (7.0 if company_weight >= 1.1 else 4.0))
    total = (
        (func_score * 0.45)
        + (overlap_ratio * 100.0 * 0.30)
        + priority_bonus
        + ops_boost
        - sci_penalty
        - pre_acceptance_penalty
    )
    final_score = int(round(max(0.0, min(100.0, total))))

    # Preserve readable capitalization for display keywords
    return {
        "match_score": final_score,
        "functional_score": func_score,
        "candidate_overlap_pct": round(overlap_ratio * 100.0, 1),
        "operational_boost": ops_boost,
        "scientific_penalty": sci_penalty,
        "pre_acceptance_penalty": pre_acceptance_penalty,
        "top_matched_keywords": sorted(matched_display, key=lambda x: (-len(x), x))[:12],
        "missing_keywords": sorted(missing_display, key=lambda x: (-len(x), x))[:10],
        "stm_signals_count": len(stm_signals),
    }


def deduplicate_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate by (company, normalized_title, location), keeping richest record."""
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for job in jobs:
        key = (
            normalize_text(job.get("company", "")),
            normalize_title(job.get("title", "")),
            normalize_text(job.get("location", "")),
        )
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = job
            continue
        # Keep the record with higher match_score or longer description
        new_rank = (job.get("match_score", 0), len(job.get("description", "")))
        old_rank = (existing.get("match_score", 0), len(existing.get("description", "")))
        if new_rank > old_rank:
            by_key[key] = job
    return list(by_key.values())
