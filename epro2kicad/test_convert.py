"""Self-check of the translation rules that were measured against EasyEDA's own output (no files needed).

    python3 -m epro2kicad.test_convert
"""

from . import geom
from .easyeda.records import Rec
from .easyeda.rules import parse_rules
from .kicad import textfit
from .validate import compare, identical, pcb_net_names

MIL = 0.0254


def close(a, b, tol, what):
    assert abs(a - b) <= tol, f"{what}: {a} != {b} (+-{tol})"


def text_layout():
    # the "+" of a board's bottom silkscreen, fontSize 236.2205 mil, stroke 31.4961 mil: EasyEDA's Gerber draws its
    # bar 2.92608 mm long, centred 2.99974 mm above the anchor, the stroke's outer edge on the anchor
    F, t = 236.2205, 31.4961
    w, h, lines = textfit.ee_layout("+", F, t)
    x0, x1, y0, y1, base = lines[0]
    close((x1 - x0) * MIL, 2.92608, 0.002, "ink length of +")
    close((y0 + y1) / 2 * MIL, 2.99974, 0.002, "centre of + above the box")
    close(x0, t / 2, 1e-9, "the pen starts half a stroke inside the box")
    close(h, F, 1e-9, "one line is fontSize high")
    close(w, x1 + t / 2, 1e-9, "the box ends half a stroke after the ink")
    # the cap height follows the stroke width: (F - t) * 21 / 32
    close(textfit.fit("AB", 0, 0, 0, "LEFT_BOTTOM", 100, 8, False).h, 92 * 21 / 32, 1e-9, "cap height, 100/8")
    close(textfit.fit("AB", 0, 0, 0, "LEFT_BOTTOM", 45, 3, False).h, 42 * 21 / 32, 1e-9, "cap height, 45/3")
    # KiCad draws with at most a quarter of the text size: a bolder EasyEDA text grows by what the pen loses
    bold = textfit.fit("AB", 0, 0, 0, "LEFT_BOTTOM", 100, 30, False)
    pen = textfit.K_MAX_PEN * min(bold.w, bold.h)
    assert pen < 30, bold
    close(bold.h + pen, 70 * 21 / 32 + 30, 1e-3, "outer height of bold text")
    # lines are fontSize apart and the first is on top: an empty last line lifts the text by one line
    one = textfit.fit("AB", 0, 0, 0, "LEFT_BOTTOM", 50, 5, False)
    two = textfit.fit("AB\n", 0, 0, 0, "LEFT_BOTTOM", 50, 5, False)
    close(two.y - one.y, 50, 1e-6, "trailing newline")
    assert two.text == "AB" and one.hjust == "" and two.line_spacing == 1.0, two
    multi = textfit.fit("AB\nCDE", 0, 0, 0, "LEFT_BOTTOM", 50, 5, False)
    assert multi.text == "AB\nCDE" and multi.hjust == "left", multi
    close(multi.line_spacing * textfit.K_INTERLINE * multi.h, 50, 1e-6, "KiCad's line pitch is EasyEDA's")
    # the box hangs off the anchor as the origin says; bottom-side text is mirrored
    left = textfit.fit("R10", 100, 0, 0, "LEFT_BOTTOM", 45, 6, False)
    right = textfit.fit("R10", 100, 0, 0, "RIGHT_BOTTOM", 45, 6, False)
    box = textfit.ee_layout("R10", 45, 6)[0]
    close(left.x - right.x, box, 1e-6, "LEFT vs RIGHT origin")
    back = textfit.fit("R10", 100, 0, 0, "LEFT_BOTTOM", 45, 6, True)
    close(left.x - 100, 100 - back.x, 1e-6, "mirrored about the anchor")
    # signs sit at other heights in KiCad's font: the ink is matched, not the baseline
    minus = textfit.fit("-", 0, 0, 0, "LEFT_BOTTOM", 100, 10, False)
    m = 90 / 32
    ink_y = 5 + 16 * m  # EasyEDA's bar
    k = textfit.kicad_line("-")
    k_y = minus.y - (minus.h / 21 + minus.h - textfit.K_PEN_UP * 10 - textfit.K_FIRST_LINE * minus.h / 2) \
        + (1 - k[3]) * minus.h / 21  # KiCad's bar: baseline of a centred line + the glyph's height above it
    close(k_y, ink_y, 1e-6, "the minus sign's bar")


