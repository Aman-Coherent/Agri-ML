"""
Finds and reads a trustworthy text about a company. Nothing is ever made up
here: when no source can be read, the result says so and the company is
marked "Needs source".

Order of attempts:
  1. The website from the CSV - plain fetch of the homepage + up to 4
     product/service pages, also trying the www / http:// variants of the
     address; Jina Reader for pages that need a real browser.
  2. The domain of the company's business e-mail, when the CSV has one. Only
     used when the company's name is really on that site.
  3. Web search (Groq browser_search). If it reports an official website,
     that site is read directly and used instead of the AI's report.

Every page is checked by core/site_checks.py first (parked domains, web-host
pages, gambling spam), and every address is checked before it is opened:
only public internet addresses are allowed (see _block_private).

Groq browser_search costs ~13K tokens per call against an 8K-TPM / 200K-TPD
free bucket, so GroqSearchPool rotates across every (key, model) slot and
rests each slot after use. When every slot is resting the result is flagged
`search_busy`, and the job looks at that company again later.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import time
from html import unescape as html_unescape
from urllib.parse import urljoin, urlparse

import httpx
import trafilatura
from lxml import html as lxml_html
from redis.asyncio import Redis

from backend.core.circuit_breaker import ContentUnavailable, jina_breaker
from backend.core.models import SourcePage, UrlReadResult, UrlReadSource
from backend.core.site_checks import domain_has_name, junk_page, name_on_site
from backend.core.usage_tracker import record_usage

logger = logging.getLogger("url_reader")

# Goes into every analysis prompt. 9,000 characters is ~2,300 tokens: enough
# for a homepage and its product pages, and the whole prompt still fits
# Groq's 8K-tokens-per-minute free limit.
MAX_SOURCE_CHARS = 9000
# The homepage may not use up the room the product pages need.
MAX_HOME_CHARS = 3500
CACHE_TTL_SECONDS = 7 * 24 * 3600
MIN_CONTENT_LENGTH = 200
CIRCUIT_STATUS_KEY = "circuit_status:jina_reader"

# ─────────────────────────── Direct fetch ───────────────────────────

DIRECT_TIMEOUT = httpx.Timeout(15.0, connect=8.0)
MAX_PAGE_BYTES = 3_000_000
MAX_SUBPAGES = 4
MAX_LINK_LABELS = 60
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)
_HEADERS = {"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5", "Accept-Language": "en"}
_SUBPAGE_PATH_RE = re.compile(
    r"product|service|solution|offering|portfolio|range|catalog|brand|crop|seed|fertili|machine|equipment|what-we-do",
    re.I,
)
_SUBPAGE_TEXT_RE = re.compile(r"product|service|solution|offering|portfolio|our range|catalog|brands|what we do", re.I)
_SKIP_PATH_RE = re.compile(
    r"blog|news|post|article|career|job|press|media|event|investor|contact|privacy|terms|cookie|login|"
    r"signin|register|cart|checkout|account|\.(pdf|jpe?g|png|gif|zip|docx?|xlsx?)$",
    re.I,
)



async def _block_private(request: httpx.Request) -> None:
    """Runs before every request, including each redirect: a CSV row (or a
    site's redirect) must never make this app open an address on this PC or
    the local network."""
    host = request.url.host
    if request.url.scheme not in ("http", "https") or not host:
        raise ContentUnavailable("address_not_allowed")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise ContentUnavailable("connect_error") from None
    for info in infos:
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise ContentUnavailable("address_not_allowed")


# One pooled client per worker process (created lazily inside the running
# event loop). A second client with certificate verification off is used only
# as a retry for sites whose TLS setup is broken (expired/self-signed certs
# are common on small business sites): we only ever READ public marketing
# pages here and feed the text to an LLM, so a forged page could at worst
# mislabel one company - an acceptable trade for not losing those sites.
_clients: dict[bool, httpx.AsyncClient] = {}


def _client(verify: bool = True) -> httpx.AsyncClient:
    client = _clients.get(verify)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=DIRECT_TIMEOUT,
            follow_redirects=True,
            headers=_HEADERS,
            verify=verify,
            limits=httpx.Limits(max_connections=300, max_keepalive_connections=50),
            event_hooks={"request": [_block_private]},
        )
        _clients[verify] = client
    return client


async def _get_html(url: str) -> tuple[str, str]:
    """Returns (final_url, html). Raises ContentUnavailable for anything that
    isn't a readable HTML page."""
    for verify in (True, False):
        try:
            async with _client(verify).stream("GET", url) as resp:
                if resp.status_code >= 400:
                    raise ContentUnavailable(f"http_{resp.status_code}")
                ctype = resp.headers.get("content-type", "")
                if ctype and "html" not in ctype and "xml" not in ctype:
                    raise ContentUnavailable("not_html")
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > MAX_PAGE_BYTES:
                        break
                raw = b"".join(chunks)
                return str(resp.url), raw.decode(resp.encoding or "utf-8", errors="replace")
        except httpx.ConnectError as exc:
            # Certificate problems surface as ConnectError - retry once unverified.
            if verify and "certificate" in str(exc).lower():
                continue
            raise ContentUnavailable("connect_error") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise ContentUnavailable(type(exc).__name__) from exc
    raise ContentUnavailable("tls_error")


def _pick_subpages(base_url: str, raw_html: str) -> list[str]:
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []
    host = urlparse(base_url).netloc.lower().removeprefix("www.")
    base_norm = base_url.rstrip("/")
    by_path, by_text = [], []
    seen: set[str] = set()
    for a in tree.iter("a"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        parsed = urlparse(url)
        if parsed.netloc.lower().removeprefix("www.") != host or parsed.scheme not in ("http", "https"):
            continue
        if url.rstrip("/") == base_norm or url in seen or _SKIP_PATH_RE.search(parsed.path):
            continue
        seen.add(url)
        if _SUBPAGE_PATH_RE.search(parsed.path):
            by_path.append(url)
        elif _SUBPAGE_TEXT_RE.search(a.text_content() or ""):
            by_text.append(url)
    # Shortest paths first: "/products" beats "/products/x/y/some-item".
    by_path.sort(key=lambda u: urlparse(u).path.count("/"))
    return (by_path + by_text)[:MAX_SUBPAGES]


def _extract_text(raw_html: str) -> str:
    return trafilatura.extract(
        raw_html, output_format="markdown", include_links=False, include_tables=True, favor_recall=True
    ) or ""


def _link_labels(raw_html: str, base_url: str) -> list[str]:
    """Texts of links to product/service pages - menus and product grids,
    which the text extraction often leaves out but which name exactly what
    the company sells."""
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []
    labels: dict[str, None] = {}
    for a in tree.iter("a"):
        path = urlparse(urljoin(base_url, (a.get("href") or "").strip())).path
        label = " ".join((a.text_content() or "").split())
        if 3 <= len(label) <= 70 and path.strip("/") and _SUBPAGE_PATH_RE.search(path) and not _SKIP_PATH_RE.search(path):
            labels.setdefault(label)
            if len(labels) >= MAX_LINK_LABELS:
                break
    return list(labels)


def _page_title(raw_html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", raw_html[:200_000], re.I | re.S)
    return " ".join(html_unescape(m.group(1)).split())[:200] if m else ""


def _read_html(raw_html: str, url: str) -> str:
    parts = [_page_title(raw_html), _extract_text(raw_html)]
    if labels := _link_labels(raw_html, url):
        parts.append("Product and service links on this page:\n" + "\n".join(f"- {x}" for x in labels))
    return "\n".join(p for p in parts if p)


def _cut(text: str, limit: int) -> str:
    """Cut at a line end, so no product name is chopped in half."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[: cut.rfind("\n")] if "\n" in cut[limit // 2 :] else cut


def fit_pages(pages: list[SourcePage]) -> list[SourcePage]:
    """Drops lines already seen on an earlier page (repeated menus, banners)
    and shares MAX_SOURCE_CHARS fairly: what a short page doesn't need goes to
    the longer ones."""
    seen: set[str] = set()
    cleaned: list[SourcePage] = []
    for page in pages:
        out = []
        for line in page.text.splitlines():
            key = " ".join(line.lower().split())
            if key and key not in seen:
                seen.add(key)
                out.append(line.rstrip())
        if out:
            cleaned.append(SourcePage(url=page.url, text="\n".join(out)))
    if not cleaned:
        return []
    if len(cleaned) == 1:
        return [SourcePage(url=cleaned[0].url, text=_cut(cleaned[0].text, MAX_SOURCE_CHARS))]
    left = MAX_SOURCE_CHARS
    fitted: dict[int, str] = {0: _cut(cleaned[0].text, MAX_HOME_CHARS)}
    left -= len(fitted[0])
    rest = sorted(range(1, len(cleaned)), key=lambda i: len(cleaned[i].text))
    for n, i in enumerate(rest):
        fitted[i] = _cut(cleaned[i].text, left // (len(rest) - n))
        left -= len(fitted[i])
    if left > 200:  # short product pages: give the homepage the remainder
        fitted[0] = _cut(cleaned[0].text, len(fitted[0]) + left)
    return [SourcePage(url=cleaned[i].url, text=fitted[i]) for i in sorted(fitted) if fitted[i].strip()]


def _result(pages: list[SourcePage], source: UrlReadSource) -> UrlReadResult:
    pages = fit_pages(pages)
    return UrlReadResult(
        pages=pages, source=source, success=True, token_estimate=sum(len(p.text) for p in pages) // 4
    )


async def _fetch_direct(url: str) -> UrlReadResult:
    final_url, raw = await _get_html(url)
    home_text, subpages = await asyncio.gather(
        asyncio.to_thread(_read_html, raw, final_url), asyncio.to_thread(_pick_subpages, final_url, raw)
    )

    async def _sub(u: str) -> SourcePage | None:
        try:
            sub_url, sub_raw = await _get_html(u)
            return SourcePage(url=sub_url, text=await asyncio.to_thread(_read_html, sub_raw, sub_url))
        except Exception:
            return None

    subs = await asyncio.gather(*(_sub(u) for u in subpages)) if subpages else []
    pages = [SourcePage(url=final_url, text=home_text), *(p for p in subs if p)]
    if sum(len(p.text) for p in pages) < MIN_CONTENT_LENGTH:
        raise ContentUnavailable("direct_empty")
    return _result(pages, UrlReadSource.DIRECT_FETCH)


def address_variants(url: str) -> list[str]:
    """The same site written differently. Some sites only answer with (or
    without) "www.", or only on http://."""
    parsed = urlparse(url)
    host = parsed.netloc
    other = host.removeprefix("www.") if host.startswith("www.") else f"www.{host}"
    if host.startswith("www.") or host.count(".") <= 2:
        hosts = [host, other]
    else:  # shop.example.co.uk has no www. version
        hosts = [host]
    variants = [parsed._replace(netloc=h).geturl() for h in hosts]
    variants += [v.replace("https://", "http://", 1) for v in variants if v.startswith("https://")]
    return list(dict.fromkeys([url, *variants]))


async def _fetch_any_variant(url: str) -> UrlReadResult:
    """Tries each way of writing the address. Only problems a different
    address can fix are retried; the first error is the one reported."""
    first: ContentUnavailable | None = None
    for variant in address_variants(url):
        try:
            return await _fetch_direct(variant)
        except ContentUnavailable as exc:
            # Two slow answers are enough: each one can cost 15 seconds.
            slow_twice = "Timeout" in str(exc) and first is not None and "Timeout" in str(first)
            first = first or exc
            if slow_twice or str(exc) in ("not_html", "direct_empty", "address_not_allowed"):
                break
    raise first or ContentUnavailable("connect_error")


# ─────────────────────────── Jina Reader ───────────────────────────

# The free/unauthenticated r.jina.ai tier renders noticeably slower than the
# paid tier (observed 2-16s+ per site) since it has no priority queueing.
JINA_TIMEOUT = 25.0
# Jina's published unauthenticated limit; with a user key it's 500 RPM.
JINA_RPM_NO_KEY = 20
JINA_RPM_WITH_KEY = 450


class _RateLimiter:
    """Non-blocking sliding-window limiter: `try_acquire()` says whether a
    call is allowed right now. Callers skip Jina rather than queue behind a
    20-RPM limit while hundreds of companies are in flight."""

    def __init__(self) -> None:
        self._calls: list[float] = []

    def try_acquire(self, per_minute: int) -> bool:
        now = time.monotonic()
        self._calls = [t for t in self._calls if now - t < 60.0]
        if len(self._calls) >= per_minute:
            return False
        self._calls.append(now)
        return True


_jina_limiter = _RateLimiter()


def _cache_key(url: str) -> str:
    return f"url_cache:v2:{hashlib.sha256(url.encode()).hexdigest()}"


def _search_cache_key(company_name: str, location: str | None) -> str:
    raw = f"{company_name.strip().lower()}|{(location or '').strip().lower()}"
    return f"search_cache:v2:{hashlib.sha256(raw.encode()).hexdigest()}"


async def _sync_circuit_status(redis: Redis | None) -> None:
    """Mirrors the in-process circuit breaker state into Redis so the FastAPI
    process (which never calls Jina itself) can show a live indicator of
    what the ARQ worker process is doing."""
    if redis is None:
        return
    try:
        await redis.set(CIRCUIT_STATUS_KEY, json.dumps(jina_breaker.status()), ex=120)
    except Exception:
        logger.warning("Failed to sync circuit breaker status to Redis", exc_info=True)


async def _fetch_jina(
    url: str,
    jina_api_key: str | None = None,
    redis: Redis | None = None,
    key_ref: str | None = None,
) -> UrlReadResult:
    """r.jina.ai works completely unauthenticated - no key, no charge - just
    at lower throughput/priority than the paid tier. There is no shared
    system-level Jina key: `jina_api_key` (when given) is always a specific
    USER's own key from Settings (see llm_router.pick_jina_key). A 402 means
    THAT USER's key balance is exhausted, not that Jina Reader itself is
    unusable - retrying without the Authorization header falls through to
    the free tier instead of abandoning Jina entirely."""
    jina_url = f"https://r.jina.ai/{url}"
    base_headers = {"Accept": "application/json", "X-Return-Format": "markdown"}

    async with httpx.AsyncClient(timeout=JINA_TIMEOUT) as client:
        resp = None
        if jina_api_key:
            headers = {**base_headers, "Authorization": f"Bearer {jina_api_key}"}
            resp = await client.get(jina_url, headers=headers)
            if resp.status_code == 402:
                logger.warning("User's Jina API key has no balance (402) - falling back to free/unauthenticated tier")
                resp = None

        if resp is None:
            resp = await client.get(jina_url, headers=base_headers)

        if redis is not None and key_ref is not None:
            # Jina isn't token-billed, so prompt/completion tokens are always
            # 0 here - record_usage still increments the "requests" counter.
            try:
                await record_usage(redis, f"{key_ref}__reader", "jina", 0, 0, headers=dict(resp.headers))
            except Exception:
                logger.debug("jina usage capture failed", exc_info=True)

        # 400/404/422 mean "Jina looked at THIS url and couldn't render it" -
        # a fact about the company's website, not about Jina's health, so it
        # must not count as a circuit-breaker failure (see ContentUnavailable).
        if resp.status_code in (400, 404, 422):
            raise ContentUnavailable(f"jina_rejected_{resp.status_code}")
        resp.raise_for_status()
        data = resp.json()
        content = data.get("data", {}).get("content", "") or data.get("content", "")

        if len(content) < MIN_CONTENT_LENGTH:
            raise ContentUnavailable("empty_content")

        return _result([SourcePage(url=url, text=content)], UrlReadSource.JINA_READER)


# ─────────────────────────── Groq browser_search ───────────────────────────

BROWSER_SEARCH_TIMEOUT = 45.0
# browser_search answers carry inline citation markers like 【5†L8-L12】 that
# are pure noise once the text is pasted into another LLM prompt.
_CITATION_RE = re.compile(r"【[^】]*】")
# Groq's browser_search built-in tool only runs on gpt-oss models.
_SEARCH_MODELS = (("openai/gpt-oss-20b", "gpt-oss-20b"), ("openai/gpt-oss-120b", "gpt-oss-120b"))
# One search (~13K tokens) uses more than a free slot's whole 8K TPM, so
# a slot is rested for a minute after every use; a 429 rests it for as long
# as Groq says (TPD exhaustion: much longer).
_REST_AFTER_USE_S = 60.0
_REST_AFTER_TPD_S = 30 * 60.0
_NOT_FOUND_RE = re.compile(r"\bNOT[_ ]FOUND\b", re.I)


class GroqSearchPool:
    """Round-robins browser_search calls across every (user Groq key, model)
    slot. Built once per job from the user's own keys."""

    def __init__(self, keys: list[tuple[str, str]]):
        self._slots = [
            {"api_key": k, "key_ref": ref, "model": model, "tag": tag, "free_at": 0.0}
            for k, ref in keys
            for model, tag in _SEARCH_MODELS
        ]
        self._next = 0
        self._lock = asyncio.Lock()
        # On hold: every search counts as "busy", so it is done later.
        self.on_hold = False

    def __bool__(self) -> bool:
        return bool(self._slots)

    def next_free_in(self) -> float:
        """Seconds until any slot is free (0 = now)."""
        if not self._slots or self.on_hold:
            return float("inf")
        return max(0.0, min(s["free_at"] for s in self._slots) - time.monotonic())

    async def acquire(self) -> dict | None:
        if self.on_hold:
            return None
        async with self._lock:
            now = time.monotonic()
            for i in range(len(self._slots)):
                slot = self._slots[(self._next + i) % len(self._slots)]
                if slot["free_at"] <= now:
                    self._next = (self._next + i + 1) % len(self._slots)
                    slot["free_at"] = now + _REST_AFTER_USE_S
                    return slot
            return None

    @staticmethod
    def rest(slot: dict, resp: httpx.Response) -> None:
        retry_after = resp.headers.get("retry-after")
        seconds = _REST_AFTER_USE_S
        if "per day" in resp.text.lower() or "tpd" in resp.text.lower():
            seconds = _REST_AFTER_TPD_S
        elif retry_after:
            try:
                seconds = max(float(retry_after), 5.0)
            except ValueError:
                pass
        slot["free_at"] = time.monotonic() + seconds


async def _browser_search(
    pool: GroqSearchPool, prompt: str, source: UrlReadSource, redis: Redis | None, page_url: str | None = None
) -> UrlReadResult | None:
    """One browser_search call on the next free slot. Returns None when no
    slot is free (caller degrades instead of waiting)."""
    slot = await pool.acquire()
    if slot is None:
        return None
    async with httpx.AsyncClient(timeout=BROWSER_SEARCH_TIMEOUT) as client:
        resp = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {slot['api_key']}"},
            json={
                "model": slot["model"],
                "messages": [{"role": "user", "content": prompt}],
                "tools": [{"type": "browser_search"}],
                "tool_choice": "required",
                # Per Groq's docs, "low" stops browser_search from running
                # extended, token-hungry browsing sessions.
                "reasoning_effort": "low",
                "max_completion_tokens": 1500,
            },
        )
    if resp.status_code == 429:
        GroqSearchPool.rest(slot, resp)
        return None
    resp.raise_for_status()
    data = resp.json()
    content = _CITATION_RE.sub("", data["choices"][0]["message"].get("content") or "").strip()

    if redis is not None:
        usage = data.get("usage") or {}
        try:
            await record_usage(
                redis, f"{slot['key_ref']}__{slot['tag']}", "groq",
                usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), headers=dict(resp.headers),
            )
        except Exception:
            logger.debug("browser_search usage capture failed", exc_info=True)

    if len(content) < MIN_CONTENT_LENGTH or _NOT_FOUND_RE.search(content[:300]):
        raise ContentUnavailable("browser_search_empty")
    return _result([SourcePage(url=page_url or _first_link(content), text=content)], source)


_LINK_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}|*]+", re.I)
_OFFICIAL_RE = re.compile(r"official (?:web ?site|site)\W{0,12}((?:https?://|www\.)[^\s<>\"'()\[\]{}|*]+)", re.I)


