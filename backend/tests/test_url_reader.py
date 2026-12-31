import httpx
import pytest

from backend.core import url_reader as ur
from backend.core.circuit_breaker import ContentUnavailable
from backend.core.models import SourcePage


@pytest.mark.parametrize("raw,want", [
    ("example.com", "https://example.com"),
    ("Http://Example.com/", "http://example.com/"),
    ("https://https://example.com/a", "https://example.com/a"),
    ("HTTPS://www.Example.co.uk/Path?x=1", "https://www.example.co.uk/Path?x=1"),
    ("www.example.com, www.other.com", "https://www.example.com"),
    ("http://example.com", "http://example.com"),
    ("not available", None), ("n/a", None), ("-", None), ("", None), (None, None), ("None", None),
    ("info@example.com", None),
    ("https://www.facebook.com/somefarm", None), ("https://uk.linkedin.com/company/x", None),
    ("http://localhost:8001", None), ("https://", None),
])
def test_normalize_url(raw, want):
    assert ur.normalize_url(raw) == want


def test_email_website():
    assert ur.email_website("Leeds, sales@greenfarm.co.uk") == "https://greenfarm.co.uk"
    assert ur.email_website("a@gmail.com") is None
    assert ur.email_website("Leeds") is None


def test_address_variants():
    assert ur.address_variants("https://a.com/x") == ["https://a.com/x", "https://www.a.com/x", "http://a.com/x", "http://www.a.com/x"]
    assert ur.address_variants("https://www.a.co.uk")[1] == "https://a.co.uk"


@pytest.mark.parametrize("url", ["http://127.0.0.1:8001/", "http://192.168.1.1/", "http://10.0.0.5/", "http://[::1]/", "http://169.254.169.254/", "http://localhost/"])
async def test_private_addresses_are_never_opened(url):
    with pytest.raises(ContentUnavailable, match="address_not_allowed"):
        await ur._block_private(httpx.Request("GET", url))


async def test_redirect_to_private_address_is_blocked():
    """The check runs for every hop, not only the first address."""
    def handler(request):
        if request.url.host == "8.8.8.8":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        return httpx.Response(200, text="secret")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks={"request": [ur._block_private]}) as c:
        with pytest.raises(ContentUnavailable, match="address_not_allowed"):
            await c.get("http://8.8.8.8/")


def test_pages_share_the_room_fairly():
    home = "\n".join(f"home line {i} " + "x" * 80 for i in range(200))
    prod = "\n".join(f"product line {i}" for i in range(400))
    pages = ur.fit_pages([SourcePage(url="h", text=home), SourcePage(url="p", text=prod), SourcePage(url="s", text="short page")])
    assert sum(len(p.text) for p in pages) <= ur.MAX_SOURCE_CHARS
    assert len(pages[0].text) <= ur.MAX_HOME_CHARS + 200 and len(pages[1].text) > 4000 and pages[2].text == "short page"


def test_repeated_lines_are_dropped():
    pages = ur.fit_pages([SourcePage(url="h", text="Menu\nHome"), SourcePage(url="p", text="Menu\nSeeds")])
    assert pages[1].text == "Seeds"


def test_product_menu_links_are_kept():
    html = '<html><head><title>Farm &amp; Co</title></head><body><nav><a href="/products/drip-irrigation">Drip Irrigation</a><a href="/contact">Contact</a></nav><p>hi</p></body></html>'
    text = ur._read_html(html, "https://a.com/")
    assert "Farm & Co" in text and "- Drip Irrigation" in text and "- Contact" not in text


def test_official_website():
    assert ur.official_website("**Official website:** https://www.acme.com/ \nmore") == "https://www.acme.com"
    assert ur.official_website("Official website: none\nhttps://dir.com/acme") is None