def polygons():
    # a keyhole bridge that lands on a corner repeats it: cleaning up must not cut the corner off
    sq = [(0, 0), (10, 0), (10, 0), (10, 10), (0, 10)]
    close(abs(geom.signed_area(geom.simplify_collinear(sq))), 100, 1e-9, "repeated corner")
    hole = [(4, 4), (6, 4), (6, 6), (4, 6)]
    pts = geom.simplify_collinear(geom.fracture([(0, 0), (10, 0), (10, 10), (0, 10)], [hole]))
    close(abs(geom.signed_area(pts)), 96, 1e-9, "outline with a hole")
    line = [(0, 0), (5, 0), (5, 0), (10, 0), (10, 10), (0, 10)]
    assert len(geom.simplify_collinear(line)) == 4, geom.simplify_collinear(line)


def rules():
    # 3.x spacing table (13 rows): row 7 is the copper pour, row 6 solid fills, 11 the outline, 12 holes
    table = [[4.0157], [5.9843] * 2, [5.9843] * 3, [5.9843] * 4, [5.9843] * 5, [5.9843] * 6,
             [11.811] + [5.9843] * 6, [10] * 8, [5.9843] * 6 + [11.811, 10, 5.9843],
             [5.9843] * 7 + [10, 5.9843, 5.9843], [5.9843] * 7 + [10, 5.9843, 5.9843, 5.9843],
             [11.811] * 7 + [10] + [11.811] * 3, [6.9] * 7 + [10] + [6.9] * 4]
    R = parse_rules([Rec("RULE", "SAFE:a", {"ruleType": "SAFE", "name": "a", "isDefault": True,
                                             "context": {"unit": "mm", "safeSpacing": [{"content": table}]}})])
    safe = R.default("SAFE")
    assert safe.value("zone", "track") == 10 and safe.value("fill", "track") == 11.811, "pour row"
    assert safe.value("zone", "outline") == 10 and safe.value("hole", "track") == 6.9, "outline / hole rows"
    # a project migrated from the old format: every rule typed OTHER, told apart by name and shape
    old = [Rec("RULE", "OTHER:safeClearance", {"ruleType": "OTHER", "name": "safeClearance", "isDefault": True, "context": {
        "unit": "mil", "deviceClearance": [[5.9] * 8 + [9.8, 5.9]] + [[5.9] + [0] * 7 + [9.8, 0]] * 7
        + [[9.8] * 10, [5.9] + [0] * 7 + [9.8, 0]], "thru2SmdClearance": 0, "holeClearance": 11.8}}),
           Rec("RULE", "OTHER:trackWidth", {"ruleType": "OTHER", "name": "trackWidth", "isDefault": True, "context": {
               "unit": "mil", "deviceClearance": 5.9, "thru2SmdClearance": 6, "holeClearance": 100}}),
           Rec("RULE", "OTHER:CopperRegion", {"ruleType": "OTHER", "name": "CopperRegion", "isDefault": True, "context": {
               "unit": "mil", "deviceClearance": 10, "thru2SmdClearance": 10, "holeClearance": "0"}}),
           Rec("RULE", "OTHER:Common", {"ruleType": "OTHER", "name": "Common", "isDefault": True, "context": {
               "unit": "mil", "deviceClearance": 0, "thru2SmdClearance": 0, "holeClearance": 11.8}})]
    R = parse_rules(old)
    assert R.default("SAFE").value("track", "via") == 5.9 and R.default("SAFE").value("outline", "track") == 9.8, R.safe
    assert R.default("TRACK") == (5.9, 6, 100) and R.default("COPPER").clearance == 10 and R.hole_to_hole == 11.8, R


