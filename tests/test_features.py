"""hython test of the 2026-12-17 features, driven through ui/panel.py (no window):

  A. several matches in one network: every Blast of a GEO gets the swap,
     including the second Blast of the network the user edited
  B. node paths in values: an Object Merge path and a ch("../toy/ty") reference
     point at each network's own nodes, whatever they are called
  C. other contexts: a LOP network (Solaris), a SOP subnet inside a GEO, and the
     /obj level itself (Object category)
  D. macro library: save, list, run a saved macro in another scene, delete
  E. loose anchor: nodes appended after the output node of one GEO go after the
     output node of every GEO, whatever node type ends it; a second Run adds nothing
  F. picked targets: Run on the networks the user picked (a GEO, or a node in it)
  G. picked by hand, built differently: Auto leaves them alone (listed as
     pickable); picked, they get the edit at the same place; no double on a rerun

    hython macro_recorder/tests/test_features.py
"""

import os
import shutil
import sys
import tempfile

import hou

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_test_scene import scene_ext  # noqa: E402

EXT = scene_ext()  # .hip / .hiplc / .hipnc, whatever this licence saves

PKG = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PKG)

from ui import panel  # noqa: E402

FAILS = []


def check(ok, what):
    print("  %s %s" % ("ok  " if ok else "FAIL", what))
    if not ok:
        FAILS.append(what)


def quiet(*_a, **_k):
    pass


def new_scene(tmp, name):
    hou.hipFile.clear(suppress_save_prompt=True)
    hou.hipFile.save(os.path.join(tmp, name).replace("\\", "/"))


def chain(g, i, suffix=""):
    toy = g.createNode("testgeometry_rubbertoy", "toy%s" % suffix)
    blast = g.createNode("blast", "blast%s" % suffix)
    blast.setInput(0, toy)
    blast.parm("group").set("0-%d" % (10 * i))
    null = g.createNode("null", "out%s" % suffix)
    null.setInput(0, blast)
    return toy, blast, null


def test_multi(tmp):
    print("A. several matches in one network")
    new_scene(tmp, "multi" + EXT)
    for i in range(1, 5):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        chain(g, i, "1")
        chain(g, i, "2")
        g.node("out1").setDisplayFlag(True)
    panel.record()
    g = hou.node("/obj/geo1")
    old = g.node("blast1")
    d = g.createNode("delete")
    d.setInput(0, g.node("toy1"))
    g.node("out1").setInput(0, d)
    d.parm("group").set(old.parm("group").eval())
    old.destroy()
    rec, _ = panel.stop()
    out = panel.run(rec, log=quiet)
    rep = out["report"]["applied"]
    check(sorted(rep) == ["/obj/geo%d" % i for i in range(1, 5)], "all 4 GEOs changed, geo1 too: %s" % sorted(rep))
    blasts = [n.path() for i in range(1, 5) for n in hou.node("/obj/geo%d" % i).children() if n.type().name() == "blast"]
    deletes = sum(1 for i in range(1, 5) for n in hou.node("/obj/geo%d" % i).children() if n.type().name() == "delete")
    check(not blasts and deletes == 8, "no Blast left, 8 Deletes (left: %s, deletes %d)" % (blasts, deletes))
    check(hou.node("/obj/geo3/out2").inputs()[0].parm("group").eval() == "0-30",
          "geo3's second chain kept its own group: %s" % hou.node("/obj/geo3/out2").inputs()[0].parm("group").eval())
    check(len(rep["/obj/geo2"]) == 2 and all(l.startswith("[") for l in rep["/obj/geo2"]),
          "geo2 report names each match: %s" % rep["/obj/geo2"])
    out = panel.run(rec, log=quiet)
    check(out["report"]["applied"] == {}, "a second Run changes nothing")


