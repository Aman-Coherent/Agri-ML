"""
All Pydantic schemas shared across the pipeline: URL reading results, the two
answers the LLM gives per company (the facts its source states, then the
roles those facts show), and the resolved result that is stored and exported.

Two rules are enforced here in code, not just asked for in the prompt:
  - roles and entities can only come from the user's list (backend/taxonomy);
  - a product, service or activity is only kept when core/evidence.py finds it
    in the source text, and a role only when such a fact supports it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema  # filled in by code: never shown to the AI

from backend.core.evidence import SourceIndex, key_stems, says_nothing
from backend.core.taxonomy import Role, Taxonomy, get_taxonomy


# ─────────────────────────── URL reading ───────────────────────────

class UrlReadSource(str, Enum):
    DIRECT_FETCH = "direct_fetch"  # our own homepage(+product pages) fetch - the fast, free default
    JINA_READER = "jina_reader"
    COMPOUND_BETA = "compound_beta"  # Groq browser_search on the URL: an AI's report, not the page itself
    WEB_SEARCH = "web_search"  # Groq browser_search on name + location: an AI's report
    NAME_LOCATION = "name_location"  # nothing could be read
    NONE = "none"


# Sources whose text is the company's own page (the rest is an AI's report).
WEBSITE_SOURCES = (UrlReadSource.DIRECT_FETCH, UrlReadSource.JINA_READER)


class SourcePage(BaseModel):
    url: str | None = None
    text: str


class UrlReadResult(BaseModel):
    pages: list[SourcePage] = Field(default_factory=list)
    source: UrlReadSource = UrlReadSource.NONE
    success: bool = False
    token_estimate: int = 0
    error: str | None = None
    from_cache: bool = False
    # Is the company's name on the site (or in its address)? None = can't tell.
    name_on_site: bool | None = None
    # The free web search was busy: look again later instead of giving up.
    search_busy: bool = False

    @property
    def markdown(self) -> str:
        if len(self.pages) <= 1:
            return self.pages[0].text if self.pages else ""
        return "\n\n".join(f"[PAGE {p.url or n}]\n{p.text}" for n, p in enumerate(self.pages, start=1))

    @property
    def url(self) -> str | None:
        """Where the text came from (the page itself, after redirects)."""
        return next((p.url for p in self.pages if p.url), None)

    def index(self) -> SourceIndex:
        return SourceIndex([(p.url, p.text) for p in self.pages])

    def shortened(self, share: float) -> "UrlReadResult":
        """Every page cut to its first `share` (for a model that can't take all)."""
        if share >= 1:
            return self
        return self.model_copy(
            update={"pages": [SourcePage(url=p.url, text=p.text[: int(len(p.text) * share)]) for p in self.pages]}
        )


# ─────────────────────── Question 1: the facts ───────────────────────
#
# There is no minimum number of products: fewer, true ones are the goal.

MAX_PRODUCTS = 50
MAX_ACTIVITIES = 8
MAX_NAME_CHARS = 100

# Placeholder product names weaker models emit instead of real ones,
# e.g. "Herbicide XYZ", "Insecticide ABC", "Product 1", "Brand X".
_PLACEHOLDER_RE = re.compile(
    r"\b(?:XYZ|ABC|DEF|PQR|Lorem|Ipsum|TBD|N/?A)\b|\b(?:product|brand|item|model|variety)\s+(?:[A-Z]|\d{1,2})$",
    re.I,
)
# "Herbicides (e.g. glyphosate)" / "Tools, such as spades" -> the part before.
_EXAMPLES_RE = re.compile(r"\s*[(,;:-]*\s*\b(?:e\.?\s?g\.?|i\.?\s?e\.?|such as|including|etc\.?)(?=[\s,:)]|$).*$", re.I)
_SERVICE_RE = re.compile(
    r"\b(?:services?|repairs?|servicing|consult(?:ing|ancy|ation)|installations?|hire|rentals?|training|"
    r"maintenance|testing|delivery|advice|advisory|courses?|insurance|loans?)$",
    re.I,
)


def clean_product_name(name: str) -> str:
    name = _EXAMPLES_RE.sub("", " ".join(name.split()))
    return name.strip(" ,;:-–—.*")


class Activity(BaseModel):
    what: str = Field(description="What the company itself does, in English, max 10 words, e.g. 'makes cattle feed', 'runs cold stores', 'exports fresh onions'.")
    quote: str = Field(description="Exact words copied from the source (original language, max 12 words) that say so.")
    proof_text: SkipJsonSchema[str] = ""

    @field_validator("what", "quote", mode="before")
    @classmethod
    def _as_str(cls, v):
        return "" if v is None else str(v).strip()


class ProductItem(BaseModel):
    name: str = Field(description="Product or service name. ALWAYS in English, also when the source is not.")
    kind: Literal["product", "service"] = "product"
    quote: str = Field(
        default="",
        description="Exact words copied from the source (original language, max 8 words). "
        "'' when `name` is already word for word in the source.",
    )
    proof_text: SkipJsonSchema[str] = ""
    proof_url: SkipJsonSchema[str | None] = None
    foreign: SkipJsonSchema[bool] = False  # name copied from a non-English page

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, v):
        # "Product", "SERVICE", "services", "solution" ... -> product | service
        return "service" if "serv" in str(v).lower() else "product"

    @field_validator("quote", mode="before")
    @classmethod
    def _as_str(cls, v):
        return "" if v is None else str(v).strip()