async def test_parked_and_foreign_sites_are_rejected(monkeypatch):
    async def fake(url, *a, **k):
        text = {"https://parked.com": "This domain is for sale. Buy this domain now. " * 6,
                "https://other.com": "Blue Moon Bakery sells bread and cakes in Paris. " * 6,
                "https://good.com": "Dalton Seeds buys peas and beans from growers. " * 6}[url]
        return ur._result([SourcePage(url=url, text=text)], ur.UrlReadSource.DIRECT_FETCH)

    monkeypatch.setattr(ur, "_read_url", fake)
    assert (await ur.read_website("Dalton Seeds Ltd", "https://parked.com")).error == "not_a_company_site:domain_for_sale"
    assert (await ur.read_website("Dalton Seeds Ltd", "https://other.com", must_show_name=True)).error == "name_not_on_site"
    own = await ur.read_website("Dalton Seeds Ltd", "https://other.com")
    assert own.success and own.name_on_site is False
    good = await ur.read_website("Dalton Seeds Ltd", "https://good.com", must_show_name=True)
    assert good.success and good.name_on_site


async def test_failed_search_is_marked_busy_not_finished(monkeypatch):
    class Pool:
        def __bool__(self): return True

    async def busy(*a, **k): return None
    monkeypatch.setattr(ur, "_browser_search", busy)
    r = await ur.find_by_search("X", None, search_pool=Pool())
    assert not r.success and r.search_busy


@pytest.mark.parametrize("name,url,want", [
    ("Kelterei Mustermann GmbH", "https://www.kelterei-mustermann.de", True),
    ("Mustermühle Bäckerbedarf GmbH", "https://mustermuehle.de", True),
    ("Bäckerei Großmuster", "https://grossmuster-baeckerei.de/kontakt", True),
    ("QXT Testhandel GmbH", "https://qxt.eu", True),
    ("QXT Testhandel GmbH", "https://testhandel.eu", True),
    ("QXT GmbH", "https://aqxt.eu", False),
    # A parent group, a directory, an unrelated business sharing a common word.
    ("Deutsche Musterwerke GmbH", "https://www.example-steel-group.com", False),
    ("Musterfirma Peters", "https://www.firmenverzeichnis.de/musterfirma-peters", False),
    ("Deutsche Stahl Handel GmbH", "https://deutsche-bank.de", False),
])
def test_a_found_address_must_carry_the_company_name(name, url, want):
    from backend.core.site_checks import domain_has_name
    assert domain_has_name(name, url) is want


async def test_description_finder_uses_only_the_company_own_website(monkeypatch):
    """Web search for a Description Finder company: never the search report
    itself, and never a site whose address is not the company's."""
    class Pool:
        def __bool__(self): return True

    reports = iter([
        "Official website: none\nZyqlonbau Pexmora GmbH builds sheds (dir.test/zyqlonbau).",
        "Official website: https://www.example-group.com\nZyqlonbau Pexmora GmbH builds sheds.",
        "Official website: https://www.zyqlonbau-pexmora.de\nZyqlonbau Pexmora GmbH builds sheds.",
        "Official website: none\nZyqlonbau Pexmora GmbH builds sheds.",
    ])

    async def search(*a, **k):
        return ur.UrlReadResult(pages=[SourcePage(url="search", text=next(reports))], source=ur.UrlReadSource.WEB_SEARCH, success=True)

    read = []

    async def read_website(name, url, **k):
        read.append(url)
        return ur.UrlReadResult(pages=[SourcePage(url=url, text="Zyqlonbau Pexmora GmbH")], source=ur.UrlReadSource.DIRECT_FETCH, success=True)

    monkeypatch.setattr(ur, "_browser_search", search)
    monkeypatch.setattr(ur, "read_website", read_website)
    find = lambda **k: ur.find_by_search("Zyqlonbau Pexmora GmbH", None, search_pool=Pool(), **k)
    assert (await find(own_site_only=True)).error == "web_search_no_own_website"
    assert (await find(own_site_only=True)).error == "web_search_site_not_own"
    own = await find(own_site_only=True)
    assert own.success and own.source == ur.UrlReadSource.DIRECT_FETCH and read == ["https://www.zyqlonbau-pexmora.de"]
    # The agriculture analysis still accepts the report (its products need proof quotes).
    assert (await find()).source == ur.UrlReadSource.WEB_SEARCH