def net_names():
    # the PCB decides which pads share a net; the schematic names the nets where it agrees
    pads = {("U1", "1"): "A", ("R1", "1"): "A", ("R1", "2"): "B", ("C1", "1"): "B", ("C1", "2"): "", ("J1", "1"): "A"}
    sch = {"VCC": {("U1", "1"), ("R1", "1"), ("J1", "1")}, "Net-(C1-Pad1)": {("R1", "2"), ("C1", "1")},
           "unconnected-(C1-Pad2)": {("C1", "2")}}
    cmp = compare(sch, pads)
    assert identical(cmp), cmp
    names, rename = pcb_net_names(sch, pads, cmp)
    assert rename == {"A": "VCC", "B": "Net-(C1-Pad1)"} and names[("C1", "2")] == "unconnected-(C1-Pad2)", (names, rename)
    # a pin wired to another net in the schematic: the pad keeps the net of the copper it sits on
    sch2 = {"VCC": {("U1", "1"), ("R1", "1")}, "Net-(C1-Pad1)": {("R1", "2"), ("C1", "1"), ("J1", "1")},
            "unconnected-(C1-Pad2)": {("C1", "2")}}
    cmp = compare(sch2, pads)
    assert not identical(cmp) and cmp["split"], cmp
    names, _ = pcb_net_names(sch2, pads, cmp)
    assert names[("J1", "1")] == names[("U1", "1")] == "VCC", names
    # a pad on copper whose pin hangs loose in the schematic is a difference too
    sch3 = dict(sch, VCC={("U1", "1"), ("R1", "1")}, **{"unconnected-(J1-Pad1)": {("J1", "1")}})
    cmp = compare(sch3, pads)
    assert cmp["open"] == [(("J1", "1"), "A")] and not identical(cmp), cmp
    # ... also when none of the net's pins is wired in the schematic
    pads4 = {**pads, ("J2", "1"): "X", ("J3", "1"): "X"}
    sch4 = dict(sch, **{"unconnected-(J2-Pad1)": {("J2", "1")}, "unconnected-(J3-Pad1)": {("J3", "1")}})
    cmp = compare(sch4, pads4)
    assert [nd for nd, _ in cmp["open"]] == [("J2", "1"), ("J3", "1")] and not identical(cmp), cmp
    # a net of a single pad connects nothing: it takes the name its pin has in the schematic, nothing differs
    pads5 = {**pads, ("J2", "1"): "OLD"}
    sch5 = dict(sch, **{"unconnected-(J2-Pad1)": {("J2", "1")}})
    cmp = compare(sch5, pads5)
    names, rename = pcb_net_names(sch5, pads5, cmp)
    assert identical(cmp) and names[("J2", "1")] == rename["OLD"] == "unconnected-(J2-Pad1)", (cmp, names)
    # a pad the PCB has no net for yet takes the schematic's, as updating the PCB from the schematic would
    pads6 = {**pads, ("J1", "1"): ""}
    cmp = compare(sch, pads6)
    names, _ = pcb_net_names(sch, pads6, cmp)
    assert identical(cmp) and cmp["extra"] == [(("J1", "1"), "VCC")] and names[("J1", "1")] == "VCC", (cmp, names)


def v3_records():
    from .easyeda.records import assemble_v3_wires, flip_v3_sch_y, norm_v3
    # an arc's point on the curve is referX/referY in v3 and flips with the rest
    arc = norm_v3({"type": "ARC", "id": "a"}, {"startX": -4, "startY": 0, "referX": 0, "referY": -4,
                                               "endX": 4, "endY": 0}, "SYMBOL")
    flip_v3_sch_y([arc])
    assert (arc.num("referenceX"), arc.num("referenceY")) == (0, 4), arc.d
    # a LINE belongs to its WIRE; one whose wire is gone is a leftover EasyEDA does not show
    rows = [norm_v3({"type": "WIRE", "id": "w1"}, {}, "SCH_PAGE"),
            norm_v3({"type": "LINE", "id": "l1"}, {"startX": 0, "startY": 0, "endX": 5, "endY": 0, "lineGroup": "w1"}, "SCH_PAGE"),
            norm_v3({"type": "LINE", "id": "l2"}, {"startX": 0, "startY": 9, "endX": 5, "endY": 9, "lineGroup": "gone"}, "SCH_PAGE")]
    out = assemble_v3_wires(rows)
    assert [r.id for r in out] == ["w1"] and out[0].d["segments"] == [(0, 0, 5, 0)], out