def _first_link(text: str) -> str | None:
    m = _LINK_RE.search(text)
    return m.group(0).rstrip(".,;:") if m else None


def official_website(report: str) -> str | None:
    """The address after "Official website:" in a search report."""
    m = _OFFICIAL_RE.search(report.replace("**", ""))
    return normalize_url(m.group(1).rstrip(".,;:/")) if m else None


def _visit_prompt(url: str) -> str:
    return (
        f"Visit {url} and report only what is written there: what the company does, and the exact names of "
        "the products and services it offers. Do not add anything that is not on the site. If the site can't "
        "be opened, or it is not a company's website, reply with just NOT_FOUND."
    )


def _search_prompt(company_name: str, location: str | None) -> str:
    where = f" located in {location}" if location else ""
    return (
        f'Search the web for the company "{company_name}"{where}. First line: "Official website: <full address>" '
        'or "Official website: none". Then report what the company does and the exact names of the products and '
        "services it offers, each with the web address of the page where you read it. Only report facts you "
        "actually found about THIS company at this location. If you cannot find this specific company, reply "
        "with just NOT_FOUND."
    )


# ─────────────────────────── Entry point ───────────────────────────

async def _cached(redis: Redis | None, key: str) -> UrlReadResult | None:
    if redis is None:
        return None
    try:
        raw = await redis.get(key)
        if raw:
            result = UrlReadResult(**json.loads(raw))
            result.from_cache = True
            return result
    except Exception:
        logger.warning("Redis cache read failed for %s", key, exc_info=True)
    return None


