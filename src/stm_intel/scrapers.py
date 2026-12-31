"""Public career portal adapters (Workday CXS, Teamtailor RSS, Straive, TNQ, HTML fallback).

Every adapter strictly uses CachedRateLimitedClient (>=2s delay, zero cookies/logins,
never bypasses CAPTCHAs/WAFs/TLS errors). Failures return clean status diagnostics.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .http_client import BlockedPortalError, CachedRateLimitedClient
from .roles import target_role
from .matching import (
    classify_location,
    is_closed_or_expired,
    is_excluded_role,
    normalize_text,
    parse_posted_date,
    score_functional_stm_relevance,
)

logger = logging.getLogger(__name__)


def html_to_text(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "lxml")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    # Collapse excessive blank lines
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _base_job_record(company: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return {
        "company": company["name"],
        "company_aliases": company.get("aliases", []),
        "tier": int(company.get("tier", 2)),
        "side": company.get("side", "Vendor"),
        "company_weight": float(company.get("weight", 1.0)),
        "title": kwargs.get("title", "").strip(),
        "location": kwargs.get("location", "").strip() or "Unspecified",
        "work_mode": kwargs.get("work_mode", "Unspecified"),
        "posted_raw": kwargs.get("posted_raw") or "",
        "posted_date": kwargs.get("posted_date"),
        "age_days": kwargs.get("age_days"),
        "apply_url": kwargs.get("apply_url", "").strip(),
        "department": kwargs.get("department", "").strip(),
        "description": kwargs.get("description", "").strip(),
        "source_adapter": company.get("adapter", "generic_html"),
        "source_portal": company.get("portal_url", ""),
    }


def scrape_workday_cxs(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",  # "live" (India active only) or "corpus" (global + India STM JDs)
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch public Workday CXS JSON listings + individual job descriptions."""
    wd = company.get("workday", {})
    base_url = wd["base_url"].rstrip("/")
    tenant = wd["tenant"]
    site = wd["site"]
    list_endpoint = f"{base_url}/wday/cxs/{tenant}/{site}/jobs"
    detail_base = f"{base_url}/wday/cxs/{tenant}/{site}"
    referer = company.get("portal_url", f"{base_url}/{site}")

    default_queries = [
        "Journal Manager",
        "Editorial Project Manager",
        "Production Editor",
        "Publishing Operations",
        "Peer Review",
        "Editorial Coordinator",
        "Editorial Associate",
    ]
    queries = wd.get("search_queries") or default_queries
    seen_paths: dict[str, dict[str, Any]] = {}
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "workday_cxs",
        "portal_url": referer,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }

    list_rate_limited = False
    try:
        for q in queries:
            offset = 0
            page_size = 20
            pages_done = 0
            while pages_done < 2:
                payload = {
                    "appliedFacets": {},
                    "limit": page_size,
                    "offset": offset,
                    "searchText": q,
                }
                data = client.post_json(
                    list_endpoint,
                    payload,
                    extra_headers={"Referer": referer, "Origin": base_url},
                )
                postings = data.get("jobPostings") or []
                total = int(data.get("total") or 0)
                if not postings:
                    break
                for p in postings:
                    ext_path = p.get("externalPath")
                    if ext_path and ext_path not in seen_paths:
                        seen_paths[ext_path] = p
                offset += page_size
                pages_done += 1
                if offset >= total:
                    break
    except BlockedPortalError as exc:
        if not seen_paths:
            status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
            status_info["note"] = str(exc)
            return [], status_info
        status_info["note"] = f"Partial fetch before stop: {exc}"
        if "429" in str(exc):
            list_rate_limited = True
            status_info["status"] = "http_429"
        else:
            status_info["status"] = "partial"

    status_info["raw_listings"] = len(seen_paths)
    if list_rate_limited:
        status_info["matched_after_filter"] = 0
        return [], status_info

    # Rank candidate postings before fetching detail JSONs so rate-limit budget goes to best STM fits
    candidates: list[tuple[float, dict[str, Any]]] = []
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)

    for ext_path, p in seen_paths.items():
        title = (p.get("title") or "").strip()
        loc_text = (p.get("locationsText") or "").strip()
        posted_raw = p.get("postedOn") or ""
        posted_date, age_days = parse_posted_date(posted_raw)

        if is_excluded_role(title, "", cfg):
            continue
        if is_closed_or_expired(title, "", age_days, max_age):
            continue

        loc_low = loc_text.lower()
        is_multi = "location" in loc_low and any(ch.isdigit() for ch in loc_low)
        is_india_hint, _ = classify_location(loc_text, "", cfg)
        func_score, _ = score_functional_stm_relevance(title, "", cfg)

        if mode == "live":
            # Keep India-hinted OR multi-location (which may include India in additionalLocations)
            if not (is_india_hint or is_multi):
                continue
            priority = (100.0 if is_india_hint else 40.0) + func_score
        else:
            # Corpus mode: prioritize high functional STM titles (especially Elsevier JM / Editorial / Peer Review)
            if func_score < 6.0 and not is_india_hint:
                continue
            priority = func_score + (20.0 if is_india_hint else 0.0)

        if target_role(title):
            priority += 200.0
        candidates.append((priority, p))

    candidates.sort(key=lambda x: (-x[0], x[1].get("title", "")))

    jobs: list[dict[str, Any]] = []
    fetched = 0
    consecutive_429 = 0
    skipped_429 = 0
    settings = cfg.get("settings", {})
    detail_ttl = float(settings.get("detail_cache_ttl_hours", 168))
    cooldown = float(settings.get("rate_limit_cooldown_seconds", 120))
    read_paths: set[str] = set()
    for _, p in candidates:
        if fetched >= max_jd_fetches:
            break
        ext_path = p["externalPath"]
        det_url = f"{detail_base}{ext_path}"
        try:
            det = client.get_json(det_url, extra_headers={"Referer": referer}, ttl_hours=detail_ttl)
        except BlockedPortalError as exc:
            logger.warning("[%s] Detail fetch skipped (%s): %s", company["name"], ext_path, exc)
            if "429" not in str(exc):
                # A WAF/CAPTCHA/TLS block is a refusal: stop asking this portal.
                status_info["note"] = str(exc)
                status_info["status"] = "partial"
                break
            skipped_429 += 1
            consecutive_429 += 1
            if consecutive_429 >= 2:
                break
            time.sleep(cooldown)
            continue
        consecutive_429 = 0

        fetched += 1
        read_paths.add(ext_path)
        info = det.get("jobPostingInfo") or {}
        title = (info.get("title") or p.get("title") or "").strip()
        desc_html = info.get("jobDescription") or ""
        desc_text = html_to_text(desc_html)

        primary_loc = (info.get("location") or p.get("locationsText") or "").strip()
        add_locs = info.get("additionalLocations") or []
        all_locs = [primary_loc, *add_locs] if add_locs else [primary_loc]
        combined_loc = "; ".join(loc for loc in all_locs if loc)

        posted_raw = info.get("startDate") or info.get("postedOn") or p.get("postedOn") or ""
        posted_date, age_days = parse_posted_date(posted_raw)
        if is_excluded_role(title, desc_text, cfg):
            continue
        if is_closed_or_expired(title, desc_text, age_days, max_age):
            continue

        apply_url = info.get("externalUrl") or f"{referer}{ext_path}"
        # Prefer India city string when multi-location includes India
        display_loc = combined_loc
        india_locs = [loc for loc in all_locs if classify_location(loc, "", cfg)[0]]
        if india_locs:
            display_loc = " / ".join(dict.fromkeys(india_locs))

        loc_ok, work_mode = classify_location(display_loc, desc_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        job = _base_job_record(
            company,
            title=title,
            location=display_loc,
            work_mode=work_mode if loc_ok else "Global",
            posted_raw=str(posted_raw),
            posted_date=posted_date,
            age_days=age_days,
            apply_url=apply_url,
            department="Macmillan / Springer Nature" if ("macmillan" in desc_text.lower() and company["name"] == "Springer Nature") else "",
            description=desc_text,
        )
        jobs.append(job)

    # A rate-limited description must not hide an opening whose title is a target role
    fetched_urls = {j["apply_url"] for j in jobs}
    for _, p in candidates if mode == "live" and skipped_429 else []:
        title = (p.get("title") or "").strip()
        loc_text = (p.get("locationsText") or "").strip()
        url = f"{referer}{p['externalPath']}"
        if p["externalPath"] in read_paths or url in fetched_urls or not target_role(title):
            continue
        loc_ok, work_mode = classify_location(loc_text, "", cfg)
        if not loc_ok:
            continue
        posted_date, age_days = parse_posted_date(p.get("postedOn") or "")
        job = _base_job_record(
            company, title=title, location=loc_text, work_mode=work_mode,
            posted_raw=str(p.get("postedOn") or ""), posted_date=posted_date,
            age_days=age_days, apply_url=url, department="", description="",
        )
        job["title_only"] = True
        jobs.append(job)

    if skipped_429:
        status_info["status"] = "partial"
        status_info["note"] = (
            f"HTTP 429 rate limit: read {fetched} of {len(candidates)} candidate job descriptions this run"
        )
    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_teamtailor_rss(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse Teamtailor public RSS feed (used by SAGE Publishing)."""
    rss_url = company["rss_url"]
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "teamtailor_rss",
        "portal_url": company["portal_url"],
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        xml_text = client.get_text(rss_url)
    except BlockedPortalError as exc:
        status_info["status"] = "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        status_info["status"] = "error"
        status_info["note"] = f"RSS parse error: {exc}"
        return [], status_info

    tt_ns = "{https://teamtailor.com/locations}"
    items = root.findall(".//item")
    status_info["raw_listings"] = len(items)
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)

    jobs: list[dict[str, Any]] = []
    for item in items:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        raw_desc = item.findtext("description") or ""
        desc_text = html_to_text(raw_desc)
        dept = (item.findtext(f"{tt_ns}department") or item.findtext("department") or "").strip()

        loc_parts: list[str] = []
        for loc_el in item.findall(f"{tt_ns}location"):
            name = loc_el.findtext(f"{tt_ns}name") or ""
            city = loc_el.findtext(f"{tt_ns}city") or ""
            country = loc_el.findtext(f"{tt_ns}country") or ""
            joined = ", ".join(x for x in (name or city, country) if x)
            if joined:
                loc_parts.append(joined)
        remote_status = (item.findtext(f"{tt_ns}remoteStatus") or "").strip()
        location = "; ".join(dict.fromkeys(loc_parts)) if loc_parts else ""
        if remote_status and remote_status.lower() not in ("none", "on_site", ""):
            location = f"{location} ({remote_status})".strip()

        posted_date, age_days = parse_posted_date(pub_date)
        if is_excluded_role(title, desc_text, cfg):
            continue
        if is_closed_or_expired(title, desc_text, age_days, max_age):
            continue

        loc_ok, work_mode = classify_location(location, desc_text, cfg)
        func_score, _ = score_functional_stm_relevance(title, desc_text, cfg)

        if mode == "live" and not loc_ok:
            continue
        if mode == "corpus" and func_score < 10.0 and not loc_ok:
            continue

        jobs.append(
            _base_job_record(
                company,
                title=title,
                location=location or "Unspecified",
                work_mode=work_mode if loc_ok else "Global",
                posted_raw=pub_date,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=link,
                department=dept,
                description=desc_text,
            )
        )

    jobs = jobs[:max_jd_fetches] if mode == "corpus" else jobs
    status_info["details_fetched"] = len(jobs)
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_straive_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape Straive (SPi Global) public job-postings page + candidate JD detail pages."""
    portal_url = company["portal_url"]
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "straive_html",
        "portal_url": portal_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    anchors = soup.select('a[href*="job-description?id="]')
    status_info["raw_listings"] = len(anchors)

    candidates: list[tuple[float, dict[str, str]]] = []
    seen_hrefs: set[str] = set()
    stm_dept_hints = ("editorial", "journal", "publish", "content", "research", "book", "production", "project", "academic", "education", "copy", "proof", "xml")

    for a in anchors:
        href = (a.get("href") or "").strip()
        if not href or href in seen_hrefs:
            continue
        seen_hrefs.add(href)
        title = a.get_text(" ", strip=True)
        row = a.find_parent(["tr", "li", "div", "article"])
        row_text = row.get_text(" | ", strip=True) if row else title
        parts = [p.strip() for p in row_text.split("|") if p.strip()]
        dept = parts[1] if len(parts) >= 2 else ""
        location = parts[2] if len(parts) >= 3 else ""

        if is_excluded_role(title, dept, cfg):
            continue

        loc_ok, work_mode = classify_location(location, row_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        # Preliminary STM filter before fetching individual detail pages (to stay polite!)
        probe_low = normalize_text(f"{title} {dept}")
        func_score, _ = score_functional_stm_relevance(title, dept, cfg)
        dept_hit = any(h in probe_low for h in stm_dept_hints)
        if func_score < 4.0 and not dept_hit:
            continue

        full_url = urljoin(portal_url, href)
        candidates.append(
            (
                func_score + (15.0 if dept_hit else 0.0) + (10.0 if loc_ok else 0.0),
                {
                    "title": title,
                    "dept": dept,
                    "location": location or "India",
                    "work_mode": work_mode,
                    "url": full_url,
                },
            )
        )

    candidates.sort(key=lambda x: (-x[0], x[1]["title"]))
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for _, c in candidates:
        if fetched >= max_jd_fetches:
            break
        desc_text = ""
        posted_raw = ""
        try:
            jd_html = client.get_text(c["url"])
            fetched += 1
            jd_soup = BeautifulSoup(jd_html, "lxml")
            # Extract main content area avoiding header/footer boilerplate
            main = (
                jd_soup.select_one(".job-description, .entry-content, article, main")
                or jd_soup.body
            )
            desc_text = html_to_text(str(main)) if main else ""
            # Trim navigation boilerplate above Job Posted / Role Overview if present
            for marker in ("Job Posted On", "Department", "Job Description"):
                idx = desc_text.find(marker)
                if 0 <= idx < 1200:
                    desc_text = desc_text[idx:]
                    break
            m_date = re.search(
                r"Job Posted On\s*[:\n]\s*([A-Za-z0-9,\-\s/]{4,25})",
                desc_text,
                flags=re.I,
            )
            if m_date:
                posted_raw = m_date.group(1).strip().splitlines()[0]
        except BlockedPortalError as exc:
            logger.warning("[Straive] JD detail failed %s: %s", c["url"], exc)
            desc_text = f"{c['title']} — {c['dept']} ({c['location']})"

        posted_date, age_days = parse_posted_date(posted_raw)
        if is_excluded_role(c["title"], desc_text, cfg):
            continue
        if is_closed_or_expired(c["title"], desc_text, age_days, max_age):
            continue

        loc_ok, work_mode = classify_location(c["location"], desc_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        jobs.append(
            _base_job_record(
                company,
                title=c["title"],
                location=c["location"],
                work_mode=work_mode if loc_ok else c["work_mode"],
                posted_raw=posted_raw,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=c["url"],
                department=c["dept"],
                description=desc_text[:12000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_tnq_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape TNQ Technologies public open-positions & job-openings pages."""
    urls = [company["portal_url"], *(company.get("extra_urls") or [])]
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "tnq_html",
        "portal_url": company["portal_url"],
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    discovered: dict[str, str] = {}
    errors: list[str] = []

    for u in urls:
        try:
            html = client.get_text(u)
        except BlockedPortalError as exc:
            errors.append(str(exc))
            continue
        soup = BeautifulSoup(html, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            full = urljoin(u, href)
            if not re.search(r"tnqtech\.com/(?:careers|jobs)/[^/?#]+/?$", full):
                continue
            slug = full.rstrip("/").split("/")[-1].lower()
            if slug in (
                "open-positions", "contentrole", "technology-roles", "freelancerole",
                "support-roles", "freelance-careers", "careersintechnology", "careers",
                "job-openings",
            ):
                continue
            label = a.get_text(" ", strip=True)
            if label.upper() in ("APPLY NOW", "VIEW", "READ MORE", "LEARN MORE", ""):
                # Infer readable title from slug or parent card heading
                card = a.find_parent(["article", "div", "li", "section"])
                heading = card.find(["h1", "h2", "h3", "h4"]) if card else None
                label = heading.get_text(" ", strip=True) if heading else slug.replace("-", " ").title()
            if full not in discovered:
                discovered[full] = label

    if not discovered and errors:
        status_info["status"] = "blocked"
        status_info["note"] = "; ".join(errors)
        return [], status_info

    status_info["raw_listings"] = len(discovered)
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for full_url, approx_title in list(discovered.items())[:max_jd_fetches]:
        if is_excluded_role(approx_title, "", cfg):
            continue
        try:
            jd_html = client.get_text(full_url)
            fetched += 1
        except BlockedPortalError as exc:
            logger.warning("[TNQ] Failed detail %s: %s", full_url, exc)
            continue

        soup = BeautifulSoup(jd_html, "lxml")
        h1 = soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else approx_title
        main = soup.find("main") or soup.find("article") or soup.body
        desc_text = html_to_text(str(main)) if main else ""

        if is_excluded_role(title, desc_text, cfg):
            continue
        if is_closed_or_expired(title, desc_text, None, None):
            continue

        # TNQ Technologies is headquartered in Chennai, Coimbatore, Madurai (India)
        location = "Chennai, India"
        low = desc_text.lower()
        found_cities = [c for c in ("Chennai", "Coimbatore", "Madurai", "Bengaluru", "Pune", "Remote") if c.lower() in low]
        if found_cities:
            location = ", ".join(found_cities[:3]) + (", India" if "remote" not in found_cities[:1] else "")
        _, work_mode = classify_location(location, desc_text, cfg)

        jobs.append(
            _base_job_record(
                company,
                title=title,
                location=location,
                work_mode=work_mode,
                posted_raw="",
                posted_date=None,
                age_days=None,
                apply_url=full_url,
                department="Content / Editorial",
                description=desc_text[:10000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_generic_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Probe public career page cleanly; extracts visible job links or logs block/no-feed."""
    portal_url = company["portal_url"]
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "generic_html",
        "portal_url": portal_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": company.get("notes", ""),
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "blocked"
        note = company.get("notes", "")
        status_info["note"] = f"{exc}" + (f" ({note})" if note else "")
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    # Look for any obvious public job detail links
    job_links: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        text = a.get_text(" ", strip=True)
        if re.search(r"(?:job-detail|job-description|/jobs/\d+|/careers/[^/]+-\d+|opening|vacancy)", href, re.I):
            full = urljoin(portal_url, href)
            if text and len(text) > 4:
                job_links[full] = text

    if not job_links:
        status_info["status"] = "no_public_feed"
        if not status_info["note"]:
            status_info["note"] = "Page reachable but no structured/static public job listings found."
        return [], status_info

    status_info["raw_listings"] = len(job_links)
    jobs: list[dict[str, Any]] = []
    for url, title in list(job_links.items())[:max_jd_fetches]:
        if is_excluded_role(title, "", cfg):
            continue
        try:
            jd_html = client.get_text(url)
            desc = html_to_text(jd_html)[:8000]
            loc_ok, work_mode = classify_location("India", desc, cfg)
            if mode == "live" and not loc_ok:
                continue
            jobs.append(
                _base_job_record(
                    company,
                    title=title,
                    location="India",
                    work_mode=work_mode,
                    apply_url=url,
                    description=desc,
                )
            )
        except BlockedPortalError:
            continue

    status_info["details_fetched"] = len(jobs)
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_smartrecruiters(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch public SmartRecruiters JSON API postings (e.g. Taylor & Francis / Informa)."""
    sr = company.get("smartrecruiters", {})
    org = sr["company_id"]
    brand_filter = [b.lower() for b in (sr.get("brand_keywords") or [])]
    country = sr.get("country", "in")
    list_url = f"https://api.smartrecruiters.com/v1/companies/{org}/postings?limit=100"
    if mode == "live" and country:
        list_url += f"&country={country}"
    careers_url = company.get("careers_url") or company.get("portal_url", f"https://careers.smartrecruiters.com/{org}")

    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "smartrecruiters",
        "portal_url": company.get("portal_url", careers_url),
        "careers_url": careers_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        data = client.get_json(list_url, extra_headers={"Referer": careers_url})
    except BlockedPortalError as exc:
        status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    postings = data.get("content") or []
    status_info["raw_listings"] = len(postings)
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)
    detail_ttl = float(cfg.get("settings", {}).get("detail_cache_ttl_hours", 168))
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for p in postings:
        if fetched >= max_jd_fetches:
            break
        title = (p.get("name") or "").strip()
        pid = p.get("id")
        if not pid or is_excluded_role(title, "", cfg):
            continue
        loc_obj = p.get("location") or {}
        loc_parts = [loc_obj.get("city") or "", loc_obj.get("region") or "", "India" if (loc_obj.get("country") or "").lower() == "in" else (loc_obj.get("country") or "")]
        loc_text = ", ".join(x for x in loc_parts if x)
        if loc_obj.get("remote"):
            loc_text = f"{loc_text} (Remote)".strip()
        posted_raw = p.get("releasedDate") or ""
        posted_date, age_days = parse_posted_date(posted_raw)
        if is_closed_or_expired(title, "", age_days, max_age):
            continue
        loc_ok, work_mode = classify_location(loc_text, "", cfg)
        if mode == "live" and not loc_ok:
            continue

        det_url = f"https://api.smartrecruiters.com/v1/companies/{org}/postings/{pid}"
        try:
            det = client.get_json(det_url, extra_headers={"Referer": careers_url}, ttl_hours=detail_ttl)
            fetched += 1
        except BlockedPortalError as exc:
            logger.warning("[%s] Detail fetch skipped (%s): %s", company["name"], pid, exc)
            continue

        sections = (det.get("jobAd") or {}).get("sections") or {}
        desc_html = "\n".join(
            (sections.get(k) or {}).get("text", "")
            for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
        )
        desc_text = html_to_text(desc_html)
        if brand_filter and not any(b in desc_text.lower() or b in title.lower() for b in brand_filter):
            continue
        if is_excluded_role(title, desc_text, cfg):
            continue
        if is_closed_or_expired(title, desc_text, age_days, max_age):
            continue

        apply_url = det.get("applyUrl") or f"https://jobs.smartrecruiters.com/{org}/{pid}"
        dept = ((det.get("department") or {}).get("label") or (p.get("department") or {}).get("label") or "").strip()
        jobs.append(
            _base_job_record(
                company,
                title=title,
                location=loc_text or "India",
                work_mode=work_mode,
                posted_raw=posted_raw,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=apply_url,
                department=dept,
                description=desc_text[:12000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_successfactors_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 25,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape SAP SuccessFactors career search HTML (e.g. Oxford University Press)."""
    portal_url = company["portal_url"]
    careers_url = company.get("careers_url") or portal_url
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "successfactors_html",
        "portal_url": portal_url,
        "careers_url": careers_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    seen: dict[str, dict[str, str]] = {}
    for a in soup.select("a.jobTitle-link"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full_url = urljoin(portal_url, href)
        if full_url in seen:
            continue
        title = a.get_text(" ", strip=True)
        tr = a.find_parent("tr")
        loc = tr.select_one(".jobLocation").get_text(" ", strip=True) if tr and tr.select_one(".jobLocation") else "India"
        posted_raw = tr.select_one(".jobDate").get_text(" ", strip=True) if tr and tr.select_one(".jobDate") else ""
        seen[full_url] = {"title": title, "location": loc, "posted_raw": posted_raw, "url": full_url}

    status_info["raw_listings"] = len(seen)
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for item in list(seen.values()):
        if fetched >= max_jd_fetches:
            break
        if is_excluded_role(item["title"], "", cfg):
            continue
        loc_ok, work_mode = classify_location(item["location"], "", cfg)
        if mode == "live" and not loc_ok:
            continue
        try:
            jd_html = client.get_text(item["url"])
            fetched += 1
        except BlockedPortalError as exc:
            logger.warning("[%s] Detail fetch skipped %s: %s", company["name"], item["url"], exc)
            continue

        jd_soup = BeautifulSoup(jd_html, "lxml")
        desc_el = jd_soup.select_one(".jobdescription, span[itemprop='description'], main") or jd_soup.body
        desc_text = html_to_text(str(desc_el)) if desc_el else ""
        date_meta = jd_soup.select_one("meta[itemprop='datePosted']")
        posted_raw = item["posted_raw"] or (date_meta.get("content", "") if date_meta else "")
        posted_date, age_days = parse_posted_date(posted_raw)
        if is_excluded_role(item["title"], desc_text, cfg):
            continue
        if is_closed_or_expired(item["title"], desc_text, age_days, max_age):
            continue
        loc_ok, work_mode = classify_location(item["location"], desc_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        jobs.append(
            _base_job_record(
                company,
                title=item["title"],
                location=item["location"],
                work_mode=work_mode,
                posted_raw=posted_raw,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=item["url"],
                description=desc_text[:12000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_thieme_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 25,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape Thieme Group public job-offers HTML portal."""
    portal_url = company["portal_url"]
    careers_url = company.get("careers_url") or portal_url
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "thieme_html",
        "portal_url": portal_url,
        "careers_url": careers_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    discovered: dict[str, dict[str, str]] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not re.search(r"-j\d+\.html$", href, re.I):
            continue
        full_url = urljoin(portal_url, href)
        if full_url in discovered:
            continue
        title = a.get_text(" ", strip=True)
        card = a.find_parent(["li", "tr", "div", "article"])
        outer_card = card.find_parent(["li", "tr", "div", "article"]) if card else None
        card_node = outer_card if outer_card is not None and len(outer_card.get_text(" ", strip=True)) < 500 else card
        card_text = card_node.get_text(" | ", strip=True) if card_node else title
        discovered[full_url] = {"title": title, "card_text": card_text, "url": full_url}

    status_info["raw_listings"] = len(discovered)
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for item in list(discovered.values()):
        if fetched >= max_jd_fetches:
            break
        if is_excluded_role(item["title"], "", cfg):
            continue
        loc_ok, _ = classify_location(item["card_text"], "", cfg)
        if mode == "live" and not loc_ok:
            continue
        try:
            jd_html = client.get_text(item["url"])
            fetched += 1
        except BlockedPortalError as exc:
            logger.warning("[%s] Detail fetch skipped %s: %s", company["name"], item["url"], exc)
            continue

        jd_soup = BeautifulSoup(jd_html, "lxml")
        h1 = jd_soup.find("h1")
        title = h1.get_text(" ", strip=True) if h1 else item["title"]
        main = jd_soup.select_one("main, article, .job-description, #job-description") or jd_soup.body
        desc_text = html_to_text(str(main)) if main else ""
        # Extract location cleanly from header/body
        loc_match = re.search(r"\b(Noida|Chennai|Bengaluru|Bangalore|Gurugram|Gurgaon|New Delhi|Delhi|Pune|Hyderabad|Mumbai)(?:\s*\(India\)|,\s*India)?\b", desc_text[:1000], re.I)
        location = f"{loc_match.group(1)}, India" if loc_match else ("India" if "india" in desc_text[:1000].lower() else item["card_text"])
        date_match = re.search(r"(?:Published|Veröffentlicht)\s*:\s*(\d{4}-\d{2}-\d{2})", desc_text, re.I)
        posted_raw = date_match.group(1) if date_match else ""
        posted_date, age_days = parse_posted_date(posted_raw)
        if is_excluded_role(title, desc_text, cfg):
            continue
        if is_closed_or_expired(title, desc_text, age_days, max_age):
            continue
        loc_ok, work_mode = classify_location(location, desc_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        jobs.append(
            _base_job_record(
                company,
                title=title,
                location=location,
                work_mode=work_mode,
                posted_raw=posted_raw,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=item["url"],
                description=desc_text[:12000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_zoho_recruit_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape public Zoho Recruit career portals (e.g. Exeter Premedia Services)."""
    portal_url = company["portal_url"]
    careers_url = company.get("careers_url") or portal_url
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "zoho_recruit_html",
        "portal_url": portal_url,
        "careers_url": careers_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    discovered: dict[str, dict[str, str]] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if "/jobs/Careers/" not in href:
            continue
        full_url = urljoin(portal_url, href)
        if full_url in discovered:
            continue
        title = a.get_text(" ", strip=True)
        card = a.find_parent(["li", "tr", "div", "article"])
        card_text = card.get_text(" ", strip=True) if card else title
        if "position filled" in card_text.lower():
            continue
        discovered[full_url] = {"title": title, "card_text": card_text, "url": full_url}

    status_info["raw_listings"] = len(discovered)
    max_age = cfg.get("settings", {}).get("max_posting_age_days", 120)
    jobs: list[dict[str, Any]] = []
    fetched = 0

    for item in list(discovered.values()):
        if fetched >= max_jd_fetches:
            break
        if is_excluded_role(item["title"], "", cfg):
            continue
        try:
            jd_html = client.get_text(item["url"])
            fetched += 1
        except BlockedPortalError as exc:
            logger.warning("[%s] Detail fetch skipped %s: %s", company["name"], item["url"], exc)
            continue

        jd_soup = BeautifulSoup(jd_html, "lxml")
        desc_text = html_to_text(str(jd_soup.body or jd_soup))
        # Zoho Recruit embeds Date Opened MM/DD/YYYY
        posted_raw = ""
        m_dt = re.search(r"Date Opened\s*[:\n]?\s*(\d{2}/\d{2}/\d{4})", desc_text, re.I)
        if m_dt:
            mm, dd, yyyy = m_dt.group(1).split("/")
            posted_raw = f"{yyyy}-{mm}-{dd}"
        posted_date, age_days = parse_posted_date(posted_raw)
        if is_excluded_role(item["title"], desc_text, cfg):
            continue
        if is_closed_or_expired(item["title"], desc_text, age_days, max_age):
            continue

        location = "Chennai, India"
        if "puducherry" in desc_text[:1500].lower() or "pondicherry" in desc_text[:1500].lower():
            location = "Puducherry, India"
        loc_ok, work_mode = classify_location(location, desc_text, cfg)
        if mode == "live" and not loc_ok:
            continue

        jobs.append(
            _base_job_record(
                company,
                title=item["title"],
                location=location,
                work_mode=work_mode,
                posted_raw=posted_raw,
                posted_date=posted_date,
                age_days=age_days,
                apply_url=item["url"],
                department="Publishing Services",
                description=desc_text[:12000],
            )
        )

    status_info["details_fetched"] = fetched
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


def scrape_aptara_html(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 20,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scrape Aptara public careers HTML (#applynow cards)."""
    portal_url = company["portal_url"]
    careers_url = company.get("careers_url") or portal_url
    status_info: dict[str, Any] = {
        "company": company["name"],
        "side": company["side"],
        "adapter": "aptara_html",
        "portal_url": portal_url,
        "careers_url": careers_url,
        "status": "ok",
        "raw_listings": 0,
        "details_fetched": 0,
        "note": "",
    }
    try:
        html = client.get_text(portal_url)
    except BlockedPortalError as exc:
        status_info["status"] = "http_429" if "429" in str(exc) else "blocked"
        status_info["note"] = str(exc)
        return [], status_info

    soup = BeautifulSoup(html, "lxml")
    anchors = soup.find_all("a", href="#applynow")
    status_info["raw_listings"] = len(anchors)
    jobs: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for a in anchors:
        card = a.find_parent(["div", "li", "article", "tr"])
        outer = card.find_parent(["div", "li", "article", "tr"]) if card else None
        node = outer if outer is not None and len(outer.get_text(" ", strip=True)) < 350 else card
        if not node:
            continue
        parts = [p.strip() for p in node.get_text(" | ", strip=True).split("|") if p.strip() and p.strip().lower() != "apply now"]
        if not parts:
            continue
        title = parts[0]
        location = parts[1] if len(parts) >= 2 else "India"
        key = (normalize_text(title), normalize_text(location))
        if key in seen:
            continue
        seen.add(key)
        if is_excluded_role(title, title, cfg):
            continue
        loc_ok, work_mode = classify_location(location, "", cfg)
        if mode == "live" and not loc_ok:
            continue
        jobs.append(
            _base_job_record(
                company,
                title=title,
                location=location,
                work_mode=work_mode,
                apply_url=careers_url,
                description=f"{title} — {location} (Aptara public careers page)",
            )
        )
    status_info["details_fetched"] = len(jobs)
    status_info["matched_after_filter"] = len(jobs)
    return jobs, status_info


ADAPTER_MAP = {
    "workday_cxs": scrape_workday_cxs,
    "smartrecruiters": scrape_smartrecruiters,
    "teamtailor_rss": scrape_teamtailor_rss,
    "successfactors_html": scrape_successfactors_html,
    "thieme_html": scrape_thieme_html,
    "zoho_recruit_html": scrape_zoho_recruit_html,
    "straive_html": scrape_straive_html,
    "tnq_html": scrape_tnq_html,
    "aptara_html": scrape_aptara_html,
    "generic_html": scrape_generic_html,
}


def scrape_company(
    company: dict[str, Any],
    client: CachedRateLimitedClient,
    cfg: dict[str, Any],
    *,
    mode: str = "live",
    max_jd_fetches: int = 35,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    adapter_name = company.get("adapter", "generic_html")
    fn = ADAPTER_MAP.get(adapter_name, scrape_generic_html)
    careers_url = company.get("careers_url") or company.get("portal_url", "")
    try:
        rows, status = fn(company, client, cfg, mode=mode, max_jd_fetches=max_jd_fetches)
        status.setdefault("careers_url", careers_url)
        status.setdefault("tier", int(company.get("tier", 2)))
        return rows, status
    except Exception as exc:  # Defensive isolation so one company never breaks the pipeline
        logger.exception("Unexpected error scraping %s", company.get("name"))
        return [], {
            "company": company.get("name", "unknown"),
            "side": company.get("side", "Vendor"),
            "tier": int(company.get("tier", 2)),
            "adapter": adapter_name,
            "portal_url": company.get("portal_url", ""),
            "careers_url": careers_url,
            "status": "error",
            "raw_listings": 0,
            "details_fetched": 0,
            "note": str(exc),
        }