def test_paths(tmp):
    print("B. node paths in values point at each network's own nodes")
    new_scene(tmp, "paths" + EXT)
    for i in range(1, 5):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        toy, blast, null = chain(g, i, "_%d" % i)  # toy_1, blast_1, out_1 in geo1; toy_3... in geo3
        null.setDisplayFlag(True)
        g.createNode("object_merge", "om")         # not wired to anything
    panel.record()
    g = hou.node("/obj/geo1")
    g.node("om").parm("objpath1").set("/obj/geo1/out_1")
    g.node("blast_1").parm("group").set('0-`ch("../toy_1/ty")*10 + 5`')
    rec, _ = panel.stop()
    out = panel.run(rec, log=quiet)
    rule = out["rule"]
    vals = sorted(a["value"] for a in rule["actions"] if a["action"] == "set_parm")
    print("    values in the rule:", vals)
    check(any("{{node:" in v for v in vals) and any("{{rel:" in v for v in vals),
          "the rule stores placeholders, not geo1's paths")
    check(any(r["relation"]["kind"] == "in_network" for r in rule["match"]["roles"]),
          "the unwired Object Merge is found with in_network")
    check(sorted(out["report"]["applied"]) == ["/obj/geo2", "/obj/geo3", "/obj/geo4"],
          "geo2-geo4 changed: %s" % sorted(out["report"]["applied"]))
    om = hou.node("/obj/geo3/om").parm("objpath1").eval()
    grp = hou.node("/obj/geo3/blast_3").parm("group").unexpandedString()
    check(om == "/obj/geo3/out_3", "geo3's Object Merge reads geo3's own output: %s" % om)
    check(grp == '0-`ch("../toy_3/ty")*10 + 5`', "geo3's group refers to its own toy_3: %s" % grp)
    check(hou.node("/obj/geo3/om").geometry() is not None and
          len(hou.node("/obj/geo3/om").geometry().points()) == len(hou.node("/obj/geo3/out_3").geometry().points()),
          "the Object Merge cooks geo3's geometry")
    out = panel.run(rec, log=quiet)
    check(sorted(out["report"]["applied"]) == ["/obj/geo2", "/obj/geo3", "/obj/geo4"],
          "plain values: a second Run sets the same values again (harmless)")


def test_contexts(tmp):
    print("C. other contexts")
    # -- LOP networks
    new_scene(tmp, "lops" + EXT)
    for i in range(1, 4):
        net = hou.node("/obj").createNode("lopnet", "stage%d" % i)
        sph = net.createNode("sphere")
        null = net.createNode("null")
        null.setInput(0, sph)
        null.setDisplayFlag(True)
    panel.record()
    net = hou.node("/obj/stage1")
    xf = net.createNode("xform")
    xf.setInput(0, net.node("sphere1"))
    net.node("null1").setInput(0, xf)
    xf.parm("ty").set(2.0)
    rec, lines = panel.stop()
    out = panel.run(rec, log=quiet)
    check(out["rule"]["match"].get("category") == "Lop", "LOP rule (category %s)" % out["rule"]["match"].get("category"))
    check(sorted(out["report"]["applied"]) == ["/obj/stage2", "/obj/stage3"],
          "stage2 and stage3 get the Transform LOP: %s" % sorted(out["report"]["applied"]))
    ins = hou.node("/obj/stage3/null1").inputs()[0]
    check(ins.type().name() == "xform" and abs(ins.parm("ty").eval() - 2.0) < 1e-6
          and ins.inputs()[0].name() == "sphere1", "stage3: sphere1 -> xform (ty 2) -> null1")
    # -- SOP subnets inside GEOs
    new_scene(tmp, "subnets" + EXT)
    for i in range(1, 4):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        sub = g.createNode("subnet", "sub")
        toy = sub.createNode("testgeometry_rubbertoy")
        b = sub.createNode("blast")
        b.setInput(0, toy)
        o = sub.createNode("output")
        o.setInput(0, b)
    panel.record()
    hou.node("/obj/geo1/sub/blast1").parm("negate").set(1)
    rec, _ = panel.stop()
    out = panel.run(rec, log=quiet)
    check(out["rule"]["match"]["container_type"] == "subnet", "rule for SOP subnets")
    check(sorted(out["report"]["applied"]) == ["/obj/geo2/sub", "/obj/geo3/sub"],
          "the subnets of geo2 and geo3 changed: %s" % sorted(out["report"]["applied"]))
    check(hou.node("/obj/geo3/sub/blast1").parm("negate").eval() == 1, "geo3/sub/blast1 negate on")
    # -- the /obj level itself (Object nodes)
    new_scene(tmp, "objects" + EXT)
    for i in range(1, 5):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        g.parm("tx").set(float(i))
    hou.node("/obj").createNode("cam", "cam1")
    panel.record()
    hou.node("/obj/geo1").parm("ty").set(3.0)
    rec, _ = panel.stop()
    out = panel.run(rec, log=quiet, relative=True)
    check(out["rule"]["match"].get("category") == "Object", "Object rule (category %s)"
          % out["rule"]["match"].get("category"))
    tys = [round(hou.node("/obj/geo%d" % i).parm("ty").eval(), 4) for i in range(1, 5)]
    check(tys == [3.0, 3.0, 3.0, 3.0], "every GEO object moved up by 3, geo1 once: %s" % tys)
    check(hou.node("/obj/cam1").parm("ty").eval() == 0, "the camera is not a geo: left alone")


