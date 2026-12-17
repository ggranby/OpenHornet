"""Tests against real drawings in release/. Run: python -m pytest utils/tools/pl_reader/tests"""

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import pl_reader  # noqa: E402

RELEASE = HERE.parents[3] / "release"


@pytest.fixture(scope="module")
def lib():
    return pl_reader.Library(RELEASE)


def test_single_sheet_parts_list(lib):
    sheet = lib.resolve("OH4A4A1")
    assert sheet.dwg_no == "OH4A4A1-1"
    assert len(sheet.lines) == 10
    by_item = {l.item: l for l in sheet.lines}
    assert by_item["7"].part_number == "100SP4T8B13M1QEH"
    assert by_item["5"].qty == "2"
    assert by_item["5"].description == "PHS, #6-32 X .625, 18-8, BLK"
    assert by_item["5"].material == "SS"


def test_rows_without_rules_between_them(lib):
    # Sheet 2 of OH4A2A1-1 prints items 20-22 in one ruled cell.
    sheet = lib.resolve("OH4A2A1-1")
    assert sorted(int(l.item) for l in sheet.lines) == list(range(1, 24))
    assert {l.item: l.part_number for l in sheet.lines}["21"] == "OH4A2A1-21"


def test_side_by_side_parts_list(lib):
    sheet = lib.resolve("OH1A1-1")
    assert sorted(int(l.item) for l in sheet.lines) == list(range(1, 70))


def test_sub_assembly_sheet_in_parent_pdf(lib):
    sheet = lib.find("OH4A2A1-20")
    assert [l.part_number for l in sheet.lines] == ["93365A130", "OH4A2A1-20A"]


def test_indented_parts_list(lib):
    sheet = lib.find("OHC0001-2")
    assert sorted(l.part_number for l in sheet.lines) == ["OHC0001-20", "S1AL"]


def test_knob_from_family_drawing(lib):
    sheet = lib.find("OHC0003-A-18FLGB1")
    assert "OHC0003-18FLGB1" in [l.part_number for l in sheet.lines]


def test_order_expands_and_multiplies(lib):
    lines, problems = pl_reader.build_order(lib, [("OH4A2A1", 2)])
    by_pn = {o.part_number: o for o in lines}
    # OH4A2A1-20 and OH4A2A1-217 (one of each per panel) each use one
    # 93365A130 insert; two panels need 4.
    assert by_pn["93365A130"].qty == 4
    assert by_pn["93365A130"].used_in == ["OH4A2A1-20", "OH4A2A1-217"]
    assert "OH4A2A1-20" not in by_pn  # expanded, not listed
    assert by_pn["91249A151"].qty == 4  # 2 per panel


def test_csv_output(lib, tmp_path):
    lines, _ = pl_reader.build_order(lib, [("OH4A4A1", 1)])
    out = tmp_path / "parts.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        pl_reader.write_csv(lines, f)
    rows = out.read_text(encoding="utf-8-sig").splitlines()
    assert rows[0] == "Part Number,Description,Material,Qty,Used In,Note"
    assert '90760A007,"NUT, JAM, #6-32, STEEL",STL,2,OH4A4A1-1,' in rows


def test_cots_only():
    assert pl_reader.is_cots("91249A151")
    assert pl_reader.is_cots("S1AL")
    assert not pl_reader.is_cots("OH4A4A1-11")
    assert not pl_reader.is_cots("OHC0003-18FLGB1")
    assert not pl_reader.is_cots("ABSIS001")


def test_mcmaster_numbers():
    for pn in ("91249A151", "7658K16", "9414T3", "1368A15", "7900T707"):
        assert pl_reader.is_mcmaster(pn)
    for pn in ("1938", "AT503M", "S1AL", "39-01-2041", "B09V6WY1SD", "OH4A9-100"):
        assert not pl_reader.is_mcmaster(pn)
