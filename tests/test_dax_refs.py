from pbimig.dax_refs import extract_refs, strip_comments_and_strings


def test_qualified_unqualified_and_quoted_tables():
    refs = extract_refs("DIVIDE([Total Profit], SUM('Sales Fact'[amount])) + Store[region]")
    assert refs["qualified"] == [("Sales Fact", "amount"), ("Store", "region")]
    assert refs["unqualified"] == ["Total Profit"]


def test_comments_and_strings_never_create_refs():
    dax = 'SUM(sales[amount]) // old: [Legacy Measure]\n/* [Another] */ & "[not a ref] -- nor this"'
    refs = extract_refs(dax)
    assert refs["unqualified"] == []
    assert refs["qualified"] == [("sales", "amount")]
    assert "Legacy" not in strip_comments_and_strings(dax)


def test_bare_table_references():
    refs = extract_refs("CALCULATE([sales], ALL(sales), 'Date Table') + COUNTROWS(store)",
                        ["sales", "store", "Date Table", "unused"])
    assert refs["tables"] == ["Date Table", "sales", "store"]  # [sales] is a measure, ALL(sales) is the table