async def _store(redis: Redis | None, key: str, result: UrlReadResult) -> None:
    if redis is not None and result.success:
        try:
            await redis.setex(key, CACHE_TTL_SECONDS, result.model_dump_json())
        except Exception:
            logger.warning("Redis cache write failed for %s", key, exc_info=True)


# Pages about (or profiles of) a company that can't be read as its website.
_NOT_A_WEBSITE = (
    "facebook.com", "fb.com", "fb.me", "instagram.com", "linkedin.com", "twitter.com", "x.com", "youtube.com", "youtu.be",
    "tiktok.com", "pinterest.com", "wa.me", "whatsapp.com", "t.me", "goo.gl", "maps.app.goo.gl", "google.com", "linktr.ee",
)
FREE_MAIL_DOMAINS = set(
    "gmail.com googlemail.com yahoo.com yahoo.co.uk yahoo.co.in yahoo.in yahoo.fr yahoo.de ymail.com rocketmail.com "
    "hotmail.com hotmail.co.uk hotmail.fr outlook.com outlook.in live.com live.co.uk msn.com aol.com aol.co.uk icloud.com "
    "me.com mac.com mail.com proton.me protonmail.com zoho.com gmx.com gmx.de gmx.net web.de t-online.de libero.it "
    "orange.fr wanadoo.fr free.fr laposte.net rediffmail.com qq.com 163.com 126.com sina.com foxmail.com naver.com "
    "hanmail.net yandex.ru mail.ru btinternet.com btconnect.com btopenworld.com talk21.com sky.com talktalk.net "
    "virginmedia.com ntlworld.com tiscali.co.uk blueyonder.co.uk fsmail.net bigpond.com".split()
)
_EMAIL_RE = re.compile(r"[\w.+'-]+@([\w-]+(?:\.[\w-]+)+)")
_HOST_RE = re.compile(r"^(?=.{4,253}$)(?:[\w](?:[\w-]{0,61}[\w])?\.)+[^\W\d_][\w-]{1,62}$")


