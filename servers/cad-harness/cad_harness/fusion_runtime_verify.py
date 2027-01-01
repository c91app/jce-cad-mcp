"""Stage 2 Fusion Runtime (`verify_design`): read-only deep engineering audit.

Injected with `SPEC_JSON` by `tools/cad_harness/compiler.py` before execution inside Fusion.
Audits:
1. World-space proxy bodies (`root.allOccurrences`) with world bboxes, volumes, masses, materials, appearances
2. 3D interference / collisions (`design.analyzeInterference`, flush faces excluded, >= 1e-4 cm^3 hard clash)
3. Sketch constraint completeness (`sketch.isFullyConstrained == True` AND 0 `FixConstraint`)
4. Alloy-density-scaled physical mass (kg) vs Ferrus `kg_m * length` for harness-tagged catalog parts
5. Non-hybrid structural state, body naming, material/appearance presence, and optional JCE WBS naming
"""
import json
import re
import time
import adsk.core
import adsk.fusion

SPEC_JSON = None
VERIFY_BEGIN = "===FUSION_VERIFY_REPORT_BEGIN==="
VERIFY_END = "===FUSION_VERIFY_REPORT_END==="
ATTR_GROUP = "cad_harness"

_WBS_RE = re.compile(r"^[A-Za-z0-9]{1,12}_[A-Za-z]{1,4}\d{3}_([A-Za-z]{2,5})(?:_[A-Za-z0-9_]+)?$")
_VALID_TIPOS = {"CH", "TB", "BR", "CT", "VG", "CL", "PC", "MONT", "VC", "VR", "CMP", "SUP", "PL", "BL"}


def _get_attr(occ, key):
    attr = occ.attributes.itemByName(ATTR_GROUP, key)
    return attr.value if attr else None


def _count_fix_constraints(sk):
    cnt = 0
    gc = sk.geometricConstraints
    for i in range(gc.count):
        c = gc.item(i)
        if "FixConstraint" in getattr(c, "objectType", ""):
            cnt += 1
    return cnt


