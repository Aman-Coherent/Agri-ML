from backend.core import agri_analyzer as aa
from backend.core.agri_analyzer import _resolve
from backend.core.entity_words import _RES, possible_roles
from backend.core.models import (
    CompanyFacts, RoleChecks, SourcePage, UrlReadResult, UrlReadSource, confidence_level, proven_roles,
)
from backend.core.taxonomy import get_taxonomy

import pytest
from pydantic import ValidationError

TEXT = """Dalton Seeds
Dalton Seeds is a seed company in the heart of Lincolnshire and we produce hybrid maize seed for farmers.
- Hybrid maize seed
- Grass seed mixtures
- Soil testing
We distribute seeds across the UK."""
READ = UrlReadResult(
    pages=[SourcePage(url="https://dalton.test/products", text=TEXT)], source=UrlReadSource.DIRECT_FETCH, success=True, name_on_site=True
)
TAX = get_taxonomy()
SEED = next(r for r in TAX.roles if r.name == "Seed Company / Seed Producer")
BANK = next(r for r in TAX.roles if "bank" in r.name.lower())


def check(final=False, **data):
    return CompanyFacts.model_validate(data, context={"source": READ.index(), "final_attempt": final})


def test_only_proven_products_survive_and_nothing_is_padded():
    a = check(
        products=[{"name": "Hybrid maize seeds"}, {"name": "Grass seed mixtures"}, {"name": "Urea fertilizer"}, {"name": "Drip irrigation"}],
    )
    assert [p.name for p in a.products] == ["Hybrid maize seeds", "Grass seed mixtures"]
    assert a.dropped == ["Urea fertilizer", "Drip irrigation"]
    assert all(p.proof_text and p.proof_url == "https://dalton.test/products" for p in a.products)


def test_activities_need_their_words_in_the_source():
    a = check(activities=[
        {"what": "produces maize seed", "quote": "we produce hybrid maize seed"},
        {"what": "gives crop loans", "quote": "gives crop loans to farmers"}, {"what": "sells", "quote": ""}, "nonsense",
    ])
    assert [(x.what, "heart of Lincolnshire" in x.proof_text) for x in a.activities] == [("produces maize seed", True)]


def roles(*checks, facts=3):
    return [m.role.id for m in proven_roles(RoleChecks.model_validate({"checks": list(checks)}), facts)]


def test_roles_come_only_from_the_list():
    assert roles({"role_id": 99999, "role": "Seed Wizard", "fits": True, "facts": [1]}) == []
    assert roles({"role_id": f"R{SEED.id}", "role": SEED.name, "fits": True, "facts": ["1"]}) == [SEED.id]
    assert roles({"role_id": "N1", "role": "Seed Wizard", "fits": True, "facts": [1]}, "nonsense", {"role_id": 1}) == []


def test_a_role_needs_a_proven_fact_and_a_yes():
    assert roles({"role_id": SEED.id, "role": SEED.name, "fits": False, "facts": [1]}) == []
    assert roles({"role_id": SEED.id, "role": SEED.name, "fits": True, "facts": []}) == []
    assert roles({"role_id": SEED.id, "role": SEED.name, "fits": True, "facts": [9]}) == []  # there is no fact 9


def test_number_and_name_of_a_role_must_agree():
    """Small models mix up the numbers: the name counts, if it is in the list once."""
    assert roles({"role_id": BANK.id, "role": SEED.name, "fits": True, "facts": [1]}) == [SEED.id]
    assert roles({"role_id": BANK.id, "role": "Aqua Brand", "fits": True, "facts": [1]}) == []  # in the list twice
    assert roles({"role_id": BANK.id, "role": "Seed Wizard", "fits": True, "facts": [1]}) == []
    long = next(r for r in TAX.roles if "i.e." in r.name)
    assert roles({"role_id": long.id, "role": long.name.split(",")[0], "fits": True, "facts": [1]}) == [long.id]