def net_integrity():
    # A track or zone with no numbered pads still owns its net name.
    pads = {("J1", "1"): "old", ("J1", "2"): ""}
    sch = {"shield": {("J1", "1")}, "bias": {("J1", "2"), ("R1", "1")}}
    cmp = compare(sch, pads)
    assert not identical(cmp) and cmp["absent"] == [(("R1", "1"), "bias")]
    names, rename = pcb_net_names(sch, pads, cmp, {"shield", "bias", "old"})
    assert names[("J1", "1")] != rename.get("shield", "shield")
    assert names[("J1", "2")] != rename.get("bias", "bias")
    assert not identical(compare(sch, {}))
    schematic = {"shield": set(pads)}
    result = compare(schematic, pads)
    names, _ = pcb_net_names(schematic, pads, result, {"old", "shield"})
    assert names[("J1", "2")] == "" and not identical(result), result
    # A fallback PCB name must not take the name a previously unassigned pad needs.
    source = {("J1", "1"): "A", ("J1", "2"): ""}
    schematic = {"A": {("J1", "2"), ("R1", "1")}}
    names, _ = pcb_net_names(schematic, source, compare(schematic, source))
    assert names[("J1", "1")] != names[("J1", "2")] == "A", names
    # A user label can start with "unconnected-" too.
    cmp = compare({"unconnected-detect": set(pads)}, {p: "X" for p in pads})
    assert identical(cmp) and cmp["rename"] == {"X": "unconnected-detect"}


def manufacturing_layers():
    from .easyeda.project import Doc, Project
    from .kicad.board import BoardConverter
    from .kicad.footprint import FpOptions, convert_pad
    from .kicad.layers import LayerMap
    from .kicad.footprint import _via_pad
    # In some v2 round holes the slot length is stale. The drill diameter is the height.
    hole = convert_pad(Rec("PAD", "h", {"layerId": 12, "defaultPad": {"padType": "ELLIPSE", "width": 140, "height": 140},
                                       "hole": {"holeType": "ROUND", "width": 118.1102, "height": 106.2992}}),
                       LayerMap(), (0, 0), FpOptions())
    assert hole.drill == (False, 2.69999968, 2.69999968), hole.drill
    via = _via_pad(Rec("VIA", "v", {"holeDiameter": 10, "viaDiameter": 20,
                                    "topSolderExpansion": -1000, "bottomSolderExpansion": 0}), (0, 0), [])
    assert via.layers == ["*.Cu", "B.Mask"], via
    assert via.flipped().layers == ["*.Cu", "F.Mask"]
    inherited = _via_pad(Rec("VIA", "v", {"holeDiameter": 10, "viaDiameter": 20}), (0, 0), [], (True, False))
    assert inherited.layers == inherited.flipped().layers == ["*.Cu", "B.Mask"]
    # The pad belongs to the bottom of the library footprint before the component is flipped.
    pad = convert_pad(Rec("PAD", "p", {"layerId": 2, "defaultPad": {"padType": "RECT", "width": 20, "height": 10},
                                      "topPasteExpansion": 0, "bottomPasteExpansion": -3937,
                                      "topSolderExpansion": -1000, "bottomSolderExpansion": 4}),
                      LayerMap(), (0, 0), FpOptions())
    assert pad.layers == ["B.Cu", "B.Mask"] and pad.mask_margin == 4 * MIL, pad
    doc = Doc("board", "Board", [
        Rec("RULE", "s", {"ruleType": "SOLDER", "name": "s", "isDefault": True,
                          "context": {"viaTopExpan": -1000, "viaBotExpan": 0}}),
        Rec("VIA", "v", {"holeDiameter": 10, "viaDiameter": 20,
                         "topSolderExpansion": 0, "bottomSolderExpansion": -1000}),
        Rec("ARC", "arc", {"startX": 0, "startY": 0, "endX": 100, "endY": 0,
                           "angle": 0.001, "layerId": 1, "width": 6, "locked": True})])
    board = BoardConverter(Project("test", 3), doc, "L", {}).convert().sexp
    items = {x[0]: x for x in board if isinstance(x, list)}
    assert ["tenting", ["front", "yes"], ["back", "no"]] in items["setup"]
    assert ["tenting", ["front", "no"], ["back", "yes"]] in items["via"]
    assert ["locked", "yes"] in items["segment"]


