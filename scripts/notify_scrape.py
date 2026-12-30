#!/usr/bin/env python3
"""End-of-scrape notifier for STM Jobs Radar.

Diffs the newly generated docs/data/active_jobs.json against a pre-run snapshot
(or HEAD~1 when run in git without --previous) and sends optional notifications:
  - Channel 1: ntfy.sh push (when NTFY_TOPIC is set)
  - Channel 2: Native iOS/Desktop PWA Web Push via pywebpush (when
               VAPID_PRIVATE_KEY, VAPID_SUBJECT, and PWA_PUSH_SUBSCRIPTION are set)

Gracefully logs "Notifications skipped: no secrets configured" and exits 0 if no
notification secrets are present. Zero PII logged or committed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("notify_scrape")

PWA_URL = "https://jeevansurya-s.github.io/stm-job-intelligence/"


def job_key(job: dict[str, Any]) -> str:
    url = str(job.get("apply_url") or "").strip()
    if url:
        return url
    return "|".join([
        str(job.get("company") or "").strip().lower(),
        str(job.get("title") or "").strip().lower(),
        str(job.get("location") or "").strip().lower(),
    ])


def load_json_file(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", path, exc)
        return None


def load_previous_from_git(rel_path: str = "docs/data/active_jobs.json") -> dict[str, Any] | None:
    try:
        out = subprocess.check_output(
            ["git", "show", f"HEAD~1:{rel_path}"],
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return json.loads(out)
    except (subprocess.SubprocessError, ValueError, FileNotFoundError):
        return None


def compute_diff_summary(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    curr_jobs = list(current.get("jobs") or [])
    prev_jobs = list((previous or {}).get("jobs") or [])
    prev_keys = {job_key(j) for j in prev_jobs}
    new_jobs = [j for j in curr_jobs if job_key(j) not in prev_keys] if previous is not None else curr_jobs
    new_jobs.sort(key=lambda j: -int(j.get("match_score") or 0))

    jm_pm_count = sum(1 for j in curr_jobs if (j.get("track") or "jm_pm") == "jm_pm")
    pr_count = sum(1 for j in curr_jobs if j.get("track") == "peer_review")
    top_new = new_jobs[0] if new_jobs else None

    if new_jobs:
        title = f"STM Radar: {len(new_jobs)} new role{'s' if len(new_jobs) != 1 else ''} ({len(curr_jobs)} active)"
        body = (
            f"Top new: [{top_new.get('match_score', 0)}%] {top_new.get('title', '')} — {top_new.get('company', '')}\n"
            f"Active: {len(curr_jobs)} | JM & PM: {jm_pm_count} | Peer Review: {pr_count}"
        )
        priority = "high"
    else:
        title = f"STM Radar: 0 new roles ({len(curr_jobs)} active)"
        body = f"No newly added roles this run. Active: {len(curr_jobs)} | JM & PM: {jm_pm_count} | Peer Review: {pr_count}"
        priority = "default"

    return {
        "total_active": len(curr_jobs),
        "jm_pm_count": jm_pm_count,
        "peer_review_count": pr_count,
        "new_count": len(new_jobs),
        "new_jobs": new_jobs,
        "top_new": top_new,
        "title": title,
        "body": body,
        "priority": priority,
        "url": PWA_URL,
    }


def send_ntfy(summary: dict[str, Any], topic: str) -> bool:
    endpoint = f"https://ntfy.sh/{topic.strip()}"
    headers = {
        "Title": summary["title"],
        "Click": summary["url"],
        "Priority": summary["priority"],
        "Tags": "briefcase" if summary["new_count"] > 0 else "white_check_mark",
    }
    try:
        resp = requests.post(
            endpoint,
            data=summary["body"].encode("utf-8"),
            headers=headers,
            timeout=15,
            cookies={},
        )
        resp.raise_for_status()
        logger.info("Sent ntfy.sh notification (HTTP %d, new=%d)", resp.status_code, summary["new_count"])
        return True
    except requests.RequestException as exc:
        logger.warning("ntfy.sh notification failed: %s", exc)
        return False


def send_webpush(
    summary: dict[str, Any],
    vapid_private_key: str,
    vapid_subject: str,
    subscription_json: str,
) -> bool:
    try:
        from pywebpush import WebPushException, webpush
    except ImportError as exc:
        logger.warning("pywebpush unavailable: %s", exc)
        return False

    try:
        subscription_info = json.loads(subscription_json)
    except ValueError as exc:
        logger.warning("Invalid PWA_PUSH_SUBSCRIPTION JSON: %s", exc)
        return False

    payload = json.dumps({
        "title": summary["title"],
        "body": summary["body"],
        "url": summary["url"],
        "tag": "stm-jobs-radar-scrape",
        "new_count": summary["new_count"],
    })
    try:
        webpush(
            subscription_info=subscription_info,
            data=payload,
            vapid_private_key=vapid_private_key,
            vapid_claims={"sub": vapid_subject},
            ttl=86400,
        )
        logger.info("Sent Web Push notification (new=%d)", summary["new_count"])
        return True
    except WebPushException as exc:
        logger.warning("Web Push failed: %s", exc)
        return False
    except Exception as exc:
        logger.warning("Web Push error: %s", exc)
        return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Send end-of-scrape notifications via ntfy.sh and/or Web Push.")
    parser.add_argument("--current", default="docs/data/active_jobs.json")
    parser.add_argument("--previous", default="", help="Optional path to pre-run snapshot JSON.")
    parser.add_argument("--dry-run", action="store_true", help="Compute diff and log summary without sending.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    current_path = Path(args.current)
    current = load_json_file(current_path)
    if current is None:
        logger.error("Current feed not found or invalid: %s", current_path)
        return 1

    previous = load_json_file(Path(args.previous)) if args.previous else load_previous_from_git()
    summary = compute_diff_summary(current, previous)
    logger.info(
        "Diff summary -> active=%d | jm_pm=%d | peer_review=%d | new=%d | priority=%s",
        summary["total_active"],
        summary["jm_pm_count"],
        summary["peer_review_count"],
        summary["new_count"],
        summary["priority"],
    )

    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    vapid_private = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    vapid_subject = os.environ.get("VAPID_SUBJECT", "").strip()
    push_sub = os.environ.get("PWA_PUSH_SUBSCRIPTION", "").strip()

    has_ntfy = bool(ntfy_topic)
    has_webpush = bool(vapid_private and vapid_subject and push_sub)

    if not has_ntfy and not has_webpush:
        print("Notifications skipped: no secrets configured")
        return 0

    if args.dry_run:
        logger.info("Dry run: %s | %s", summary["title"], summary["body"].replace("\n", " / "))
        return 0

    if has_ntfy:
        send_ntfy(summary, ntfy_topic)
    if has_webpush:
        send_webpush(summary, vapid_private, vapid_subject, push_sub)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
