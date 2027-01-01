"""Stacked-transform guard, ViewBox, contract-driven rendering and engineering notes."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = _bootstrap.ROOT

from tests.test_drawing_rules_and_classifier import (
    _make_double_miter_tube_topology,
    _make_multiface_drilled_tube_topology,
)
from drawing_harness import part_classifier as pc
from drawing_harness import planner, sc_helpers, solidcraft_assembly_engine
from drawing_harness.backends.solidcraft import compile_solidcraft_recipe
from drawing_harness.completeness import evaluate_sheet_completeness
from drawing_harness.part_rules import DrawingSettings, EmittedSheetLedger, TitleBlockMetadata
from drawing_harness.render_bent import _draw_bent_sheet
from drawing_harness.render_part import _draw_standard_part_sheet

IDENTITY = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def _at(z: float) -> list[list[float]]:
    """Column-major placement translated along Z, as `component.list` reports it."""
    return IDENTITY[:3] + [[0.0, 0.0, z, 1.0]]


def _occ(component: int, name: str, transform: list[list[float]]) -> dict:
    return {"component": component, "id": component * 100, "name": name, "transform": transform}


def _comp(cid: int, children: list[dict] | None = None, bodies: list[str] | None = None, name: str = "c") -> dict:
    return {"id": cid, "name": name, "children": children or [], "bodies": bodies or []}


class FakeSolidCraft:
    """Records `call_command` calls and answers with SolidCraft's reply shapes."""

    def __init__(self, replies: dict | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.replies = replies or {}
        self._views: dict[str, list[float]] = {}
        self._n = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def call_tool(self, name, arguments):
        cmd, params = arguments["id"], arguments["params"]
        self.calls.append((cmd, params))
        self._n += 1
        res = self.replies.get(cmd, {})
        if cmd in ("drawing.view.base", "drawing.view.flat", "drawing.view.detail"):
            vid = f"v{self._n}"
            self._views[vid] = params.get("position_mm") or params["place"]["at"]
            res = {"view": vid, **(res or {})}
        elif cmd == "drawing.view.inspect":
            x, y = self._views[params["view"]]
            res = {
                "boundary_mm": {"min": [x - 40.0, y - 10.0], "max": [x + 40.0, y + 10.0]},
                "direction": {"x": [1.0, 0.0, 0.0], "y": [0.0, 1.0, 0.0]},
                "rotation": 0.0,
            }
        elif cmd == "drawing.dimension.add":
            res = self.replies.get(cmd, {"dimension": f"d{self._n}", "value": 45.0})
        return {"content": [{"type": "text", "text": json.dumps(res)}]}

    def of(self, cmd: str) -> list[dict]:
        return [p for c, p in self.calls if c == cmd]


def _make_crowded_notched_tube_topology() -> dict:
    """The drilled tube plus a 20 x 20 cut-out near each end of the top wall (crowded enough for a detail view)."""
    topo = _make_multiface_drilled_tube_topology()
    walls = []
    for u0 in (100.0, 380.0):
        for normal, centroid in (
            ([1.0, 0.0, 0.0], [u0, 30.0, 39.0]), ([-1.0, 0.0, 0.0], [u0 + 20.0, 30.0, 39.0]),
            ([0.0, 1.0, 0.0], [u0 + 10.0, 20.0, 39.0]), ([0.0, -1.0, 0.0], [u0 + 10.0, 40.0, 39.0]),
        ):
            walls.append({"surface_type": "plane", "index": 20 + len(walls), "area": 40.0,
                          "plane_normal": normal, "centroid": centroid})
    return {"faces": topo["faces"] + walls, "edges": topo["edges"]}


def _render_part(topology: dict, rule_type: str, replies: dict | None = None):
    sc = FakeSolidCraft(replies)
    ledger = EmittedSheetLedger(sheet_index=1, sheet_name="01_X", part_id="X", rule_type=rule_type)
    _draw_standard_part_sheet(
        sc,
        sheet_name="01_X",
        body_name="Body1",
        occ_path=[],
        geom=pc.PartGeometry(topology),
        rule_type=rule_type,
        meta={},
        settings=DrawingSettings(),
        ledger=ledger,
    )
    return sc, ledger


class TestPreFlightStackedTransforms(unittest.TestCase):
    def test_two_instances_in_the_same_place_are_rejected_by_name(self):
        comps = [
            _comp(0, [_occ(1, "Rail:1", _at(0.0)), _occ(1, "Rail:2", _at(0.0))]),
            _comp(1, bodies=["Body1"]),
        ]
        with self.assertRaisesRegex(RuntimeError, r"Rail:1.*Rail:2"):
            sc_helpers.check_duplicate_instance_transforms(comps)

    def test_separated_instances_and_shared_identity_of_different_parts_pass(self):
        comps = [
            _comp(0, [_occ(1, "Rail:1", _at(0.0)), _occ(1, "Rail:2", _at(3814.0)), _occ(2, "Plate:1", _at(0.0))]),
            _comp(1, bodies=["Body1"]),
            _comp(2, bodies=["Body2"]),
        ]
        sc_helpers.check_duplicate_instance_transforms(comps)

    def test_instances_placed_through_separate_sub_assemblies_are_not_stacked(self):
        comps = [
            _comp(0, [_occ(1, "Panel:1", _at(0.0)), _occ(1, "Panel:2", _at(963.0))]),
            _comp(1, [_occ(2, "Tube:1", _at(0.0))]),
            _comp(2, bodies=["Body1"]),
        ]
        sc_helpers.check_duplicate_instance_transforms(comps)

    def test_stacked_sub_assemblies_are_rejected(self):
        comps = [
            _comp(0, [_occ(1, "Panel:1", _at(5.0)), _occ(1, "Panel:2", _at(5.0))]),
            _comp(1, [_occ(2, "Tube:1", _at(0.0))]),
            _comp(2, bodies=["Body1"]),
        ]
        with self.assertRaisesRegex(RuntimeError, r"Panel:1.*Panel:2"):
            sc_helpers.check_duplicate_instance_transforms(comps)

    def test_pipeline_refuses_a_stacked_step_before_creating_a_drawing(self):
        fake = FakeSolidCraft(
            {
                "component.list": {
                    "components": [
                        _comp(0, [_occ(1, "Rail:1", _at(0.0)), _occ(1, "Rail:2", _at(0.0))]),
                        _comp(1, bodies=["Body1"]),
                    ]
                }
            }
        )
        with tempfile.TemporaryDirectory() as td:
            step = Path(td) / "stacked.step"
            step.write_text("ISO-10303-21;", encoding="utf-8")
            with mock.patch.object(solidcraft_assembly_engine, "SolidCraftMcpClient", return_value=fake), \
                    mock.patch.object(solidcraft_assembly_engine, "resolve_solidcraft_cli", return_value=step):
                with self.assertRaisesRegex(RuntimeError, "identical placement"):
                    solidcraft_assembly_engine.build_step_assembly_drawings(step, out_dir=td, log_path=None)
        self.assertEqual(fake.of("drawing.create"), [])
        self.assertEqual(fake.of("file.save"), [])


class TestViewBoxScalesAndCli(unittest.TestCase):
    def test_view_box_reads_the_inspect_boundary_and_unpacks(self):
        box = sc_helpers.ViewBox.from_inspect({"boundary_mm": {"min": [1.0, 2.0], "max": [11.0, 22.0]}})
        self.assertEqual(tuple(box), (1.0, 2.0, 11.0, 22.0))
        self.assertEqual((box.x0, box.y1), (1.0, 22.0))

    def test_fractional_scale_fits_without_int_parsing(self):
        self.assertEqual(sc_helpers.scale_den("1:2.5"), 2.5)
        # 200 mm at 1:2.5 is exactly 80 mm: fits, scale kept
        self.assertEqual(sc_helpers.fit_ortho_scale("1:2.5", 100.0, 132.0, 200.0, 80.0), ("1:2.5", 2.5))
        # 300 mm overflows at 1:2.5 (120 mm) and at 1:3 (100 mm) -> 1:5 (60 mm)
        self.assertEqual(sc_helpers.fit_ortho_scale("1:2.5", 100.0, 132.0, 300.0, 80.0), ("1:5", 5.0))

    def test_cli_falls_back_to_path_lookup_when_app_bundle_is_absent(self):
        with tempfile.TemporaryDirectory() as td:
            on_path = Path(td) / "solidcraft-cli"
            on_path.write_text("")
            with mock.patch.object(sc_helpers, "DEFAULT_CLI", Path(td) / "missing"), \
                    mock.patch.object(sc_helpers.shutil, "which", return_value=str(on_path)):
                self.assertEqual(sc_helpers.resolve_solidcraft_cli(), on_path)
                self.assertIsNone(sc_helpers.resolve_solidcraft_cli(Path(td) / "explicit-missing"))


class TestContractDrivenRendering(unittest.TestCase):
    def test_t11_with_perpendicular_holes_gets_a_second_longitudinal_view(self):
        _, ledger = _render_part(_make_multiface_drilled_tube_topology(), "T11")
        self.assertIn("side", ledger.views_created)

    def test_perpendicular_wall_holes_are_dimensioned_on_the_second_view(self):
        sc, _ = _render_part(_make_multiface_drilled_tube_topology(), "T11")
        side_view = next(
            f"v{i}" for i, (cmd, prm) in enumerate(sc.calls, start=1)
            if cmd == "drawing.view.base" and prm["view"] != "iso" and prm["view"]["direction"] == [-0.0, -1.0, -0.0]
        )
        kinds = [p["kind"] for p in sc.of("drawing.dimension.add") if p["view"] == side_view]
        directions = [k["linear"]["direction"] for k in kinds if "linear" in k]
        self.assertEqual(directions, ["horizontal", "vertical"])  # u and transverse position
        self.assertEqual(sum("radial" in k for k in kinds), 1)  # Ø10 callout

    def test_plain_tube_keeps_no_middle_view(self):
        _, ledger = _render_part(_make_double_miter_tube_topology(), "T11")
        self.assertNotIn("side", ledger.views_created)

    def test_miters_are_dimensioned_when_the_rule_contract_asks_not_only_on_t11(self):
        for rule_type in ("T3", "T8", "T11"):
            with self.subTest(rule_type):
                _, ledger = _render_part(_make_double_miter_tube_topology(), rule_type)
                self.assertEqual(ledger.miter_angles_dimensioned, 2)
        _, ledger = _render_part(_make_double_miter_tube_topology(), "T1")
        self.assertEqual(ledger.miter_angles_dimensioned, 0)

    def test_holes_are_dimensioned_for_every_contract_that_requires_them(self):
        for rule_type in ("T3", "T12", "T2"):
            with self.subTest(rule_type):
                _, ledger = _render_part(_make_multiface_drilled_tube_topology(), rule_type)
                self.assertTrue(ledger.hole_diameter_dimensioned)
                self.assertGreaterEqual(ledger.hole_u_positions_dimensioned, 2)
        _, ledger = _render_part(_make_multiface_drilled_tube_topology(), "T1")
        self.assertFalse(ledger.hole_diameter_dimensioned)


def _segments(x0, y0, x1, y1):
    corners = [[x0, y0], [x0, y1], [x1, y1], [x1, y0]]
    return {"segments": [{"line": [a, b]} for a, b in zip(corners, corners[1:] + corners[:1])]}


def _render_bent(cutout_shapes: list[dict], replies: dict | None = None):
    """300 x 200 flat blank with one bend, in the flat's own mm."""
    flat = {
        "outline": [[[0.0, 0.0], [300.0, 0.0], [300.0, 200.0], [0.0, 200.0]]],
        "bends": [{"start": [0.0, 30.0], "end": [300.0, 30.0], "angle_deg": 90.0, "direction": "down"}],
        "cutout_shapes": cutout_shapes,
    }
    sc = FakeSolidCraft(replies)
    ledger = EmittedSheetLedger(sheet_index=1, sheet_name="01_X", part_id="X", rule_type="T9")
    _draw_bent_sheet(
        sc,
        sheet_name="01_X",
        body_name="Body1",
        occ_path=[],
        geom=pc.PartGeometry(_make_double_miter_tube_topology()),
        meta={},
        flat_data=flat,
        settings=DrawingSettings(),
        ledger=ledger,
    )
    flat_dims = [p["kind"]["flat_distance"] for p in sc.of("drawing.dimension.add") if "flat_distance" in p["kind"]]
    return sc, ledger, flat_dims


class TestBentSheetHolesAndCutouts(unittest.TestCase):
    def test_every_flat_hole_position_is_dimensioned_in_u_and_v(self):
        sc, ledger, dims = _render_bent(
            [{"circle": {"center": [40.0, 60.0], "radius": 5.0}}, {"circle": {"center": [200.0, 60.0], "radius": 5.0}}]
        )
        targets = [(d["b"]["hole"], d["direction"]["along"]) for d in dims if "hole" in d.get("b", {})]
        self.assertEqual(
            targets,
            [([40.0, 60.0], [1.0, 0.0]), ([200.0, 60.0], [1.0, 0.0]), ([40.0, 60.0], [0.0, 1.0])],
        )
        self.assertEqual(ledger.hole_u_positions_dimensioned, 2)
        self.assertEqual(ledger.hole_v_positions_dimensioned, 1)
        self.assertTrue(ledger.hole_diameter_dimensioned)

    def test_flat_stations_run_from_one_datum_in_ascending_order_covering_cutout_edges(self):
        _, ledger, dims = _render_bent(
            [{"circle": {"center": [200.0, 60.0], "radius": 5.0}}, _segments(60.0, 80.0, 110.0, 130.0)]
        )
        stations = [d for d in dims if "hole" in d["b"] or d["b"].get("corner") not in ([300.0, 0.0], [0.0, 200.0])]
        stations = [d for d in stations if "bend" not in d["b"]]
        self.assertTrue(all(d["a"] == {"corner": [0.0, 0.0]} for d in stations))
        along_u = [next(iter(d["b"].values()))[0] for d in stations if d["direction"]["along"] == [1.0, 0.0]]
        along_v = [next(iter(d["b"].values()))[1] for d in stations if d["direction"]["along"] == [0.0, 1.0]]
        self.assertEqual(along_u, [60.0, 110.0, 200.0])  # both cut-out edges and the hole
        self.assertEqual(along_v, [60.0, 80.0, 130.0])
        self.assertEqual(ledger.cutouts_dimensioned_count, 1)
        self.assertEqual(ledger.hole_u_positions_dimensioned, 1)
        self.assertEqual(ledger.hole_v_positions_dimensioned, 1)


class TestBentSheetGateAForHolesOnTwoFaces(unittest.TestCase):
    """A T9 has no `side` view: the flat pattern is where web and flange holes are dimensioned."""

    FLAT_HOLES = [{"circle": {"center": [x, y], "radius": r}} for x, y, r in
                  ((40.0, 60.0, 4.0), (200.0, 60.0, 4.0), (120.0, 15.0, 5.0))]

    def _hole_faults(self, ledger: EmittedSheetLedger) -> list[str]:
        # 3 holes in 3D: 2 on the web (Ø8) and 1 on the perpendicular flange (Ø10)
        facts = pc.PartGeometry(_make_multiface_drilled_tube_topology()).to_geometry_facts(
            part_id="X", component_name="X", rule_type="T9"
        )
        return [f["rule"] for f in evaluate_sheet_completeness(facts, ledger) if f["rule"].startswith("HOLE")]

    def test_flat_pattern_that_dimensions_every_hole_passes(self):
        _, ledger, _ = _render_bent(self.FLAT_HOLES)
        self.assertEqual(self._hole_faults(ledger), [])
        # The counts survive the JSON round trip a CAD backend makes
        self.assertEqual(self._hole_faults(EmittedSheetLedger.from_dict(ledger.to_dict())), [])

    def test_hole_missing_from_the_flat_pattern_still_fails(self):
        _, ledger, _ = _render_bent(self.FLAT_HOLES[:2])
        self.assertEqual(self._hole_faults(ledger), ["HOLE-04"])

    def test_hole_whose_dimension_could_not_be_placed_still_fails(self):
        _, ledger, _ = _render_bent(self.FLAT_HOLES, {"drawing.dimension.add": {}})
        ledger.hole_diameter_dimensioned = True
        ledger.hole_u_positions_dimensioned = ledger.hole_v_positions_dimensioned = 2
        self.assertEqual(self._hole_faults(ledger), ["HOLE-04"])


class TestDetailViewSymmetryNote(unittest.TestCase):
    def test_note_names_the_letter_solidcraft_gave_the_detail_view(self):
        sc, ledger = _render_part(
            _make_crowded_notched_tube_topology(), "T11", {"drawing.view.detail": {"letter": "C"}}
        )
        note = "NOTA: PORMENOR C SIMÉTRICO NO OUTRO TOPO (1 FACE)."
        self.assertIn(note, ledger.notes)
        self.assertIn(note, [p["content"] for p in sc.of("drawing.note.add")])


class TestDetailAndSideViewShareTheSheet(unittest.TestCase):
    def test_face_side_and_detail_are_stacked_top_down_without_overlap(self):
        sc, ledger = _render_part(_make_crowded_notched_tube_topology(), "T11")
        self.assertEqual(ledger.views_created[:2], ["face", "side"])
        ids = {f"v{i}": cmd for i, (cmd, _) in enumerate(sc.calls, start=1)}
        face_id = next(k for k, c in ids.items() if c == "drawing.view.base")
        side_id = [k for k, c in ids.items() if c == "drawing.view.base"][1]
        detail_id = next(k for k, c in ids.items() if c == "drawing.view.detail")

        def dim_ys(view_id):
            return [p["line_through_mm"][1] for p in sc.of("drawing.dimension.add") if p["view"] == view_id]

        # Every dimension line of one view stays in its own band: face above side above detail
        self.assertLess(max(dim_ys(side_id)), min(dim_ys(face_id)))
        self.assertLess(max(dim_ys(detail_id)), min(dim_ys(side_id)))


class TestEngineeringNote(unittest.TestCase):
    def _note(self, tb: TitleBlockMetadata):
        sc = FakeSolidCraft()
        ledger = EmittedSheetLedger(sheet_index=1, sheet_name="01_X", part_id="X", rule_type="T1")
        sc_helpers.add_engineering_note(sc, sheet_name="01_X", tb=tb, table_top_mm=61.0, ledger=ledger, warnings=[])
        return sc.of("drawing.note.add"), ledger

    def test_specified_metadata_is_rendered_left_of_the_sheet_above_the_table(self):
        tb = TitleBlockMetadata(
            material_grade="S235JR", surface_finish="Galvanizado a Quente", general_tolerance="ISO 2768-mK"
        )
        (note,), ledger = self._note(tb)
        expected = "Material: S235JR | Acabamento: Galvanizado a Quente | Tolerância geral: ISO 2768-mK"
        self.assertEqual(note["content"], expected)
        self.assertEqual(ledger.notes, [expected])
        x, y = note["at"]
        self.assertLess(x, 30.0)
        self.assertGreater(y, 61.0)

    def test_empty_metadata_adds_no_note(self):
        notes, ledger = self._note(TitleBlockMetadata(general_tolerance=""))
        self.assertEqual(notes, [])
        self.assertEqual(ledger.notes, [])

class TestSingleSheetEngineeringNote(unittest.TestCase):
    def _notes(self, title_block: dict) -> tuple[list[dict], dict]:
        plan = planner.plan_drawing({
            "source": {"source_kind": "descriptor", "name": "ZZ1_CN001_CH_Placa", "size_mm": [200.0, 100.0, 6.0]},
            "settings": {"title_block": title_block},
        })
        with tempfile.TemporaryDirectory() as td:
            steps = compile_solidcraft_recipe(plan, Path(td))["steps"]
        tools = [s["tool"] for s in steps]
        if "drawing.note.add" in tools:
            self.assertLess(tools.index("drawing.note.add"), tools.index("drawing.save_file"))
        return [s["args"] for s in steps if s["tool"] == "drawing.note.add"], plan

    def test_single_sheet_recipe_prints_the_same_note_above_the_table_area(self):
        (note,), plan = self._notes(
            {"material_grade": "S235JR", "surface_finish": "Galvanizado", "general_tolerance": "ISO 2768-mK"}
        )
        self.assertEqual(
            note["content"], "Material: S235JR | Acabamento: Galvanizado | Tolerância geral: ISO 2768-mK"
        )
        self.assertEqual(note["anchor"], {"sheet": "01_ZZ1_CN001_CH_Placa"})
        self.assertGreater(note["at"][1], 49.0)  # above the title block

    def test_only_non_empty_values_are_printed(self):
        (note,), _ = self._notes({"surface_finish": "Pintado RAL 7016", "general_tolerance": ""})
        self.assertEqual(note["content"], "Acabamento: Pintado RAL 7016")
        notes, _ = self._notes({"general_tolerance": ""})
        self.assertEqual(notes, [])


if __name__ == "__main__":
    unittest.main()