def normalize_url(url: str | None) -> str | None:
    """A clean address, or None when the value is not a website at all
    ("not available", an e-mail address, a Facebook page, ...)."""
    text = (url or "").strip().strip("\"'<>,;").strip()
    # Several values in one cell: keep the first.
    text = re.split(r"[\s,;|]+(?=https?:|www\.)|\s+", text, maxsplit=1)[0] if text else ""
    text = re.sub(r"^(?:https?:?/{0,2})+", lambda m: "http://" if m.group(0).lower().startswith("http:") and m.group(0).lower().count("http") == 1 else "https://", text, flags=re.I)
    if not text:
        return None
    if not text.startswith(("http://", "https://")):
        text = f"https://{text}"
    try:
        parsed = urlparse(text)
        host = (parsed.hostname or "").rstrip(".")
        port = parsed.port
    except ValueError:
        return None
    if "@" in parsed.netloc or not _HOST_RE.match(host):
        return None
    if any(host == d or host.endswith("." + d) for d in _NOT_A_WEBSITE):
        return None
    return parsed._replace(scheme=parsed.scheme.lower(), netloc=host + (f":{port}" if port else "")).geturl()


def email_website(text: str | None) -> str | None:
    """https://company.com for "sales@company.com"; None for free mail."""
    for m in _EMAIL_RE.finditer(text or ""):
        domain = m.group(1).lower()
        if domain not in FREE_MAIL_DOMAINS:
            return normalize_url(domain)
    return None


