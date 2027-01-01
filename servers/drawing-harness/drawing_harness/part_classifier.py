"""Generic CAD-agnostic 3D-to-2D part geometry analyzer, classifier & metadata provider.

Zero hardcoded part names. Classifies ANY solid from SolidCraft `body_topology` (or
equivalent Fusion B-Rep topology dict) into JCE drawing rule sheets (`T1`..`T13`,
`ROUND_BAR`, `SKIP_CMP`) using a pluggable 3-layer metadata hierarchy:
  1. A custom `PartMetadataProvider`
  2. STEP component WBS names + optional JSON sidecar overrides
  3. Always-on pure 3D `body_topology` shape classifier with feature-first `ORIENT-01`

Exports canonical `PartGeometryFacts` for CAD-agnostic Gate A completeness verification.
"""
from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from .part_rules import (
    BendFeature,
    CutoutFeature,
    HoleFeature,
    MiterEndFeature,
    PartGeometryFacts,
)

# Standard JCE A4 Vertical ISO reduction scales (never enlarged, capped at 1:80 per APPROVED_SCALES)
JCE_ORTHO_SCALES: tuple[int, ...] = (1, 2, 3, 5, 10, 15, 20, 25, 30, 40, 50, 60, 80)
JCE_ISO_SCALES: tuple[int, ...] = (1, 2, 3, 4, 5, 6, 8, 10, 15, 20, 25, 30, 40, 50, 60, 80, 100)

_WBS_RE = re.compile(r"^([A-Za-z0-9]{1,12})_([A-Za-z0-9]{1,8})_([A-Za-z]{2,5})(?:_(.*))?$")
_SITE_CMP_TOKENS = ("betao", "betão", "poco", "poço", "chao", "chão", "solo", "parede", "terreno", "env_", "site_")
_PT_ACCENT_WORDS: dict[str, str] = {
    "varao": "Varão",
    "reforco": "Reforço",
    "poco": "Poço",
    "betao": "Betão",
    "peca": "Peça",
    "pecas": "Peças",
    "seccao": "Secção",
    "planificacao": "Planificação",
    "fixacao": "Fixação",
    "uniao": "União",
    "protecao": "Proteção",
    "ligacao": "Ligação",
    "chao": "Chão",
    "mola": "Mola",
    "esquadro": "Esquadro",
    "travao": "Travão",
    "portao": "Portão",
}


def normalize_pt_label(text: str) -> str:
    """Restore standard Portuguese diacritics on common ASCII STEP/WBS component words."""
    if not text:
        return text
    words = text.split()
    out = []
    for w in words:
        repl = _PT_ACCENT_WORDS.get(w.lower())
        if repl is not None:
            out.append(repl.upper() if w.isupper() else (repl if w[0].isupper() else repl.lower()))
        else:
            out.append(w)
    return " ".join(out)


def _dot(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _cross(a: list[float], b: list[float]) -> list[float]:
    return [
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ]


def _norm(a: list[float]) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: list[float]) -> list[float]:
    n = _norm(a)
    if n < 1e-12:
        return [1.0, 0.0, 0.0]
    return [a[0] / n, a[1] / n, a[2] / n]


def _face_pt(face: dict[str, Any]) -> list[float]:
    return list(face.get("centroid") or face.get("point") or [0.0, 0.0, 0.0])


def _ortho_basis_from_axis(u: list[float]) -> tuple[list[float], list[float]]:
    """Build two unit vectors (v, n) orthogonal to unit vector u."""
    ref = [0.0, 0.0, 1.0] if abs(u[2]) < 0.9 else [0.0, 1.0, 0.0]
    v = _unit(_cross(u, ref))
    n = _unit(_cross(u, v))
    return v, n


def _point_line_dist(pt: list[float], line_origin: list[float], line_axis: list[float]) -> float:
    ax = _unit(line_axis)
    diff = _sub(pt, line_origin)
    proj = _dot(diff, ax)
    perp = [diff[i] - proj * ax[i] for i in range(3)]
    return _norm(perp)


def _canonical_axis_key(vec: list[float]) -> tuple[float, float, float]:
    u = _unit(vec)
    for c in u:
        if abs(c) > 1e-3:
            if c < 0:
                u = [-x for x in u]
            break
    return (round(u[0], 2), round(u[1], 2), round(u[2], 2))


def is_site_reference_component(component_name: str, meta: dict[str, Any] | None = None) -> bool:
    """Return True for non-steel site/concrete/environment CMP blocks (e.g. Base_Betao)."""
    if meta and meta.get("hide_in_assembly") is not None:
        return bool(meta["hide_in_assembly"])
    low = (component_name or "").lower()
    return any(tok in low for tok in _SITE_CMP_TOKENS)


def _circles_from_arcs(
    edges: list[dict[str, Any]], cyls: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], list[float], float]]:
    """Circles exported as several arcs (e.g. two halves): arcs on one cylinder axis at one axial level adding up to 360 deg.

    Slot ends and fillets never add up: each arc of theirs has its own axis.
    """
    circles: list[dict[str, Any]] = []
    for face in cyls:
        cyl = face["cylinder"]
        r, ax, orig = float(cyl["radius"]), _unit(cyl["axis"]), list(cyl["origin"])
        for e in edges:
            pts = [e["start"], e["mid"], e["end"]]
            if math.dist(e["start"], e["end"]) < 1e-3:
                continue
            levels = [_dot(_sub(p, orig), ax) for p in pts]
            if max(levels) - min(levels) > 0.05:
                continue
            if any(abs(_point_line_dist(p, orig, ax) - r) > 0.05 for p in pts):
                continue
            centre = [orig[i] + levels[0] * ax[i] for i in range(3)]
            for c in circles:
                if abs(c["r"] - r) < 0.05 and math.dist(c["centre"], centre) < 0.05 and abs(_dot(c["axis"], ax)) > 0.99:
                    c["arcs"].setdefault(id(e), e)
                    break
            else:
                circles.append({"centre": centre, "axis": ax, "r": r, "arcs": {id(e): e}})
    return [
        (max(c["arcs"].values(), key=lambda e: e["length"]), c["centre"], 2.0 * c["r"])
        for c in circles
        if abs(sum(e["length"] for e in c["arcs"].values()) - 2.0 * math.pi * c["r"]) < 0.01 * c["r"]
    ]