def test_business_types_are_only_those_of_the_role():
    importer = next(r for r in TAX.roles if r.name == "Seed Importer / Exporter")
    def types(r, *given):
        return proven_roles(RoleChecks.model_validate({"checks": [{"role_id": r.id, "role": r.name, "fits": True, "facts": [1], "business_types": list(given)}]}), 1)[0].business_types
    assert types(importer, "importer", "Retailer") == ["Importer"]
    assert types(importer) == [] and types(SEED) == ["Manufacturer"]


def ai(monkeypatch, *answers):
    """`answers`: what the AI says, question by question. Returns the questions."""
    asked, left = [], list(answers)

    async def answer(router, model, messages, schema_cls, validation_context=None, **kw):
        asked.append(messages[1]["content"])
        data = left.pop(0)
        if isinstance(data, Exception):
            raise data
        return schema_cls.model_validate(data, context=validation_context)

    from backend.core import structured_output
    monkeypatch.setattr(structured_output, "generate_structured", answer)
    monkeypatch.setattr(aa, "generate_structured", answer)
    return asked


FACTS = {
    "source_is_company": True, "description": "Dalton Seeds is a seed company.",
    "activities": [{"what": "produces maize seed", "quote": "we produce hybrid maize seed"}],
    "products": [{"name": "Hybrid maize seed"}, {"name": "Soil testing", "kind": "service"}, {"name": "Tractors"}],
}


async def test_two_questions_give_roles_with_their_proof_and_products(monkeypatch):
    asked = ai(monkeypatch, FACTS, {"checks": [
        {"role_id": SEED.id, "role": SEED.name, "fits": True, "facts": [1, 2]},
        {"role_id": BANK.id, "role": BANK.name, "fits": False, "facts": [1]},
    ]})
    p = await aa.analyze_company(None, "Dalton Seeds", "Leeds", "https://dalton.test", READ)
    assert [(r.role, r.entity, r.business_types) for r in p.roles] == [(SEED.name, SEED.entity, ["Manufacturer"])]
    assert "we produce hybrid maize seed" in p.roles[0].note
    assert [(x.name, x.role_id) for x in p.products] == [("Hybrid maize seed", SEED.id), ("Soil testing", None)]
    assert SEED.name in asked[1] and BANK.name not in asked[1] and SEED.name not in asked[0] + aa._facts_prompt()
    assert "1. produces maize seed" in asked[1] and "3. Soil testing" in asked[1] and "Tractors" not in asked[1]
    allowed = {(r.group, r.entity, r.name) for r in TAX.roles}
    assert all((r.group, r.entity, r.role) in allowed for r in p.roles)


async def test_no_answer_about_roles_means_no_role_but_keeps_the_products(monkeypatch):
    ai(monkeypatch, FACTS, RuntimeError("invalid answer"))
    p = await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, READ)
    assert p.roles == [] and len(p.products) == 2


async def test_no_second_question_for_a_company_that_never_mentions_farming(monkeypatch):
    """Found in a live test: a shop-front maker labelled as an agri manufacturer."""
    text = "We manufacture aluminium shop fronts and door fittings for shops."
    read = UrlReadResult(pages=[SourcePage(url="https://x.test", text=text)], source=UrlReadSource.DIRECT_FETCH, success=True)
    asked = ai(monkeypatch, {"description": "X is a shop-front maker.", "products": [{"name": "aluminium shop fronts"}],
                             "activities": [{"what": "makes shop fronts", "quote": "We manufacture aluminium shop fronts"}]})
    p = await aa.analyze_company(None, "X", None, None, read)
    assert len(asked) == 1 and p.roles == [] and [x.name for x in p.products] == ["Aluminium shop fronts"]


async def test_page_about_another_company_gives_nothing(monkeypatch):
    ai(monkeypatch, {"source_is_company": False})
    assert await aa.analyze_company(None, "Dalton Seeds", None, None, READ) is None


