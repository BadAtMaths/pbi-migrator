from pbimig import tmdl

TABLE = (
    "/// Fact table of orders\n"
    "table Sales\n"
    "\tlineageTag: 123\n"
    "\n"
    "\tmeasure 'Total Sales' = SUM(Sales[amount])\n"
    "\t\tformatString: #,0\n"
    "\n"
    "\t/// Profit share\n"
    "\tmeasure 'Margin %' =\n"
    "\t\t\tDIVIDE(\n"
    "\t\t\t    [Total Profit],\n"
    "\t\t\t    [Total Sales]\n"
    "\t\t\t)\n"
    "\t\tformatString: 0.0%\n"
    "\n"
    "\tmeasure 'It''s Fenced' = ```\n"
    "\t\t\tCOUNTROWS(Sales)\n"
    "\t\t\t```\n"
    "\n"
    "\tcolumn amount\n"
    "\t\tdataType: decimal\n"
    "\t\tisHidden\n"
    "\n"
    "\tpartition Sales = m\n"
    "\t\tmode: import\n"
    "\t\tsource =\n"
    "\t\t\t\tlet\n"
    "\t\t\t\t    Source = Snowflake.Databases(\"acct\", \"WH\")\n"
    "\t\t\t\tin\n"
    "\t\t\t\t    Source\n"
)


def node(nodes, kind, name):
    return next(n for n in nodes if n["kind"] == kind and n["name"] == name)


def test_table_measures_columns_and_partition():
    [table] = tmdl.parse_text(TABLE)
    assert (table["kind"], table["name"], table["description"]) == ("table", "Sales", "Fact table of orders")
    total = node(table["children"], "measure", "Total Sales")
    assert total["expression"] == "SUM(Sales[amount])"
    assert tmdl.prop(total, "formatString") == "#,0"


def test_multiline_and_fenced_expressions():
    [table] = tmdl.parse_text(TABLE)
    margin = node(table["children"], "measure", "Margin %")
    assert margin["expression"].startswith("DIVIDE(") and "[Total Profit]" in margin["expression"]
    assert margin["description"] == "Profit share"
    assert tmdl.prop(margin, "formatString") == "0.0%"      # property after the expression is a child
    fenced = node(table["children"], "measure", "It's Fenced")  # '' is an escaped quote
    assert fenced["expression"] == "COUNTROWS(Sales)"


def test_flags_and_property_expressions():
    [table] = tmdl.parse_text(TABLE)
    assert tmdl.prop(node(table["children"], "column", "amount"), "isHidden") is True
    partition = node(table["children"], "partition", "Sales")
    assert partition["expression"] == "m"
    assert tmdl.prop(partition, "mode") == "import"
    assert "Snowflake.Databases" in tmdl.prop(partition, "source")


def test_ref_and_role_permission():
    nodes = tmdl.parse_text("model Model\n\tculture: en-US\n\nref table Sales\n\nrole West\n\ttablePermission Store = [region] = \"West\"\n")
    assert [n["kind"] for n in nodes] == ["model", "ref", "role"]
    perm = nodes[2]["children"][0]
    assert (perm["kind"], perm["name"], perm["expression"]) == ("tablePermission", "Store", '[region] = "West"')
