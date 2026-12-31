"""
Per-company pipeline: find a trustworthy source -> one LLM call on it.

The LLM call is the roles + products analysis, or - for Description Finder
projects (mode == DESCRIPTION_MODE) - just the company description. The
reading step is identical for both, so both share the same caches.

When no trustworthy source can be read, NO AI call is made: the company is
returned as `needs_source`, with no roles and no products, and a description
that only repeats the user's own data.
"""
from __future__ import annotations

import time

from litellm import Router
from redis.asyncio import Redis

from backend.core.agri_analyzer import analyze_company
from backend.core.ai_capacity import NoUsableKeys
from backend.core.description_writer import basic_description, clean_location, describe_company
from backend.core.models import (
    DESCRIPTION_MODE,
    AgriProfile,
    CompanyResult,
    UrlReadResult,
    UrlReadSource,
)
from backend.core.url_reader import GroqSearchPool, email_website, find_by_search, normalize_url, read_website


async def process_company(
    router: Router,
    redis: Redis | None,
    company_id: str,
    native_id: str | None,
    company_name: str,
    location: str | None,
    url: str | None,
    alt_url: str | None = None,
    search_pool: GroqSearchPool | None = None,
    jina_api_key: str | None = None,
    jina_key_ref: str | None = None,
    mode: str | None = None,
) -> CompanyResult:
    """`alt_url`: the domain of the company's business e-mail, if known.
    `search_pool` and the Jina key are built ONCE per job by JobEngine and
    shared by every company, so slot rotation/rest state is job-wide."""
    start = time.monotonic()
    errors: list[str] = []
    place = clean_location(location)
    website = normalize_url(url)
    read_options = {"redis": redis, "jina_api_key": jina_api_key, "jina_key_ref": jina_key_ref}

    async def website_from_file() -> UrlReadResult:
        if not website:
            return UrlReadResult(error="no_website")
        return await read_website(company_name, website, search_pool=search_pool, **read_options)

    async def website_from_email() -> UrlReadResult:
        candidate = normalize_url(alt_url) or email_website(location)
        if not candidate or candidate == website:
            return UrlReadResult()
        return await read_website(company_name, candidate, must_show_name=True, **read_options)

    async def web_search() -> UrlReadResult:
        return await find_by_search(
            company_name, place, redis=redis, search_pool=search_pool, own_site_only=mode == DESCRIPTION_MODE
        )

    def finish(url_read: UrlReadResult, **fields) -> CompanyResult:
        return CompanyResult(
            company_id=company_id, native_id=native_id, company_name=company_name, location=place, url=url,
            url_read=url_read, processing_time_ms=int((time.monotonic() - start) * 1000), **fields,
        )

    url_read = UrlReadResult()
    try:
        busy = False
        for attempt in (website_from_file, website_from_email, web_search):
            url_read = await attempt()
            busy = busy or url_read.search_busy
            if not url_read.success:
                if url_read.error:
                    errors.append(url_read.error)
                continue
            if mode == DESCRIPTION_MODE:
                description = await describe_company(router, company_name, place, url, url_read)
                if description:
                    return finish(url_read, description=description)
            else:
                profile = await analyze_company(router, company_name, place, url, url_read)
                if profile is not None:
                    return finish(url_read, profile=profile)
            # The page was readable, but it is about somebody else.
            errors.append("source_is_another_company")

        none = UrlReadResult(
            source=UrlReadSource.NAME_LOCATION, error="; ".join(dict.fromkeys(errors))[:200], search_busy=busy
        )
        basic = basic_description(company_name, place)
        if mode == DESCRIPTION_MODE:
            return finish(none, needs_source=True, description=basic)
        return finish(
            none, needs_source=True, profile=AgriProfile(description=basic, confidence="", roles=[], products=[])
        )
    except NoUsableKeys:  # nothing can be processed any more: ends the job
        raise
    except Exception as exc:  # noqa: BLE001 - must never crash the whole batch
        return finish(url_read, success=False, error=str(exc)[:2000])
