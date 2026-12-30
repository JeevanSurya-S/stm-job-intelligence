"""Rate-limited, disk-cached HTTP client for public career portals only.

Hard constraints enforced:
- No cookies, no session tokens, no authentication headers, no logins.
- Minimum 2.0 second delay between live HTTP requests to the same host.
- Local SHA-256 disk cache so repeated runs stay gentle and deterministic.
- Never bypasses CAPTCHAs, Cloudflare challenges, or WAF blocks; logs cleanly.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class BlockedPortalError(RuntimeError):
    """Raised when a public career portal returns a WAF/captcha/rate-limit block."""


def looks_like_bot_challenge(status_code: int, text: str) -> str | None:
    """Detect bot challenges or blocks without attempting to bypass them."""
    if status_code in (401, 403):
        return f"HTTP {status_code} access denied / WAF protection"
    if status_code == 429:
        return "HTTP 429 rate limited"
    lowered = (text or "")[:2000].lower()
    if "/.well-known/sgcaptcha" in lowered or "sgcaptcha" in lowered:
        return "SiteGround anti-bot CAPTCHA gate"
    if "cf-challenge" in lowered or "just a moment..." in lowered or "turnstile" in lowered:
        return "Cloudflare verification challenge"
    if "recaptcha" in lowered and len(lowered) < 1500:
        return "reCAPTCHA challenge page"
    return None


class CachedRateLimitedClient:
    """HTTP client enforcing >= min_delay_seconds per host and JSON/text disk caching."""

    def __init__(
        self,
        cache_dir: str | Path = "data/cache",
        min_delay_seconds: float = 2.0,
        cache_ttl_hours: float = 12.0,
        timeout: int = 20,
        use_cache: bool = True,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_delay_seconds = max(2.0, float(min_delay_seconds))
        self.cache_ttl_seconds = max(0.0, float(cache_ttl_hours) * 3600.0)
        self.timeout = timeout
        self.use_cache = use_cache
        self._last_request_at: dict[str, float] = {}
        # Deliberately use requests.get/post directly with no cookie jar persistence.
        self._base_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
        }
        self.live_requests = 0
        self.cache_hits = 0

    def _cache_key(self, method: str, url: str, json_body: dict[str, Any] | None = None) -> Path:
        payload = {
            "method": method.upper(),
            "url": url,
            "json": json_body or None,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()
        host = urlparse(url).netloc.replace(":", "_") or "unknown"
        return self.cache_dir / f"{host}_{digest[:20]}.json"

    def _read_cache(self, path: Path, ttl_seconds: float | None = None) -> dict[str, Any] | None:
        ttl = self.cache_ttl_seconds if ttl_seconds is None else ttl_seconds
        if not self.use_cache or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - float(data.get("fetched_at", 0))
            if ttl <= 0 or age <= ttl:
                self.cache_hits += 1
                return data
        except (OSError, ValueError, TypeError):
            return None
        return None

    def _write_cache(
        self,
        path: Path,
        url: str,
        status_code: int,
        text: str,
        content_type: str,
    ) -> None:
        try:
            payload = {
                "url": url,
                "status_code": status_code,
                "content_type": content_type,
                "fetched_at": time.time(),
                "text": text,
            }
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            logger.debug("Cache write failed for %s: %s", path, exc)

    def _rate_bucket(self, url: str) -> tuple[str, float]:
        host = urlparse(url).netloc.lower()
        if host == "wiley.wd1.myworkdayjobs.com":
            return "myworkdayjobs.com", max(self.min_delay_seconds, 25.0)
        if host.endswith("myworkdayjobs.com"):
            return "myworkdayjobs.com", max(self.min_delay_seconds, 8.0)
        return host, self.min_delay_seconds

    def _retry_schedule(self, url: str) -> list[float]:
        host = urlparse(url).netloc.lower()
        if host == "wiley.wd1.myworkdayjobs.com":
            return [30.0, 60.0, 90.0]
        if host.endswith("myworkdayjobs.com"):
            return [30.0, 60.0]
        return [12.0]

    def _respect_rate_limit(self, url: str) -> None:
        bucket, delay = self._rate_bucket(url)
        now = time.monotonic()
        last = self._last_request_at.get(bucket)
        if last is not None:
            elapsed = now - last
            if elapsed < delay:
                time.sleep(delay - elapsed)
        self._last_request_at[bucket] = time.monotonic()

    def request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        allow_status: tuple[int, ...] = (200,),
        cache: bool = True,
        ttl_hours: float | None = None,
    ) -> tuple[int, str, str]:
        cache_path = self._cache_key(method, url, json_body)
        if cache:
            cached = self._read_cache(cache_path, None if ttl_hours is None else ttl_hours * 3600.0)
            if cached is not None:
                status = int(cached["status_code"])
                text = str(cached["text"])
                # Ignore previously cached transient 429s
                if status != 429:
                    block = looks_like_bot_challenge(status, text)
                    if block:
                        raise BlockedPortalError(f"{block} at {url}")
                    return status, text, str(cached.get("content_type", ""))

        headers = {**self._base_headers, **(extra_headers or {})}
        backoffs = self._retry_schedule(url)
        max_attempts = 1 + len(backoffs)
        resp = None
        for attempt in range(max_attempts):
            self._respect_rate_limit(url)
            try:
                resp = requests.request(
                    method=method.upper(),
                    url=url,
                    json=json_body,
                    headers=headers,
                    timeout=self.timeout,
                    allow_redirects=True,
                    cookies={},  # Explicitly send zero cookies.
                )
            except requests.RequestException as exc:
                raise BlockedPortalError(f"Network/TLS error fetching {url}: {exc}") from exc

            self.live_requests += 1
            if resp.status_code == 429 and attempt < len(backoffs):
                default_wait = backoffs[attempt]
                retry_hdr = resp.headers.get("Retry-After", "")
                try:
                    wait_s = min(180.0, max(default_wait, float(retry_hdr)))
                except ValueError:
                    wait_s = default_wait
                logger.info(
                    "HTTP 429 from %s (attempt %d/%d) — backing off %.0fs",
                    urlparse(url).netloc,
                    attempt + 1,
                    max_attempts,
                    wait_s,
                )
                time.sleep(wait_s)
                continue
            break

        assert resp is not None
        status = resp.status_code
        text = resp.text
        content_type = resp.headers.get("Content-Type", "")

        block = looks_like_bot_challenge(status, text)
        if block:
            # Never persist transient 429 rate-limits in disk cache
            if cache and status != 429:
                self._write_cache(cache_path, resp.url, status, text[:2500], content_type)
            raise BlockedPortalError(f"{block} at {url}")

        if status not in allow_status:
            raise BlockedPortalError(f"Unexpected HTTP {status} at {url}")

        if cache:
            self._write_cache(cache_path, resp.url, status, text, content_type)
        return status, text, content_type

    def get_text(
        self,
        url: str,
        *,
        extra_headers: dict[str, str] | None = None,
        cache: bool = True,
    ) -> str:
        _, text, _ = self.request("GET", url, extra_headers=extra_headers, cache=cache)
        return text

    def post_json(
        self,
        url: str,
        payload: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
        cache: bool = True,
    ) -> dict[str, Any]:
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            **(extra_headers or {}),
        }
        _, text, _ = self.request("POST", url, json_body=payload, extra_headers=headers, cache=cache)
        try:
            return json.loads(text)
        except ValueError as exc:
            raise BlockedPortalError(f"Invalid JSON response from {url}: {exc}") from exc

    def get_json(
        self,
        url: str,
        *,
        extra_headers: dict[str, str] | None = None,
        cache: bool = True,
        ttl_hours: float | None = None,
    ) -> dict[str, Any]:
        headers = {"Accept": "application/json", **(extra_headers or {})}
        _, text, _ = self.request("GET", url, extra_headers=headers, cache=cache, ttl_hours=ttl_hours)
        try:
            return json.loads(text)
        except ValueError as exc:
            raise BlockedPortalError(f"Invalid JSON response from {url}: {exc}") from exc
