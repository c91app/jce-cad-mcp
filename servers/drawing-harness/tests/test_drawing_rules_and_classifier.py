"""Auto-decimals, multi-face 3D holes, classifier and Gate A rules."""
from __future__ import annotations

import _bootstrap  # noqa: F401  (sys.path + temp export dir)

import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = _bootstrap.ROOT

from drawing_harness import part_classifier as pc
from drawing_harness.backends import fusion as fusion_be
from drawing_harness.completeness import evaluate_sheet_completeness
from drawing_harness.part_rules import (
    BendFeature,
    CutoutFeature,
    DrawingSettings,
    EmittedSheetLedger,
    HoleFeature,
    MiterEndFeature,
    PART_RULE_CONTRACTS,
    PartGeometryFacts,
)


def _circle_edge(centre: list[float], radius: float, radial_dir: list[float]) -> dict:
    start = [centre[i] + radius * radial_dir[i] for i in range(3)]
    mid = [centre[i] - radius * radial_dir[i] for i in range(3)]
    return {"start": start, "end": list(start), "mid": mid, "length": round(2.0 * math.pi * radius, 4)}


def _make_multiface_drilled_tube_topology() -> dict:
    """Hollow 60x40x2 tube (L=500) with 2 holes on Z wall (Ø8) and 1 through-hole on Y wall (Ø10)."""
    planes = [
        {"surface_type": "plane", "index": 0, "area": 20000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [250.0, 0.0, 20.0]},
        {"surface_type": "plane", "index": 1, "area": 18000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [250.0, 2.0, 20.0]},
        {"surface_type": "plane", "index": 2, "area": 18000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [250.0, 58.0, 20.0]},
        {"surface_type": "plane", "index": 3, "area": 20000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [250.0, 60.0, 20.0]},
        {"surface_type": "plane", "index": 4, "area": 30000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [250.0, 30.0, 0.0]},
        {"surface_type": "plane", "index": 5, "area": 28000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [250.0, 30.0, 2.0]},
        {"surface_type": "plane", "index": 6, "area": 28000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [250.0, 30.0, 38.0]},
        {"surface_type": "plane", "index": 7, "area": 30000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [250.0, 30.0, 40.0]},
        {"surface_type": "plane", "index": 8, "area": 384.0, "plane_normal": [-1.0, 0.0, 0.0], "centroid": [0.0, 30.0, 20.0]},
        {"surface_type": "plane", "index": 9, "area": 384.0, "plane_normal": [1.0, 0.0, 0.0], "centroid": [500.0, 30.0, 20.0]},
    ]
    cyls = [
        # 2 primary-wall holes (axis Z, d=8 -> r=4)
        {"surface_type": "cylinder", "index": 10, "area": 50.0, "cylinder": {"axis": [0.0, 0.0, 1.0], "radius": 4.0, "origin": [100.0, 30.0, 39.0]}},
        {"surface_type": "cylinder", "index": 11, "area": 50.0, "cylinder": {"axis": [0.0, 0.0, 1.0], "radius": 4.0, "origin": [400.0, 30.0, 39.0]}},
        # 1 perpendicular through-hole across BOTH Y walls (2 coaxial cylinder faces, axis Y, d=10 -> r=5)
        {"surface_type": "cylinder", "index": 12, "area": 62.8, "cylinder": {"axis": [0.0, 1.0, 0.0], "radius": 5.0, "origin": [250.0, 1.0, 20.0]}},
        {"surface_type": "cylinder", "index": 13, "area": 62.8, "cylinder": {"axis": [0.0, 1.0, 0.0], "radius": 5.0, "origin": [250.0, 59.0, 20.0]}},
    ]
    edges = [
        {"start": [0.0, 0.0, 0.0], "end": [500.0, 0.0, 0.0], "mid": [250.0, 0.0, 0.0], "length": 500.0},
        {"start": [0.0, 60.0, 0.0], "end": [500.0, 60.0, 0.0], "mid": [250.0, 60.0, 0.0], "length": 500.0},
        {"start": [0.0, 0.0, 40.0], "end": [500.0, 0.0, 40.0], "mid": [250.0, 0.0, 40.0], "length": 500.0},
        {"start": [0.0, 60.0, 40.0], "end": [500.0, 60.0, 40.0], "mid": [250.0, 60.0, 40.0], "length": 500.0},
        # Z-wall hole circular edges
        _circle_edge([100.0, 30.0, 40.0], 4.0, [1.0, 0.0, 0.0]),
        _circle_edge([100.0, 30.0, 38.0], 4.0, [1.0, 0.0, 0.0]),
        _circle_edge([400.0, 30.0, 40.0], 4.0, [1.0, 0.0, 0.0]),
        _circle_edge([400.0, 30.0, 38.0], 4.0, [1.0, 0.0, 0.0]),
        # Y-wall perpendicular hole circular edges (both walls)
        _circle_edge([250.0, 0.0, 20.0], 5.0, [1.0, 0.0, 0.0]),
        _circle_edge([250.0, 2.0, 20.0], 5.0, [1.0, 0.0, 0.0]),
        _circle_edge([250.0, 58.0, 20.0], 5.0, [1.0, 0.0, 0.0]),
        _circle_edge([250.0, 60.0, 20.0], 5.0, [1.0, 0.0, 0.0]),
    ]
    return {"faces": planes + cyls, "edges": edges}


