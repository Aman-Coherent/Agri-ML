"""
Is this really the company's website?

Free checks on the text that was read, done before any AI call:
  - junk_page():    parked / for-sale domains, web-host and error pages, and
                    sites taken over by gambling spam.
  - name_on_site(): does the company's name appear on the page or in the
                    address?
  - domain_has_name(): does the web address itself carry the company's
                    name? (for addresses found by a web search)
The AI is asked as well (CompanyFacts.source_is_company); either one can
reject a page. A rejected page is treated as "no website": nothing from it is
ever stored.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from backend.core.evidence import words

# Only believed on short pages: a real business may mention any of these in
# passing ("our new shop is coming soon").
_JUNK_MAX_CHARS = 3000
_WEAK_MAX_CHARS = 800
_WEAK_REASONS = {"under_construction", "blocked_by_site", "error_page", "site_suspended"}
_JUNK_RES = [
    (re.compile(p, re.I), reason)
    for p, reason in (
        (r"\b(?:domain|site|website)(?: name)?\b.{0,40}\b(?:is|may be|are) (?:available )?for sale\b", "domain_for_sale"),
        (r"\b(?:buy|purchase|get|own) this domain\b|\bmake an offer\b.{0,60}\bdomain\b", "domain_for_sale"),
        (r"\bdomain(?: name)? (?:is|has been|was) (?:parked|registered|expired)\b|\bparked (?:free|domain|page)\b", "parked_domain"),
        (r"\bcourtesy of (?:godaddy|namecheap|ionos)|\bfuture home of\b|\bthis is a placeholder\b", "parked_domain"),
        (r"\baccount (?:has been |is )?suspended\b|\b(?:site|website) (?:has been |is )?(?:suspended|disabled|deactivated)\b", "site_suspended"),
        (r"\bdefault web ?(?:site )?page\b|\bapache2? .{0,20}default page\b|\bwelcome to nginx\b|\bindex of /", "web_host_page"),
        (r"\b(?:site|website|page|store|shop) (?:is )?(?:currently |still )?(?:under construction|coming soon|being (?:built|updated))\b", "under_construction"),
        (r"^\W*(?:under construction|coming soon|launching soon|website coming soon)\b", "under_construction"),
        (r"\bworking on (?:our|a|the) new (?:web ?site|site|home ?page)\b", "under_construction"),
        (r"\barbeiten (?:\w+ )?an (?:unserer|einer|der) neuen (?:web ?site|webseite|homepage|internetseite)\b", "under_construction"),
        (r"\b(?:web ?site|webseite|homepage|internetseite|seite) (?:\w+ ){0,3}(?:im aufbau|in bearbeitung|in aanbouw)\b", "under_construction"),
        (r"\bsite (?:\w+ ){0,2}en construction\b|\b(?:sitio|web|p[áa]gina) (?:\w+ ){0,2}en construcci[óo]n\b|\bsito (?:\w+ ){0,2}in (?:costruzione|allestimento)\b", "under_construction"),
        (r"\b(?:enter|input) (?:the )?(?:store )?password to (?:enter|continue)\b|\bopening soon\b", "under_construction"),
        (r"\b(?:checking your browser|verify(?:ing)? (?:that )?you are (?:a )?human|enable javascript and cookies|access denied|just a moment)\b", "blocked_by_site"),
        (r"\b(?:404|page) not found\b|\bthis (?:page|site) (?:can.t|cannot|could not) be (?:found|reached)\b", "error_page"),
    )
]
# The text IS about the web host, not the company ("One.com Website Builder").
_HOST_BRANDS = (
    "one.com", "godaddy", "hostinger", "namecheap", "bluehost", "hostgator", "ionos", "123-reg", "fasthosts",
    "sedo", "hugedomains", "afternic", "dan.com", "wix.com", "squarespace", "weebly", "hover.com", "gandi",
)
_HOST_WORDS_RE = re.compile(r"\b(?:web ?hosting|website builder|domain (?:name|registration|search)|ssl certificate|wordpress hosting)\b", re.I)
_PARKING_HOSTS = ("sedo.com", "sedoparking.com", "hugedomains.com", "afternic.com", "dan.com", "parkingcrew.net", "bodis.com", "domainmarket.com")
_GAMBLING_RE = re.compile(
    r"\b(?:casinos?|slots?|slot gacor|togel|judi|jackpots?|betting|sportsbook|poker|baccarat|roulette|blackjack|"
    r"free spins|bookmakers?|sabung|gambling)\b",
    re.I,
)
_GAMBLING_NAME_RE = re.compile(r"casino|bet|gam(?:e|ing|bl)|slot|poker|bingo|racing|lotter|leisure|arcade|resort|hotel", re.I)

# Words too generic to identify a company.
_GENERIC_NAME_WORDS = set(
    "the and of for co company companies ltd limited pvt private inc llc llp plc corp corporation group holdings holding "
    "cic cio trust uk gb india usa uae international global national world industries industry industrial agro agri "
    "agriculture agricultural agency agencies farm farms farming seed seeds fertilizers fertiliser fertilisers fertilizer "
    "chemicals enterprise enterprises trader traders trading trade agent agents solutions services service products "
    "product sciences science foods food gmbh srl spa sarl ltda kgaa est establishment factory shop store centre center "
    "supplies supply import export imports exports and sons son brothers bros management consulting consultants "
    "construction building engineering technology technologies systems design property properties estate estates general "
    "new old north south east west sa sl bv nv ag kg oy ab as fze fzc sdn bhd pte pty jsc ooo tic san ve".split()
)


def junk_page(text: str, final_url: str | None, company_name: str) -> str | None:
    """A short reason when the page is not a real company site, else None."""
    host = (urlparse(final_url or "").hostname or "").removeprefix("www.")
    if any(host == h or host.endswith("." + h) for h in _PARKING_HOSTS):
        return "parked_domain"
    name = company_name.lower()
    if len(text) <= _JUNK_MAX_CHARS:
        for rx, reason in _JUNK_RES:
            if len(text) > _WEAK_MAX_CHARS and reason in _WEAK_REASONS:
                continue
            if rx.search(text):
                return reason
    brand = next((b for b in _HOST_BRANDS if b in text.lower()), None)
    if brand and brand.split(".")[0] not in name and len(_HOST_WORDS_RE.findall(text)) >= (2 if len(text) <= _JUNK_MAX_CHARS else 5):
        return "web_host_page"
    if not _GAMBLING_NAME_RE.search(name) and len(_GAMBLING_RE.findall(text)) >= max(6, len(text) // 600):
        return "gambling_spam"
    return None


def name_tokens(company_name: str) -> list[str]:
    return [w for w in words(company_name) if len(w) > 2 and w not in _GENERIC_NAME_WORDS]


# German spelling in web addresses: "Müller" -> mueller (or muller), "Groß" -> gross.
_ADDRESS_SPELLINGS = (
    str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"}),
    str.maketrans({"ß": "ss"}),
)
# Name words that many unrelated businesses have in their addresses too.
_NOT_DISTINCTIVE = set(
    "deutsche deutscher deutsches deutschland german germany europe european europa euro "
    "gesellschaft mbh werk werke handel handels technik metall stahl bau logistik transport elektro".split()
)


def domain_has_name(company_name: str, url: str) -> bool:
    """Does the web address carry a distinctive word of the company's name?
    "Kelterei Muster GmbH" -> kelterei-muster.de yes; a directory, a news
    site or a parent group's site (example-group.com) no."""
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    labels = host.split(".")
    core = re.sub(r"[^a-z0-9]", "", "".join(labels[:-1]) if len(labels) > 1 else host)
    first = labels[0] if labels else ""
    if not core:
        return False
    for spelling in _ADDRESS_SPELLINGS:
        name = company_name.translate(spelling)
        tokens = [t for t in name_tokens(name) if t not in _NOT_DISTINCTIVE]
        if any(len(t) >= 4 and t in core for t in tokens):
            return True
        # Short names only as the whole first part: "ABC Muster" -> abc.de, abc-muster.de
        if any(len(t) == 3 and re.fullmatch(rf"{re.escape(t)}(?:[-\d].*)?", first) for t in tokens):
            return True
        every = words(name)
        if len("".join(every[:2])) >= 5 and "".join(every[:2]) in core and not set(every[:2]) <= _NOT_DISTINCTIVE | _GENERIC_NAME_WORDS:
            return True
    return False


def name_on_site(company_name: str, url: str | None, text: str) -> bool | None:
    """None when it can't be judged: the name is only generic words, or the
    name and the page are written in different scripts."""
    host = re.sub(r"[^a-z0-9]", "", (urlparse(url or "").hostname or "").lower().removeprefix("www."))
    every = words(company_name)
    tokens = name_tokens(company_name)
    page_words = words(text)
    if not every:
        return None
    if not tokens:
        phrase = " ".join(every[:3])
        return True if len(every) >= 2 and phrase in " ".join(page_words) else None
    if any(len(t) >= 4 and t in host for t in tokens) or (len("".join(every[:2])) >= 5 and "".join(every[:2]) in host):
        return True
    # Initials in the address: "Punjab Agro Industries Corp" -> paic.gov.in
    initials = "".join(w[0] for w in every)
    if len(initials) >= 3 and host.startswith(initials[:4]):
        return True
    have = set(page_words)
    found = sum(1 for t in tokens if t in have)
    if found * 2 >= len(tokens) and found:
        return True
    latin_name = all(t.isascii() for t in tokens)
    latin_page = sum(1 for w in page_words[:400] if w.isascii()) >= len(page_words[:400]) * 0.5
    return False if latin_name == latin_page else None
