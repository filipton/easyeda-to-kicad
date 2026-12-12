# epro2kicad

Turn **EasyEDA Pro** projects into native **KiCad 10** projects, and place **LCSC parts** from inside KiCad.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/flow-dark.svg">
  <img src="docs/flow-light.svg" alt="An EasyEDA Pro project goes through epro2kicad and comes out as a KiCad 10 project that KiCad itself has checked" width="880">
</picture>

![A converted board in KiCad's 3D viewer](docs/screenshots/board.png)

## Install

Use Python 3.9 or later and KiCad 10. The standalone command runs without opening KiCad.
To install the extension too, close KiCad first.

```sh
git clone https://github.com/filipton/easyeda-to-kicad
cd easyeda-to-kicad
uv tool install .                   # standalone command, or use pipx install .
python3 -m epro2kicad.install       # optional toolbar and Remote Symbols panel
```

Use `uv tool uninstall epro2kicad` for the command or `python3 -m epro2kicad.install --uninstall` for the extension.

## Import a project

| From | How |
|---|---|
| Schematic or PCB editor | **Import EasyEDA Pro project**, right end of the top toolbar |
| Any KiCad window (macOS) | **KiCad → Services → Import EasyEDA Pro Project…** or `⇧⌘I` |
| Finder | double-click an `.epro` / `.epro2`, or drop it on the import window |
| Terminal | `epro2kicad MyProject.epro2` |

Each board becomes its own KiCad project folder, with a `conversion-report.md` saying what was translated and what
KiCad's checks found. The default destination gets a fresh name on repeat imports. An explicit output path
refuses existing board folders. Review net mismatches, missing parts, fills and fabrication layers before
updating the PCB from the schematic or using a board for production.

## What carries over

| | |
|---|---|
| **Schematic** | sheets, wires, net names, power symbols and links to PCB footprints |
| **PCB** | tracks, vias, pours, plane layers, silkscreen text where EasyEDA prints it, stackup, teardrops |
| **Rules** | net classes, clearances, track and via sizes, as KiCad constraints and custom rules |
| **Libraries** | one symbol and one footprint library per board, 3D models on request |

## LCSC parts

`Shift+A` or the **LCSC parts** toolbar button in the schematic editor. Search, filter by parameter, see stock and
prices, and place a part with its symbol, footprint and 3D model. It works from the keyboard: type, `↑` `↓`, `Enter`.

![The LCSC parts panel](docs/screenshots/lcsc.png)

## Command line

```sh
epro2kicad MyProject.epro2 -o out/ --json
epro2kicad MyProject.epro2 -b Main --3d
epro2kicad lcsc C2040 C25804 --project out/Main/Main.kicad_pro --json
```

| Option | |
|---|---|
| `--list` | show the boards and stop |
| `-b NAME` | only this board (repeatable) |
| `--3d` | download STEP models from the EasyEDA library |
| `--kicad-symbols` | use KiCad's standard symbols where the netlist stays identical |
| `--tolerance UM` | lower rule limits by at most this many µm for rounding (default 0) |
| `--json` | return project and report paths, check results, warnings and failures |

With `--json`, read `boards[].checks` even on success. A null result means the check did not run.
Exit 1 means a check failed to run or a part failed to import. Exit 2 means invalid input or setup.
Conversion uses local files unless you request `--3d` or `--kicad-symbols`.

`lcsc` adds symbols, footprints and available STEP models to project libraries. It accepts a project
directory or a `.kicad_pro`. Check `parts[].model_status` and `warnings`. Use `--no-3d` to skip models,
`--lib` to choose another library if an entry differs, and `--json` or `--no-clipboard` to leave the
clipboard alone. Placement and wiring are separate steps. Concurrent CLI imports to the same project run one at a time.

## Checking a translation

```sh
python3 -m epro2kicad.test_convert && python3 -m epro2kicad.test_stock && python3 -m epro2kicad.test_lcsc
python3 tools/public_projects.py ../easyeda-samples/public --out ../public-check
uv run --with numpy --with pillow tools/gerber_check.py MyProject.epro2 Gerber_MyBoard.zip
```

`public_projects.py` verifies nine pinned public projects and the Avaota A1 Gerber archive by SHA-256.
Omit `--out` to fetch only. The checks cover conversion and KiCad readability. Inspect the JSON for design errors.

`gerber_check.py` compares rendered copper, mask, paste, outline, silk and drill files against EasyEDA exports.
For the public eight-layer Avaota A1 sample, select `--board "Avaota Pi A"` and its v1.4 Gerber ZIP.