@pytest.mark.parametrize("facts,role", [
    ("It runs cold stores for frozen goods", "Cold Storage Operator"), ("imports green coffee", "Agri Commodity Importer"),
    ("landscape design and garden care", "Landscaping Contractor"), ("cooperative of tomato producers", "Farmer Producer Organisation, FPO"),
    ("grafting of vine rootstocks", "Nursery / Plant Propagator"), ("makes cattle feed", "Compound Feed Manufacturer"),
    ("processes frozen shrimps", "Seafood Processor"), ("sells tractors and spare parts", "Authorised Tractor / Machinery Dealer"),
    ("state bank giving crop loans", "Agri Lending Bank"), ("drone spraying", "Drone Spraying Service Provider"),
])
def test_the_right_role_is_among_those_offered(facts, role):
    """A cold store once got no role because the AI overlooked it in 240."""
    offered = [r.name for r in possible_roles(facts)]
    assert role in offered and len(offered) < 130


def test_every_entity_of_the_list_can_be_offered():
    assert {r.entity for r in TAX.roles} == set(_RES)
    assert possible_roles("wedding photographer") == []


def test_no_activity_and_no_product_is_a_valid_answer():
    a = check(activities=[], products=[], description="Dalton Seeds is a seed company.")
    assert a.activities == [] and a.products == []


def test_all_invented_is_asked_again_then_dropped():
    made_up = [{"name": n} for n in ("Urea", "Tractors", "Pesticides")]
    with pytest.raises(ValidationError, match="none of these"):
        check(products=made_up)
    assert check(final=True, products=made_up).products == []


def test_wrong_site_keeps_nothing():
    a = check(source_is_company=False, activities=[{"what": "x", "quote": "we produce"}], products=[{"name": "Soil testing"}])
    assert not a.source_is_company and a.activities == [] and a.products == []


def test_near_duplicates_and_example_lists():
    a = check(products=[{"name": "Grass seed mixtures (e.g. ryegrass)"}, {"name": "Grass Seed Mixture"}, "Soil testing services"])
    assert [p.name for p in a.products] == ["Grass seed mixtures", "Soil testing services"]


def test_confidence_comes_from_the_evidence():
    assert confidence_level(READ, 3) == "High"
    assert confidence_level(READ, 1) == "Medium"
    assert confidence_level(READ.model_copy(update={"name_on_site": False}), 9) == "Medium"
    assert confidence_level(READ.model_copy(update={"source": UrlReadSource.WEB_SEARCH}), 9) == "Low"
    assert confidence_level(READ, 0) == "Low"


def test_hedged_description_falls_back_to_checked_facts():
    a = check(products=[{"name": "Soil testing"}, {"name": "Hybrid maize seed"}], description="It appears to be a trading firm.")
    assert _resolve(a, [], "Dalton Seeds", "Leeds, x@y.com", READ).description == (
        "Dalton Seeds is a company based in Leeds. It offers Soil testing and Hybrid maize seed."
    )


def analyse(text, **data):
    source = UrlReadResult(pages=[SourcePage(url="https://x.test", text=text)], source=UrlReadSource.DIRECT_FETCH, success=True)
    return CompanyFacts.model_validate(data, context={"source": source.index()})


def test_names_copied_from_a_foreign_page_are_marked_for_translation():
    german = "Frischwasserstationen und Schichtenspeicher\n" + "Wir fertigen seit vielen Jahren Anlagen und Speicher für Warmwasser in Ehingen. " * 4
    a = analyse(german, products=[{"name": "Frischwasserstationen"}, {"name": "Stratified tanks", "quote": "Schichtenspeicher"}])
    assert [(p.name, p.foreign) for p in a.products] == [("Frischwasserstationen", True), ("Stratified tanks", False)]
    assert not any(p.foreign for p in check(products=[{"name": "Soil testing"}]).products)


def test_web_search_proof_has_the_items_own_link():
    a = analyse("- Mops | https://shop.test/mops |\n- Dustbin – https://shop.test/dustbin\nMade for the farm and the garden.", products=[{"name": "Mops"}, {"name": "Dustbin"}])
    assert [(p.proof_text, p.proof_url) for p in a.products] == [("Mops", "https://shop.test/mops"), ("Dustbin", "https://shop.test/dustbin")]