def sheet_links():
    from .easyeda.project import Doc, Page, Project, Schematic
    from .kicad.schematic import SchematicConverter
    # EasyEDA short markers may link separately named nets which remain distinct on the PCB.
    proj = Project("Example", 3)
    proj.symbols["s"] = Doc("s", "Bridge", [Rec("PIN", "1", {"x": -10}), Rec("PIN", "2", {"x": 10})],
                            {"symbolType": 22})
    doc = Doc("p", "main", [
        Rec("COMPONENT", "c", {"x": 100, "y": 0}),
        Rec("ATTR", "a", {"parentId": "c", "key": "Symbol", "value": "s"}),
        Rec("WIRE", "a1", {"segments": [(50, 0, 90, 0)]}),
        Rec("WIRE", "b1", {"segments": [(110, 0, 150, 0)]}),
        Rec("ATTR", "n1", {"parentId": "a1", "key": "NET", "value": "A"}),
        Rec("ATTR", "n2", {"parentId": "b1", "key": "NET", "value": "B"})])
    sch = Schematic("s", "Main", [Page("p", "main", 1, doc), Page("q", "Sheet", 2, Doc("q", "Sheet"))])
    def translate(nets):
        return SchematicConverter(proj, sch, "Main", "Main", {}, "Main", pcb_nets=nets).convert()
    res = translate({"A", "B"})
    assert len({n.lower() for n in res.files}) == 3, res.files.keys()
    assert res.stats["wires"] == 2 and res.stats["short_markers"] == 1, res.stats
    assert translate({"A"}).stats["wires"] == 3


def project_output():
    import os
    import tempfile
    from .convert import proj_name
    from .kicad.projectfile import write_lib_table
    from .sexp import loads
    assert proj_name("..") not in (".", "..")
    with tempfile.TemporaryDirectory() as td:
        table = os.path.join(td, "sym-lib-table")
        desc = 'Board "A" \\ prototype'
        write_lib_table(table, "sym", [("A", "A.kicad_sym", desc)])
        with open(table, encoding="utf-8") as f:
            assert loads(f.read())[-1][-1] == ["descr", desc]


