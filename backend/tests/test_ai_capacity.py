"""Free quota runs out and keys get refused. Tested with the real router
against a pretend AI service on this computer - no real key is used."""
import asyncio
import json
import os

import litellm
import pytest
from aiohttp import web
from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

from backend.core import key_check, llm_router
from backend.core.ai_capacity import NoUsableKeys, complete
from backend.core.connection import Connection
from backend.core.description_writer import describe_company
from backend.core.llm_router import AGRI_MODEL, build_router
from backend.core.models import SourcePage, UrlReadResult, UrlReadSource

MISTRAL_402 = {"object": "error", "message": "You need a subscription to access this API.", "type": "billing_no_api_budget_configured", "code": "2314"}


@pytest.fixture
async def ai(monkeypatch):
    """`ai.answer(key, model, body)` -> (status, json) decides every reply."""

    class Fake:
        calls: list = []

        def answer(self, key, model, body):
            return 200, None

    fake = Fake()
    fake.calls = []

    async def handle(request: web.Request):
        body = await request.json()
        key = request.headers["Authorization"].removeprefix("Bearer ")
        fake.calls.append((key, body["model"]))
        status, payload = fake.answer(key, body["model"], body)
        if payload is None:
            content = json.dumps({"reasoning": "x", "source_is_company": True, "description": "Acme is a seed company in Leeds."})
            payload = {"id": "1", "object": "chat.completion", "created": 1, "model": body["model"],
                       "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                       "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        return web.json_response(payload, status=status)

    app = web.Application(client_max_size=10**7)
    app.router.add_post("/v1/chat/completions", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"
    real_deployment = llm_router._deployment

    def deployment(*args, **kwargs):  # every key talks to the pretend service
        d = real_deployment(*args, **kwargs)
        d["litellm_params"]["api_base"] = base
        return d

    monkeypatch.setattr(llm_router, "_deployment", deployment)
    # litellm shares one connection pool for all Groq calls; the previous
    # test's belongs to an event loop that is closed by now.
    monkeypatch.setattr(litellm, "module_level_aclient", AsyncHTTPHandler(timeout=30))
    # Waiting is real, only faster.
    real_sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda s, *a: real_sleep(min(s, 0.05), *a))
    yield fake
    await runner.cleanup()


def keys(**providers):
    """Fresh ids every time: usage is counted per id and minute."""
    run = os.urandom(3).hex()
    return [{"id": f"{p}{i}x{run}", "provider": p, "api_key": f"{p}-{i}", "model_name": None, "base_url": None}
            for p, n in providers.items() for i in range(n)]


async def ask(router):
    return await complete(router, model=AGRI_MODEL, messages=[{"role": "user", "content": "hi"}], max_tokens=5)


async def test_refused_keys_are_dropped_and_the_others_do_the_work(ai):
    ai.answer = lambda key, model, body: (402, MISTRAL_402) if key.startswith("mistral") else (200, None)
    router = build_router(keys(mistral=3, groq=2))
    for _ in range(2):  # 2 free Groq models (the others are kept for searching)
        assert (await ask(router)).choices
    refused = router.capacity.refused
    assert refused and all(ref.startswith("user-mistral") for ref in refused)
    assert "no paid plan" in next(iter(refused.values()))
    assert sum(k.startswith("mistral") for k, _ in ai.calls) <= 6  # not asked again and again


async def test_all_keys_refused_ends_the_job_with_the_reason(ai):
    ai.answer = lambda key, model, body: (402, MISTRAL_402)
    router = build_router(keys(mistral=2))
    with pytest.raises(NoUsableKeys, match="no paid plan"):
        await asyncio.wait_for(ask(router), 30)


async def test_used_up_quota_is_waited_for_not_failed(ai, monkeypatch):
    # Only the daily quota matters here, not the one question a minute.
    monkeypatch.setattr(llm_router, "GROQ_PRIMARY_MODELS", [m._replace(rpm=1000) for m in llm_router.GROQ_PRIMARY_MODELS])
    state = {"full": True}
    ai.answer = lambda key, model, body: (
        (429, {"error": {"message": "Rate limit reached for model on tokens per day (TPD): Limit 200000. Please try again in 22m10s.", "type": "tokens", "code": "rate_limit_exceeded"}})
        if state["full"] else (200, None))
    router = build_router(keys(groq=1))
    call = asyncio.create_task(ask(router))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if len(router.capacity.resting) == 3 and router.capacity.waiting:
            break
    assert not call.done() and len(router.capacity.resting) == 3
    router.capacity.last_answer -= 120
    assert "used up" in router.capacity.note() and "22 min" in router.capacity.note()
    asked = len(ai.calls)
    for _ in range(10):
        await asyncio.sleep(0.05)
    assert len(ai.calls) == asked  # a used-up key is left alone
    state["full"] = False  # the day's quota comes back
    router.cooldown_cache.cache.in_memory_cache.flush_cache()
    router.cooldown_cache.cache.flush_cache()
    assert (await asyncio.wait_for(call, 30)).choices
    assert router.capacity.waiting == 0 and router.capacity.note() is None


async def test_trouble_with_one_company_only_is_reported(ai):
    ai.answer = lambda key, model, body: (500, {"error": {"message": "boom"}}) if "BAD" in str(body) else (200, None)
    router = build_router(keys(mistral=3))
    good = asyncio.create_task(_forever(router))
    try:
        with pytest.raises(Exception, match="boom"):
            await asyncio.wait_for(complete(router, model=AGRI_MODEL, messages=[{"role": "user", "content": "BAD"}]), 60)
    finally:
        good.cancel()


async def _forever(router):
    while True:
        router.capacity.last_answer = __import__("time").monotonic() + 1
        await asyncio.sleep(0.05)


async def test_too_long_text_is_shortened(ai):
    sizes = []

    def answer(key, model, body):
        sizes.append(len(body["messages"][-1]["content"]))
        if sizes[-1] > 4000:
            return 413, {"error": {"message": "Request too large for model on tokens per minute (TPM): Limit 8000, Requested 9000", "type": "tokens", "code": "rate_limit_exceeded"}}
        return 200, None

    ai.answer = answer
    read = UrlReadResult(pages=[SourcePage(url="https://a.test", text="Seeds and more. " * 560)], source=UrlReadSource.DIRECT_FETCH, success=True)
    text = await asyncio.wait_for(describe_company(build_router(keys(groq=2)), "Acme", "Leeds", None, read), 60)
    assert text and sizes[-1] <= 4000 < sizes[0]


async def test_key_check_messages(monkeypatch):
    import httpx

    def reply(request):
        key = request.headers["Authorization"][7:]
        return {"nopay": httpx.Response(402, json=MISTRAL_402), "wrong": httpx.Response(401), "busy": httpx.Response(429)}.get(key, httpx.Response(200, json={}))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        assert "no longer includes API" in await key_check.key_problem(client, "mistral", "nopay")
        assert "wrong or was deleted" in await key_check.key_problem(client, "groq", "wrong")
        assert await key_check.key_problem(client, "mistral", "busy") is None
        assert await key_check.key_problem(client, "groq", "fine") is None


async def test_outage_is_noticed(monkeypatch):
    from backend.core import connection as module
    net = {"up": True}

    async def reachable(host, port):
        return net["up"]

    monkeypatch.setattr(module, "_reachable", reachable)
    monkeypatch.setattr(module, "_FRESH_S", 0.0)
    import time
    c = Connection()
    start = time.monotonic()
    assert await c.was_up_since(start)
    net["up"] = False
    await asyncio.sleep(0.02)
    assert not await c.was_up_since(start)
    net["up"] = True
    await asyncio.sleep(0.02)
    assert not await c.was_up_since(start)  # it was away in between: look again
    assert await c.was_up_since(time.monotonic())


async def test_finished_job_leaves_nothing_behind(ai):
    import gc
    import weakref

    import litellm
    before = len(litellm.callbacks)
    router = build_router(keys(groq=2))
    await ask(router)
    llm_router.close_router(router)
    assert len(litellm.callbacks) <= before + 1  # the shared cooldown hook
    ref = weakref.ref(router)
    del router
    await asyncio.sleep(0)
    gc.collect()
    assert ref() is None


async def test_text_that_can_never_fit_a_free_key_is_shortened_before_asking(ai):
    """Found in a live test: two companies with long pages waited for ever."""
    read = UrlReadResult(pages=[SourcePage(url="https://a.test", text="种子肥料农药" * 1500)], source=UrlReadSource.DIRECT_FETCH, success=True)
    router = build_router(keys(groq=2))
    assert not router.capacity.fits([{"role": "user", "content": read.markdown}])
    text = await asyncio.wait_for(describe_company(router, "Acme", "Wuhan", None, read), 30)
    assert text and len(ai.calls) == 1


async def test_descriptions_ask_the_biggest_free_model_first(ai):
    router = build_router(keys(groq=2), prefer_best=True)
    best = {m["model_info"]["id"] for m in router.model_list if m["model_name"] == llm_router.BEST_MODEL}
    others = {m["model_info"]["id"] for m in router.model_list if m["model_name"] == AGRI_MODEL}
    assert best and all(d.endswith(llm_router.BEST_MODEL_TAG) for d in best)
    assert not any(d.endswith(llm_router.BEST_MODEL_TAG) for d in others)  # each quota counted once
    answer = await complete(router, prefer=llm_router.BEST_MODEL, model=AGRI_MODEL, messages=[{"role": "user", "content": "hi"}], max_tokens=5)
    assert answer.choices and ai.calls[-1][1].endswith(llm_router.BEST_MODEL_TAG)
    # Other jobs (the agriculture analysis) are unchanged.
    plain = build_router(keys(groq=1))
    assert llm_router.BEST_MODEL not in plain.model_names


async def test_when_the_biggest_model_is_used_up_the_others_answer_at_once(ai):
    used_up = {"error": {"message": "Rate limit reached for model on tokens per day (TPD): Limit 200000. Please try again in 40m0s.",
                         "type": "tokens", "code": "rate_limit_exceeded"}}
    ai.answer = lambda key, model, body: (429, used_up) if model.endswith(llm_router.BEST_MODEL_TAG) else (200, None)
    router = build_router(keys(groq=2), prefer_best=True)
    for _ in range(3):
        answer = await asyncio.wait_for(
            complete(router, prefer=llm_router.BEST_MODEL, model=AGRI_MODEL, messages=[{"role": "user", "content": "hi"}], max_tokens=5), 10)
        assert answer.choices and not ai.calls[-1][1].endswith(llm_router.BEST_MODEL_TAG)
    big = [m for _, m in ai.calls if m.endswith(llm_router.BEST_MODEL_TAG)]
    assert len(big) <= 2  # each used-up key is asked once, then left to rest
    assert router.capacity.waiting == 0