@pytest.mark.parametrize("location,want", [
    ("Noida, Uttar Pradesh, India, Noida, uttar pradesh, India", "X is a company based in Noida, Uttar Pradesh, India."),
    ("Boppstr. 10, Berlin, Germany", "X is a company located at Boppstr. 10, Berlin, Germany."),
    ("a@b.com", "X is a company."), (None, "X is a company."),
])
def test_basic_description_python_and_sql_agree(location, want):
    import duckdb

    from backend.core.description_writer import basic_description
    from backend.storage.duckdb_queries import _BASIC_DESCRIPTION_SQL
    assert basic_description("X", location) == want
    assert duckdb.execute(f"SELECT {_BASIC_DESCRIPTION_SQL} FROM (SELECT 'X' AS company_name, ?::VARCHAR AS location)", [location]).fetchone()[0] == want


@pytest.mark.parametrize("text,want", [
    ("plant hire and tool rental", False), ("day nursery school for children", False), ("news feed and RSS", False),
    ("manufacturing plant in Leeds", False), ("pharmacy", False), ("aluminium shop fronts", False), ("steel seedless", False),
    ("cattle feed", True), ("hybrid maize seed", True), ("drip irrigation", True), ("Landwirtschaft", True), ("有机肥料", True), ("tractors", True),
])
def test_farming_words(text, want):
    from backend.core.agri_words import mentions_farming
    assert mentions_farming(text) is want


def test_which_listed_roles_are_farming_roles():
    from backend.core.agri_words import mentions_farming
    generic = [r.name for r in TAX.roles if not mentions_farming(f"{r.entity} / {r.name}")]
    assert "Stockist / Wholesaler" in generic and "Trading House" in generic
    assert "Agri Equipment Manufacturer" not in generic and "Seed Distributor" not in generic


@pytest.mark.parametrize("facts,role,offered", [
    ("manufactures lemongrass powder", "Agri-input Manufacturer", False), ("manufactures organic fertilizer", "Agri-input Manufacturer", True),
    ("grows mangoes", "Farm Produce Exporter", False), ("grows mangoes and exports them", "Farm Produce Exporter", True),
    ("imports green coffee", "Agri Commodity Importer", True), ("landscaping work", "Landscaping Contractor", True),
    ("installs drip irrigation", "Irrigation Installer / Turnkey Contractor", True), ("imports vegetable seeds", "Seed Importer / Exporter", True),
    ("sells tractors", "Custom Hiring / Machinery Rental Service", False), ("makes cattle feed", "Veterinary Formulation Developer", False),
])
def test_roles_that_the_facts_do_not_even_mention_are_never_offered(facts, role, offered):
    assert (role in [r.name for r in possible_roles(facts)]) is offered


LONG = READ.model_copy(update={"pages": [SourcePage(url="https://dalton.test", text=TEXT + "\nWe are open all year." * 30)]})


async def test_an_empty_or_foreign_answer_gets_one_second_opinion(monkeypatch):
    empty = {**FACTS, "products": []}
    asked = ai(monkeypatch, empty, FACTS, {"checks": []})
    p = await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, LONG)
    assert len(asked) == 3 and len(p.products) == 2

    asked = ai(monkeypatch, empty, {**empty, "activities": []}, {"checks": []})  # worse: the first one counts
    p = await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, LONG)
    assert len(asked) == 3 and p.products == [] and "produces maize seed" in asked[2]

    asked = ai(monkeypatch, empty, {"checks": []})  # a short page: nothing more to find
    await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, READ)
    assert len(asked) == 2

    japanese = {**FACTS, "description": "株式会社は山形県にある農業機械販売会社です。"}
    ai(monkeypatch, japanese, japanese, {"checks": []})
    p = await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, READ)
    assert p.description == "Dalton Seeds is a company based in Leeds. It offers Hybrid maize seed and Soil testing."


async def test_a_failed_second_opinion_costs_nothing(monkeypatch):
    ai(monkeypatch, {**FACTS, "products": []}, RuntimeError("busy"), {"checks": []})
    assert (await aa.analyze_company(None, "Dalton Seeds", "Leeds", None, LONG)).description == "Dalton Seeds is a seed company."