def _no_source(error: str, busy: bool = False) -> UrlReadResult:
    return UrlReadResult(source=UrlReadSource.NAME_LOCATION, success=False, error=error[:200], search_busy=busy)


async def read_website(
    company_name: str,
    url: str,
    *,
    must_show_name: bool = False,
    redis: Redis | None = None,
    search_pool: GroqSearchPool | None = None,
    jina_api_key: str | None = None,
    jina_key_ref: str | None = None,
) -> UrlReadResult:
    """Reads one website and checks it is a real company site. With
    `must_show_name` (addresses we found ourselves, not the user's own) the
    company's name must be on it. Never raises."""
    try:
        result = await _read_url(url, redis, None if must_show_name else search_pool, jina_api_key, jina_key_ref)
    except Exception as exc:  # noqa: BLE001 - a read failure must never fail the company
        logger.info("Website read failed for %s (%s): %s", company_name, url, exc)
        return _no_source(f"read_failed:{type(exc).__name__}")
    if not result.success:
        return result
    text = "\n".join(p.text for p in result.pages)
    if reason := junk_page(text, result.url, company_name):
        return _no_source(f"not_a_company_site:{reason}")
    on_site = name_on_site(company_name, result.url, text)
    if must_show_name and not on_site:
        return _no_source("name_not_on_site")
    return result.model_copy(update={"name_on_site": on_site})


