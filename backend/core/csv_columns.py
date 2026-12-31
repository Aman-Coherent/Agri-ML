"""
CSV header detection used by routers/projects.py - suggests which columns of
an arbitrary company list hold the company name, website, location and
native/lead id. The user confirms the suggestion before the import.
"""
from __future__ import annotations

import re

# Real-world company lists rarely use our exact internal field names, so we
# fuzzy-match a wide range of common header variants instead of requiring an
# exact "company_name" / "location" / "url" header. Order matters: aliases
# are tried in this priority order for exact matches first, then substring
# matches, so the most specific/common variant wins over a looser guess.
COMPANY_NAME_ALIASES = [
    "company_name", "companyname", "company", "business_name", "businessname",
    "business", "trading_name", "organization_name", "organisation_name", "organization",
    "organisation", "org_name", "orgname", "supplier_name", "suppliername",
    "supplier", "firm_name", "firmname", "firm", "vendor_name", "vendorname",
    "vendor", "manufacturer_name", "manufacturer", "client_name", "clientname",
    "client", "account_name", "accountname", "entity_name", "name",
]
URL_ALIASES = [
    "url", "website", "website_url", "web_site", "site", "domain", "homepage",
    "home_page", "web_page", "webpage", "link", "company_url", "company_website",
    "web_address", "www",
]
LOCATION_ALIASES = [
    "location", "address", "full_address", "fulladdress", "mailing_address",
    "hq_location", "headquarters", "hq", "city", "town", "state", "province",
    "region", "country", "county", "district", "postcode", "zip", "pincode", "location_name", "city_country",
]

# A column whose normalized name contains one of these tokens holds
# metadata ABOUT the data (a count, id, flag, ...) rather than the data
# itself — even if it also happens to contain an alias as a substring. A
# real-world export can easily have a "location_count" or "location_entries"
# column sitting right next to "main_city"/"main_state"/"main_country"; the
# loose `alias in norm` substring check below would otherwise happily fold
# that integer into the combined location string (e.g. "Paris, France, 1").
# This only guards the fuzzy substring fallback — an exact alias match is
# still always accepted, since a column literally named e.g. "location" is
# unambiguous regardless.
_METADATA_TOKENS = {
    "count", "counts", "id", "ids", "num", "number", "numbers", "total",
    "totals", "qty", "quantity", "flag", "flags", "entries", "entry",
    "index", "idx", "amount", "amounts", "size", "length", "len",
}


# The user's own record id, carried into every export. Exact names first (in
# priority order), then any header combining an id-ish token with one of the
# id-owner words below (e.g. "Lead No", "CRM Record ID", "native_lead_id").
NATIVE_ID_ALIASES = [
    "native_id", "nativeid", "native", "lead_id", "leadid", "lead", "record_id",
    "recordid", "crm_id", "crmid", "company_id", "companyid", "account_id",
    "accountid", "customer_id", "customerid", "client_id", "clientid",
    "unique_id", "uniqueid", "external_id", "externalid", "reference_id", "ref_id",
    "uid", "id",
]
_ID_OWNER_TOKENS = {"native", "lead", "record", "crm", "company", "account", "customer", "client", "unique", "external", "ref", "reference"}
_ID_TOKENS = {"id", "no", "number", "num", "code"}


def resolve_native_id_column(fieldnames: list[str]) -> str | None:
    normalized = [(h, normalize_header(h)) for h in fieldnames]
    for alias in NATIVE_ID_ALIASES:
        for orig, norm in normalized:
            if norm == alias:
                return orig
    for orig, norm in normalized:
        tokens = set(norm.split("_"))
        squashed = norm.replace("_", "")
        if (tokens & _ID_OWNER_TOKENS and tokens & _ID_TOKENS) or any(
            squashed == f"{owner}{idt}" for owner in _ID_OWNER_TOKENS for idt in _ID_TOKENS
        ):
            return orig
    return None


def normalize_header(header: str) -> str:
    header = header.strip().lower()
    header = re.sub(r"[^a-z0-9]+", "_", header)
    return header.strip("_")


# Headers that look like an alias but hold something else. "Email Address" is
# not an address, "LinkedIn URL" is not the website, "Business Type" is not
# the business, "Regional Manager" is not the region.
_NOT_LOCATION = {"email", "mail", "e", "web", "website", "url", "ip", "phone", "mobile", "tel", "fax", "contact", "manager", "person", "owner", "director", "title", "status", "statement", "code"}
_NOT_WEBSITE = {"linkedin", "facebook", "twitter", "instagram", "youtube", "tiktok", "email", "mail", "status", "source", "title", "manager", "visited", "logo", "image", "job"}
_NOT_COMPANY = {"type", "types", "category", "email", "mail", "phone", "mobile", "tel", "website", "url", "web", "address", "city", "state", "country", "status", "size", "description", "industry", "sector", "contact", "person", "owner", "date", "registration", "turnover", "revenue", "employees", "first", "last", "sur", "middle", "user", "file", "product", "profile", "nature", "about", "linkedin"}
_EMAIL_TOKENS = {"email", "emails", "mail", "emailid", "emailaddress"}


def email_columns(fieldnames: list[str]) -> list[str]:
    return [h for h in fieldnames if set(normalize_header(h).split("_")) & _EMAIL_TOKENS or "e_mail" in normalize_header(h)]


def resolve_columns(fieldnames: list[str]) -> tuple[str | None, str | None, list[str], str | None]:
    """
    Suggests (company_name_column, url_column, location_columns,
    native_id_column) for a CSV's headers. Only a suggestion: the user
    confirms or changes it before anything is imported (routers/projects.py).

    `location_columns` can be several headers (separate City/State/Country
    columns), combined into one text per row. The id column is resolved first
    and taken out of the pool so "Company ID" can never be the company name.
    """
    id_col = resolve_native_id_column(fieldnames)
    pool = [(h, normalize_header(h)) for h in fieldnames if h != id_col]

    def matches(alias: str, norm: str, excluded: set[str]) -> bool:
        """The alias as whole words: "city" is in "main_city" but not in
        "electricity", "state" not in "estate_manager"."""
        tokens = norm.split("_")
        if not norm or set(tokens) & (_METADATA_TOKENS | excluded):
            return False
        return f"_{alias}_" in f"_{norm}_" or "".join(tokens) == alias.replace("_", "")

    def take(aliases: list[str], excluded: set[str]) -> str | None:
        for test in (lambda alias, norm: norm == alias, lambda alias, norm: matches(alias, norm, excluded)):
            for alias in aliases:
                for i, (orig, norm) in enumerate(pool):
                    if test(alias, norm):
                        return pool.pop(i)[0]
        return None

    company_col = take(COMPANY_NAME_ALIASES, _NOT_COMPANY)
    url_col = take(URL_ALIASES, _NOT_WEBSITE)
    # In the CSV's own left-to-right order, so "City, State, Country" reads
    # naturally.
    location_cols = [
        orig for orig, norm in pool
        if norm in LOCATION_ALIASES or any(matches(alias, norm, _NOT_LOCATION) for alias in LOCATION_ALIASES)
    ]
    return company_col, url_col, location_cols, id_col