class TestQuarterMmAutoDecimalsAndFormatting(unittest.TestCase):
    def test_auto_decimals_resolves_zero_one_and_two_places(self):
        s_auto = DrawingSettings(decimals="auto")
        self.assertEqual(s_auto.resolve_decimals(100.0), 0)
        self.assertEqual(s_auto.resolve_decimals(100.002), 0)
        self.assertEqual(s_auto.resolve_decimals(1080.5), 1)
        self.assertEqual(s_auto.resolve_decimals(12.3), 1)
        self.assertEqual(s_auto.resolve_decimals(99.25), 2)
        self.assertEqual(s_auto.resolve_decimals(12.75), 2)
        self.assertEqual(s_auto.resolve_decimals(10.05), 2)

    def test_explicit_decimals_override_auto(self):
        self.assertEqual(DrawingSettings(decimals=0).resolve_decimals(99.25), 0)
        self.assertEqual(DrawingSettings(decimals=1).resolve_decimals(99.25), 1)
        self.assertEqual(DrawingSettings(decimals=2).resolve_decimals(100.0), 2)

    def test_fmt_num_preserves_quarter_and_hundredth_mm_without_rounding_away(self):
        self.assertEqual(pc._fmt_num(100.0), "100")
        self.assertEqual(pc._fmt_num(1080.5), "1080.5")
        self.assertEqual(pc._fmt_num(99.25), "99.25")
        self.assertEqual(pc._fmt_num(12.75), "12.75")
        self.assertEqual(pc._fmt_num(2.0), "2")
        self.assertEqual(pc._fmt_num(1.5), "1.5")
        self.assertEqual(pc._fmt_num(2.25), "2.25")


class TestScaleCapAndHeightFitting(unittest.TestCase):
    def test_jce_ortho_scales_capped_at_80(self):
        self.assertEqual(max(pc.JCE_ORTHO_SCALES), 80)
        self.assertNotIn(100, pc.JCE_ORTHO_SCALES)
        self.assertEqual(pc.pick_jce_ortho_scale(15000.0, max_paper_w_mm=132.0), "1:80")

    def test_pick_jce_ortho_scale_steps_down_for_height_and_supports_float_min_den(self):
        # Width 500 fits in 132 at 1:5 (100 <= 132), but height 400 overflows 70 (80 > 70) -> steps to 1:10
        self.assertEqual(
            pc.pick_jce_ortho_scale(500.0, max_paper_w_mm=132.0, part_height_mm=400.0, max_paper_h_mm=70.0),
            "1:10",
        )
        # Float min_scale_den (e.g. from parse_scale_ratio on 1:2.5) skips 1:1 and 1:2
        self.assertEqual(
            pc.pick_jce_ortho_scale(100.0, max_paper_w_mm=132.0, min_scale_den=2.5),
            "1:3",
        )