async def find_by_search(
    company_name: str,
    location: str | None,
    *,
    redis: Redis | None = None,
    search_pool: GroqSearchPool | None = None,
    own_site_only: bool = False,
) -> UrlReadResult:
    """Web search by name + location. Reads the official website it reports
    when there is one; otherwise returns the report itself. Never raises.

    `own_site_only` (Description Finder): the report itself is never the
    source, and the website it names only when the address carries the
    company's name. A report, a directory page or a parent group's site put
    other companies' facts into the descriptions; "Needs source" is better."""
    if not search_pool:
        return _no_source("no_search_key")
    key = _search_cache_key(company_name, location)
    report = await _cached(redis, key)
    if report is None:
        try:
            report = await _browser_search(search_pool, _search_prompt(company_name, location), UrlReadSource.WEB_SEARCH, redis)
        except ContentUnavailable:
            return _no_source("web_search_not_found")
        except Exception as exc:  # noqa: BLE001
            logger.info("Web search failed for %s: %s", company_name, exc)
            return _no_source(f"web_search_failed:{type(exc).__name__}", busy=True)
        if report is None:
            return _no_source("web_search_busy", busy=True)
        await _store(redis, key, report)
    site = official_website(report.markdown)
    if own_site_only:
        if not site:
            return _no_source("web_search_no_own_website")
        if not domain_has_name(company_name, site):
            return _no_source("web_search_site_not_own")
        return await read_website(company_name, site, must_show_name=True, redis=redis)
    if site:
        own_site = await read_website(company_name, site, must_show_name=True, redis=redis)
        if own_site.success:
            return own_site
    on_report = name_on_site(company_name, None, report.markdown)
    if on_report is False:
        return _no_source("web_search_other_company")
    return report.model_copy(update={"name_on_site": on_report})


