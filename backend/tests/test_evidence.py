from backend.core.evidence import SourceIndex

EN = """# Green Valley Farm Supplies
We are a family business in the heart of Devon and we have supplied farmers since 1978.
- Organic fertiliser
- Agro-chemicals and sprayers
## Seeds
- Hybrid maize
- Grass seed mixtures
Our team offers soil testing and crop advice for farms of all sizes. We do not sell machinery to the public.
| Cattle feed | Sheep feed |
"""
ES = "Somos una empresa familiar.\nFertilizantes orgánicos para el campo\nVenta de semillas de maíz y trigo\n"


def idx(text=EN, url="https://x.test/products"):
    return SourceIndex([(url, text)])


def test_word_for_word_with_spelling_and_plural_differences():
    p = idx().find_product("Organic Fertilizers")
    assert p and p.text == "Organic fertiliser" and p.url == "https://x.test/products"


def test_spacing_difference():
    assert idx().find_product("Agrochemicals")


def test_filler_word_is_not_required():
    assert idx().find_product("Soil testing service").text.startswith("Our team offers soil testing")


def test_heading_and_item_together():
    p = idx().find_product("Hybrid maize seeds")
    assert p and "Hybrid maize" in p.text


def test_invented_products_are_rejected():
    for name in ("Machinery", "Urea fertilizer", "Drip irrigation systems", "Tractors", "Crop insurance", "Organic maize flour"):
        assert idx().find_product(name) is None, name


def test_words_far_apart_do_not_count():
    text = "Organic honey\n" + "\n".join(f"Filler line number {i} about nothing in particular" for i in range(20)) + "\nFertiliser"
    assert idx(text).find_product("Organic fertiliser") is None


def test_words_from_different_pages_do_not_count():
    s = SourceIndex([("a", "Organic honey"), ("b", "Fertiliser")])
    assert s.find_product("Organic fertiliser") is None


def test_fake_quote_is_rejected():
    assert idx().find_product("Urea fertilizer", "high grade urea fertilizer") is None


def test_real_quote_does_not_prove_an_unrelated_name():
    assert idx().find_product("Pesticides", "crop advice") is None


def test_source_wording_replaces_the_ai_wording():
    p = idx().find_product("Advice on crop rotation planning", "crop advice")
    assert p and p.name == "Crop advice"


def test_translated_name_needs_the_original_words():
    s = idx(ES)
    p = s.find_product("Corn seeds", "semillas de maíz")
    assert p and p.translated and "maíz" in p.text
    assert s.find_product("Tractors", "tractores") is None


def test_chinese():
    s = idx("我们公司生产有机肥料和农药产品\n欢迎联系")
    assert s.find_product("Organic fertilizer", "有机肥料")
    assert s.find_product("Tractors", "拖拉机") is None


def test_filler_only_and_empty_names():
    assert idx().find_product("General products and services") is None
    assert idx().find_product("") is None
    assert not SourceIndex([])


def test_table_cells():
    assert idx().find_product("Sheep feed")


def test_long_proof_is_cut_around_the_product():
    text = "We have been here for years and " + "offer many things " * 30 + "including drone spraying for farms"
    p = idx(text).find_product("Drone spraying")
    assert p and "drone spraying" in p.text and len(p.text) <= 250


def test_numbers_in_names_are_kept():
    s = idx("1. 20-20-20 NPK fertilizer\n- 3 wheel sprayer")
    assert s.find_product("20-20-20 NPK fertilizer").text == "20-20-20 NPK fertilizer"
    assert s.find_product("4 wheel sprayer") is None


def test_shortened_quote_counts_only_inside_one_sentence():
    """Found live: "Verkauf von Land- und Forstmaschinen" for "Verkauf und die Reparatur von ..."."""
    s = idx("Die Firma hat sich auf den Verkauf und die Reparatur von Land- und Forstmaschinen spezialisiert.\nWir beraten Sie.")
    p = s.find_quote("spezialisiert auf den Verkauf von Land- und Forstmaschinen")
    assert p and p.text.startswith("Die Firma") and p.text.endswith("spezialisiert.")
    assert s.find_quote("Verkauf ... von Land- und Forstmaschinen")
    assert s.find_product("Farm machinery sales", "Verkauf ... Land- und Forstmaschinen").translated
    assert s.find_quote("spezialisiert auf den Verkauf von Traktoren und Forstmaschinen") is None
    assert s.find_quote("Verkauf Forstmaschinen beraten Sie") is None  # two sentences
    assert s.find_quote("Verkauf von Forstmaschinen") is None  # too few words to be sure
    assert idx().find_quote("we sell machinery to the public") is None  # "do not sell"