class TestMultiFace3DHolesAndGateA(unittest.TestCase):
    def test_part_geometry_detects_perpendicular_holes_and_exports_all_to_facts(self):
        geom = pc.PartGeometry(_make_multiface_drilled_tube_topology())
        self.assertTrue(geom.is_hollow_tube)
        # Primary face is +Z (2 holes)
        self.assertEqual(len(geom.holes), 2)
        # Perpendicular Y-wall through-hole deduplicated to 1 entry
        self.assertEqual(len(geom.perpendicular_holes), 1)
        perp = geom.perpendicular_holes[0]
        self.assertAlmostEqual(perp["u"], 250.0, places=1)
        self.assertAlmostEqual(perp["n"], 20.0, places=1)
        self.assertAlmostEqual(perp["d"], 10.0, places=1)

        facts = geom.to_geometry_facts(part_id="T_MULTI", component_name="T_MULTI", rule_type="T11")
        # ALL 3D holes (2 primary + 1 perpendicular) must be present in PartGeometryFacts
        self.assertEqual(facts.hole_count, 3)
        self.assertTrue(facts.has_perpendicular_holes)
        self.assertEqual(facts.distinct_hole_axes_count, 2)
        dias = sorted(h.diameter_mm for h in facts.holes)
        self.assertEqual(dias, [8.0, 8.0, 10.0])

    def test_gate_a_catches_missing_secondary_view_for_perpendicular_holes(self):
        geom = pc.PartGeometry(_make_multiface_drilled_tube_topology())
        facts = geom.to_geometry_facts(part_id="T_MULTI", component_name="T_MULTI", rule_type="T11")

        # Sheet rendered ONLY face + end_section (dropped 'side' view where perpendicular hole lives!)
        ledger_missing_side = EmittedSheetLedger(
            sheet_index=3,
            sheet_name="03_T_MULTI",
            part_id="T_MULTI",
            rule_type="T11",
            views_created=["face", "end_section", "iso"],
            overall_dims_count=1,
            section_dims_count=2,
            hole_diameter_dimensioned=True,
            hole_u_positions_dimensioned=2,
            hole_v_positions_dimensioned=1,
            table_row_count=1,
            material_text="Tubo 60x40x2 mm",
            title_block_text="T_MULTI\nTubo\nTubo 60x40x2 mm",
        )
        rules_hit = {f["rule"] for f in evaluate_sheet_completeness(facts, ledger_missing_side)}
        self.assertIn("HOLE-04", rules_hit)

        # Once 'side' longitudinal view is included, Gate A passes cleanly!
        ledger_with_side = EmittedSheetLedger(
            sheet_index=3,
            sheet_name="03_T_MULTI",
            part_id="T_MULTI",
            rule_type="T11",
            views_created=["face", "side", "end_section", "iso"],
            overall_dims_count=1,
            section_dims_count=2,
            hole_diameter_dimensioned=True,
            hole_u_positions_dimensioned=3,
            hole_v_positions_dimensioned=2,
            table_row_count=1,
            material_text="Tubo 60x40x2 mm",
            title_block_text="T_MULTI\nTubo\nTubo 60x40x2 mm",
        )
        self.assertEqual(evaluate_sheet_completeness(facts, ledger_with_side), [])


def _half_circle_edges(centre: list[float], radius: float) -> list[dict]:
    """One circle in the XY plane exported as two half arcs (no closed edge)."""
    cx, cy, cz = centre
    east, west = [cx + radius, cy, cz], [cx - radius, cy, cz]
    half = round(math.pi * radius, 4)
    return [
        {"start": east, "end": west, "mid": [cx, cy + radius, cz], "length": half},
        {"start": west, "end": east, "mid": [cx, cy - radius, cz], "length": half},
    ]


def _plate_topology(extra_faces: list[dict], extra_edges: list[dict]) -> dict:
    """200 x 80 x 5 flat plate plus the given features."""
    faces = [
        {"surface_type": "plane", "index": 0, "area": 16000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [100.0, 40.0, 0.0]},
        {"surface_type": "plane", "index": 1, "area": 16000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [100.0, 40.0, 5.0]},
    ]
    edges = [
        {"start": [0.0, y, z], "end": [200.0, y, z], "mid": [100.0, y, z], "length": 200.0}
        for y in (0.0, 80.0)
        for z in (0.0, 5.0)
    ]
    return {"faces": faces + extra_faces, "edges": edges + extra_edges}