def test_a_product_called_services_is_not_a_product():
    text = "Our services\nProducts\nSoil testing service"
    a = CompanyFacts.model_validate({"products": [{"name": "Services"}, {"name": "Our products"}, {"name": "Soil testing service"}]},
                                    context={"source": READ.model_copy(update={"pages": [SourcePage(url=None, text=text)]}).index()})
    assert [p.name for p in a.products] == ["Soil testing service"]


@pytest.mark.parametrize("text,junk", [
    ("## Wir arbeiten an unserer neuen Website\nTelefon: 030 - 1", True), ("Diese Homepage befindet sich im Aufbau.", True),
    ("Ce site est en construction", True), ("Wir arbeiten an neuen Maschinen für die Landwirtschaft.", False),
    ("Site de vente de machines, entreprise de construction", False), ("We are working on our new website", True),
])
def test_unfinished_websites_in_other_languages(text, junk):
    from backend.core.site_checks import junk_page
    assert bool(junk_page(text, "https://x.test", "X")) is junk


def test_plastics_roles_need_their_own_words():
    names = lambda facts: {r.name for r in possible_roles(facts)}  # noqa: E731
    role = "Greenhouse / Mulch Film Manufacturer"
    assert role in names("makes mulch film") | names("makes plastic greenhouse covers")
    assert role not in names("makes woven plastic sacks, geotextiles and garden bags for the agriculture sector")
    assert "Agri Pipe & Fittings Manufacturer" not in names("makes woven plastic sacks and garden bags")
    assert "Agri Pipe & Fittings Manufacturer" in names("makes plastic irrigation pipes")


@pytest.mark.parametrize("text,want", [
    ("X is a shop-front maker.", True), ("株式会社テスト農機 is a farm machinery dealer based in Sendai, Japan.", True),
    ("株式会社は山形県にある農業機械販売会社です。", False), ("Die Firma ist ein Hersteller in Köln und verkauft Maschinen.", False),
    ("La empresa es un fabricante de maquinaria en Madrid.", False), ("", False),
    ("De Witte Akker is een biologisch varkensbedrijf in Nederland dat vlees aan consumenten verkoopt.", False),
    ("Nordwerk Gesellschaft für Pumpen und Industrietechnik mbH supplies pumps and industrial equipment.", True),
    ("Acme Van Fitters Ltd provides van installation services.", True),
    ("Explotaciones Campo Del Sol operates as a crop farm in Villa La Nueva, Spain.", True),
    ("Commune Les Trois Moulins is a municipal administration in Les Trois-Moulins, France.", True),
    ("Funeral directors in Testford, UK, offering traditional funeral services since 1912.", True),
])
def test_is_the_description_english(text, want):
    from backend.core.description_writer import is_english
    assert is_english(text) is want


def test_a_description_that_is_not_english_is_never_shown():
    from backend.core.description_writer import tidy_description
    assert tidy_description("山田商店は東京都にある総合小売店です。") == ""
    assert tidy_description("Die Firma ist ein Hersteller in Köln und verkauft Maschinen.") == ""
    assert tidy_description("Dalton Seeds is a seed company based in Leeds.") == "Dalton Seeds is a seed company based in Leeds."


async def test_description_finder_falls_back_to_english(monkeypatch):
    """Asked three times; still not English: a plain English sentence from the file."""
    from backend.core import description_writer as dw, structured_output as so
    answers = iter([{"description": "株式会社は山形県にある農業機械販売会社です。"}] * 3)

    async def complete(router, **kw):
        class R:
            choices = [type("C", (), {"message": type("M", (), {"content": __import__("json").dumps(next(answers))})()})()]
            usage = None
        return R()

    monkeypatch.setattr(so, "complete", complete)
    monkeypatch.setattr(so, "_capture_usage", lambda *a, **k: __import__("asyncio").sleep(0))
    text = await dw.describe_company(None, "Sato Farm Machines", "Sendai, Japan", None, READ)
    assert text == dw.basic_description("Sato Farm Machines", "Sendai, Japan") and dw.is_english(text)