class CompanyFacts(BaseModel):
    source_is_company: bool = Field(
        default=True,
        description="false if the source text is not really about this company (see SOURCE OF TRUTH), else true.",
    )
    description: str = Field(default="", description="Company description, following the DESCRIPTION rules.")
    activities: list[Activity] = Field(default_factory=list)
    products: list[ProductItem] = Field(default_factory=list)
    # Products the AI gave that could not be found in the source (for logs/tests).
    dropped: SkipJsonSchema[list[str]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _tolerate_small_mistakes(cls, data):
        """Harmless shape mistakes of smaller models, fixed instead of
        burning a retry: text given as a list of sentences, a product given
        as plain text, one malformed item in a list."""
        if not isinstance(data, dict):
            return data
        if isinstance(data.get("description"), list):
            data["description"] = " ".join(str(x) for x in data["description"])
        elif data.get("description") is None:
            data["description"] = ""
        data["products"] = [
            {"name": p} if isinstance(p, str) else p
            for p in data.get("products") or []
            if isinstance(p, str) or (isinstance(p, dict) and p.get("name"))
        ]
        data["activities"] = [
            {"what": x.get("what"), "quote": x.get("quote")}
            for x in data.get("activities") or []
            if isinstance(x, dict) and x.get("what")
        ]
        data.pop("dropped", None)
        return data

    @model_validator(mode="after")
    def _keep_only_what_is_proven(self, info: ValidationInfo) -> "CompanyFacts":
        """Validation context: {"source": SourceIndex, "final_attempt": bool}.

        Everything that can't be proven is dropped silently - a retry costs a
        whole extra call. The one thing worth a retry: the AI listed several
        products and NOT ONE is in the source (it answered from imagination)."""
        context = info.context or {}
        source: SourceIndex | None = context.get("source")
        if source is None or not self.source_is_company:
            self.activities, self.products = [], []
            return self

        seen: set[frozenset[str]] = set()
        products: list[ProductItem] = []
        for p in self.products:
            name = clean_product_name(p.name)
            if len(name) < 2 or says_nothing(name) or _PLACEHOLDER_RE.search(name):
                continue
            proof = source.find_product(name, p.quote)
            if proof is None:
                self.dropped.append(name)
                continue
            name = clean_product_name(proof.name or name)
            key = frozenset(key_stems(name))
            if not key or key in seen or len(name) > MAX_NAME_CHARS:
                continue
            seen.add(key)
            name = name[:1].upper() + name[1:]
            products.append(
                ProductItem(
                    name=name,
                    kind="service" if _SERVICE_RE.search(name) else p.kind,
                    quote=p.quote, proof_text=proof.text, proof_url=proof.url, foreign=proof.foreign,
                )
            )

        if len(self.dropped) >= 3 and not products and not context.get("final_attempt"):
            raise ValueError(
                "none of these products/services is named in the source text: "
                f"{self.dropped[:8]}. List only what the source text itself names, in its own words, "
                "or return an empty products list"
            )
        self.products = products[:MAX_PRODUCTS]

        activities = []
        for x in self.activities[:MAX_ACTIVITIES]:
            proof = source.find_quote(x.quote) if len(x.quote.split()) >= 2 or source.has_foreign_page else None
            if proof:
                activities.append(Activity(what=x.what, quote=x.quote, proof_text=proof.text))
        self.activities = activities
        return self


# ─────────────────────── Question 2: the roles ───────────────────────

class RoleCheck(BaseModel):
    role_id: int = Field(description="Number of the role in the ROLE LIST.")
    role: str = Field(default="", description="Its name, copied from the ROLE LIST.")
    because: str = Field(default="", description="What the facts say, max 10 words.")
    fits: bool
    business_types: list[str] = Field(
        default_factory=list,
        description="Only the option(s) of that role's code that the facts show. [] if they don't say.",
    )
    facts: list[int] = Field(
        default_factory=list, description="Numbers of ALL facts that belong to this role (products included)."
    )

    @field_validator("role_id", mode="before")
    @classmethod
    def _plain_id(cls, v):
        # "R12" / "12" / 12 -> 12
        return v.strip().lstrip("Rr#") if isinstance(v, str) else v

    @field_validator("facts", mode="before")
    @classmethod
    def _numbers(cls, v):
        v = v if isinstance(v, list) else [v]
        return [int(x) for x in (str(x).strip(" FfNn#.") for x in v) if x.isdigit()]

    @field_validator("business_types", mode="before")
    @classmethod
    def _list(cls, v):
        return [str(x) for x in v] if isinstance(v, list) else [v] if isinstance(v, str) and v else []


class RoleChecks(BaseModel):
    checks: list[RoleCheck] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _drop_malformed(cls, data):
        """One unusable entry must not cost the whole answer."""
        if isinstance(data, dict):
            data["checks"] = [
                c for c in data.get("checks") or []
                if isinstance(c, dict) and str(c.get("role_id", "")).strip(" Rr#").isdigit() and isinstance(c.get("fits"), bool)
            ]
        return data


@dataclass(frozen=True)
class RoleMatch:
    role: Role
    business_types: list[str]
    facts: frozenset[int]  # numbers of the facts that show it


def _plain(name: str) -> str:
    name = re.sub(r"\((?:M|3PM|EI|D|F|R|B|SP|G|EI\+D)\)\s*$", "", name.strip())  # the code after it
    return re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def _role_meant(check: RoleCheck, taxonomy: Taxonomy) -> Role | None:
    """Number and name must agree. AIs mix up numbers more than names, so a
    name that exists exactly once in the list wins over a different number."""
    by_number, name = taxonomy.by_id.get(check.role_id), _plain(check.role)
    if by_number and (not name or _plain(by_number.name).startswith(name) or name.startswith(_plain(by_number.name))):
        return by_number
    same_name = [r for r in taxonomy.roles if _plain(r.name) == name]
    return same_name[0] if len(same_name) == 1 else None


def proven_roles(answer: RoleChecks, n_facts: int) -> list[RoleMatch]:
    """The roles to keep: in the user's list, judged to fit, and supported by
    at least one of the `n_facts` proven facts."""
    taxonomy = get_taxonomy()
    kept: dict[int, RoleMatch] = {}
    for check in answer.checks:
        role = _role_meant(check, taxonomy)
        facts = frozenset(n for n in check.facts if 1 <= n <= n_facts)
        if not check.fits or role is None or not facts:
            continue
        allowed = {o.lower(): o for o in role.business_types_allowed}
        chosen = [allowed[b.strip().lower()] for b in check.business_types if b.strip().lower() in allowed]
        if not chosen:
            # Only facts: a role with one possible type, or a type that is
            # in the role's own name ("Seed Distributor" is a Distributor).
            in_name = [o for o in role.business_types_allowed if re.search(rf"\b{re.escape(o)}\b", role.name, re.I)]
            if len(role.business_types_allowed) == 1:
                chosen = list(role.business_types_allowed)
            elif len(in_name) == 1:
                chosen = in_name
        if before := kept.get(role.id):
            chosen, facts = [*before.business_types, *chosen], before.facts | facts
        kept[role.id] = RoleMatch(role=role, business_types=list(dict.fromkeys(chosen)), facts=facts)
    return list(kept.values())


# ─────────────────────── Resolved result (stored / exported) ───────────────────────

class ResolvedRole(BaseModel):
    role_id: int
    group: str
    entity: str
    role: str
    business_types: list[str]
    note: str = ""  # the source's own words that show this role


class ResolvedProduct(BaseModel):
    name: str
    kind: str  # product | service
    source: str  # website | web_search
    role_id: int | None = None  # None: no listed role fits
    proof_text: str = ""
    proof_url: str | None = None


def confidence_level(url_read: UrlReadResult, proven: int) -> str:
    """Worked out from the evidence, never from the AI's own opinion:
    High    the company's own site, its name is on it, 3+ proven products
    Medium  the company's own site with something proven
    Low     everything else (web search reports, sites naming no product)"""
    if url_read.source in WEBSITE_SOURCES and proven:
        return "High" if proven >= 3 and url_read.name_on_site else "Medium"
    return "Low"


class AgriProfile(BaseModel):
    description: str
    confidence: str  # High | Medium | Low
    roles: list[ResolvedRole]
    products: list[ResolvedProduct]

    def summary_label(self) -> str:
        return roles_label([(r.entity, r.role) for r in self.roles])


def roles_label(pairs: list[tuple[str, str]]) -> str:
    """Short one-line label for the companies table, e.g.
    'Seeds & biologicals: Seed Distributor, Seed Importer / Exporter · Fertilizers: ...'."""
    by_entity: dict[str, list[str]] = {}
    for entity, role in pairs:
        by_entity.setdefault(entity, []).append(role)
    return " · ".join(f"{e}: {', '.join(rs)}" for e, rs in by_entity.items())[:500]


# ─────────────────────────── Pipeline result ───────────────────────────

# Project/Job `mode` of the Description Finder section: only a company
# description is written (core/description_writer.py). Every other mode runs
# the full agriculture analysis.
DESCRIPTION_MODE = "description"


class CompanyResult(BaseModel):
    company_id: str
    native_id: str | None = None
    company_name: str
    location: str | None = None
    url: str | None = None

    url_read: UrlReadResult
    profile: AgriProfile | None = None  # roles + products analysis
    description: str | None = None  # Description Finder (DESCRIPTION_MODE)

    success: bool = True
    # Nothing trustworthy could be read: no roles, no products, no guesses.
    needs_source: bool = False
    error: str | None = None
    processing_time_ms: int = 0


# ─────────────────────────── SSE events ───────────────────────────

class SSEEventType(str, Enum):
    PROGRESS = "progress"
    COMPANY_DONE = "company_done"
    COMPANY_FAILED = "company_failed"
    STATUS_CHANGE = "status_change"
    LOG = "log"
    COMPLETE = "complete"
    ERROR = "error"


class SSEEvent(BaseModel):
    event: SSEEventType
    job_id: str
    data: dict
    seq: int = 0