def _cyl_face(index: int, origin: list[float], radius: float) -> dict:
    return {"surface_type": "cylinder", "index": index, "area": 50.0,
            "cylinder": {"axis": [0.0, 0.0, 1.0], "radius": radius, "origin": origin}}


class TestHolesSplitIntoArcs(unittest.TestCase):
    def test_hole_split_into_two_half_arcs_is_counted_once_and_gate_a_catches_its_omission(self):
        # Two half-cylinder faces, and two half arcs on each side of the plate
        topo = _plate_topology(
            [_cyl_face(2, [60.0, 40.0, 0.0], 5.0), _cyl_face(3, [60.0, 40.0, 0.0], 5.0)],
            _half_circle_edges([60.0, 40.0, 5.0], 5.0) + _half_circle_edges([60.0, 40.0, 0.0], 5.0),
        )
        geom = pc.PartGeometry(topo)
        self.assertEqual([(h["u"], h["v"], h["d"]) for h in geom.holes], [(60.0, 40.0, 10.0)])
        facts = geom.to_geometry_facts(part_id="P", component_name="P", rule_type="T2")
        self.assertEqual(facts.hole_count, 1)
        ledger = EmittedSheetLedger(sheet_index=1, sheet_name="01_P", part_id="P", rule_type="T2")
        self.assertIn("HOLE-01", {f["rule"] for f in evaluate_sheet_completeness(facts, ledger)})

    def test_slot_ends_and_fillets_are_not_holes(self):
        # Obround slot: two half cylinders on different axes, each with half arcs on both faces
        slot_faces = [_cyl_face(2, [60.0, 40.0, 0.0], 5.0), _cyl_face(3, [100.0, 40.0, 0.0], 5.0)]
        slot_edges = []
        for z in (0.0, 5.0):
            for cx, side in ((60.0, -1.0), (100.0, 1.0)):
                slot_edges.append({"start": [cx, 35.0, z], "end": [cx, 45.0, z],
                                   "mid": [cx + side * 5.0, 40.0, z], "length": round(math.pi * 5.0, 4)})
        # Quarter-circle corner fillet of radius 8
        k = 8.0 / math.sqrt(2.0)
        slot_faces.append(_cyl_face(4, [8.0, 8.0, 0.0], 8.0))
        for z in (0.0, 5.0):
            slot_edges.append({"start": [0.0, 8.0, z], "end": [8.0, 0.0, z],
                               "mid": [8.0 - k, 8.0 - k, z], "length": round(math.pi * 4.0, 4)})
        geom = pc.PartGeometry(_plate_topology(slot_faces, slot_edges))
        self.assertEqual(geom.all_3d_holes, [])
        self.assertEqual(geom.holes, [])


