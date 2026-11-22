"""Read identifier glyphs in native order, preserving the detector's original text."""

from types import SimpleNamespace


def test_native_identifier_order_recovers_displaced_underscores():
    from document_parser.adapters.native_glyphs import recover_table_identifiers

    class Page:
        def get_text(self, mode, *, clip):
            assert mode == "dict"
            return {"blocks": [{"lines": [{"spans": [{"text": "rate_limit"}]}]}]}

    rows = [["Parameter", "Value"], ["rate limit\n_", "0.2"]]
    table = SimpleNamespace(
        rows=[SimpleNamespace(cells=[None, None]), SimpleNamespace(cells=[(0, 0, 2, 2), None])]
    )
    fixed, history = recover_table_identifiers(Page(), table, rows)
    assert fixed == [["Parameter", "Value"], ["rate_limit", "0.2"]]
    assert rows[1][0] == "rate limit\n_"
    assert history[0]["original_text"] == rows[1][0]
    assert history[0]["text"] == "rate_limit"


def test_identifier_recovery_refuses_missing_or_extra_native_characters():
    from document_parser.adapters.native_glyphs import recover_table_identifiers

    class Page:
        def get_text(self, mode, *, clip):
            return {"blocks": [{"lines": [{"spans": [{"text": "rate_limits"}]}]}]}

    rows = [["rate limit\n_"]]
    table = SimpleNamespace(rows=[SimpleNamespace(cells=[(0, 0, 2, 2)])])
    fixed, history = recover_table_identifiers(Page(), table, rows)
    assert fixed == rows
    assert history == []


def test_distinct_native_lines_are_not_joined_into_one_identifier():
    from document_parser.adapters.native_glyphs import recover_table_identifiers

    class Page:
        def get_text(self, mode, *, clip):
            return {
                "blocks": [{"lines": [{"spans": [{"text": "foo"}]}, {"spans": [{"text": "bar_"}]}]}]
            }

    rows = [["foo\nbar\n_"]]
    table = SimpleNamespace(rows=[SimpleNamespace(cells=[(0, 0, 2, 2)])])
    fixed, history = recover_table_identifiers(Page(), table, rows)
    assert fixed == rows
    assert history == []


def test_quoted_native_model_paths_preserve_underscores_and_quotes():
    from document_parser.adapters.native_glyphs import recover_table_identifiers

    class Page:
        def get_text(self, mode, *, clip):
            return {"blocks": [{"lines": [{"spans": [{"text": '"org/model_checkpoint"'}]}]}]}

    rows = [['"org/model checkpoint"\n_']]
    table = SimpleNamespace(rows=[SimpleNamespace(cells=[(0, 0, 2, 2)])])
    fixed, history = recover_table_identifiers(Page(), table, rows)
    assert fixed == [['"org/model_checkpoint"']]
    assert history[0]["original_text"] == rows[0][0]
