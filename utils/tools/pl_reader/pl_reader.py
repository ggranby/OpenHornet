#!/usr/bin/env python3
"""OpenHornet parts list (PL) reader.

Reads the PARTS LIST tables printed on OpenHornet assembly drawings (the PDFs
under ``release/``) and writes an Excel-friendly CSV of everything needed to
build one or more assemblies.

Each drawing sheet carries its own drawing number (``DWG NO``) and, usually, a
parts list for that drawing. A parts list line whose part number has its own
parts list somewhere in the repository is a sub-assembly: it is expanded
(multiplied by its quantity) instead of being listed. Everything else is a
part you buy or make, and its quantities are added up across all the
requested assemblies.

Usage::

    python pl_reader.py OH4A4A1 OH4A5A1:2 -o parts.csv

See README.md in this folder for details.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium

HEADER_NAMES = ("ITEM", "QTY", "PART NUMBER", "DESCRIPTION", "MATERIAL")
REQUIRED_COLUMNS = ("ITEM", "QTY", "PART NUMBER")
# Part number at the start of a file or folder name: "OH4A4A1-1 - ASSY, ..."
NAME_PN_RE = re.compile(r"^([A-Z0-9][A-Z0-9.]*(?:-[A-Z0-9]+)?)\s+-\s", re.IGNORECASE)
VIEW_LABEL_RE = re.compile(r"^-(\d+[A-Z]?)$")
ITEM_RE = re.compile(r"^\d+(\.\d+)*$")  # 3, or 3.1 in an indented parts list
PN_RE = re.compile(r"^[A-Z0-9][A-Z0-9.]*-?[A-Z0-9]*$")
# Part numbers of parts OpenHornet designs (printed, cut, machined, its PCBs);
# anything else is a commercial off-the-shelf (COTS) part you buy.
OPENHORNET_PREFIXES = ("OH", "ABSIS")
# McMaster-Carr catalog numbers: digits, one or two letters, digits (91249A151, 7658K16).
MCMASTER_RE = re.compile(r"^\d{1,5}[A-Z]{1,2}\d{1,4}$")
LINE_TOLERANCE = 3  # points; words closer than this vertically share a line


@dataclass
class PartLine:
    """One line of a parts list."""

    item: str
    qty: str
    part_number: str
    description: str = ""
    material: str = ""


@dataclass
class Sheet:
    """The parts list of one drawing number, possibly from several sheets."""

    dwg_no: str
    source: str
    lines: list[PartLine] = field(default_factory=list)
    # True when the sheet's title block repeats a number that another sheet
    # already uses, so it is not known which drawing this parts list is for.
    unnamed: bool = False


# --------------------------------------------------------------------------
# PDF parsing
# --------------------------------------------------------------------------


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _pages_with_parts_list(path: Path) -> list[int]:
    """Quick text scan (pdfium) for sheets that print a parts list header."""
    doc = pdfium.PdfDocument(str(path))
    try:
        hits = []
        for i in range(len(doc)):
            page = doc[i]
            text = page.get_textpage().get_text_range()
            if "PART NUMBER" in text and "QTY" in text and "DESCRIPTION" in text:
                hits.append(i)
        return hits
    finally:
        doc.close()


def _header_groups(cells_text: list[str | None]) -> list[dict[str, int]]:
    """Find parts list header(s) in a table row.

    A long parts list can be wrapped into two side-by-side blocks, so one row
    may hold several headers. Returns one {column name: cell index} per block.
    """
    groups: list[dict[str, int]] = []
    current: dict[str, int] | None = None
    for idx, text in enumerate(cells_text):
        name = _clean(text)
        if name == "ITEM":
            current = {"ITEM": idx}
            groups.append(current)
        elif current is not None and name in HEADER_NAMES and name not in current:
            current[name] = idx
    return [g for g in groups if all(c in g for c in REQUIRED_COLUMNS)]


def _headers_from_words(page, words, known: list[dict]) -> list[dict]:
    """Find parts list headers whose cells are not ruled, from word positions.

    Header labels are centred in their cells and the cells touch, so starting
    from the table's left edge (where the horizontal rules start) each
    label's centre gives the next cell boundary.
    """
    found = []
    for i, w in enumerate(words):
        if w["text"] != "ITEM":
            continue
        same_line = [v for v in words[i:i + 12] if abs(v["top"] - w["top"]) <= LINE_TOLERANCE]
        texts = [v["text"] for v in same_line]
        if texts[:6] != ["ITEM", "QTY", "PART", "NUMBER", "DESCRIPTION", "MATERIAL"]:
            continue
        if any(abs(h["top"] - w["top"]) < 30 and h["columns"]["ITEM"][0] - 5 <= w["x0"] <= h["columns"]["ITEM"][1] + 5
               for h in known):
            continue  # already found from the ruled table
        item, qty, part, number, desc, mat = same_line[:6]
        rules = [ln for ln in page.lines
                 if abs(ln["top"] - ln["bottom"]) < 1 and abs(ln["top"] - w["top"]) < 30
                 and ln["x0"] < w["x0"] and ln["x1"] > mat["x1"]]
        edges = [ln["x0"] for ln in rules if ln["x0"] <= w["x0"] - 1]
        left = max(edges) if edges else item["x0"] - (qty["x0"] - item["x1"])
        centres = {
            "ITEM": (item["x0"] + item["x1"]) / 2,
            "QTY": (qty["x0"] + qty["x1"]) / 2,
            "PART NUMBER": (part["x0"] + number["x1"]) / 2,
            "DESCRIPTION": (desc["x0"] + desc["x1"]) / 2,
            "MATERIAL": (mat["x0"] + mat["x1"]) / 2,
        }
        columns = {}
        for name in HEADER_NAMES:
            right = 2 * centres[name] - left
            columns[name] = (left, right)
            left = right
        above = [ln["top"] for ln in rules if ln["top"] <= w["top"]]
        below = [ln["top"] for ln in rules if ln["top"] >= w["bottom"]]
        top = max(above) if above else w["top"] - 4
        bottom = min(below) if below else w["bottom"] + 4
        found.append({"top": top, "bottom": bottom, "columns": columns})
    return found


def _headers(page, words) -> list[dict]:
    """Locate parts list header(s) on a sheet.

    Returns one dict per parts list block with the header's vertical extent,
    the x range of each column, and whether the rows sit above the header.
    The column ranges come from the ruled header cells; a long parts list can
    be wrapped into two side-by-side blocks sharing one header row.
    """
    found = []
    for table in page.find_tables():
        texts = table.extract()
        for r, row_text in enumerate(texts):
            cells = table.rows[r].cells
            for group in _header_groups(row_text):
                columns = {n: (cells[i][0], cells[i][2]) for n, i in group.items() if cells[i] is not None}
                if not all(c in columns for c in REQUIRED_COLUMNS):
                    continue
                top, bottom = table.rows[r].bbox[1], table.rows[r].bbox[3]
                found.append({"top": top, "bottom": bottom, "columns": columns})
    found += _headers_from_words(page, words, found)
    for h in found:
        # Fusion 360 puts the header under the rows, with the "PARTS LIST"
        # title under the header. Handle the other way round too.
        x0 = min(c[0] for c in h["columns"].values())
        x1 = max(c[1] for c in h["columns"].values())
        below = [w for w in words if x0 <= w["x0"] <= x1 and 0 < w["top"] - h["bottom"] < 2 * (h["bottom"] - h["top"])]
        h["rows_above"] = any(w["text"] == "PARTS" for w in below) or not below
    return found


def _read_rows(words, header) -> list[PartLine]:
    """Read parts list lines next to a header, using word positions.

    Rows are not always separated by ruled lines, and descriptions wrap onto
    extra lines, so rows are rebuilt from words: a line with an item number,
    quantity and part number starts a part; a line without an item number
    continues the part above it (descriptions wrap downward).
    """
    columns = header["columns"]
    x0 = min(c[0] for c in columns.values())
    x1 = max(c[1] for c in columns.values())
    row_h = header["bottom"] - header["top"]
    if header["rows_above"]:
        region = [w for w in words if w["bottom"] <= header["top"] + 1]
    else:
        region = [w for w in words if w["top"] >= header["bottom"] - 1]
    region = [w for w in region if x0 <= (w["x0"] + w["x1"]) / 2 <= x1]

    # Group words into text lines.
    region.sort(key=lambda w: w["top"])
    lines: list[list[dict]] = []
    for w in region:
        if lines and w["top"] - lines[-1][0]["top"] <= LINE_TOLERANCE:
            lines[-1].append(w)
        else:
            lines.append([w])
    if header["rows_above"]:
        lines.reverse()  # walk away from the header

    def split(line):
        cols: dict[str, list[str]] = {}
        for w in sorted(line, key=lambda w: w["x0"]):
            mid = (w["x0"] + w["x1"]) / 2
            for name, (cx0, cx1) in columns.items():
                if cx0 <= mid <= cx1:
                    cols.setdefault(name, []).append(w["text"])
                    break
        return {k: " ".join(v) for k, v in cols.items()}

    kept = []
    edge = header["top"] if header["rows_above"] else header["bottom"]
    for line in lines:
        top = line[0]["top"]
        bottom = max(w["bottom"] for w in line)
        gap = (edge - bottom) if header["rows_above"] else (top - edge)
        if gap > row_h:
            break  # past the end of the table
        cols = split(line)
        item = cols.get("ITEM", "")
        if item:
            if not (ITEM_RE.match(item) and cols.get("QTY") and cols.get("PART NUMBER")):
                break
        kept.append((top, cols))
        edge = top if header["rows_above"] else bottom

    kept.sort(key=lambda t: t[0])
    parts: list[dict[str, list[str]]] = []
    for _, cols in kept:
        if cols.get("ITEM"):
            parts.append({k: [v] for k, v in cols.items()})
        elif parts:
            for k, v in cols.items():
                parts[-1].setdefault(k, []).append(v)
    return [
        PartLine(
            item=" ".join(p.get("ITEM", [])),
            qty=" ".join(p.get("QTY", [])),
            part_number=" ".join(p.get("PART NUMBER", [])),
            description=" ".join(p.get("DESCRIPTION", [])),
            material=" ".join(p.get("MATERIAL", [])),
        )
        for p in parts
    ]



def _drawing_number(page) -> str | None:
    """Read the DWG NO box of the title block (the number under the label)."""
    words = page.extract_words()
    for i, w in enumerate(words[:-1]):
        nxt = words[i + 1]
        if w["text"] != "DWG" or nxt["text"] != "NO" or abs(nxt["top"] - w["top"]) > LINE_TOLERANCE:
            continue
        # The number is printed beside the label or just below it.
        near = [
            c for c in words
            if c is not w and c is not nxt
            and -LINE_TOLERANCE <= c["top"] - w["top"] <= 30
            and w["x0"] - 5 <= c["x0"] <= w["x0"] + 400
            and PN_RE.match(c["text"]) and any(ch.isdigit() for ch in c["text"])
        ]
        if near:
            near.sort(key=lambda c: (abs(c["top"] - w["top"]) > LINE_TOLERANCE, c["top"], c["x0"]))
            return near[0]["text"].upper()
    return None


def _assembly_view_label(words) -> str | None:
    """Dash number of the assembly shown on a sheet, from view labels like "-11 ASSY".

    Some drawings put several sub-assemblies on extra sheets but keep the
    parent's number in every title block; the view label says which
    sub-assembly the sheet (and its parts list) is for.
    """
    labels = set()
    for i, w in enumerate(words[:-1]):
        m = VIEW_LABEL_RE.match(w["text"])
        nxt = words[i + 1]
        after_thru = i > 0 and words[i - 1]["text"] == "THRU"  # "-1 THRU -6 ASSY"
        if (m and not after_thru and nxt["text"] in ("ASSY", "ASSEMBLY")
                and abs(nxt["top"] - w["top"]) <= LINE_TOLERANCE):
            labels.add(m.group(1))
    return labels.pop() if len(labels) == 1 else None


def parse_pdf(path: Path) -> tuple[list[Sheet], list[str]]:
    """Return the parts lists found in a PDF, and any warnings."""
    warnings: list[str] = []
    pages = _pages_with_parts_list(path)
    by_dwg: "OrderedDict[str, Sheet]" = OrderedDict()
    unnamed: list[Sheet] = []
    if not pages:
        return [], warnings
    with pdfplumber.open(str(path)) as pdf:
        for i in pages:
            page = pdf.pages[i].dedupe_chars()  # bold text is drawn twice
            words = page.extract_words()
            lines: list[PartLine] = []
            for header in _headers(page, words):
                lines.extend(_read_rows(words, header))
            dwg_no = _drawing_number(page) or _pn_from_name(path.name) or path.stem
            dash = _assembly_view_label(words)
            # "-1 ASSY" is the template label for a drawing's main view, so
            # only other dash numbers are taken to name a sub-assembly.
            if dash and dash != "1":
                dwg_no = f"{dwg_no.rsplit('-', 1)[0]}-{dash}"
            where = f"{path.name} (sheet {i + 1})"
            if not lines:
                warnings.append(f"{where}: parts list header found but no rows read")
                continue
            # Indented parts list: lines 2.1, 2.2 are the parts of line 2.
            for parent in [l for l in lines if "." not in l.item]:
                children = [l for l in lines if l.item.rsplit(".", 1)[0] == parent.item and "." in l.item]
                if children:
                    by_dwg.setdefault(parent.part_number.upper(), Sheet(parent.part_number.upper(), where, children))
            lines = [l for l in lines if "." not in l.item]
            sheet = by_dwg.get(dwg_no)
            if sheet is None:
                by_dwg[dwg_no] = Sheet(dwg_no, where, lines)
                continue
            known = {l.item: l.part_number for l in sheet.lines}
            if any(known.get(l.item, l.part_number) != l.part_number for l in lines):
                # A different parts list under the same drawing number: either
                # a title block error, or a family drawing (all knobs share
                # OHC0003). The first keeps the number; this one is unnamed.
                unnamed.append(Sheet(dwg_no, where, lines, unnamed=True))
                continue
            # A parts list repeated (or continued) on several sheets: merge.
            sheet.lines.extend(l for l in lines if l.item not in known)
    return list(by_dwg.values()) + unnamed, warnings


# --------------------------------------------------------------------------
# Finding drawings in the repository
# --------------------------------------------------------------------------


def _pn_from_name(name: str) -> str | None:
    m = NAME_PN_RE.match(name)
    return m.group(1).upper() if m else None


def _file_version(pdf: Path) -> int:
    m = re.search(r"[._-]v(\d+)", pdf.stem, re.IGNORECASE)
    return int(m.group(1)) if m else 0


class Library:
    """Finds and caches parts lists for part numbers in a release folder."""

    def __init__(self, root: Path):
        self.root = root
        self.by_name: dict[str, list[Path]] = {}
        for pdf in sorted(root.rglob("*.pdf")):
            keys = {_pn_from_name(pdf.name), _pn_from_name(pdf.parent.name)}
            for key in keys - {None}:
                self.by_name.setdefault(key, []).append(pdf)
        # Where a folder holds several versions of a drawing, read the newest first.
        for paths in self.by_name.values():
            paths.sort(key=_file_version, reverse=True)
        self.parsed: set[Path] = set()
        self.sheets: dict[str, Sheet] = {}
        self.unnamed: list[Sheet] = []
        self.warnings: list[str] = []

    def _load(self, pdf: Path) -> None:
        if pdf in self.parsed:
            return
        self.parsed.add(pdf)
        print(f"  reading {pdf.relative_to(self.root)}", file=sys.stderr)
        sheets, warnings = parse_pdf(pdf)
        self.warnings.extend(warnings)
        for s in sheets:
            if s.unnamed:
                self.unnamed.append(s)
            else:
                self.sheets.setdefault(s.dwg_no, s)

    def find(self, pn: str) -> Sheet | None:
        """Parts list for a drawing number, or None if it has none."""
        pn = pn.upper()
        if pn in self.sheets:
            return self.sheets[pn]
        # The drawing is either in a file/folder named after it, or is an
        # extra sheet in its parent's file/folder (OH4A2A1-20 lives in the
        # OH4A2A1 folder; knob OHC0003-A-1AUGGN6 in "OHC0003 - ASSY, KNOBS").
        candidates = [pn]
        while "-" in candidates[-1]:
            candidates.append(candidates[-1].rsplit("-", 1)[0])
        for key in candidates:
            for pdf in self.by_name.get(key, []):
                self._load(pdf)
                if pn in self.sheets:
                    return self.sheets[pn]
        # Family drawings (knobs) give each assembly a sheet but not its own
        # number. Assembly "OHC0003-A-1AUGGN6" is the sheet that lists the
        # knob body "OHC0003-1AUGGN6".
        if "-A-" in pn:
            body = pn.replace("-A-", "-", 1)
            for sheet in self.unnamed + list(self.sheets.values()):
                if any(l.part_number.upper() == body for l in sheet.lines):
                    self.sheets[pn] = Sheet(pn, sheet.source, sheet.lines)
                    return self.sheets[pn]
        return None

    def resolve(self, name: str) -> Sheet | None:
        """Find a requested assembly. "OH4A4A1" also matches "OH4A4A1-1"."""
        return self.find(name) or self.find(f"{name}-1")


# --------------------------------------------------------------------------
# Building the order list
# --------------------------------------------------------------------------


def _number(qty: str) -> float | None:
    try:
        return float(qty)
    except ValueError:
        return None


@dataclass
class OrderLine:
    part_number: str
    description: str
    material: str
    qty: float = 0
    other_qty: list[str] = field(default_factory=list)
    used_in: list[str] = field(default_factory=list)
    # A sub-assembly whose parts list could not be found, so the parts inside
    # it (printed and COTS) are not in the list.
    unexpanded: bool = False


def build_order(lib: Library, requests: list[tuple[str, float]], expand: bool = True):
    totals: "OrderedDict[str, OrderLine]" = OrderedDict()
    problems: list[str] = []

    def add(sheet: Sheet, mult: float, path: tuple[str, ...]):
        for line in sheet.lines:
            pn = line.part_number.strip()
            if not pn:
                problems.append(f"{sheet.dwg_no} item {line.item}: no part number")
                continue
            qty = _number(line.qty)
            sub = lib.find(pn) if expand and pn.upper() != sheet.dwg_no else None
            if sub is not None and pn.upper() in path:
                problems.append(f"{sheet.dwg_no} item {line.item}: {pn} contains itself, not expanded")
                sub = None
            if sub is not None:
                if qty is None:
                    problems.append(f"{sheet.dwg_no} item {line.item}: sub-assembly {pn} has quantity '{line.qty}', counted as 1")
                    qty = 1
                add(sub, mult * qty, path + (sub.dwg_no,))
                continue
            unexpanded = expand and line.description.upper().startswith(("ASSY", "PRE-ASSY"))
            if unexpanded and pn.upper() not in totals:
                problems.append(f"no parts list found for sub-assembly {pn} ({line.description}, "
                                f"used in {sheet.dwg_no}); listed as one part")
            key = pn.upper()
            o = totals.get(key)
            if o is None:
                o = totals[key] = OrderLine(pn, line.description, line.material, unexpanded=unexpanded)
            if qty is None:
                o.other_qty.append(f"{line.qty} x{mult:g}" if mult != 1 else line.qty)
            else:
                o.qty += qty * mult
            if sheet.dwg_no not in o.used_in:
                o.used_in.append(sheet.dwg_no)

    for name, mult in requests:
        sheet = lib.resolve(name)
        if sheet is None:
            problems.append(f"{name}: no parts list found")
            continue
        print(f"{name}: using parts list of {sheet.dwg_no} from {sheet.source}", file=sys.stderr)
        add(sheet, mult, (sheet.dwg_no,))
    return list(totals.values()), problems


def is_cots(part_number: str) -> bool:
    """True for a bought part: anything without an OpenHornet part number."""
    return not part_number.strip().upper().startswith(OPENHORNET_PREFIXES)


def is_mcmaster(part_number: str) -> bool:
    return bool(MCMASTER_RE.match(part_number.strip().upper()))


def is_pcb(o: "OrderLine") -> bool:
    """A circuit board: an ABSIS board or a line described as a PCB."""
    return o.part_number.upper().startswith("ABSIS") or o.description.upper().startswith("PCB")


def write_csv(lines: list[OrderLine], out) -> None:
    writer = csv.writer(out)
    writer.writerow(["Part Number", "Description", "Material", "Qty", "Used In", "Note"])
    for o in sorted(lines, key=lambda o: o.part_number):
        qty = f"{o.qty:g}" if o.qty else ""
        if o.other_qty:
            qty = " + ".join(([qty] if qty else []) + o.other_qty)
        note = "Parts list not found: check this drawing for the parts inside it" if o.unexpanded else ""
        writer.writerow([o.part_number, o.description, o.material, qty, "; ".join(o.used_in), note])


def parse_request(text: str) -> tuple[str, float]:
    name, _, mult = text.partition(":")
    try:
        return name.strip(), float(mult) if mult else 1.0
    except ValueError:
        raise argparse.ArgumentTypeError(f"bad quantity in '{text}', use PN or PN:QTY")


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[3] / "release"
    ap = argparse.ArgumentParser(description="Build an order list (CSV) from OpenHornet assembly drawing parts lists.")
    ap.add_argument("assemblies", nargs="+", type=parse_request, metavar="PN[:QTY]",
                    help="assembly drawing numbers, e.g. OH4A4A1 or OH4A4A1-1:2 for two of them")
    ap.add_argument("-o", "--output", help="CSV file to write (default: print to the screen)")
    ap.add_argument("--release-dir", type=Path, default=default_root,
                    help=f"folder with the drawing PDFs (default: {default_root})")
    ap.add_argument("--cots-only", action="store_true",
                    help="list only commercial off-the-shelf parts (leave out OH... and ABSIS... parts you make)")
    ap.add_argument("--mcmaster", metavar="FILE",
                    help="write McMaster-Carr part numbers to this CSV instead of the main output")
    ap.add_argument("--no-expand", action="store_true",
                    help="list sub-assemblies as single lines instead of expanding their parts lists")
    args = ap.parse_args(argv)

    lib = Library(args.release_dir)
    lines, problems = build_order(lib, args.assemblies, expand=not args.no_expand)
    if args.cots_only:
        # Keep sub-assemblies that could not be expanded: they hide COTS
        # hardware. PCBs and their parts are not hardware, so they go.
        lines = [o for o in lines if (is_cots(o.part_number) or o.unexpanded) and not is_pcb(o)]

    if args.mcmaster:
        mcmaster = [o for o in lines if is_mcmaster(o.part_number)]
        lines = [o for o in lines if not is_mcmaster(o.part_number)]
        with open(args.mcmaster, "w", newline="", encoding="utf-8-sig") as f:
            write_csv(mcmaster, f)
        print(f"wrote {len(mcmaster)} McMaster-Carr parts to {args.mcmaster}", file=sys.stderr)

    if args.output:
        # utf-8-sig so Excel opens symbols such as the degree sign correctly.
        with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
            write_csv(lines, f)
        print(f"wrote {len(lines)} parts to {args.output}", file=sys.stderr)
    else:
        write_csv(lines, sys.stdout)

    for msg in lib.warnings + problems:
        print(f"warning: {msg}", file=sys.stderr)
    return 1 if not lines else 0


if __name__ == "__main__":
    sys.exit(main())