def _make_double_miter_tube_topology() -> dict:
    """Hollow 60x30x3 tube (outer L=400, inner L=280) with 45 deg miters at both ends."""
    planes = [
        {"surface_type": "plane", "index": 0, "area": 12000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [200.0, 0.0, 15.0]},
        {"surface_type": "plane", "index": 1, "area": 10000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [200.0, 3.0, 15.0]},
        {"surface_type": "plane", "index": 2, "area": 10000.0, "plane_normal": [0.0, -1.0, 0.0], "centroid": [200.0, 57.0, 15.0]},
        {"surface_type": "plane", "index": 3, "area": 12000.0, "plane_normal": [0.0, 1.0, 0.0], "centroid": [200.0, 60.0, 15.0]},
        {"surface_type": "plane", "index": 4, "area": 20000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [200.0, 30.0, 0.0]},
        {"surface_type": "plane", "index": 5, "area": 18000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [200.0, 30.0, 3.0]},
        {"surface_type": "plane", "index": 6, "area": 18000.0, "plane_normal": [0.0, 0.0, -1.0], "centroid": [200.0, 30.0, 27.0]},
        {"surface_type": "plane", "index": 7, "area": 20000.0, "plane_normal": [0.0, 0.0, 1.0], "centroid": [200.0, 30.0, 30.0]},
        # 45-degree miter faces at start (x=0..60) and end (x=340..400), visible along Z
        {"surface_type": "plane", "index": 8, "area": 700.0, "plane_normal": [-0.7071, 0.7071, 0.0], "centroid": [30.0, 30.0, 15.0]},
        {"surface_type": "plane", "index": 9, "area": 700.0, "plane_normal": [0.7071, 0.7071, 0.0], "centroid": [370.0, 30.0, 15.0]},
    ]
    edges = [
        # Outer z=0 longitudinal edges
        {"start": [0.0, 0.0, 0.0], "end": [400.0, 0.0, 0.0], "mid": [200.0, 0.0, 0.0], "length": 400.0},
        {"start": [60.0, 60.0, 0.0], "end": [340.0, 60.0, 0.0], "mid": [200.0, 60.0, 0.0], "length": 280.0},
        # Outer z=30 (+n) longitudinal edges
        {"start": [0.0, 0.0, 30.0], "end": [400.0, 0.0, 30.0], "mid": [200.0, 0.0, 30.0], "length": 400.0},
        {"start": [60.0, 60.0, 30.0], "end": [340.0, 60.0, 30.0], "mid": [200.0, 60.0, 30.0], "length": 280.0},
        # Outer z=30 (+n) 45-degree miter edges at start and end
        {"start": [0.0, 0.0, 30.0], "end": [60.0, 60.0, 30.0], "mid": [30.0, 30.0, 30.0], "length": round(math.hypot(60.0, 60.0), 4)},
        {"start": [400.0, 0.0, 30.0], "end": [340.0, 60.0, 30.0], "mid": [370.0, 30.0, 30.0], "length": round(math.hypot(60.0, 60.0), 4)},
        # Back z=0 miter edges (must NOT be chosen over +n outer edges)
        {"start": [0.0, 0.0, 0.0], "end": [60.0, 60.0, 0.0], "mid": [30.0, 30.0, 0.0], "length": round(math.hypot(60.0, 60.0), 4)},
        {"start": [400.0, 0.0, 0.0], "end": [340.0, 60.0, 0.0], "mid": [370.0, 30.0, 0.0], "length": round(math.hypot(60.0, 60.0), 4)},
    ]
    return {"faces": planes, "edges": edges}


class TestPartGeometryMiterMethods(unittest.TestCase):
    def test_find_miter_edge_pair_and_short_longitudinal_edge(self):
        geom = pc.PartGeometry(_make_double_miter_tube_topology())
        self.assertEqual(len(geom.miter_ends), 2)

        start_pair = geom.find_miter_edge_pair("start")
        self.assertIsNotNone(start_pair)
        start_miter, start_long = start_pair
        self.assertAlmostEqual(start_miter["mid"][0], 30.0, places=1)
        self.assertAlmostEqual(start_miter["mid"][2], 30.0, places=1)
        self.assertAlmostEqual(start_long["length"], 400.0, places=1)

        end_pair = geom.find_miter_edge_pair("end")
        self.assertIsNotNone(end_pair)
        end_miter, end_long = end_pair
        self.assertAlmostEqual(end_miter["mid"][0], 370.0, places=1)
        self.assertAlmostEqual(end_miter["mid"][2], 30.0, places=1)
        self.assertAlmostEqual(end_long["length"], 400.0, places=1)

        short_edge = geom.find_short_longitudinal_edge()
        self.assertIsNotNone(short_edge)
        self.assertAlmostEqual(short_edge["length"], 280.0, places=1)
        self.assertAlmostEqual(short_edge["mid"][2], 30.0, places=1)

    def test_straight_tube_returns_none_for_miter_and_short_edge(self):
        geom = pc.PartGeometry(_make_multiface_drilled_tube_topology())
        self.assertIsNone(geom.find_miter_edge_pair("start"))
        self.assertIsNone(geom.find_miter_edge_pair("end"))
        self.assertIsNone(geom.find_short_longitudinal_edge())