class PartGeometry:
    """Principal local frame (u=length, v=width, n=feature-face normal), stock thickness & 3D features."""

    def __init__(self, topology: dict[str, Any]) -> None:
        self.faces: list[dict[str, Any]] = list(topology.get("faces") or [])
        self.edges: list[dict[str, Any]] = list(topology.get("edges") or [])
        self.points: list[list[float]] = [
            e[k] for e in self.edges for k in ("start", "end", "mid") if k in e
        ]
        if not self.points:
            raise ValueError("body_topology contains no edge points")

        planes = [f for f in self.faces if f.get("surface_type") == "plane" and f.get("plane_normal")]
        cyls = [f for f in self.faces if f.get("surface_type") == "cylinder" and f.get("cylinder")]
        self.plane_count = len(planes)
        self.cylinder_count = len(cyls)

        # 1. Full closed circular edges (holes, bores, or round-bar end caps)
        self.full_circles: list[tuple[dict[str, Any], list[float], float]] = []
        for e in self.edges:
            if math.dist(e["start"], e["end"]) < 1e-3 and e.get("length", 0.0) > 1e-3:
                centre = [(a + b) / 2.0 for a, b in zip(e["start"], e["mid"])]
                dia = e["length"] / math.pi
                self.full_circles.append((e, centre, dia))
        self.full_circles += _circles_from_arcs(self.edges, cyls)

        # 2. Pure cylindrical round bar check (1 cylinder + 2 end planes, zero bore)
        self.is_round_bar = (self.cylinder_count == 1 and self.plane_count == 2 and bool(cyls))
        self.bar_diameter_mm: float | None = None
        self.wall_thickness_mm: float | None = None
        self.inner_length_mm: float | None = None
        self.bends: list[BendFeature] = []
        self.miter_ends: list[dict[str, Any]] = []
        self.cutouts: list[dict[str, Any]] = []
        self.holes: list[dict[str, Any]] = []
        self.perpendicular_holes: list[dict[str, Any]] = []
        self.all_3d_holes: list[dict[str, Any]] = []

        # 3. Extract ALL 3D circular holes BEFORE picking self.n
        hole_cyl_indices: set[int] = set()
        claimed_circle_edge_ids: set[int] = set()
        if not self.is_round_bar:
            for c_face in cyls:
                cyl = c_face["cylinder"]
                r = float(cyl["radius"])
                ax = _unit(cyl["axis"])
                orig = list(cyl["origin"])
                matching_edges = []
                for e, centre, dia in self.full_circles:
                    if abs(dia - 2.0 * r) < 0.25 and _point_line_dist(centre, orig, ax) < 0.3:
                        matching_edges.append((e, centre, dia))
                        claimed_circle_edge_ids.add(id(e))
                if matching_edges:
                    hole_cyl_indices.add(int(c_face.get("index", -1)))
                    # Dedup coaxial cylinder walls (e.g. through-hole piercing both walls of a tube)
                    d_mm = round(2.0 * r, 2)
                    merged = False
                    for existing in self.all_3d_holes:
                        if (
                            abs(_dot(ax, existing["axis"])) > 0.95
                            and abs(d_mm - existing["d"]) < 0.25
                            and _point_line_dist(orig, existing["origin"], existing["axis"]) < 0.5
                        ):
                            existing_ids = {id(item[0]) for item in existing["edges"]}
                            for item in matching_edges:
                                if id(item[0]) not in existing_ids:
                                    existing["edges"].append(item)
                                    existing_ids.add(id(item[0]))
                            merged = True
                            break
                    if not merged:
                        self.all_3d_holes.append({
                            "axis": ax,
                            "origin": orig,
                            "d": d_mm,
                            "edges": list(matching_edges),
                            "face_index": int(c_face.get("index", -1)),
                        })

        # 4. Determine primary length axis `u` first, then choose `n` via ORIENT-01
        if self.is_round_bar:
            cyl = cyls[0]["cylinder"]
            self.u = _unit(cyl["axis"])
            self.v, self.n = _ortho_basis_from_axis(self.u)
            self.bar_diameter_mm = round(2.0 * float(cyl["radius"]), 2)
        elif planes:
            # Find dominant longitudinal axis u from straight edges lying on the largest planar faces
            big = max(planes, key=lambda f: float(f.get("area", 0.0)))
            big_n = _unit(big["plane_normal"])
            straight = [
                e for e in self.edges
                if e.get("length", 0.0) > 1e-3
                and math.dist(e["mid"], [(a + b) / 2.0 for a, b in zip(e["start"], e["end"])]) < 1e-3
            ]
            # Prefer longest straight edge perpendicular to largest face; fallback to overall longest straight edge
            in_big = [e for e in straight if abs(_dot(_unit(_sub(e["end"], e["start"])), big_n)) < 1e-2]
            if in_big:
                longest = max(in_big, key=lambda e: float(e["length"]))
                self.u = _unit(_sub(longest["end"], longest["start"]))
            elif straight:
                longest = max(straight, key=lambda e: float(e["length"]))
                self.u = _unit(_sub(longest["end"], longest["start"]))
            else:
                self.u, _ = _ortho_basis_from_axis(big_n)

            # Collect candidate transverse axes perpendicular to u (planes with |fn · u| < 0.05)
            trans_axes: dict[tuple[float, float, float], dict[str, Any]] = {}
            for f in planes:
                fn = _unit(f["plane_normal"])
                if abs(_dot(fn, self.u)) < 0.05:
                    key = _canonical_axis_key(fn)
                    entry = trans_axes.setdefault(key, {"axis": list(key), "faces": [], "max_area": 0.0, "total_area": 0.0})
                    entry["faces"].append(f)
                    area = float(f.get("area", 0.0))
                    entry["total_area"] += area
                    if area > entry["max_area"]:
                        entry["max_area"] = area

            # Identify angled/miter end faces (0.05 < |fn · u| < 0.995) before choosing n
            miter_faces = [
                f for f in planes
                if 0.05 < abs(_dot(_unit(f["plane_normal"]), self.u)) < 0.995
            ]

            # Build candidate transverse normals (orthogonalized to u)
            cand_normals: list[tuple[list[float], float]] = []
            for entry in trans_axes.values():
                ax = _unit(_sub(entry["axis"], [x * _dot(entry["axis"], self.u) for x in self.u]))
                cand_normals.append((ax, entry["max_area"]))
            if not cand_normals:
                v0, n0 = _ortho_basis_from_axis(self.u)
                cand_normals = [(n0, 1.0), (v0, 0.5)]

            # Preliminary cutout detection per candidate normal so ORIENT-01 sees cutouts too!
            def _count_holes_for_axis(ax: list[float]) -> int:
                return sum(1 for h in self.all_3d_holes if abs(_dot(h["axis"], ax)) > 0.95)

            def _count_visible_miters_for_axis(ax: list[float]) -> int:
                # A miter face with normal fn is seen in profile (non-degenerate) when viewing along ax
                # iff ax is nearly perpendicular to BOTH u and fn (i.e. |ax · cross(fn, u)| large -> |ax · fn| < 0.15)
                cnt = 0
                for mf in miter_faces:
                    fn = _unit(mf["plane_normal"])
                    if abs(_dot(ax, fn)) < 0.15:
                        cnt += 1
                return cnt

            def _count_cutout_walls_for_axis(ax: list[float]) -> int:
                # Cutouts through a wall with normal `ax` have side planes perpendicular to `ax` (and small area)
                v_ax = _unit(_cross(ax, self.u))
                air_u = self._find_opposing_pairs(planes, self.u, solid=False, area_max=5000.0)
                air_v = self._find_opposing_pairs(planes, v_ax, solid=False, area_max=5000.0)
                # Verify pair centroids cluster near one outer wall along `ax`
                if not air_u or not air_v:
                    return 0
                hits = 0
                for pu in air_u:
                    cu = pu["mid"]
                    for pv in air_v:
                        cv = pv["mid"]
                        if abs(_dot(_sub(cu, cv), ax)) < 12.0 and abs(_dot(_sub(cu, cv), self.u)) < pu["dist"] * 0.75 + 5.0:
                            hits += 1
                            break
                return hits

            # ORIENT-01: score candidate face normals by 100*holes + 50*cutouts + 20*visible_miters BEFORE area
            best_n = cand_normals[0][0]
            best_score = (-1, -1.0)
            for ax, max_area in cand_normals:
                h_cnt = _count_holes_for_axis(ax)
                c_cnt = _count_cutout_walls_for_axis(ax)
                m_cnt = _count_visible_miters_for_axis(ax)
                feat_score = 100 * h_cnt + 50 * c_cnt + 20 * m_cnt
                key = (feat_score, round(max_area, 1))
                if key > best_score:
                    best_score = key
                    best_n = ax

            self.n = _unit(best_n)
            # ORIENT-01 sign check: orient +n toward the wall carrying holes / cutouts
            n_vals = [_dot(p, self.n) for p in self.points]
            n_mid = 0.5 * (min(n_vals) + max(n_vals))
            feat_n_samples: list[float] = []
            for h in self.all_3d_holes:
                if abs(_dot(h["axis"], self.n)) > 0.95:
                    for _, centre, _ in h["edges"]:
                        feat_n_samples.append(_dot(centre, self.n))
            if not feat_n_samples:
                # Check small interior cutout planes whose centroids lie inside one wall
                v_tmp = _unit(_cross(self.n, self.u))
                for p in self._find_opposing_pairs(planes, v_tmp, solid=False, area_max=5000.0):
                    feat_n_samples.append(_dot(p["mid"], self.n))
            if feat_n_samples and (sum(feat_n_samples) / len(feat_n_samples)) < n_mid - 1.0:
                self.n = [-x for x in self.n]

            self.v = _unit(_cross(self.n, self.u))
        else:
            self.u, self.v, self.n = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]

        # 5. Compute local bounding extents along (u, v, n)
        self._recompute_extents()
        if self.is_round_bar and self.bar_diameter_mm is not None:
            self.size[1] = self.bar_diameter_mm
            self.size[2] = self.bar_diameter_mm

        # Keep u as the longest of (u, v) for flat plates/bars so drawings run horizontally along u
        if not self.is_round_bar and self.size[1] > self.size[0] + 0.5:
            self.u, self.v = self.v, [-x for x in self.u]
            self._recompute_extents()

        # 6. Extract deduplicated circular holes visible on the chosen View 1 face (axis || self.n)
        #    and perpendicular-wall 3D holes (axis NOT || self.n) so multi-face drilled parts are never truncated.
        if not self.is_round_bar:
            hole_map: dict[tuple[float, float], dict[str, Any]] = {}
            for h in self.all_3d_holes:
                if abs(_dot(h["axis"], self.n)) <= 0.95:
                    continue
                edge, centre, dia = max(h["edges"], key=lambda item: _dot(item[1], self.n))
                u_pos = round(_dot(centre, self.u) - self.low[0], 2)
                v_pos = round(_dot(centre, self.v) - self.low[1], 2)
                key = (round(u_pos, 1), round(v_pos, 1))
                hole_map.setdefault(
                    key,
                    {
                        "u": u_pos,
                        "v": v_pos,
                        "d": round(dia, 2),
                        "centre": centre,
                        "mid": edge["mid"],
                        "edge": edge,
                    },
                )
            # Fallback for minimal topologies containing full circular edges without cylinder faces
            for edge, centre, dia in sorted(self.full_circles, key=lambda item: -_dot(item[1], self.n)):
                if id(edge) in claimed_circle_edge_ids:
                    continue
                v_rad = _sub(edge["start"], centre)
                if abs(_dot(_unit(v_rad), self.n)) > 0.25:
                    continue
                u_pos = round(_dot(centre, self.u) - self.low[0], 2)
                v_pos = round(_dot(centre, self.v) - self.low[1], 2)
                key = (round(u_pos, 1), round(v_pos, 1))
                hole_map.setdefault(
                    key,
                    {
                        "u": u_pos,
                        "v": v_pos,
                        "d": round(dia, 2),
                        "centre": centre,
                        "mid": edge["mid"],
                        "edge": edge,
                    },
                )
            self.holes = [hole_map[k] for k in sorted(hole_map)]

            perp_holes: list[dict[str, Any]] = []
            for h in self.all_3d_holes:
                ax = _unit(h["axis"])
                if abs(_dot(ax, self.n)) > 0.95:
                    continue
                if abs(_dot(ax, self.v)) > 0.5:
                    if _dot(ax, self.v) < 0:
                        ax = [-x for x in ax]
                elif abs(_dot(ax, self.u)) > 0.5:
                    if _dot(ax, self.u) < 0:
                        ax = [-x for x in ax]
                edges = h.get("edges") or []
                if not edges:
                    continue
                edge, centre, dia = max(edges, key=lambda item: _dot(item[1], ax))
                u_pos = round(_dot(centre, self.u) - self.low[0], 2)
                v_pos = round(_dot(centre, self.v) - self.low[1], 2)
                n_pos = round(_dot(centre, self.n) - self.low[2], 2)
                perp_holes.append({
                    "u": u_pos,
                    "v": v_pos,
                    "n": n_pos,
                    "d": round(dia, 2),
                    "axis": ax,
                    "centre": centre,
                    "mid": edge["mid"],
                    "edge": edge,
                })
            perp_holes.sort(key=lambda item: (item["u"], item["n"], item["v"]))
            self.perpendicular_holes = perp_holes

        # 7. Detect hollow structural tube (4-wall closed loop along BOTH v and n, ignoring corner fillets & holes)
        self.is_hollow_tube = False
        if not self.is_round_bar and planes:
            t_v = self._measure_tube_axis_wall(planes, self.v)
            t_n = self._measure_tube_axis_wall(planes, self.n)
            if t_v is not None and t_n is not None and abs(t_v - t_n) <= 0.6:
                self.is_hollow_tube = True
                self.wall_thickness_mm = round(0.5 * (t_v + t_n), 2)

        # 8. Detect bent sheet metal strictly from concentric bend cylinder pairs (R_out - R_in ≈ sheet_t) on open profiles
        self.bend_cylinders: list[dict[str, Any]] = []
        self.is_bent_sheet = False
        if not self.is_round_bar and not self.is_hollow_tube:
            non_hole_cyls = [
                f for f in cyls
                if int(f.get("index", -1)) not in hole_cyl_indices
            ]
            # Group coaxial cylinders by shared axis line (origin distance < 0.5 mm and parallel axis)
            groups: list[list[dict[str, Any]]] = []
            for cf in non_hole_cyls:
                c = cf["cylinder"]
                ax = _unit(c["axis"])
                orig = list(c["origin"])
                placed = False
                for g in groups:
                    g0 = g[0]["cylinder"]
                    if abs(_dot(ax, _unit(g0["axis"]))) > 0.99 and _point_line_dist(orig, list(g0["origin"]), g0["axis"]) < 0.5:
                        g.append(cf)
                        placed = True
                        break
                if not placed:
                    groups.append([cf])

            bend_idx = 0
            sheet_ts: list[float] = []
            for g in groups:
                radii = sorted(set(round(float(cf["cylinder"]["radius"]), 2) for cf in g))
                if len(radii) >= 2:
                    r_in, r_out = radii[0], radii[-1]
                    t_est = round(r_out - r_in, 2)
                    if 0.4 <= t_est <= 30.0:
                        bend_idx += 1
                        self.bend_cylinders.extend(g)
                        sheet_ts.append(t_est)
                        self.bends.append(
                            BendFeature(
                                index=bend_idx,
                                angle_deg=90.0,  # Refined by SolidCraft sheet.flat_pattern when unfolded
                                inner_radius_mm=r_in,
                                outer_radius_mm=r_out,
                            )
                        )
            if self.bends and self.plane_count >= 8:
                self.is_bent_sheet = True
                self.wall_thickness_mm = round(sum(sheet_ts) / len(sheet_ts), 2)

        # Fallback sheet thickness for flat plates (T1/T2/T8)
        if self.wall_thickness_mm is None and not self.is_round_bar:
            self.wall_thickness_mm = round(self.thickness, 2)

        # 9. Extract mitered / angled end faces + inner/short length (H3)
        self.has_angled_ends = False
        if not self.is_round_bar and planes:
            u_mid = 0.5 * (self.low[0] + self.high[0])
            for f in planes:
                fn = _unit(f["plane_normal"])
                du = abs(_dot(fn, self.u))
                if 0.05 < du < 0.995:
                    # Acute cut angle between angled end face and longitudinal wall
                    cut_deg = round(90.0 - math.degrees(math.acos(min(1.0, du))), 1)
                    if cut_deg > 0.5:
                        fc = _face_pt(f)
                        side = "end" if _dot(fc, self.u) >= u_mid else "start"
                        self.miter_ends.append({
                            "end_side": side,
                            "cut_angle_deg": cut_deg,
                            "face_normal": fn,
                            "centroid": fc,
                            "face_index": int(f.get("index", -1)),
                        })
            # Deduplicate miter ends by side (if inner+outer split faces exist)
            dedup_miters: dict[str, dict[str, Any]] = {}
            for m in self.miter_ends:
                dedup_miters.setdefault(m["end_side"], m)
            self.miter_ends = [dedup_miters[k] for k in ("start", "end") if k in dedup_miters]
            self.has_angled_ends = bool(self.miter_ends)

            if self.has_angled_ends:
                # Compute distinct inner/short longitudinal edge length along u
                long_edge_lens = sorted(
                    {
                        round(float(e["length"]), 2)
                        for e in self.edges
                        if e.get("length", 0.0) > self.length * 0.45
                        and math.dist(e["mid"], [(a + b) / 2.0 for a, b in zip(e["start"], e["end"])]) < 1e-2
                        and abs(_dot(_unit(_sub(e["end"], e["start"])), self.u)) > 0.99
                    }
                )
                shorter = [ln for ln in long_edge_lens if ln < self.length - 1.0]
                if shorter:
                    self.inner_length_mm = round(min(shorter), 2)
                else:
                    self.inner_length_mm = round(self.length, 2)

        # 10. Extract rectangular cutouts on the primary View 1 face (H2 inward-air-cavity test)
        if not self.is_round_bar and planes:
            self.cutouts = self._extract_rectangular_cutouts(planes)

    def _recompute_extents(self) -> None:
        self.low = [min(_dot(p, a) for p in self.points) for a in (self.u, self.v, self.n)]
        self.high = [max(_dot(p, a) for p in self.points) for a in (self.u, self.v, self.n)]
        self.size = [round(h - l, 3) for h, l in zip(self.high, self.low)]

    def _find_opposing_pairs(
        self,
        planes: list[dict[str, Any]],
        axis: list[float],
        *,
        solid: bool,
        area_min: float = 1.0,
        area_max: float = 1e12,
    ) -> list[dict[str, Any]]:
        """Find opposing parallel plane pairs along `axis` filtered by inward-material sign.

        Two opposing planes (c1, n1) and (c2, n2) with n1·n2 < -0.99:
          - Enclose SOLID metal iff dot(c2 - c1, n1) < 0
          - Enclose AIR cavity (cutout/bore) iff dot(c2 - c1, n1) > 0
        """
        aligned = [
            f for f in planes
            if abs(_dot(_unit(f["plane_normal"]), axis)) > 0.99
            and area_min <= float(f.get("area", 0.0)) <= area_max
        ]
        pairs: list[dict[str, Any]] = []
        used: set[int] = set()
        for i, f1 in enumerate(aligned):
            if i in used:
                continue
            n1 = _unit(f1["plane_normal"])
            c1 = _face_pt(f1)
            best_j = -1
            best_d = 1e12
            for j, f2 in enumerate(aligned):
                if j <= i or j in used:
                    continue
                n2 = _unit(f2["plane_normal"])
                if _dot(n1, n2) > -0.99:
                    continue
                c2 = _face_pt(f2)
                signed = _dot(_sub(c2, c1), n1)
                if solid and signed >= -0.2:
                    continue
                if (not solid) and signed <= 0.2:
                    continue
                # Check transverse overlap (centroids close along orthogonal axes)
                d_axis = abs(signed)
                diff = _sub(c2, c1)
                perp_dist = math.sqrt(max(0.0, _dot(diff, diff) - d_axis * d_axis))
                if perp_dist > max(20.0, d_axis * 1.5):
                    continue
                if d_axis < best_d:
                    best_d = d_axis
                    best_j = j
            if best_j >= 0:
                used.add(i)
                used.add(best_j)
                c2 = _face_pt(aligned[best_j])
                pairs.append({
                    "f1": f1,
                    "f2": aligned[best_j],
                    "dist": round(best_d, 2),
                    "mid": [(c1[k] + c2[k]) / 2.0 for k in range(3)],
                    "c1": c1,
                    "c2": c2,
                })
        return pairs

    def _measure_tube_axis_wall(self, planes: list[dict[str, Any]], axis: list[float]) -> float | None:
        """Check if `axis` has 4 major tube walls (2 outer + 2 inner enclosing solid metal) and return wall t."""
        axis_planes = [
            f for f in planes
            if abs(_dot(_unit(f["plane_normal"]), axis)) > 0.99
            and float(f.get("area", 0.0)) > 1.0
        ]
        if len(axis_planes) < 4:
            return None
        max_area = max(float(f["area"]) for f in axis_planes)
        # Filter out tiny cutout walls (H2: require >= 25% of max axis wall area)
        major = [f for f in axis_planes if float(f["area"]) >= 0.25 * max_area]
        if len(major) < 4:
            return None
        # Deduplicate coplanar split faces by axis coordinate
        by_coord: list[tuple[float, dict[str, Any]]] = []
        for f in sorted(major, key=lambda x: _dot(_face_pt(x), axis)):
            coord = _dot(_face_pt(f), axis)
            if not by_coord or abs(coord - by_coord[-1][0]) > 0.3:
                by_coord.append((coord, f))
        if len(by_coord) != 4:
            return None
        (c0, f0), (c1, f1), (c2, f2), (c3, f3) = by_coord
        t_low = c1 - c0
        t_high = c3 - c2
        if not (0.5 <= t_low <= 25.0 and 0.5 <= t_high <= 25.0 and abs(t_low - t_high) <= 0.5):
            return None
        # Confirm inward-material sign: outer face f0 points -axis, inner f1 points +axis
        if _dot(_unit(f0["plane_normal"]), axis) > -0.9 or _dot(_unit(f1["plane_normal"]), axis) < 0.9:
            return None
        if _dot(_unit(f2["plane_normal"]), axis) > -0.9 or _dot(_unit(f3["plane_normal"]), axis) < 0.9:
            return None
        return round(0.5 * (t_low + t_high), 2)

    def _extract_rectangular_cutouts(self, planes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Detect rectangular pocket cutouts through the View 1 wall using air-cavity plane pairs."""
        wall_t = self.wall_thickness_mm or 2.0
        # Cutout wall planes are small (perimeter * wall_t), typically < 2000 mm^2 and perpendicular to u or v
        max_cut_area = max(500.0, self.width * wall_t * 4.0)
        u_pairs = self._find_opposing_pairs(planes, self.u, solid=False, area_min=1.0, area_max=max_cut_area)
        v_pairs = self._find_opposing_pairs(planes, self.v, solid=False, area_min=1.0, area_max=max_cut_area)
        if not u_pairs or not v_pairs:
            return []

        cutouts: list[dict[str, Any]] = []
        used_v: set[int] = set()
        for pu in u_pairs:
            # Must be on the visible +n half of the part
            n_pos = _dot(pu["mid"], self.n)
            if n_pos < self.high[2] - max(wall_t * 3.0, 8.0):
                continue
            best_vi = -1
            best_dist = 1e9
            for vi, pv in enumerate(v_pairs):
                if vi in used_v:
                    continue
                if abs(_dot(_sub(pu["mid"], pv["mid"]), self.n)) > max(wall_t * 2.0, 4.0):
                    continue
                d_uv = math.hypot(
                    _dot(_sub(pu["mid"], pv["mid"]), self.u),
                    _dot(_sub(pu["mid"], pv["mid"]), self.v),
                )
                if d_uv < 5.0 and d_uv < best_dist:
                    best_dist = d_uv
                    best_vi = vi
            if best_vi >= 0:
                used_v.add(best_vi)
                pv = v_pairs[best_vi]
                u_coords = sorted((_dot(pu["c1"], self.u) - self.low[0], _dot(pu["c2"], self.u) - self.low[0]))
                v_coords = sorted((_dot(pv["c1"], self.v) - self.low[1], _dot(pv["c2"], self.v) - self.low[1]))
                u0, u1 = round(u_coords[0], 2), round(u_coords[1], 2)
                v0, v1 = round(v_coords[0], 2), round(v_coords[1], 2)
                if (u1 - u0) > 2.0 and (v1 - v0) > 2.0:
                    # Locate real 3D vertices near the 4 cutout corners on the outer +n wall
                    def _near_corner(target_u: float, target_v: float) -> list[float]:
                        return min(
                            self.points,
                            key=lambda p: (
                                (_dot(p, self.u) - self.low[0] - target_u) ** 2
                                + (_dot(p, self.v) - self.low[1] - target_v) ** 2
                                + (_dot(p, self.n) - self.high[2]) ** 2 * 4.0
                            ),
                        )

                    cutouts.append({
                        "u_start": u0,
                        "u_end": u1,
                        "v_start": v0,
                        "v_end": v1,
                        "length_u": round(u1 - u0, 2),
                        "width_v": round(v1 - v0, 2),
                        "p_bl": _near_corner(u0, v0),
                        "p_br": _near_corner(u1, v0),
                        "p_tl": _near_corner(u0, v1),
                        "p_tr": _near_corner(u1, v1),
                    })
        cutouts.sort(key=lambda c: c["u_start"])
        return cutouts

    @property
    def length(self) -> float:
        return self.size[0]

    @property
    def width(self) -> float:
        return self.size[1]

    @property
    def thickness(self) -> float:
        return self.size[2]

    def extreme_point(self, u_max: bool = False, v_max: bool = False, n_max: bool = True) -> list[float]:
        """Return a real model vertex near the requested (u, v, n) corner."""
        def score(p: list[float]) -> float:
            su = _dot(p, self.u) * (1.0 if u_max else -1.0)
            sv = _dot(p, self.v) * (1.0 if v_max else -1.0)
            sn = _dot(p, self.n) * (1.0 if n_max else -1.0)
            return su * 100.0 + sv * 10.0 + sn
        return max(self.points, key=score)

    def find_miter_edge_pair(self, end_side: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Return (miter_edge, adjacent_longitudinal_edge) on the outer +n face at `end_side` ('start' or 'end')."""
        n_high = self.high[2]
        tol_n = max(1.5, (self.wall_thickness_mm or 2.0) * 0.6)
        u_mid = 0.5 * (self.low[0] + self.high[0])

        outer_straight = [
            e for e in self.edges
            if e.get("length", 0.0) > 2.0
            and math.dist(e["mid"], [(a + b) / 2.0 for a, b in zip(e["start"], e["end"])]) < 1e-2
            and abs(_dot(e["mid"], self.n) - n_high) < tol_n
        ]
        miter_cands = []
        for e in outer_straight:
            ed = _unit(_sub(e["end"], e["start"]))
            du = abs(_dot(ed, self.u))
            if 0.08 < du < 0.99:
                eu = _dot(e["mid"], self.u)
                if (end_side == "start" and eu < u_mid) or (end_side == "end" and eu >= u_mid):
                    miter_cands.append(e)
        if not miter_cands:
            return None
        miter_edge = max(miter_cands, key=lambda e: float(e["length"]))

        long_cands = []
        for e in outer_straight:
            ed = _unit(_sub(e["end"], e["start"]))
            if abs(_dot(ed, self.u)) > 0.99 and float(e["length"]) > self.length * 0.45:
                d_share = min(
                    math.dist(miter_edge["start"], e["start"]),
                    math.dist(miter_edge["start"], e["end"]),
                    math.dist(miter_edge["end"], e["start"]),
                    math.dist(miter_edge["end"], e["end"]),
                )
                if d_share < 1.5:
                    long_cands.append(e)
        if not long_cands:
            long_cands = [
                e for e in outer_straight
                if abs(_dot(_unit(_sub(e["end"], e["start"])), self.u)) > 0.99 and float(e["length"]) > self.length * 0.45
            ]
        if not long_cands:
            return None
        long_edge = max(long_cands, key=lambda e: float(e["length"]))
        return miter_edge, long_edge

    def find_short_longitudinal_edge(self) -> dict[str, Any] | None:
        """Return the shortest outer +n longitudinal edge (< outer length) for inner-length dimensioning."""
        n_high = self.high[2]
        tol_n = max(1.5, (self.wall_thickness_mm or 2.0) * 0.6)
        cands = [
            e for e in self.edges
            if e.get("length", 0.0) > self.length * 0.45
            and e.get("length", 0.0) < self.length - 1.0
            and math.dist(e["mid"], [(a + b) / 2.0 for a, b in zip(e["start"], e["end"])]) < 1e-2
            and abs(_dot(_unit(_sub(e["end"], e["start"])), self.u)) > 0.99
            and abs(_dot(e["mid"], self.n) - n_high) < tol_n
        ]
        if not cands:
            return None
        return min(cands, key=lambda e: float(e["length"]))

    def to_geometry_facts(
        self,
        *,
        part_id: str,
        component_name: str,
        rule_type: str,
        qty: int = 1,
    ) -> PartGeometryFacts:
        """Export backend-neutral canonical PartGeometryFacts for Gate A."""
        return PartGeometryFacts(
            part_id=part_id,
            component_name=component_name,
            rule_type=rule_type,
            qty=qty,
            length_mm=round(self.length, 2),
            width_mm=round(self.width, 2),
            thickness_mm=round(self.thickness, 2),
            wall_thickness_mm=self.wall_thickness_mm,
            inner_length_mm=self.inner_length_mm,
            is_round_bar=self.is_round_bar,
            bar_diameter_mm=self.bar_diameter_mm,
            is_hollow_tube=self.is_hollow_tube,
            is_bent_sheet=self.is_bent_sheet,
            bends=list(self.bends),
            miter_ends=[
                MiterEndFeature(
                    end_side=m["end_side"],
                    cut_angle_deg=m["cut_angle_deg"],
                    face_normal=tuple(round(x, 4) for x in m["face_normal"]),
                )
                for m in self.miter_ends
            ],
            holes=[
                HoleFeature(
                    u_mm=h["u"],
                    v_mm=h["v"],
                    diameter_mm=h["d"],
                    axis=tuple(round(x, 4) for x in self.n),
                )
                for h in self.holes
            ]
            + [
                HoleFeature(
                    u_mm=h["u"],
                    v_mm=h["n"] if abs(_dot(h["axis"], self.v)) > 0.5 else h["v"],
                    diameter_mm=h["d"],
                    axis=tuple(round(x, 4) for x in h["axis"]),
                )
                for h in self.perpendicular_holes
            ],
            cutouts=[
                CutoutFeature(
                    u_start_mm=c["u_start"],
                    u_end_mm=c["u_end"],
                    v_start_mm=c["v_start"],
                    v_end_mm=c["v_end"],
                    length_u_mm=c["length_u"],
                    width_v_mm=c["width_v"],
                )
                for c in self.cutouts
            ],
        )

    def summary_dict(self) -> dict[str, Any]:
        return {
            "length_mm": round(self.length, 2),
            "width_mm": round(self.width, 2),
            "thickness_mm": round(self.thickness, 2),
            "wall_thickness_mm": self.wall_thickness_mm,
            "inner_length_mm": self.inner_length_mm,
            "plane_count": self.plane_count,
            "cylinder_count": self.cylinder_count,
            "hole_count": len(self.holes) + len(self.perpendicular_holes),
            "perpendicular_hole_count": len(self.perpendicular_holes),
            "cutout_count": len(self.cutouts),
            "bend_count": len(self.bends),
            "miter_end_count": len(self.miter_ends),
            "miter_angles_deg": [m["cut_angle_deg"] for m in self.miter_ends],
            "is_round_bar": self.is_round_bar,
            "bar_diameter_mm": self.bar_diameter_mm,
            "is_hollow_tube": self.is_hollow_tube,
            "is_bent_sheet": self.is_bent_sheet,
            "has_angled_ends": self.has_angled_ends,
        }


def pick_jce_ortho_scale(
    length_mm: float,
    max_paper_w_mm: float = 132.0,
    *,
    min_scale_den: float = 1.0,
    part_height_mm: float | None = None,
    max_paper_h_mm: float | None = None,
) -> str:
    """Select the largest approved JCE ISO scale fitting width (and optional height) bounds (never enlarged)."""
    for den in JCE_ORTHO_SCALES:
        if den < min_scale_den:
            continue
        if (length_mm / den) > max_paper_w_mm:
            continue
        if part_height_mm is not None and max_paper_h_mm is not None:
            if (part_height_mm / den) > max_paper_h_mm:
                continue
        return f"1:{den}"
    return f"1:{JCE_ORTHO_SCALES[-1]}"


def pick_jce_iso_scale(size_mm: list[float], max_box_mm: float = 52.0) -> str:
    """Select compact shaded isometric scale fitting ~52 mm preview box in bottom-right."""
    diag = math.sqrt(sum(x * x for x in size_mm)) * 0.78
    for den in JCE_ISO_SCALES:
        if (diag / den) <= max_box_mm:
            return f"1:{den}"
    return f"1:{JCE_ISO_SCALES[-1]}"


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 0.005:
        return str(int(round(val)))
    if abs(val - round(val, 1)) < 0.005:
        return f"{val:.1f}"
    return f"{val:.2f}".rstrip("0").rstrip(".")


def format_dimensions_text(
    geom: PartGeometry,
    rule_type: str,
    *,
    flat_blank_mm: tuple[float, float] | None = None,
) -> str:
    """Format JCE DIMENSOES table string using decimal point (never comma, per DIM-03 & TAB-01)."""
    if rule_type == "ROUND_BAR" and geom.bar_diameter_mm is not None:
        return f"Ø{_fmt_num(geom.bar_diameter_mm)}x{_fmt_num(geom.length)} mm"
    if rule_type in ("T11", "T10"):
        return f"{_fmt_num(geom.length)} mm"
    if rule_type == "T9":
        if flat_blank_mm is not None:
            a, b = sorted(flat_blank_mm, reverse=True)
            return f"{_fmt_num(a)}x{_fmt_num(b)} mm"
        return f"{_fmt_num(geom.length)}x{_fmt_num(geom.width)}x{_fmt_num(geom.thickness)} mm"
    return f"{_fmt_num(geom.length)}x{_fmt_num(geom.width)} mm"


def infer_default_material(geom: PartGeometry, rule_type: str, wbs_type: str | None) -> str:
    """Infer MAT-01 compliant material callout when no metadata overrides it."""
    if rule_type == "ROUND_BAR" and geom.bar_diameter_mm is not None:
        return f"Varão Maciço Ø{_fmt_num(geom.bar_diameter_mm)} mm"
    if rule_type == "T11":
        a, b = sorted((geom.width, geom.thickness), reverse=True)
        if geom.wall_thickness_mm and geom.wall_thickness_mm > 0.0:
            return f"Tubo {_fmt_num(a)}x{_fmt_num(b)}x{_fmt_num(geom.wall_thickness_mm)} mm"
        return f"Tubo {_fmt_num(a)}x{_fmt_num(b)} mm"
    if rule_type == "T8":
        return f"Barra {_fmt_num(geom.width)}x{_fmt_num(geom.thickness)} mm"
    if rule_type == "T9":
        t = geom.wall_thickness_mm or geom.thickness
        return f"Chapa {_fmt_num(t)} mm"
    if wbs_type == "CH" or rule_type in ("T1", "T2", "T3", "T4", "T5", "T7", "T12"):
        t = geom.wall_thickness_mm or geom.thickness
        return f"Chapa {_fmt_num(t)} mm"
    return "Aço (por confirmar)"


class PartMetadataProvider(ABC):
    """Pluggable metadata source: the default reads STEP names plus a sidecar."""

    @abstractmethod
    def get_metadata(self, component_name: str, geom: PartGeometry | None = None) -> dict[str, Any]:
        """Return metadata dict: short_id, wbs_type, descricao, material, rule_override, skip."""


class StepAndSidecarProvider(PartMetadataProvider):
    """Default offline provider parsing JCE WBS names from STEP + optional JSON sidecar overrides."""

    def __init__(self, sidecar_path: str | Path | None = None) -> None:
        self._overrides: dict[str, dict[str, Any]] = {}
        if sidecar_path and Path(sidecar_path).exists():
            raw = json.loads(Path(sidecar_path).read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._overrides = raw.get("parts", raw)

    def get_metadata(self, component_name: str, geom: PartGeometry | None = None) -> dict[str, Any]:
        clean = (component_name or "").split(":")[0].strip()
        m = _WBS_RE.match(clean)
        if m:
            mach, zone, wbs_type, tail = m.group(1), m.group(2), m.group(3).upper(), (m.group(4) or "")
            short_id = f"{mach}_{zone}"
            desc = normalize_pt_label(tail.replace("_", " ").strip() or clean)
        else:
            wbs_type = None
            short_id = re.sub(r"[^A-Za-z0-9_-]+", "_", clean)[:20] or "PART"
            desc = normalize_pt_label(clean.replace("_", " ").strip())

        ov = self._overrides.get(clean) or self._overrides.get(short_id) or {}
        return {
            "component_name": clean,
            "short_id": str(ov.get("short_id") or short_id),
            "wbs_type": str(ov.get("wbs_type") or wbs_type).upper() if (ov.get("wbs_type") or wbs_type) else None,
            "descricao": str(ov.get("descricao") or desc),
            "material": ov.get("material"),  # None -> infer from geometry
            "rule_override": ov.get("rule_type"),
            "scale_override": ov.get("scale"),
            "skip": bool(ov.get("skip", False)),
            "hide_in_assembly": ov.get("hide_in_assembly"),
            "metadata_source": "sidecar" if ov else "step_name",
        }


def classify_part_rule(
    component_name: str,
    geom: PartGeometry | None,
    meta: dict[str, Any],
    *,
    body_count: int = 1,
) -> dict[str, Any]:
    """Classify a single leaf component into a JCE drawing rule (`T1`..`T13`, `ROUND_BAR`, `SKIP_CMP`)."""
    wbs = meta.get("wbs_type")

    if meta.get("skip") or wbs == "CMP":
        return {
            "rule_type": "SKIP_CMP",
            "confidence": "high",
            "reason": "Purchased / reference component (WBS=CMP or skip=true) -> no manufacturing sheet.",
        }
    if meta.get("rule_override"):
        return {
            "rule_type": str(meta["rule_override"]).upper(),
            "confidence": "high",
            "reason": f"Explicit sidecar override: {meta['rule_override']}",
        }
    if body_count > 1 or geom is None:
        return {
            "rule_type": "T13",
            "confidence": "needs_review",
            "reason": f"Multi-body leaf component ({body_count} bodies) without CMP tag.",
        }

    # Pure geometry + WBS signal fusion
    if geom.is_round_bar:
        return {
            "rule_type": "ROUND_BAR",
            "confidence": "high",
            "reason": f"Solid cylindrical bar Ø{geom.bar_diameter_mm} x {geom.length:.1f} mm.",
        }

    if geom.is_hollow_tube or wbs == "TU":
        tags = []
        if geom.miter_ends:
            tags.append(f"{len(geom.miter_ends)} miter(s)")
        total_holes = len(geom.holes) + len(geom.perpendicular_holes)
        if total_holes:
            tags.append(f"{total_holes} hole(s)")
        if geom.cutouts:
            tags.append(f"{len(geom.cutouts)} cutout(s)")
        suffix = f" ({', '.join(tags)})" if tags else ""
        t_str = f"x{geom.wall_thickness_mm:g}" if geom.wall_thickness_mm else ""
        return {
            "rule_type": "T11",
            "subtype": "drilled_tube" if (total_holes or geom.cutouts) else ("miter_tube" if geom.miter_ends else "straight_tube"),
            "confidence": "high" if geom.is_hollow_tube else "medium",
            "reason": f"Hollow tube {geom.width:.0f}x{geom.thickness:.0f}{t_str} L={geom.length:.1f}{suffix}.",
        }

    if geom.is_bent_sheet:
        t_str = f"{geom.wall_thickness_mm:g} mm" if geom.wall_thickness_mm else "?"
        return {
            "rule_type": "T9",
            "confidence": "high",
            "reason": f"Bent sheet metal Chapa {t_str} ({len(geom.bends)} bend(s), {geom.plane_count} planes).",
        }

    # Flat plate or bought flat bar
    if geom.holes:
        if wbs == "BA":
            return {
                "rule_type": "T8",
                "confidence": "high",
                "reason": f"Flat bar with {len(geom.holes)} through-holes (WBS=BA).",
            }
        if geom.length / max(geom.width, 1.0) >= 5.0 and geom.width <= 80.0:
            return {
                "rule_type": "T8",
                "confidence": "needs_review",
                "reason": f"Slender flat strip with {len(geom.holes)} holes — could be T8 bought bar or T2 laser strip.",
            }
        return {
            "rule_type": "T2",
            "confidence": "high",
            "reason": f"Rectangular flat plate with {len(geom.holes)} through-holes.",
        }

    if geom.plane_count == 6:
        conf = "high" if wbs in ("CH", "BA") else "medium"
        return {
            "rule_type": "T1",
            "confidence": conf,
            "reason": f"Plain rectangular plate/bar {geom.length:.1f}x{geom.width:.1f}x{geom.thickness:.1f} mm.",
        }

    return {
        "rule_type": "T3",
        "confidence": "needs_review",
        "reason": f"Non-rectangular flat/shaped part ({geom.plane_count} planes, {geom.cylinder_count} cyls).",
    }
