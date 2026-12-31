"""
The agriculture entity/role taxonomy every company is classified against.

Source of truth: backend/taxonomy/entities_and_roles.csv (columns Group,
Entity, Role, Code, Business type allowed). Each row gets a stable numeric
id = its 1-based row position, and the LLM answers with those ids instead of
names - the exact role/entity/group names are then looked up here, so the
output can never contain a misspelled or paraphrased role.

"Business type allowed" is a group of options, e.g. "Exporter / Importer" or
"Distributor / Wholesaler / Trader / Supplier" (or "A + B" for roles that
combine two groups). The LLM must write only the option(s) that actually
apply to the company - e.g. just "Importer" - never the whole group.
"""
from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

TAXONOMY_CSV = Path(__file__).resolve().parent.parent / "taxonomy" / "entities_and_roles.csv"


@dataclass(frozen=True)
class Role:
    id: int
    group: str
    entity: str
    name: str
    code: str
    business_types_allowed: tuple[str, ...]  # individual options, e.g. ("Exporter", "Importer")


def split_business_types(allowed: str) -> tuple[str, ...]:
    """'Exporter / Importer + Distributor / Wholesaler' -> ('Exporter',
    'Importer', 'Distributor', 'Wholesaler'). Empty string -> ()."""
    options: list[str] = []
    for part in allowed.split("+"):
        for option in part.split("/"):
            option = option.strip()
            if option and option not in options:
                options.append(option)
    return tuple(options)


@dataclass(frozen=True)
class Taxonomy:
    roles: tuple[Role, ...]
    version: str  # short content hash - changes whenever the CSV changes

    @property
    def by_id(self) -> dict[int, Role]:
        return {r.id: r for r in self.roles}

    def code_legend(self) -> dict[str, tuple[str, ...]]:
        legend: dict[str, tuple[str, ...]] = {}
        for r in self.roles:
            legend.setdefault(r.code, r.business_types_allowed)
        return legend

    def legend(self) -> str:
        lines = []
        for code, options in self.code_legend().items():
            if code and options:
                lines.append(f"  {code} = {' | '.join(options)}")
        return "\n".join([*lines, "  G or no code = no business type (leave business_types empty)"])


def render_roles(roles: list[Role] | tuple[Role, ...]) -> str:
    """"Entity: <id> <role name> (<code>); ..." - one line per entity."""
    by_entity: dict[str, list[Role]] = {}
    for r in roles:
        by_entity.setdefault(r.entity, []).append(r)
    return "\n".join(
        f"{entity}: " + "; ".join(f"{r.id} {r.name}" + (f" ({r.code})" if r.code else "") for r in group)
        for entity, group in by_entity.items()
    )


@lru_cache
def get_taxonomy(path: Path = TAXONOMY_CSV) -> Taxonomy:
    raw = path.read_bytes()
    rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
    roles = tuple(
        Role(
            id=i,
            group=row["Group"].strip(),
            entity=row["Entity"].strip(),
            name=row["Role"].strip(),
            code=(row.get("Code") or "").strip(),
            business_types_allowed=split_business_types(row.get("Business type allowed") or ""),
        )
        for i, row in enumerate(rows, start=1)
    )
    if not roles:
        raise RuntimeError(f"Taxonomy file {path} has no rows")
    return Taxonomy(roles=roles, version=hashlib.sha256(raw).hexdigest()[:10])