async def _read_url(
    url: str,
    redis: Redis | None,
    search_pool: GroqSearchPool | None,
    jina_api_key: str | None,
    jina_key_ref: str | None,
) -> UrlReadResult:
    key = _cache_key(url)
    if (cached := await _cached(redis, key)) is not None:
        return cached

    errors: list[str] = []
    result: UrlReadResult | None = None
    try:
        result = await _fetch_any_variant(url)
    except ContentUnavailable as exc:
        if str(exc) in ("connect_error", "address_not_allowed"):
            # The domain doesn't exist / refuses connections: Jina can't
            # render it either, and asking a browsing model to "visit" a dead
            # address just invites a made-up summary.
            return _no_source("website_unreachable" if str(exc) == "connect_error" else str(exc))
        errors.append(f"direct:{exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"direct:{type(exc).__name__}")

    if result is None and _jina_limiter.try_acquire(JINA_RPM_WITH_KEY if jina_api_key else JINA_RPM_NO_KEY):
        async def _no_fallback(*_args, **_kwargs) -> None:
            return None

        try:
            result = await jina_breaker.call(
                _fetch_jina, url, jina_api_key=jina_api_key, redis=redis, key_ref=jina_key_ref, fallback=_no_fallback
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"jina:{type(exc).__name__}")
        finally:
            await _sync_circuit_status(redis)
        if result is None:
            errors.append("jina:failed")
    elif result is None:
        errors.append("jina:rate_limited")

    if result is None and search_pool:
        try:
            result = await _browser_search(search_pool, _visit_prompt(url), UrlReadSource.COMPOUND_BETA, redis, page_url=url)
            if result is None:
                errors.append("browse:no_free_slot")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"browse:{type(exc).__name__}")

    if result is None:
        return _no_source("; ".join(errors))
    await _store(redis, key, result)
    return result
