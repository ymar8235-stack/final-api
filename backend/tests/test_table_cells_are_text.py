"""A table cell that is empty must not take the whole page down.

Five pages of the 148-page statistics book returned a bare 500 on the segments
route. The rows were fine: the extractor stores null for an empty header cell,
and `list[str]` refused it, so one ragged table made every segment on the page
unreadable. The response model now reads a null cell as the empty string.
"""

from __future__ import annotations

from app.modules.library.schemas import TableOut


def test_a_ragged_header_reads_as_empty_cells_not_a_500():
    table = TableOut(table_id="p0016t1", header=["البيان", None, "القيمة", None], rows=2, cols=4)
    assert table.header == ["البيان", "", "القيمة", ""]


def test_a_ragged_body_row_reads_as_empty_cells():
    table = TableOut(table_id="p0016t1", cells=[["أ", None], [None, "ب"]], rows=2, cols=2)
    assert table.cells == [["أ", ""], ["", "ب"]]


def test_a_table_with_no_header_still_validates():
    assert TableOut(table_id="p0016t2", header=None, rows=0).header is None