def run(context):
    t_start = time.perf_counter()
    cfg = json.loads(SPEC_JSON) if SPEC_JSON else {}
    wbs_check = bool(cfg.get("wbs_check", False))
    finish_profiles = cfg.get("finish_profiles") or {
        "": {"density_g_cm3": 7.85},
        "Inox": {"density_g_cm3": 7.93},
        "Galv": {"density_g_cm3": 7.85},
        "Aluminio": {"density_g_cm3": 2.70},
    }

    app = adsk.core.Application.get()
    doc = app.activeDocument
    design = adsk.fusion.Design.cast(app.activeProduct)
    if not design:
        print(VERIFY_BEGIN)
        print(json.dumps({"ok": False, "errors": ["No active Fusion Design"]}, indent=2))
        print(VERIFY_END)
        return

    root = design.rootComponent
    bodies_list = []
    proxy_entities = adsk.core.ObjectCollection.create()
    hygiene_errors = []
    warnings = []
    wbs_errors = []
    mass_checks = []
    occurrence_meta = []
    seen_components = {}

    # Check root non-hybrid rule (if root has occurrences, root shouldn't also hold stray bodies)
    if root.occurrences.count > 0 and root.bRepBodies.count > 0:
        hygiene_errors.append(f"hybrid_root:bodies={root.bRepBodies.count},occs={root.occurrences.count}")

    # 1. World-space proxy body collection + hygiene + mass vs Ferrus kg_m
    for i in range(root.allOccurrences.count):
        occ = root.allOccurrences.item(i)
        comp = occ.component
        seen_components[comp.id] = comp

        if comp.bRepBodies.count > 0 and comp.occurrences.count > 0:
            hygiene_errors.append(f"hybrid_component:{occ.fullPathName}")

        if wbs_check:
            m = _WBS_RE.match(comp.name or "")
            if not m or m.group(1).upper() not in _VALID_TIPOS:
                wbs_errors.append(f"wbs_invalid:{comp.name}")

        occ_mass_kg = 0.0
        for j in range(occ.bRepBodies.count):
            b = occ.bRepBodies.item(j)
            proxy_entities.add(b)
            bb = b.boundingBox
            mname = b.material.name if b.material else ""
            aname = b.appearance.name if b.appearance else ""
            mass_kg = float(b.physicalProperties.mass)
            occ_mass_kg += mass_kg

            if not b.name or b.name.startswith("Body"):
                hygiene_errors.append(f"unnamed_body:{occ.fullPathName}/{b.name}")
            if not mname:
                hygiene_errors.append(f"missing_material:{occ.fullPathName}/{b.name}")
            if not aname:
                warnings.append(f"missing_appearance:{occ.fullPathName}/{b.name}")

            bodies_list.append({
                "tag": _get_attr(occ, "part_tag") or "",
                "uid": _get_attr(occ, "part_uid") or "",
                "occurrence": occ.fullPathName,
                "component": comp.name,
                "body": b.name,
                "volume_cm3": round(b.volume, 4),
                "mass_kg": round(mass_kg, 4),
                "material": mname,
                "appearance": aname,
                "world_bbox_min_cm": [round(bb.minPoint.x, 3), round(bb.minPoint.y, 3), round(bb.minPoint.z, 3)],
                "world_bbox_max_cm": [round(bb.maxPoint.x, 3), round(bb.maxPoint.y, 3), round(bb.maxPoint.z, 3)],
            })

        # Emit raw occurrence metadata for host-side Ferrus mass audit (supports SHEET width_mm)
        kg_m_str = _get_attr(occ, "kg_m")
        len_str = _get_attr(occ, "length_mm")
        width_str = _get_attr(occ, "width_mm")
        if kg_m_str and len_str:
            try:
                kg_m = float(kg_m_str)
                length_mm = float(len_str)
                width_mm = float(width_str) if width_str else 0.0
                finish = _get_attr(occ, "finish") or ""
                shape = _get_attr(occ, "shape") or ""
                sku = _get_attr(occ, "sku") or ""
                occurrence_meta.append({
                    "occurrence": occ.fullPathName,
                    "sku": sku,
                    "shape": shape,
                    "finish": finish,
                    "kg_m": kg_m,
                    "length_mm": length_mm,
                    "width_mm": width_mm,
                    "actual_kg": round(occ_mass_kg, 4),
                })
            except Exception:
                pass

    # 2. World-space 3D interference check (>= 2 proxy bodies)
    interferences = []
    if proxy_entities.count >= 2:
        inter_in = design.createInterferenceInput(proxy_entities)
        inter_in.areCoincidentFacesIncluded = False
        results = design.analyzeInterference(inter_in)
        for i in range(results.count):
            res = results.item(i)
            vol = float(res.interferenceBody.volume) if res.interferenceBody else 0.0
            ent_a = getattr(res.entityOne, "assemblyContext", None)
            ent_b = getattr(res.entityTwo, "assemblyContext", None)
            name_a = ent_a.fullPathName if ent_a else getattr(res.entityOne, "name", "unknown")
            name_b = ent_b.fullPathName if ent_b else getattr(res.entityTwo, "name", "unknown")
            sev = "error" if vol >= 1e-4 else "warning"
            entry = {
                "occ_a": name_a,
                "occ_b": name_b,
                "volume_cm3": round(vol, 5),
                "severity": sev,
            }
            interferences.append(entry)
            if sev == "warning":
                warnings.append(f"grazing_interference:{name_a}<->{name_b}:{round(vol, 6)}cm3")

    # 3. Sketch constraint audit (isFullyConstrained == True AND 0 FixConstraint)
    sketches = []
    for comp in list(seen_components.values()) + [root]:
        for i in range(comp.sketches.count):
            sk = comp.sketches.item(i)
            if sk.sketchCurves.count == 0:
                continue
            fully = bool(sk.isFullyConstrained)
            fix_cnt = _count_fix_constraints(sk)
            sk_ok = fully and (fix_cnt == 0)
            sketches.append({
                "component": comp.name,
                "sketch": sk.name,
                "is_fully_constrained": fully,
                "fix_constraint_count": fix_cnt,
                "ok": sk_ok,
            })

    hard_interferences = [x for x in interferences if x["severity"] == "error"]
    bad_sketches = [s for s in sketches if not s["ok"]]
    all_ok = (
        len(hard_interferences) == 0
        and len(bad_sketches) == 0
        and len(hygiene_errors) == 0
        and len(wbs_errors) == 0
    )

    report = {
        "ok": all_ok,
        "document": doc.name if doc else "",
        "fusion_elapsed_s": round(time.perf_counter() - t_start, 4),
        "occurrence_count": root.allOccurrences.count,
        "body_count": len(bodies_list),
        "parameter_count": design.userParameters.count,
        "interference_count": len(hard_interferences),
        "interferences": interferences,
        "sketch_count": len(sketches),
        "unconstrained_sketch_count": len(bad_sketches),
        "sketches": sketches,
        "mass_checks": mass_checks,
        "occurrence_meta": occurrence_meta,
        "bodies": bodies_list,
        "hygiene_errors": hygiene_errors,
        "wbs_errors": wbs_errors,
        "warnings": warnings,
    }
    print(VERIFY_BEGIN)
    print(json.dumps(report, indent=2))
    print(VERIFY_END)
