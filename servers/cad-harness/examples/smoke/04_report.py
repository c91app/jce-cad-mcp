"""Smoke test step 4: JSON verification report for all 7 parts without screenshots."""
import json
import math
import adsk.core
import adsk.fusion


def _expected_volumes():
    # 3 plates with 4 corner holes each
    plate_specs = [
        ("Plate_1_Body", 10.0, 10.0, 1.0, 0.8),
        ("Plate_2_Body", 8.0, 6.0, 0.8, 0.6),
        ("Plate_3_Body", 12.0, 8.0, 1.2, 1.0),
    ]
    expected = {}
    for name, w, d, h, dia in plate_specs:
        expected[name] = w * d * h - 4.0 * math.pi * ((dia / 2.0) ** 2) * h

    # 3 blocks
    expected["Block_1_Body"] = 4.0 * 4.0 * 4.0
    expected["Block_2_Body"] = 5.0 * 3.0 * 2.0
    expected["Block_3_Body"] = 3.0 * 3.0 * 6.0

    # 90-degree bent sheet-metal L-bracket (L1=6, L2=5, t=0.2, r=0.2, R=0.4, W=8)
    l1, l2, t, r_in, width = 6.0, 5.0, 0.2, 0.2, 8.0
    r_out = r_in + t
    area = (l1 - r_out) * t + (l2 - r_out) * t + (math.pi / 4.0) * (r_out ** 2 - r_in ** 2)
    expected["SheetMetal_Bend_Body"] = area * width
    return expected


def run(context):
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    expected = _expected_volumes()

    bodies = {}
    errors = []

    for comp in design.allComponents:
        for i in range(comp.bRepBodies.count):
            b = comp.bRepBodies.item(i)
            bb = b.boundingBox
            mat_name = b.material.name if b.material else ""
            if not b.name or b.name.startswith("Body"):
                errors.append(f"unnamed_body:{comp.name}/{b.name}")
            if not mat_name:
                errors.append(f"missing_material:{comp.name}/{b.name}")
            bodies[b.name] = {
                "component": comp.name,
                "volume_cm3": round(b.volume, 4),
                "material": mat_name,
                "bbox_min_cm": [round(bb.minPoint.x, 3), round(bb.minPoint.y, 3), round(bb.minPoint.z, 3)],
                "bbox_max_cm": [round(bb.maxPoint.x, 3), round(bb.maxPoint.y, 3), round(bb.maxPoint.z, 3)],
            }

    checks = {}
    for body_name, exp_vol in expected.items():
        if body_name not in bodies:
            checks[body_name] = False
            errors.append(f"missing_body:{body_name}")
            continue
        diff = abs(bodies[body_name]["volume_cm3"] - exp_vol)
        ok = diff < 0.25
        checks[body_name] = ok
        if not ok:
            errors.append(f"volume_mismatch:{body_name}:got={bodies[body_name]['volume_cm3']} expected={exp_vol:.4f}")

    report = {
        "ok": len(errors) == 0,
        "body_count": len(bodies),
        "expected_cm3": {k: round(v, 4) for k, v in expected.items()},
        "checks": checks,
        "bodies": bodies,
        "errors": errors,
    }
    print(json.dumps(report, indent=2))