def test_library(tmp, libdir):
    print("D. macro library")
    os.environ["MACRO_RECORDER_LIBRARY"] = libdir
    new_scene(tmp, "lib_a" + EXT)
    for i in range(1, 3):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        chain(g, i, "1")
    panel.record()
    hou.node("/obj/geo1/blast1").parm("negate").set(1)
    rec, _ = panel.stop()
    path = panel.save_macro(rec, "Negate blasts")
    check(panel.list_macros() == [("Negate blasts", path)], "listed: %s" % panel.list_macros())
    try:
        panel.save_macro(rec, "Negate blasts")
        check(False, "saving twice under the same name asks first")
    except FileExistsError:
        check(True, "saving twice under the same name asks first")
    # another scene, another session: geo1 there was not edited by hand, so it gets the macro too
    new_scene(tmp, "lib_b" + EXT)
    for i in range(1, 4):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        chain(g, i, "1")
    out = panel.run(path, log=quiet)
    check(sorted(out["report"]["applied"]) == ["/obj/geo1", "/obj/geo2", "/obj/geo3"],
          "the saved macro runs in another scene, on all 3 GEOs: %s" % sorted(out["report"]["applied"]))
    check(os.path.exists(panel.rule_path(path)), "its rule is cached in the library")
    panel.delete_macro(path)
    check(panel.list_macros() == [] and not os.path.exists(panel.rule_path(path)), "deleted with its rule")


def test_loose(tmp):
    print("E. loose anchor (appended after the output node)")
    new_scene(tmp, "loose" + EXT)
    obj = hou.node("/obj")
    kinds = ["testgeometry_templatebody", "testgeometry_rubbertoy", "testgeometry_pighead", "testgeometry_rubbertoy"]
    for i, k in enumerate(kinds):
        g = obj.createNode("geo", "geo%d" % (i + 1))
        src = g.createNode(k)
        src.setDisplayFlag(True)
        if i == 3:  # this one ends with a Null after the toy
            n = g.createNode("null", "OUT")
            n.setInput(0, src)
            n.setDisplayFlag(True)
            n.setRenderFlag(True)
    panel.record()
    g1 = hou.node("/obj/geo1")
    noise = g1.createNode("attribnoise::2.0")
    noise.setInput(0, g1.children()[0])
    noise.parm("amplitude").set(0.25)
    peak = g1.createNode("peak")
    peak.setInput(0, noise)
    peak.setDisplayFlag(True)
    peak.setRenderFlag(True)
    panel.stop()
    out = panel.run(log=quiet)
    check(out["rule"]["match"]["loose_anchor"] == "output_node", "the rule knows the edit was appended at the end")
    check(sorted(out["report"]["applied"]) == ["/obj/geo2", "/obj/geo3", "/obj/geo4"],
          "the 3 other GEOs get it: %s" % sorted(out["report"]["applied"]))
    check(sorted(out["loose"]) == ["/obj/geo2", "/obj/geo3", "/obj/geo4"], "all 3 matched by place")
    ok = True
    for i in (2, 3, 4):
        g = hou.node("/obj/geo%d" % i)
        d = g.displayNode()
        up = d.inputs()[0] if d.inputs() else None
        before = up.inputs()[0] if up is not None and up.inputs() else None
        want = "null" if i == 4 else kinds[i - 1]
        ok = ok and d.type().name() == "peak" and up.type().nameComponents()[2] == "attribnoise" \
            and before is not None and before.type().name() == want \
            and abs(up.parm("amplitude").eval() - 0.25) < 1e-6
    check(ok, "each ends with attribnoise > peak after its own output node, amplitude 0.25")
    again = panel.run(log=quiet)
    check(not again["report"]["applied"], "a second Run adds nothing: %s" % sorted(again["report"]["applied"]))


