# OpenHornet Parts List Reader

Tell it which assemblies you want to build. It finds their drawings in `release/`, reads the
**PARTS LIST** tables on them, and writes a CSV you can open in Excel and order from.

## Setup

Python 3.9 or newer, plus two libraries:

```
pip install -r utils/tools/pl_reader/requirements.txt
```

## Usage

Run from the repository root:

```
python utils/tools/pl_reader/pl_reader.py OH4A4A1 OH4A5A1 -o left_console_panels.csv
```

- Name assemblies by drawing number. `OH4A4A1` finds the drawing `OH4A4A1-1`; you can also
  give the full number (`OH4A4A1-1`) or a sub-assembly (`OH4A2A1-200`).
- Add `:QTY` to build more than one: `OH4A4A1:2`.
- Leave out `-o` to print the CSV to the screen.
- `--cots-only` keeps only commercial off-the-shelf (COTS) hardware, the parts you buy. It leaves
  out every part with an OpenHornet part number (`OH...`, `OHC...`): printed, cut and machined
  parts and knobs. It also leaves out PCBs (ABSIS boards and lines described as `PCB`). COTS parts inside
  OpenHornet assemblies are still counted, because assemblies are broken down into their parts
  first. An assembly whose parts list can't be found stays in the list with a note, so the COTS
  parts inside it aren't silently lost.
- `--mcmaster FILE` puts parts with McMaster-Carr catalog numbers (digits, one or two letters,
  digits, such as `91249A151`) in their own CSV; everything else stays in the main output.
- `--no-expand` lists sub-assemblies as single lines instead of their parts.
- `--release-dir PATH` reads drawings from another folder.

Progress and warnings go to the screen (stderr). Read the warnings: they say when a drawing
was not found, or a parts list could not be read.

## Output

One row per part number, sorted by part number:

| Column      | Meaning                                                            |
|-------------|--------------------------------------------------------------------|
| Part Number | As printed in the parts list (e.g. a McMaster-Carr number)          |
| Description | From the first parts list that mentions the part                   |
| Material    | From the parts list (`ACRL`, `PETG`, `SS`, `N/A`, ...)             |
| Qty         | Total needed for everything you asked for                          |
| Used In     | Drawing numbers whose parts lists call for it                      |
| Note        | Set on a sub-assembly whose parts list could not be found          |

The file is UTF-8 with a byte order mark so Excel shows symbols correctly.

## How it works

1. **Finding drawings.** Every PDF under `release/` is indexed by the part number that starts
   its file name or its folder name (`OH4A2A1-1 - ASSY, ...pdf`,
   `OH4A2A1 - ASSY, LANDING GEAR LEVER PANEL/`).
2. **Reading sheets.** Only sheets that print a parts list header are opened. Each sheet's
   parts list belongs to the drawing number in its title block (`DWG NO`), so one PDF can hold
   the parts lists of several sub-assemblies (sheet 3 of `OH4A2A1-1` is the parts list for
   `OH4A2A1-20`). Where every sheet repeats the parent's number, a view label such as
   `-11 ASSY` names the sub-assembly instead. Long parts lists split into two side-by-side
   blocks, rows without ruled lines between them, wrapped descriptions and indented parts lists
   (items `2.1`, `2.2` under item `2`) are handled. A parts list repeated on several sheets is
   counted once.
3. **Expanding sub-assemblies.** A line whose part number has its own parts list (in the same
   PDF, a PDF named after it, or a PDF in its parent's folder) is replaced by that parts list,
   multiplied by its quantity. This repeats down to the bottom level. Knob assemblies
   (`OHC0003-A-...`) are found on the sheet of `OHC0003 - ASSY, KNOBS` that lists their knob
   body.
4. **Adding up.** Remaining lines are summed by part number across all requested assemblies.
   A quantity that is not a number (for example `A/R`) is kept as text in the Qty column.

A whole console (`OH4A1`, about 400 part numbers) takes about a minute.

Things it does **not** do yet:

- Some drawings label a sub-assembly sheet with the wrong number or no number at all (for
  example `OH4A9-100`, `OH5A5A1-201`). Those sub-assemblies cannot be matched to their sheet,
  so they are listed as one line and named in a warning: check their drawing by hand.
- Without `--cots-only`, the CSV mixes parts you make (3D prints, laser-cut plates, PCBs) with
  parts you buy. `--cots-only` decides by part number prefix only.
- PCBs (`ABSIS...`, `OH...-10` boards) are listed as single parts; their electronic BOMs are
  not read.
- Drawing notes are not read. Some drawings say a part comes with another (for example a nut
  supplied with a switch) and should not be ordered separately; those still appear in the CSV.

## Possible future features

Not built yet; listed to guide later work.

### Reader

- A **make list** to go with `--cots-only`: OpenHornet parts grouped by how they are made
  (FDM, resin, laser cut, PCB), with the manufacturing file for each.
- Read drawing **notes** such as "included with their respective switches, should not be
  ordered separately", and drop or mark those lines.
- Read **PCB BOMs** (KiCad/JLCPCB outputs in `ECAD/`) so the through-hole parts you solder
  yourself are included.
- Read the **OH-PL-INTERCONNECT** parts list for cables and connectors.
- Choose assemblies by **name** ("FIRE TEST PANEL") or by console/section ("left console").
- Pick between **configurations/variants** on one drawing (e.g. `-1` / `-2` dash numbers,
  knob variants).
- **Cache** parsed parts lists so large assemblies (whole consoles) run instantly the second
  time.
- Report the drawing **revision** and file version used, and warn when two files claim the same
  drawing number.
- An **audit mode** that checks every drawing in `release/` for unreadable or inconsistent
  parts lists (missing item numbers, odd quantities).
- Map known **part number aliases** (e.g. the same screw listed under two numbers).

### CSV / order output

- **Inventory subtraction**: feed in a CSV of parts you already have and output only what is
  still needed to finish.
- **Vendor column** for other vendors (DigiKey, Mouser, Amazon, ...) worked out from part number
  patterns, with one file per vendor, like `--mcmaster` does for McMaster-Carr.
- **Order links**: a URL per part (e.g. McMaster product page) for one-click ordering.
- **Pack sizes and spares**: round up to the vendor's pack quantity, add a spare percentage for
  small hardware.
- **Prices** and an estimated total per vendor.
- **Breakdown view**: a second file or sheet listing quantities per assembly as well as the
  total.
- A formatted **.xlsx** workbook (frozen header, filters, columns sized, tabs per vendor).
- Vendor **bulk upload formats** (e.g. DigiKey/Mouser BOM upload CSV, McMaster order pad).
- Track **ordered / received** status between runs.
