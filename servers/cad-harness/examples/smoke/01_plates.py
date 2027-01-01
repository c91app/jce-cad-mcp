"""Smoke test step 1: 3 steel plates with 4 corner holes each (Y-up XZ floor)."""
import adsk.core
import adsk.fusion

# (comp_name, body_name, w_cm, d_cm, h_cm, inset_cm, hole_dia_cm, tx_cm, tz_cm)
PLATE_SPECS = [
    ("Plate_1", "Plate_1_Body", 10.0, 10.0, 1.0, 1.0, 0.8, 0.0, 0.0),
    ("Plate_2", "Plate_2_Body", 8.0, 6.0, 0.8, 1.0, 0.6, 12.0, 0.0),
    ("Plate_3", "Plate_3_Body", 12.0, 8.0, 1.2, 1.2, 1.0, 22.0, 0.0),
]


def _find_material(app, names):
    for lib_idx in range(app.materialLibraries.count):
        lib = app.materialLibraries.item(lib_idx)
        for name in names:
            mat = lib.materials.itemByName(name)
            if mat:
                return mat
    return None


def run(context):
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)
    root = design.rootComponent
    steel = _find_material(app, ["Steel", "Steel, Mild", "Stainless Steel"])

    for comp_name, body_name, w, d, h, inset, dia, tx, tz in PLATE_SPECS:
        xform = adsk.core.Matrix3D.create()
        xform.translation = adsk.core.Vector3D.create(tx, 0.0, tz)
        occ = root.occurrences.addNewComponent(xform)
        comp = occ.component
        comp.name = comp_name

        sk = comp.sketches.add(comp.xZConstructionPlane)
        sk.sketchCurves.sketchLines.addTwoPointRectangle(
            adsk.core.Point3D.create(0.0, 0.0, 0.0),
            adsk.core.Point3D.create(w, -d, 0.0),
        )
        ext_in = comp.features.extrudeFeatures.createInput(
            sk.profiles.item(0), adsk.fusion.FeatureOperations.NewBodyFeatureOperation
        )
        ext_in.setDistanceExtent(False, adsk.core.ValueInput.createByReal(h))
        plate_body = comp.features.extrudeFeatures.add(ext_in).bodies.item(0)
        plate_body.name = body_name

        hole_sk = comp.sketches.add(comp.xZConstructionPlane)
        circles = hole_sk.sketchCurves.sketchCircles
        r = dia / 2.0
        for cx, cy in [
            (inset, -inset),
            (w - inset, -inset),
            (inset, -(d - inset)),
            (w - inset, -(d - inset)),
        ]:
            circles.addByCenterRadius(adsk.core.Point3D.create(cx, cy, 0.0), r)

        hole_profs = adsk.core.ObjectCollection.create()
        for i in range(hole_sk.profiles.count):
            hole_profs.add(hole_sk.profiles.item(i))

        cut_in = comp.features.extrudeFeatures.createInput(
            hole_profs, adsk.fusion.FeatureOperations.CutFeatureOperation
        )
        cut_in.setDistanceExtent(False, adsk.core.ValueInput.createByReal(h))
        cut_in.participantBodies = [plate_body]
        comp.features.extrudeFeatures.add(cut_in)

        if steel:
            plate_body.material = steel

        print(f"Created {body_name} volume={plate_body.volume:.3f} cm3 material={plate_body.material.name if plate_body.material else 'None'}")
