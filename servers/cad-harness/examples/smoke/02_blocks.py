"""Smoke test step 2: 3 steel blocks placed in a row on the Y-up XZ floor."""
import adsk.core
import adsk.fusion

# (comp_name, body_name, w_cm, d_cm, h_cm, tx_cm, tz_cm)
BLOCK_SPECS = [
    ("Block_1", "Block_1_Body", 4.0, 4.0, 4.0, 0.0, 14.0),
    ("Block_2", "Block_2_Body", 5.0, 3.0, 2.0, 6.0, 14.0),
    ("Block_3", "Block_3_Body", 3.0, 3.0, 6.0, 13.0, 14.0),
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

    for comp_name, body_name, w, d, h, tx, tz in BLOCK_SPECS:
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
        block_body = comp.features.extrudeFeatures.add(ext_in).bodies.item(0)
        block_body.name = body_name

        if steel:
            block_body.material = steel

        print(f"Created {body_name} volume={block_body.volume:.3f} cm3 material={block_body.material.name if block_body.material else 'None'}")
