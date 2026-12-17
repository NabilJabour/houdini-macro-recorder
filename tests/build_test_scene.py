"""Build the test scene: 30 GEO objects for the macro recorder.

    hython macro_recorder/tests/build_test_scene.py [out.hip]

The tests call ensure_scene(), which builds tests/test_scene.<ext> the first
time (.hip, .hiplc or .hipnc, whichever your Houdini licence saves).

Every GEO ends in a null called OUT (display + render). Variations:
  - upstream generator cycles through box, sphere, grid, tube, torus, platonic,
    circle, line; every third GEO has a transform or color between it and the Blast
  - Blast group, group type and negate vary
  - geo5, geo10, geo15, geo30: the Blast is called blast2
  - geo20: two Blasts in a row (blast1 -> blast2 -> OUT), ambiguous target
  - geo25: no Blast at all
  - geo28: the Blast is not right before OUT (blast1 -> transform1 -> OUT)
geo1 is the reference for the recorder test: box1 -> blast1 (group "0-5",
primitives, negate on) -> OUT.
"""

import os
import sys

import hou

HERE = os.path.dirname(os.path.abspath(__file__))
GENERATORS = ["box", "sphere", "grid", "tube", "torus", "platonic", "circle", "line"]
GROUPS = ["0-5", "@P.y>0", "1 3 5 7", "0-3 10-12", "@N.y>0.5", "!0-9"]
# blast grouptype menu: guess, breakpoints, edges, points, prims
GROUPTYPES = ["prims", "points", "guess", "prims"]

SPECIAL = {
    20: "two_blasts",
    25: "no_blast",
    28: "blast_not_before_out",
}
BLAST2_NAMED = {5, 10, 15, 30}


def set_menu(parm, token):
    parm.set(parm.menuItems().index(token))


def make_blast(geo, name, src, i, k=0):
    b = geo.createNode("blast", name)
    b.setInput(0, src)
    b.parm("group").set(GROUPS[(i + k) % len(GROUPS)])
    set_menu(b.parm("grouptype"), GROUPTYPES[(i + k) % len(GROUPTYPES)])
    b.parm("negate").set((i + k) % 2)
    return b


def build_geo(obj, i):
    geo = obj.createNode("geo", "geo%d" % i)
    for child in geo.children():  # some builds add a file1 SOP
        child.destroy()
    kind = SPECIAL.get(i, "normal")

    if i == 1:  # the test reference
        src = geo.createNode("box", "box1")
        blast = geo.createNode("blast", "blast1")
        blast.setInput(0, src)
        blast.parm("group").set("0-5")
        set_menu(blast.parm("grouptype"), "prims")
        blast.parm("negate").set(1)
        last = blast
    else:
        gen = GENERATORS[(i - 1) % len(GENERATORS)]
        src = geo.createNode(gen, gen + "1")
        if i % 3 == 0:  # an extra node upstream of the Blast
            mid_type = "xform" if i % 2 else "color"
            mid = geo.createNode(mid_type, ("transform1" if mid_type == "xform" else "color1"))
            mid.setInput(0, src)
            if mid_type == "xform":
                mid.parm("ty").set(0.5 * (i % 4))
            else:
                mid.parmTuple("color").set((0.2, 0.4 + 0.01 * i, 0.8))
            src = mid
        if kind == "no_blast":
            t = geo.createNode("xform", "transform1")
            t.setInput(0, src)
            t.parm("scale").set(1.5)
            last = t
        elif kind == "two_blasts":
            b1 = make_blast(geo, "blast1", src, i)
            b2 = make_blast(geo, "blast2", b1, i, k=1)
            last = b2
        elif kind == "blast_not_before_out":
            b = make_blast(geo, "blast1", src, i)
            t = geo.createNode("xform", "transform1")
            t.setInput(0, b)
            t.parm("ry").set(45)
            last = t
        else:
            name = "blast2" if i in BLAST2_NAMED else "blast1"
            last = make_blast(geo, name, src, i)

    out = geo.createNode("null", "OUT")
    out.setInput(0, last)
    out.setDisplayFlag(True)
    out.setRenderFlag(True)
    geo.layoutChildren()
    geo.setPosition(hou.Vector2(((i - 1) % 6) * 3.0, -((i - 1) // 6) * 2.0))
    return geo, kind


def build(path):
    hou.hipFile.clear(suppress_save_prompt=True)
    obj = hou.node("/obj")
    for i in range(1, 31):
        geo, kind = build_geo(obj, i)
        chain = []
        n = geo.node("OUT")
        while n is not None:
            chain.append(n.name())
            n = n.inputs()[0] if n.inputs() else None
        print("%-6s %-22s %s" % (geo.name(), kind, " <- ".join(chain)))
    hou.hipFile.save(path)
    print("saved", path)


def scene_ext():
    """.hip / .hiplc / .hipnc: what this Houdini licence saves."""
    cat = hou.licenseCategory()
    if cat == hou.licenseCategoryType.Indie:
        return ".hiplc"
    if cat in (hou.licenseCategoryType.Apprentice, hou.licenseCategoryType.ApprenticeHD,
               getattr(hou.licenseCategoryType, "Education", None)):
        return ".hipnc"
    return ".hip"


def ensure_scene():
    """Path of tests/test_scene.<ext>, built now if it does not exist yet."""
    path = os.path.join(HERE, "test_scene" + scene_ext())
    if not os.path.exists(path):
        build(path.replace("\\", "/"))
        hou.hipFile.clear(suppress_save_prompt=True)
    return path


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "test_scene" + scene_ext())
    build(out.replace("\\", "/"))
