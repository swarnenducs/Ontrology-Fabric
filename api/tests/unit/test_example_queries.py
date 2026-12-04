from nl2sql_api.example_queries import example_query_texts, load_example_queries


def test_example_queries_are_canonical_prompts() -> None:
    rows = load_example_queries()
    assert len(rows) == 22
    assert rows[0]["id"] == 1
    texts = example_query_texts()
    assert texts[0].startswith("show where customers/agreements are expiring")
    assert any("pricing power" in t.lower() for t in texts)
    assert any("leaving money on the table" in t.lower() for t in texts)