class TestFromDictContractsAndFusionBackend(unittest.TestCase):
    def test_part_geometry_facts_json_round_trip_and_unknown_keys(self):
        orig = PartGeometryFacts(
            part_id="ZZ1_CN201",
            component_name="ZZ1_CN201_TU_Longarina",
            rule_type="T11",
            qty=4,
            length_mm=966.25,
            width_mm=60.0,
            thickness_mm=40.0,
            wall_thickness_mm=2.5,
            inner_length_mm=886.25,
            is_round_bar=False,
            bar_diameter_mm=None,
            is_hollow_tube=True,
            is_bent_sheet=False,
            bends=[BendFeature(1, 90.0, 2.0, 4.0, "up")],
            miter_ends=[MiterEndFeature("start", 45.0, (-0.7071, 0.7071, 0.0))],
            holes=[
                HoleFeature(45.0, 20.0, 7.0, (0.0, 0.0, 1.0)),
                HoleFeature(250.0, 15.0, 10.0, (0.0, 1.0, 0.0)),
            ],
            cutouts=[CutoutFeature(57.0, 123.0, 7.0, 33.0, 66.0, 26.0)],
            assembly_bom_rows=0,
            is_subassembly=False,
            parent_subassembly="ZZ1_CN200",
        )
        wire = json.loads(json.dumps(orig.to_dict()))
        wire["unknown_future_field"] = "ignored"
        restored = PartGeometryFacts.from_dict(wire)
        self.assertEqual(restored, orig)
        self.assertIsInstance(restored.holes[0].axis, tuple)
        self.assertIsInstance(restored.miter_ends[0].face_normal, tuple)

    def test_emitted_sheet_ledger_json_round_trip_and_partial_defaults(self):
        orig = EmittedSheetLedger(
            sheet_index=7,
            sheet_name="07_CN201",
            part_id="ZZ1_CN201",
            rule_type="T11",
            backend="fusion",
            sheet_format="A4_PORTRAIT",
            views_created=["face", "side", "end_section", "iso"],
            unlabeled_diff_scale_views=["iso(1:10)"],
            has_flat_pattern=False,
            flat_blank_dims_count=0,
            bend_lines_dimensioned=0,
            bend_note_present=False,
            miter_angles_dimensioned=2,
            inner_length_dimensioned=True,
            holes_center_marks_count=3,
            hole_diameter_dimensioned=True,
            hole_u_positions_dimensioned=3,
            hole_v_positions_dimensioned=2,
            cutouts_dimensioned_count=1,
            overall_dims_count=1,
            section_dims_count=2,
            radial_bar_diameter_dimensioned=False,
            bar_center_mark_present=False,
            balloons_count=0,
            table_row_count=1,
            material_text="Tubo 60x40x2.5 mm",
            title_block_text="ZZ1_CN201\nLongarina\nTubo 60x40x2.5 mm",
            notes=["ISO 2768-mK"],
        )
        wire = json.loads(json.dumps(orig.to_dict()))
        wire["extra_key"] = 123
        restored = EmittedSheetLedger.from_dict(wire)
        self.assertEqual(restored, orig)

        minimal = EmittedSheetLedger.from_dict({"part_id": "P_MIN"})
        self.assertEqual(minimal.part_id, "P_MIN")
        self.assertEqual(minimal.sheet_index, 1)
        self.assertEqual(minimal.views_created, [])

    def test_fusion_backend_preserves_nested_facts_and_ledger_via_from_dict(self):
        plan = {
            "job_name": "FUSION_TUBE",
            "plan_id": "plan-001",
            "family": "long",
            "sheet_format": "A4_PORTRAIT",
            "source": {"source_kind": "fusion", "name": "FUSION_TUBE", "size_mm": [500.0, 60.0, 40.0]},
            "views": [],
            "table_spec": {"rows": []},
            "export_formats": ["pdf"],
        }
        fake_report = {
            "ok": True,
            "drawing_doc_name": "FUSION_TUBE Drawing",
            "sheet_count": 1,
            "staged_pdf": "/tmp/fake.pdf",
            "exported_files": ["/tmp/fake.pdf"],
            "warnings": [],
            "timings_s": {},
            "geometry_facts": {
                "part_id": "FUSION_TUBE",
                "component_name": "FUSION_TUBE",
                "rule_type": "T11",
                "length_mm": 500.0,
                "width_mm": 60.0,
                "thickness_mm": 40.0,
                "wall_thickness_mm": 2.0,
                "is_hollow_tube": True,
                "holes": [{"u_mm": 100.0, "v_mm": 30.0, "diameter_mm": 8.0, "axis": [0.0, 0.0, 1.0]}],
            },
            "emitted_ledger": {
                "sheet_index": 1,
                "sheet_name": "Sheet1",
                "part_id": "FUSION_TUBE",
                "rule_type": "T11",
                "views_created": ["face", "end_section"],
                "unlabeled_diff_scale_views": ["end_section(1:1)"],
                "overall_dims_count": 1,
                "section_dims_count": 2,
                "table_row_count": 1,
                "material_text": "Tubo 60x40 mm",
                "title_block_text": "FUSION_TUBE",
            },
        }
        raw_text = f"{fusion_be.DRAWING_BEGIN}\n{json.dumps(fake_report)}\n{fusion_be.DRAWING_END}"
        backend = fusion_be.FusionBackend()
        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(fusion_be, "_fusion_health", return_value={"status": "healthy"}),
                mock.patch.object(fusion_be, "_fusion_exec", return_value={"content": [{"type": "text", "text": raw_text}]}),
            ):
                res = backend.build(plan, Path(td), dry_run=False)
        self.assertTrue(res["ok"])
        gate_a_rules = {f["rule"] for f in res["gate_a"]["faults"]}
        # Previously dropped fields (holes, wall_thickness_mm, unlabeled_diff_scale_views) MUST now trigger Gate A!
        self.assertTrue({"HOLE-01", "MAT-01", "VIEW-SCL-01"}.issubset(gate_a_rules))


