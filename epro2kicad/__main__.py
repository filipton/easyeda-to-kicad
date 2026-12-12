"""Command line: python -m epro2kicad <project.epro|.epro2|.zip> [-o OUT] [--board NAME ...]"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import zipfile
from collections import Counter

from .convert import Options, convert_project, default_out
from .easyeda.project import FormatError, load


class _JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "lcsc":
        from .lcsc import main as parts
        return parts(argv[1:])
    parser = _JsonParser if "--json" in argv else argparse.ArgumentParser
    ap = parser(
        prog="epro2kicad",
        epilog="Use epro2kicad lcsc --help to add LCSC parts to a KiCad project.",
        description="Translate an EasyEDA Pro project (v2 .epro/.zip or v3 .epro2) into native KiCad 10 projects "
                    "(schematic + PCB + project libraries), one folder per board.")
    ap.add_argument("project", help="EasyEDA Pro project export (.epro, .epro2 or .zip)")
    ap.add_argument("-o", "--out", help="output folder (default: <project name>-kicad next to the input)")
    ap.add_argument("-b", "--board", action="append", help="only this board (repeatable; see --list)")
    ap.add_argument("--json", action="store_true", help="print a single JSON result for agents and scripts")
    ap.add_argument("--list", action="store_true", help="list the boards in the project and exit")
    ap.add_argument("--no-refill", action="store_true", help="do not fill zones / run DRC with kicad-cli")
    ap.add_argument("--no-checks", action="store_true", help="do not run ERC")
    ap.add_argument("--3d", dest="models", action="store_true",
                    help="download STEP models for the footprints from the EasyEDA library (internet)")
    ap.add_argument("--kicad-symbols", action="store_true",
                    help="use KiCad's standard symbols for standard parts (resistors, capacitors, diodes, transistors, "
                         "op-amps, connectors, ICs in KiCad's libraries ...); verified against the netlist")
    ap.add_argument("--tolerance", type=float, default=0.0, metavar="UM",
                    help="limits missed by this many micrometres or less count as rounding: the rules are written "
                         "that little lower (default 0 keeps the source limits)")
    ap.add_argument("--kicad-cli", help="path to kicad-cli (auto-detected otherwise)")
    try:
        a = ap.parse_args(argv)
        if not math.isfinite(a.tolerance) or a.tolerance < 0:
            raise ValueError("--tolerance must be a non-negative finite number")
        return _run(a)
    except (FormatError, OSError, ValueError, zipfile.BadZipFile, RuntimeError) as e:
        if "--json" in argv:
            print(json.dumps({"ok": False, "error": str(e), "boards": []}))
        else:
            print(f"epro2kicad: {e}", file=sys.stderr)
        return 2


def _summary(r):
    def counts(items):
        return dict(Counter(v["severity"] for v in items))
    drc, erc = r.checks.get("drc"), r.checks.get("erc")
    checks = {"connectivity": r.checks.get("connectivity"), "drc": None, "erc": None}
    if drc is not None:
        checks["drc"] = {"violations": counts(drc["violations"]), "unconnected": len(drc.get("unconnected_items", [])),
                         "schematic_parity": counts(drc.get("schematic_parity", []))}
    if erc is not None:
        checks["erc"] = counts(v for sheet in erc["sheets"] for v in sheet.get("violations", []))
    return {"name": r.board, "project": os.path.join(r.out_dir, os.path.basename(r.out_dir) + ".kicad_pro"),
            "report": os.path.join(r.out_dir, "conversion-report.md"), "files": r.files, "stats": r.stats,
            "checks": checks, "warnings": r.warnings, "failures": r.failures}


def _run(a) -> int:
    if a.list:
        proj = load(a.project)
        if a.json:
            print(json.dumps({"ok": True, "title": proj.title, "format": proj.fmt,
                              "boards": [{"name": b.name, "schematic": bool(b.schematic), "pcb": bool(b.pcb)}
                                         for b in proj.boards]}))
            return 0
        print(f"{proj.title}  (EasyEDA Pro v{proj.fmt})")
        for b in proj.boards:
            parts = [p for p, ok in (("schematic", b.schematic), ("pcb", b.pcb)) if ok]
            print(f"  {b.name:30} {' + '.join(parts) or 'empty'}")
        return 0

    out = os.path.abspath(a.out) if a.out else default_out(a.project)
    opts = Options(refill_zones=not a.no_refill, run_checks=not a.no_checks, boards=a.board, kicad_cli=a.kicad_cli,
                   download_3d=a.models, kicad_symbols=a.kicad_symbols, tolerance=a.tolerance / 1000)
    reps = convert_project(a.project, out, opts, log=(lambda _: None) if a.json else print)
    if not reps:
        raise FormatError("No boards to convert. Use --list to check the archive.")
    failed = any(r.failures for r in reps)
    if a.json:
        print(json.dumps({"ok": not failed, "boards": [_summary(r) for r in reps]}))
        return int(failed)
    print()
    for r in reps:
        con = r.checks.get("connectivity")
        drc = r.checks.get("drc") or {}
        line = f"{r.board}: {r.out_dir}"
        if con:
            status = "match" if con["identical"] else "differ"
            if not con["nets_checked"]:
                status = "no PCB nets to compare"
            line += f"\n    schematic/PCB nets: {status} ({con['nets_checked']} nets)"
        for error in r.failures:
            line += f"\n    {error}"
        if drc:
            line += f"\n    unconnected items: {len(drc.get('unconnected_items', []))}"
        line += f"\n    report: {os.path.join(r.out_dir, 'conversion-report.md')}"
        print(line)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
