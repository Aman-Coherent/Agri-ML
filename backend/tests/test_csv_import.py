import pytest

from backend.core.csv_columns import resolve_columns
from backend.core.csv_import import ColumnChoice, CsvProblem, read_companies


@pytest.mark.parametrize("headers,want", [
    (["Lead ID", "Company Name", "Email Address", "City", "Country", "Website"], ("Company Name", "Website", ["City", "Country"], "Lead ID")),
    (["id", "Business Type", "Business Name", "LinkedIn URL", "Web Site"], ("Business Name", "Web Site", [], "id")),
    (["native_id", "Company", "Estate Manager", "Regional Manager Phone", "Region"], ("Company", None, ["Region"], "native_id")),
    (["Lead No", "Company", "Company Email", "Electricity Supplier", "Address"], ("Company", None, ["Address"], "Lead No")),
    (["uid", "Contact Person", "Product Name"], (None, None, [], "uid")),
    (["CompanyID", "CompanyName", "main_city", "location_count"], ("CompanyName", None, ["main_city"], "CompanyID")),
])
def test_column_detection(headers, want):
    assert resolve_columns(headers) == want


def csv_bytes(text, enc="utf-8"):
    return text.encode(enc)


def test_semicolon_excel_file_with_accents():
    r = read_companies(csv_bytes("Lead ID;Company;City\n1;Café Müller;Köln\n", "cp1252"))
    assert r.rows == [{"native_id": "1", "company_name": "Café Müller", "location": "Köln", "url": None, "alt_url": None}]


def test_excel_unicode_text():
    assert read_companies("Lead ID\tCompany\n1\t有限公司\n".encode("utf-16")).rows[0]["company_name"] == "有限公司"


def test_real_excel_file_gets_a_clear_message():
    with pytest.raises(CsvProblem, match="Excel file"):
        read_companies(b"PK\x03\x04rest")


def test_every_skipped_row_is_counted():
    body = "Lead ID,Company\n" + "\n".join(f",Company {i}" for i in range(5000)) + "\n7,Good Ltd\n8,\n\n"
    r = read_companies(csv_bytes(body))
    assert (len(r.rows), r.skipped, len(r.problems)) == (1, 5001, 20)


def test_emails_leave_the_location_and_give_a_second_website():
    r = read_companies(csv_bytes("Lead ID,Company,Location,Website\n1,Green Farm,\"Leeds, info@greenfarm.co.uk\",\n2,B,b@gmail.com,not available\n"))
    assert r.rows[0]["location"] == "Leeds" and r.rows[0]["alt_url"] == "https://greenfarm.co.uk"
    assert r.rows[1] == {"native_id": "2", "company_name": "B", "location": None, "url": None, "alt_url": None}
    assert r.emails_removed == 2 and r.unusable_websites == 1


def test_email_column_and_email_as_website():
    r = read_companies(csv_bytes("Lead ID,Company,Email,Website\n1,A,x@acme.in,\n2,B,,sales@beta.com\n3,C,y@gamma.com,https://gamma.com\n"))
    assert [x["alt_url"] for x in r.rows] == ["https://acme.in", "https://beta.com", None]


def test_duplicate_ids_are_reported():
    assert read_companies(csv_bytes("Lead ID,Company\n1,A\n1,B\n1,C\n2,D\n")).duplicate_ids == 2


def test_unknown_columns_ask_the_user_instead_of_guessing():
    r = read_companies(csv_bytes("Code,Title\n1,A\n"))
    assert r.rows == [] and r.columns == ["Code", "Title"]
    assert len(read_companies(csv_bytes("Code,Title\n1,A\n"), ColumnChoice("Code", "Title", None, [])).rows) == 1
    with pytest.raises(CsvProblem, match="no column named"):
        read_companies(csv_bytes("Code,Title\n1,A\n"), ColumnChoice("Nope", "Title", None, []))
