"""Smoke test step 3: 90-degree bent sheet-metal L-bracket flat on Y-up XZ floor."""
import adsk.core
import adsk.fusion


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

    xform = adsk.core.Matrix3D.create()
    xform.translation = adsk.core.Vector3D.create(20.0, 0.0, 14.0)
    occ = root.occurrences.addNewComponent(xform)
    comp = occ.component
    comp.name = "SheetMetal_Bend"

    # Cross-section on XY plane (base flat on Y=0, flange rising +Y), extruded +width along +Z
    l1, l2, t, r_in, width = 6.0, 5.0, 0.2, 0.2, 8.0
    r_out = r_in + t

    sk = comp.sketches.add(comp.xYConstructionPlane)
    lines = sk.sketchCurves.sketchLines
    p = adsk.core.Point3D.create

    l_bottom = lines.addByTwoPoints(p(0.0, 0.0, 0.0), p(l1, 0.0, 0.0))
    l_end_h = lines.addByTwoPoints(l_bottom.endSketchPoint, p(l1, t, 0.0))
    l_in_h = lines.addByTwoPoints(l_end_h.endSketchPoint, p(t, t, 0.0))
    l_in_v = lines.addByTwoPoints(l_in_h.endSketchPoint, p(t, l2, 0.0))
    l_end_v = lines.addByTwoPoints(l_in_v.endSketchPoint, p(0.0, l2, 0.0))
    l_outer_v = lines.addByTwoPoints(l_end_v.endSketchPoint, l_bottom.startSketchPoint)

    arcs = sk.sketchCurves.sketchArcs
    arcs.addFillet(l_bottom, p(1.0, 0.0, 0.0), l_outer_v, p(0.0, 1.0, 0.0), r_out)
    arcs.addFillet(l_in_h, p(1.0, t, 0.0), l_in_v, p(t, 1.0, 0.0), r_in)

    ext_in = comp.features.extrudeFeatures.createInput(
        sk.profiles.item(0), adsk.fusion.FeatureOperations.NewBodyFeatureOperation
    )
    ext_in.setDistanceExtent(False, adsk.core.ValueInput.createByReal(width))
    bend_body = comp.features.extrudeFeatures.add(ext_in).bodies.item(0)
    bend_body.name = "SheetMetal_Bend_Body"

    steel = _find_material(app, ["Steel", "Steel, Mild", "Stainless Steel"])
    if steel:
        bend_body.material = steel

    print(f"Created SheetMetal_Bend_Body volume={bend_body.volume:.3f} cm3 material={bend_body.material.name if bend_body.material else 'None'}")