class TestBend03SimplifiedBendNoteContract(unittest.TestCase):
    def _t9_facts(self) -> PartGeometryFacts:
        return PartGeometryFacts(
            part_id="ZZ1_CN203",
            component_name="ZZ1_CN203_CH_Cobertura",
            rule_type="T9",
            length_mm=2800.0,
            width_mm=966.0,
            thickness_mm=15.0,
            wall_thickness_mm=2.0,
            is_bent_sheet=True,
            bends=[BendFeature(1, 90.0, 2.0, 4.0, "down")],
        )

    def _base_t9_ledger(self, *, bend_note_present: bool, notes: list[str]) -> EmittedSheetLedger:
        return EmittedSheetLedger(
            sheet_index=9,
            sheet_name="09_CN203",
            part_id="ZZ1_CN203",
            rule_type="T9",
            views_created=["flat", "folded_profile", "iso"],
            has_flat_pattern=True,
            bend_lines_dimensioned=1,
            bend_note_present=bend_note_present,
            overall_dims_count=2,
            table_row_count=1,
            material_text="Chapa 2 mm",
            title_block_text="ZZ1_CN203\nCobertura\nChapa 2 mm",
            notes=notes,
        )

    def test_t9_contract_describes_simplified_bend_note_without_k_factor(self):
        desc = PART_RULE_CONTRACTS["T9"].description
        self.assertIn("Planificação", desc)
        self.assertNotIn("K-factor", desc)

    def test_bend_03_requires_nonempty_bend_note_content_in_ledger_notes(self):
        facts = self._t9_facts()

        # Flag True but empty notes -> MUST fail BEND-03
        faults_empty = evaluate_sheet_completeness(facts, self._base_t9_ledger(bend_note_present=True, notes=[]))
        self.assertIn("BEND-03", {f["rule"] for f in faults_empty})
        self.assertNotIn("K-factor", faults_empty[0]["message"])

        # Flag True with whitespace or non-bend tolerance note only -> MUST fail BEND-03
        faults_ws = evaluate_sheet_completeness(facts, self._base_t9_ledger(bend_note_present=True, notes=["   "]))
        self.assertIn("BEND-03", {f["rule"] for f in faults_ws})

        faults_unrelated = evaluate_sheet_completeness(
            facts, self._base_t9_ledger(bend_note_present=True, notes=["ISO 2768-mK"])
        )
        self.assertIn("BEND-03", {f["rule"] for f in faults_unrelated})

        # Flag True with approved simplified bend note -> PASSES cleanly
        faults_ok = evaluate_sheet_completeness(
            facts,
            self._base_t9_ledger(
                bend_note_present=True,
                notes=["Planificação (e=2 mm). Q1: 90° para baixo."],
            ),
        )
        self.assertEqual(faults_ok, [])


if __name__ == "__main__":
    unittest.main()


class TestGeneralToleranceIsOptIn(unittest.TestCase):
    def test_no_tolerance_note_unless_requested(self):
        from drawing_harness.part_rules import TitleBlockMetadata

        self.assertEqual(TitleBlockMetadata().general_tolerance, "")