def archive_integrity():
    import json
    from .easyeda.project import FormatError, parse_epru, parse_v2_doc
    value = "part\u2028number\u2029A"
    row = json.dumps(["TEXT", "id", value], ensure_ascii=False)
    assert len(parse_v2_doc(row, "s", "S", "sch").recs) == 1
    for read in (lambda: parse_epru(b'[]||{}|'), lambda: parse_epru(b'{"type":"DOCHEAD"}||[]|'),
                 lambda: parse_epru(b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":[1]}|'),
                 lambda: parse_v2_doc("[broken", "s", "S", "sch"),
                 lambda: parse_epru(b'{"type":"DOCHEAD"}||{"docType":"PCB"}|\n{"type":"VIA"}||{broken|')):
        try:
            read()
        except FormatError as e:
            assert "line" in str(e)
        else:
            raise AssertionError("corrupt record silently omitted")


def safe_import():
    import json
    import tempfile
    import zipfile
    from pathlib import Path
    from .convert import Options, convert_project
    from .kicad_plugin import default_out
    with tempfile.TemporaryDirectory() as td:
        src = Path(td, "source.epro")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("project.json", json.dumps({"pcbs": {"a": "A", "b": "B"}}))
            for name in ("a", "b"):
                z.writestr(f"PCB/{name}.epcb", '["HEAD",{}]')
        out = Path(default_out(str(src)))
        (out / "B").mkdir(parents=True)
        old = out / "B" / "B.kicad_pcb"
        old.write_text("edited")
        assert Path(default_out(str(src))) != out
        for opts in (Options(), Options(boards=["A", "missing"]), Options(kicad_cli=str(out / "missing"))):
            try:
                convert_project(str(src), str(out), opts, log=lambda _: None)
            except (FileExistsError, ValueError, FileNotFoundError):
                pass
            else:
                raise AssertionError("unsafe import")
            assert not (out / "A").exists() and old.read_text() == "edited"


def embedded_library():
    import json
    import tempfile
    import zipfile
    from pathlib import Path
    from .easyeda.project import load
    # Some v2 PCB files start with edited project footprints. Each has its own canvas.
    with tempfile.TemporaryDirectory() as td:
        src = Path(td, "source.epro")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("project.json", json.dumps({"pcbs": {"a": "A"}}))
            z.writestr("PCB/a.epcb", '\n'.join([
                '["DOCTYPE","FOOTPRINT","1.7"]', '["HEAD",{"uuid":"a_c1","title":"BGA"}]',
                '["CANVAS",0,0]', '["PAD","p1",0,"",1,"A1",0,0]',
                '["DOCTYPE","PCB","1.8"]', '["HEAD",{}]', '["CANVAS",50,60]']))
        proj = load(str(src))
        board = proj.pcbs["a"]
        assert not board.of("PAD") and board.of("CANVAS")[0].num("originX") == 50
        assert proj.footprints["a_c1"].of("PAD")[0].str("num") == "A1"


def agent_cli():
    import contextlib
    import io
    import json
    import tempfile
    import zipfile
    from pathlib import Path
    from .__main__ import main as cli
    with tempfile.TemporaryDirectory() as td:
        src = Path(td, "source.epro")
        with zipfile.ZipFile(src, "w") as z:
            z.writestr("project.json", json.dumps({"pcbs": {"a": "Example"}}))
            z.writestr("PCB/a.epcb", '["HEAD",{}]')
        for opts, expected in ((["--list"], 0), ([], 0), (["-b", "missing"], 2)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                assert cli([str(src), "--json", *opts]) == expected
            data = json.loads(out.getvalue())
            if expected:
                assert "error" in data
            elif opts:
                assert data["boards"][0]["name"] == "Example"
            else:
                board = data["boards"][0]
                assert Path(board["project"]).is_file() and Path(board["report"]).is_file()
                assert board["checks"]["drc"] is None


def duplicate_pads():
    from .easyeda.project import Doc, Project
    from .kicad.board import BoardConverter
    proj = Project("Test", 3)
    proj.footprints["f"] = Doc("f", "Test", [
        Rec("PAD", p, {"num": "1", "layerId": 1, "centerX": x,
                       "defaultPad": {"padType": "RECT", "width": 10, "height": 10}})
        for p, x in (("a", 0), ("b", 50))])
    doc = Doc("pcb", "Test", [
        Rec("COMPONENT", "c", {}),
        Rec("ATTR", "r", {"parentId": "c", "key": "Designator", "value": "J1"}),
        Rec("ATTR", "fp", {"parentId": "c", "key": "Footprint", "value": "f"}),
        Rec("PAD_NET", "n1", {"parentId": "c", "num": "1", "padId": "a", "padNet": "A"}),
        Rec("PAD_NET", "n2", {"parentId": "c", "num": "1", "padId": "b", "padNet": "B"})])
    def board(override=None):
        return BoardConverter(proj, doc, "L", {"f": "Test"}, pad_nets_override=override).convert()
    result = board()
    names, _ = pcb_net_names({}, result.pad_nets, compare({}, result.pad_nets), result.nets)
    assert board(names).nets == {"A", "B"} and result.warnings, names


def main():
    for check in (text_layout, polygons, rules, net_names, v3_records, net_integrity, manufacturing_layers, sheet_links,
                  project_output, archive_integrity, safe_import, embedded_library, agent_cli, duplicate_pads):
        check()
    print("translation rules: ok")


if __name__ == "__main__":
    main()
