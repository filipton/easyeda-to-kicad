"""Offline part import and remote placement checks. Run with python3 -m epro2kicad.test_lcsc."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from . import lcsc, provider
from .easyeda.project import Doc
from .easyeda.records import Rec
from .sexp import find, find_all, loads

STEP = b"ISO-10303-21;\nEND-ISO-10303-21;\n"


class Parts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pro = self.root / "Test.kicad_pro"
        self.pro.write_text("{}")
        self.attrs = {"Symbol": "s", "Footprint": "f", "Manufacturer Part": "Test", "Designator": "U?",
                      "3D Model Title": "Case", "3D Model Transform": "0,0,0,90,0,0,10,0,0"}
        sym = Doc("s", "Test", [Rec("PIN", "1", {"x": -10}), Rec("PIN", "2", {"x": 10})])
        fp = Doc("f", "Case+1", [Rec("PAD", "1", {"layerId": 1, "num": "1",
                                                 "defaultPad": {"padType": "RECT", "width": 20, "height": 10}})])
        self.stub(lcsc, "CACHE", str(self.root / "cache"))
        self.api = self.stub(lcsc, "_get", return_value=[{"attributes": self.attrs}])
        self.read_doc = lcsc._doc
        self.docs = self.stub(lcsc, "_doc", side_effect=lambda comp, kind: sym if kind == "sym" else fp)
        self.stub(lcsc, "choose", return_value=None)
        self.stub(lcsc, "fetch_component", side_effect=self.component)
        self.lookup = self.stub(lcsc, "find_model", return_value="new")
        self.fetch_model = lcsc.fetch_model
        self.model = self.stub(lcsc, "fetch_model", return_value=STEP)
        self.stub(provider, "remote_settings", return_value={})
        self.stub(provider._workers, "run", side_effect=lambda fn: fn())

    def stub(self, *args, **kwargs):
        p = patch.object(*args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    @staticmethod
    def component(key):
        if key == "old":
            raise lcsc.NotInLibrary("gone")
        return {"uuid": key, "dataStr": '{"model":"step"}'}

    def cli(self, *codes, project=None, flags=(), rc=0):
        out = io.StringIO()
        with redirect_stdout(out), patch.object(lcsc, "copy_to_clipboard") as copy:
            result = lcsc.main([*codes, "--project", str(project or self.root), "--json", *flags])
        copy.assert_not_called()
        self.assertEqual(result, rc, out.getvalue())
        reply = json.loads(out.getvalue())
        self.assertEqual(reply["ok"], rc == 0)
        return reply["parts"]

    def test_project_and_cached_reimport(self):
        ok, bad = self.cli("c11", "bogus", project=self.pro, flags=["--lib", "Parts"], rc=1)
        self.assertTrue(ok["ok"])
        self.assertFalse(bad["ok"])
        self.assertIn("part number", bad["error"])
        self.assertEqual(ok["code"], "C11")
        self.assertEqual(ok["symbol"], "Parts:Test")
        self.assertEqual(ok["model_status"], "added")
        self.assertEqual(Path(ok["model_path"]).read_bytes(), STEP)
        sym = find(loads(Path(ok["symbol_path"]).read_text()), "symbol")
        self.assertIn(["Footprint", ok["footprint"]], [p[1:3] for p in find_all(sym, "property")])
        fp = loads(Path(ok["footprint_path"]).read_text())
        self.assertEqual(ok["footprint"], "Parts:" + fp[1])
        self.assertEqual(find(fp, "model")[1], "${KIPRJMOD}/Parts.3dshapes/" + fp[1] + ".step")
        self.lookup.assert_called_once_with("Case")
        self.api.side_effect = AssertionError("offline")
        before = self.snapshot()
        again, = self.cli("C11", flags=["--lib", "Parts"])
        self.assertEqual(again["symbol"], ok["symbol"])
        self.assertEqual(self.snapshot(), before)

    def test_missing_and_failed_step(self):
        self.attrs.pop("3D Model Title")
        p, = self.cli("C11")
        self.assertEqual(p["model_status"], "missing")
        self.assertIsNone(p["model_path"])
        self.assertTrue(p["warnings"])
        self.attrs["3D Model"] = "new"
        self.attrs["Manufacturer Part"] = "Second"
        self.model.side_effect = lcsc.LcscError("offline")
        q, = self.cli("C12")
        self.assertEqual(q["model_status"], "failed")
        self.assertIn("offline", str(q["warnings"]))
        self.assertNotEqual(p["footprint"], q["footprint"])
        self.assertIsNone(find(loads(Path(q["footprint_path"]).read_text()), "model"))

    def test_incomplete_step(self):
        with patch.object(lcsc, "_cached", return_value=b"ISO-10303-21;\nHEADER;"):
            with self.assertRaises(lcsc.LcscError):
                self.fetch_model("partial")

    def test_keep_model(self):
        p, = self.cli("C11", flags=["--no-3d"])
        self.assertEqual(p["model_status"], "skipped")
        self.lookup.assert_not_called()
        full, = self.cli("C11")
        before = self.snapshot()
        self.model.side_effect = lcsc.LcscError("offline")
        for flags in ([], ["--no-3d"]):
            q, = self.cli("C11", flags=flags)
            self.assertEqual(q["model_status"], "preserved")
            self.assertEqual(q["model_path"], full["model_path"])
            self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and "cache" not in p.parts}

    def test_malformed_part_in_batch(self):
        normal = self.docs.side_effect
        def read(comp, kind):
            self.docs.side_effect = normal
            return self.read_doc({"uuid": "broken", "dataStr": "[bad"}, kind)
        self.docs.side_effect = read
        first, second = self.cli("C11", "C12", rc=1)
        self.assertIn("line 1", first["error"])
        self.assertTrue(second["ok"])

    def test_preflight(self):
        table = self.root / "fp-lib-table"
        for text in ('(sym_lib_table)', '(fp_lib_table', '(fp_lib_table)(extra)', '(fp_lib_table (lib))',
                     '(fp_lib_table (version 7) (version 7))', '(fp_lib_table (version 7)")',
                     '(fp_lib_table (lib (name "LCSC")(type "KiCad")(uri "other.pretty")))'):
            with self.subTest(text=text):
                table.write_text(text)
                before = self.snapshot()
                err, = self.cli("C11", rc=1)
                self.assertIn("fp-lib-table", err["error"])
                self.assertEqual(self.snapshot(), before)
        table.unlink()
        (self.root / "LCSC.kicad_sym").write_text("(kicad_symbol_lib (symbol))")
        before = self.snapshot()
        err, = self.cli("C11", rc=1)
        self.assertIn("LCSC.kicad_sym", err["error"])
        self.assertEqual(self.snapshot(), before)

    def test_append_preserves_other_entries(self):
        table = self.root / "sym-lib-table"
        symbols = self.root / "LCSC.kicad_sym"
        entry = b'(lib (name "Me") (type "KiCad") (uri "${KIPRJMOD}/Custom.kicad_sym"))'
        other = b'# my symbol\r\n  (symbol "Other"   (property "Value" "Local"))'
        table.write_bytes(b"(sym_lib_table\r\n  " + entry + b"\r\n)\r\n# end (table)\r\n")
        symbols.write_bytes(b"(kicad_symbol_lib (version 20251024)\r\n" + other + b"\r\n)")
        self.cli("C11")
        self.assertIn(entry, table.read_bytes())
        self.assertTrue(table.read_bytes().endswith(b"# end (table)\r\n"))
        self.assertIn(other, symbols.read_bytes())
        before = self.snapshot()
        self.cli("C11")
        self.assertEqual(self.snapshot(), before)

    def test_edits(self):
        p, = self.cli("C11")
        for key in ("symbol_path", "footprint_path", "model_path"):
            with self.subTest(key=key):
                path = Path(p[key])
                saved = path.read_bytes()
                path.write_bytes(saved.replace(b'"Value" "Test"', b'"Value" "Changed"') if key == "symbol_path" else
                                 saved.replace(b"(LCSC", b"(Edited") if key == "footprint_path" else b"other STEP")
                before = self.snapshot()
                err, = self.cli("C11", rc=1)
                self.assertIn(path.name, err["error"])
                self.assertEqual(self.snapshot(), before)
                path.write_bytes(saved)

    def test_project_errors(self):
        self.assertEqual(self.cli("C11", project=self.root / "gone.kicad_pro", rc=2), [])
        self.assertEqual(self.cli("C11", flags=["--lib", "../other"], rc=2), [])
        self.api.assert_not_called()

    def test_invalid_args(self):
        self.assertEqual(self.cli(rc=2), [])
        self.api.assert_not_called()

    def test_provider(self):
        self.attrs["3D Model"] = "old"
        p = provider.Prepared("C11")
        self.assertFalse(p.error, p.problem)
        self.lookup.assert_not_called()
        man = p.manifest(True)
        self.lookup.assert_called_once_with("Case")
        self.assertIn("3dmodel", {a["asset_type"] for a in man["assets"]})
        fp = loads(p.files["footprint"][0].decode())
        self.assertEqual(find(fp, "model")[1], provider.model_path(fp[1]))
        sym = find(loads(p.files["symbol"][0].decode()), "symbol")
        self.assertIn(["Footprint", provider.LIBRARY + ":" + fp[1]], [n[1:3] for n in find_all(sym, "property")])
        self.assertNotIn("3dmodel", {a["asset_type"] for a in p.manifest(False)["assets"]})

    def test_provider_shared_package(self):
        names = [{f["target_name"] for f in provider.Prepared(code).manifest(True)["assets"]
                  if f["asset_type"] != "symbol"} for code in ("C11", "C12")]
        self.assertFalse(names[0] & names[1])

    def test_provider_failure(self):
        self.model.side_effect = lcsc.LcscError("offline")
        p = provider.Prepared("C11")
        self.assertTrue(p.info["has_3d"])
        man = p.manifest(True)
        self.assertIn("offline", man["note"])
        self.assertFalse(p.info["has_3d"])
        self.assertNotIn("3dmodel", {a["asset_type"] for a in man["assets"]})
        self.assertIsNone(find(loads(p.files["footprint"][0].decode()), "model"))

    def test_clipboard_uses_selected_unit(self):
        node = loads('(symbol "Test" (symbol "Test_0_1" (pin passive line (number "A")))'
                     ' (symbol "Test_1_1" (pin passive line (number "B")))'
                     ' (symbol "Test_2_1" (pin passive line (number "C"))))')
        self.stub(lcsc, "choose", return_value=("Device", "Example", {}))
        self.stub(lcsc, "stock_symbol", return_value=node)
        data = lcsc.import_part("C11", str(self.root), log=lambda s: None)
        inst = loads("(x " + data["clipboard"] + ")")[-1]
        self.assertEqual({pin[1] for pin in find_all(inst, "pin")}, {"A", "B"})


if __name__ == "__main__":
    unittest.main()