def test_targets(tmp):
    print("F. picked targets")
    new_scene(tmp, "targets" + EXT)
    for i in range(1, 5):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        chain(g, i)
    panel.record()
    hou.node("/obj/geo1/blast").parm("negate").set(1)
    panel.stop()
    out = panel.run(log=quiet, targets=["/obj/geo2", "/obj/geo4/blast", "/obj/nothing_here"])
    check(sorted(out["report"]["applied"]) == ["/obj/geo2", "/obj/geo4"],
          "only the picked GEOs (one picked by a node inside it): %s" % sorted(out["report"]["applied"]))
    negs = [hou.node("/obj/geo%d/blast" % i).parm("negate").eval() for i in range(1, 5)]
    check(negs == [1, 1, 0, 1], "geo3 was not picked, left alone: %s" % negs)
    check(out["result"]["not_networks"] == ["/obj/nothing_here"], "a path that is no node is reported")
    pv = panel.preview()
    check("/obj/geo3" in pv["exact"] and "/obj/geo1" not in pv["exact"],
          "the preview (auto) lists geo3, not the one edited by hand: %s" % pv["exact"])


def test_place(tmp):
    print("G. picked networks built differently get the edit at the same place")
    new_scene(tmp, "place" + EXT)
    for i in range(1, 7):
        g = hou.node("/obj").createNode("geo", "geo%d" % i)
        src = g.createNode("box" if i % 2 else "sphere")
        mid = g.createNode("color" if i <= 4 else "xform")  # geo5, geo6: a Transform instead of a Color
        mid.setInput(0, src)
        out = g.createNode("null", "OUT")
        out.setInput(0, mid)
        out.setDisplayFlag(True)
    panel.record()
    g1 = hou.node("/obj/geo1")
    sub = g1.createNode("subdivide")
    sub.setInput(0, g1.node("color1"))
    sub.parm("iterations").set(3)
    mtn = g1.createNode("mountain::2.0")
    mtn.setInput(0, sub)
    g1.node("OUT").setInput(0, mtn)
    panel.stop()
    pv = panel.preview()
    check(pv["exact"] == ["/obj/geo2", "/obj/geo3", "/obj/geo4"], "Auto: the 3 GEOs built the same way: %s" % pv["exact"])
    check(pv["pickable"] == ["/obj/geo5", "/obj/geo6"], "geo5, geo6 listed as pickable: %s" % pv["pickable"])
    picks = ["/obj/geo%d" % i for i in range(2, 7)]
    out = panel.run(log=quiet, targets=picks)
    check(sorted(out["report"]["applied"]) == picks, "picked: all 5 changed: %s" % sorted(out["report"]["applied"]))
    check(out["place"] == ["/obj/geo5", "/obj/geo6"], "geo5, geo6 by place: %s" % out["place"])
    chain = []
    n = hou.node("/obj/geo5/OUT")
    while n is not None:
        chain.append(n.type().nameComponents()[2])
        n = n.inputs()[0] if n.inputs() else None
    check(chain == ["null", "mountain", "subdivide", "xform", "box"], "geo5: xform > subdivide > mountain > OUT: %s" % chain)
    check(hou.node("/obj/geo5").node("subdivide1").parm("iterations").eval() == 3, "geo5 subdivide iterations 3")
    again = panel.run(log=quiet, targets=picks)
    check(not again["report"]["applied"], "a second Run on the same picks adds nothing: %s" % sorted(again["report"]["applied"]))


def main():
    tmp = tempfile.mkdtemp(prefix="macro_features_")
    libdir = os.path.join(tmp, "library")
    try:
        test_multi(tmp)
        test_paths(tmp)
        test_contexts(tmp)
        test_library(tmp, libdir)
        test_loose(tmp)
        test_targets(tmp)
        test_place(tmp)
    finally:
        hou.hipFile.clear(suppress_save_prompt=True)
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILS:
        print("%d check(s) FAILED" % len(FAILS))
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