A, B = "Musterhof GmbH is a bakery in Testdorf.", "It was founded in 1921."


@pytest.mark.parametrize("text,source,want", [
    (f"{A} {B}", "Backwaren seit 1921", f"{A} {B}"),
    (f"{A} {B}", "Backwaren aus Testdorf", A),
    (f"{A} It is registered under HRB 12345.", "Backwaren. Tel. 0123 45", A),
    ("Musterhof GmbH employs 1,500 people.", "Wir haben 1.500 Mitarbeiter", "Musterhof GmbH employs 1,500 people."),
    ("Musterhof GmbH is certified to ISO 9001 and ISO 14001.", "Zertifiziert nach ISO 9001", ""),
    ("Musterhof GmbH sells bread and cakes.", "", "Musterhof GmbH sells bread and cakes."),
])
def test_a_number_that_is_not_in_the_source_is_dropped(text, source, want):
    from backend.core.description_writer import keep_known_numbers
    assert keep_known_numbers(text, source, "Musterhof GmbH", "Testdorf") == want


def test_numbers_from_the_company_name_and_place_are_known():
    from backend.core.description_writer import keep_known_numbers
    text = "Muster 24 GmbH is a bakery based in 12345 Testdorf."
    assert keep_known_numbers(text, "Brot und Kuchen", "Muster 24 GmbH", "12345 Testdorf") == text


async def test_description_finder_drops_an_invented_year(monkeypatch):
    from backend.core import description_writer as dw, structured_output as so
    answer = {"description": "Dalton Seeds Ltd is a seed company based in Leeds, UK. It was founded in 1887."}

    async def complete(router, **kw):
        class R:
            choices = [type("C", (), {"message": type("M", (), {"content": __import__("json").dumps(answer)})()})()]
            usage = None
        return R()

    monkeypatch.setattr(so, "complete", complete)
    monkeypatch.setattr(so, "_capture_usage", lambda *a, **k: __import__("asyncio").sleep(0))
    text = await dw.describe_company(None, "Dalton Seeds Ltd", "Leeds, UK", None, READ)
    assert text == "Dalton Seeds Ltd is a seed company based in Leeds, UK."


@pytest.mark.parametrize("text,source,flagged", [
    ("Musterhof GmbH offers construction and manufacturing of fixtures.", "Konstruktion und Fertigung", True),
    ("Musterhof GmbH offers design and manufacturing of fixtures.", "Konstruktion und Fertigung", False),
    ("Musterhof GmbH offers plant construction.", "Konstruktion und Anlagenbau", False),
    ("Musterhof GmbH is a construction company.", "Bauunternehmen. Konstruktion von Hallen", False),
    ("Musterhof GmbH makes pressing machines.", "Drückmaschinen aus Testdorf", True),
    ("Musterhof GmbH sells barriers and rotary traffic islands.", "Schranken und Drehkreuze", True),
    ("Musterhof GmbH offers chromating.", "Verchromen und Eloxieren", True),
    ("Musterhof GmbH offers galvanizing.", "Galvanik", True),
    ("Musterhof GmbH offers galvanizing.", "Galvanik und Feuerverzinkung", False),
    ("Musterhof GmbH offers construction.", "", False),
])
def test_known_wrong_translations_are_caught(text, source, flagged):
    from backend.core.description_writer import mistranslations
    assert bool(mistranslations(text, source)) is flagged


def test_a_wrong_translation_is_sent_back_for_a_fix():
    from backend.core.description_writer import CompanyDescription
    text = {"description": "Musterhof GmbH offers construction and manufacturing of fixtures."}
    with pytest.raises(ValidationError, match="Konstruktion"):
        CompanyDescription.model_validate(text, context={"source": "Konstruktion und Fertigung"})
    # Kept on the final attempt rather than failing the company.
    last = CompanyDescription.model_validate(text, context={"source": "Konstruktion und Fertigung", "final_attempt": True})
    assert last.description == text["description"]
