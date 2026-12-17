"""Panel logic test (no Qt window): Record / Stop / Run on a small scene.

    hython macro_recorder/tests/test_panel.py           # rule built from the recording (rule/derive.py)
    hython macro_recorder/tests/test_panel.py --hand    # rule from examples/skip_blast.hand.rule.json

Scene: 6 GEO objects, each rubber toy -> blast1 -> null1, display/render on the
toy (like the user's macro_test.hip). geo1 is edited by hand between Record and
Stop exactly like the user did: toy wired straight into null1, blast1 bypassed
and templated, render flag on null1. Run must do the same to geo2-geo6, in one
undo step, and leave geo1 alone.
"""

import json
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
from rule import generalize  # noqa: E402

HAND_RULE = os.path.join(PKG, "examples", "skip_blast.hand.rule.json")
FAILS = []


def check(ok, what):
    print("  %s %s" % ("ok  " if ok else "FAIL", what))
    if not ok:
        FAILS.append(what)


def build(n=6):
    obj = hou.node("/obj")
    for i in range(1, n + 1):
        g = obj.createNode("geo", "geo%d" % i)
        toy = g.createNode("testgeometry_rubbertoy")
        blast = g.createNode("blast")
        blast.setInput(0, toy)
        blast.parm("group").set("0-%d" % (10 * i))
        null = g.createNode("null")
        null.setInput(0, blast)
        toy.setDisplayFlag(True)
        toy.setRenderFlag(True)
        g.layoutChildren()


def state(geo):
    """Structure of one GEO: inputs and flags per node (by name)."""
    out = {}
    for n in hou.node(geo).children():
        out[n.name()] = {"in": [i.name() if i else None for i in n.inputs()],
                         "D": n.isDisplayFlagSet(), "R": n.isRenderFlagSet(),
                         "B": n.isBypassed(), "T": n.isTemplateFlagSet()}
    return out


def edit_by_hand(geo):
    g = hou.node(geo)
    toy, blast, null = g.node("testgeometry_rubbertoy1"), g.node("blast1"), g.node("null1")
    null.setInput(0, toy)
    blast.bypass(True)
    blast.setTemplateFlag(True)
    null.setRenderFlag(True)


def main():
    use_hand = "--hand" in sys.argv
    tmp = tempfile.mkdtemp(prefix="macro_panel_")
    try:
        hou.hipFile.clear(suppress_save_prompt=True)
        build()
        hou.hipFile.save(os.path.join(tmp, "panel_test" + EXT).replace("\\", "/"))
        originals = {g: state("/obj/" + g) for g in ("geo2", "geo3")}

        print("record / stop")
        panel.record()
        edit_by_hand("/obj/geo1")
        rec, lines = panel.stop()
        print("   ", lines)
        check(len(lines) == 5, "5 recorded changes (connect, bypass, template, render on, render off)")
        check(panel.latest_recording() == rec, "latest_recording finds it")
        target = state("/obj/geo1")

        print("validator")
        with open(rec, encoding="utf-8") as fh:
            data = json.load(fh)
        with open(HAND_RULE, encoding="utf-8") as fh:
            hand = json.load(fh)
        errs = generalize.validate(hand, data["diff"], data["before"])
        check(errs == [], "hand rule validates against the recording: %s" % errs)
        bad = json.loads(json.dumps(hand))
        bad["match"]["roles"][0]["position"] = "directly_upstream_of_output"
        errs = generalize.validate(bad, data["diff"], data["before"])
        check(any("would not select the recorded blast" in e for e in errs),
              "a wrong anchor position is caught: %s" % errs[:1])
        bad = json.loads(json.dumps(hand))
        bad["actions"] = [a for a in bad["actions"] if a["parm"] != "template"]
        errs = generalize.validate(bad, data["diff"], data["before"])
        check(any("template flag on" in e for e in errs), "a missing set_flag is caught: %s" % errs[:1])
        bad = json.loads(json.dumps(hand))
        bad["actions"] = [a for a in bad["actions"] if a["action"] != "rewire"]
        bad["match"]["roles"] = bad["match"]["roles"][:1] + [r for r in bad["match"]["roles"] if r["role"] == "after"]
        errs = generalize.validate(bad, data["diff"], data["before"])
        check(any("no rewire action" in e for e in errs), "a missing rewire is caught: %s" % errs[:1])

        if use_hand:
            shutil.copy(HAND_RULE, panel.rule_path(rec))

        print("run")
        undo_before = len(hou.undos.undoLabels()) if hasattr(hou.undos, "undoLabels") else None
        out = panel.run(rec)
        rep = out["report"]
        check(sorted(rep["applied"]) == ["/obj/geo%d" % i for i in (2, 3, 4, 5, 6)],
              "geo2-geo6 changed: %s" % sorted(rep["applied"]))
        check("/obj/geo1" in out["result"]["no_match"], "geo1 (already edited) left alone")
        same = all(state("/obj/geo%d" % i) == target for i in range(2, 7))
        check(same, "every GEO now has geo1's wiring and flags")
        if not same:
            print("    geo1:", target)
            print("    geo2:", state("/obj/geo2"))
        check(os.path.exists(panel.rule_path(rec)), "rule cached next to the recording")
        if undo_before is not None:
            check(len(hou.undos.undoLabels()) == undo_before + 1, "one undo entry")
        hou.undos.performUndo()
        check(all(state("/obj/" + g) == originals[g] for g in originals), "one undo restores them")

        print("run again (cached rule)")
        out = panel.run(rec)
        check(out["cached"] and len(out["report"]["applied"]) == 5, "second run uses the cached rule")

        print("insert a node between two existing ones")
        hou.hipFile.clear(suppress_save_prompt=True)
        build()
        hou.hipFile.save(os.path.join(tmp, "panel_insert" + EXT).replace("\\", "/"))
        panel.record()
        g = hou.node("/obj/geo1")
        xf = g.createNode("xform")
        xf.setInput(0, g.node("blast1"))
        g.node("null1").setInput(0, xf)
        xf.parm("scale").set(0.5)
        rec, lines = panel.stop()
        out = panel.run(rec)
        check(not out["cached"] and sorted(out["report"]["applied"]) == ["/obj/geo%d" % i for i in (2, 3, 4, 5, 6)],
              "geo2-geo6 get the Transform, geo1 (edited by hand) is left alone: %s" % sorted(out["report"]["applied"]))

        def chain(geo):
            n = hou.node(geo + "/null1")
            x = n.inputs()[0]
            return (x.type().name(), x.parm("scale").eval() if x.parm("scale") else None, x.inputs()[0].name())

        check(all(chain("/obj/geo%d" % i) == ("xform", 0.5, "blast1") for i in range(1, 7)),
              "every GEO is blast1 -> Transform (scale 0.5) -> null1: %s" % (chain("/obj/geo2"),))
        out = panel.run(rec)
        check(out["report"]["applied"] == {}, "a second Run inserts nothing")
        check(all(sum(1 for c in hou.node("/obj/geo%d" % i).children() if c.type().name() == "xform") == 1
                  for i in range(1, 7)), "one Transform per GEO")

        print("change parameters on several nodes at once (values, menu index, expression)")
        hou.hipFile.clear(suppress_save_prompt=True)
        build()
        hou.hipFile.save(os.path.join(tmp, "panel_params" + EXT).replace("\\", "/"))
        panel.record()
        g = hou.node("/obj/geo1")
        toy, blast, null = g.node("testgeometry_rubbertoy1"), g.node("blast1"), g.node("null1")
        toy.parm("ty").set(0.5)
        toy.parm("difficulty").set(1)  # a menu set by index outside its menu items
        toy.parm("ry").setExpression("$F * 10")
        blast.parm("negate").set(1)
        null.parm("cacheinput").set(1)
        rec, lines = panel.stop()
        out = panel.run(rec)
        check(sorted(out["report"]["applied"]) == ["/obj/geo%d" % i for i in (2, 3, 4, 5, 6)],
              "geo2-geo6 get the parameters: %s" % sorted(out["report"]["applied"]))

        def parms(geo):
            gg = hou.node(geo)
            t = gg.node("testgeometry_rubbertoy1")
            return (round(t.parm("ty").eval(), 4), t.parm("difficulty").eval(), t.parm("ry").expression(),
                    gg.node("blast1").parm("negate").eval(), gg.node("null1").parm("cacheinput").eval(),
                    gg.node("blast1").parm("group").eval())

        want = [(0.5, 1, "$F * 10", 1, 1, "0-%d" % (10 * i)) for i in range(1, 7)]
        got = [parms("/obj/geo%d" % i) for i in range(1, 7)]
        check(got == want, "every GEO has ty 0.5, difficulty 1, ry = $F * 10, negate, cacheinput, and keeps "
                           "its own blast group: %s" % (got[1],))

        print("relative numbers: ty + 0.5, ry + 90 on top of each network's own values")
        hou.hipFile.clear(suppress_save_prompt=True)
        build()
        hou.hipFile.save(os.path.join(tmp, "panel_relative" + EXT).replace("\\", "/"))

        def toy(i):
            return hou.node("/obj/geo%d/testgeometry_rubbertoy1" % i)

        for i in range(1, 7):
            toy(i).parm("ty").set(0.1 * i)
            toy(i).parm("ry").set(10.0 * i)
        toy(3).parm("ty").setExpression("$F * 0.01")       # an expression: becomes ($F * 0.01) + 0.5
        k = hou.Keyframe()
        k.setFrame(1)
        k.setValue(0.0)
        toy(4).parm("ty").setKeyframe(k)
        k.setFrame(24)
        k.setValue(1.0)
        toy(4).parm("ty").setKeyframe(k)                    # keyframed: left alone
        panel.record()
        toy(1).parm("ty").set(0.6)
        toy(1).parm("ry").set(100.0)
        toy(1).parm("difficulty").set(1)                    # a menu: always copied
        rec, lines = panel.stop()
        undo_before = len(hou.undos.undoLabels()) if hou.undos.areEnabled() else None
        out = panel.run(rec, relative=True)
        check(out["relative"], "the rule is relative")
        adds = sorted((a["parm"], a["value"]) for a in out["rule"]["actions"] if a.get("mode") == "add")
        check(adds == [("ry", "90"), ("ty", "0.5")], "ty + 0.5 and ry + 90 (%s)" % adds)
        check(sorted(out["report"]["applied"]) == ["/obj/geo%d" % i for i in (2, 3, 4, 5, 6)],
              "geo2-geo6 changed: %s" % sorted(out["report"]["applied"]))
        tys = [round(toy(i).parm("ty").eval(), 4) for i in (2, 5, 6)]
        rys = [round(toy(i).parm("ry").eval(), 4) for i in (2, 3, 4, 5, 6)]
        check(tys == [0.7, 1.0, 1.1], "ty = own + 0.5: %s" % tys)
        check(rys == [110.0, 120.0, 130.0, 140.0, 150.0], "ry = own + 90: %s" % rys)
        check(toy(3).parm("ty").expression() == "($F * 0.01) + 0.5", "expression wrapped: %r"
              % toy(3).parm("ty").expression())
        check(len(toy(4).parm("ty").keyframes()) == 2 and
              any("keyframed" in l for l in out["report"]["applied"]["/obj/geo4"]),
              "keyframed ty left alone and reported: %s" % out["report"]["applied"]["/obj/geo4"])
        check(all(toy(i).parm("difficulty").eval() == 1 for i in range(1, 7)), "the menu is copied")
        check(round(toy(1).parm("ty").eval(), 4) == 0.6, "geo1 (edited by hand) is left as it is")
        out = panel.run(rec, relative=True)
        check(out["report"]["applied"] == {} and round(toy(2).parm("ty").eval(), 4) == 0.7,
              "a second Run adds nothing")
        if undo_before is not None:
            hou.undos.performUndo()  # the second Run changed nothing; this undoes the first
            hou.undos.performUndo() if round(toy(2).parm("ty").eval(), 4) == 0.7 else None
            check(round(toy(2).parm("ty").eval(), 4) == 0.2 and not toy(2).parent().userData(panel.run_mark(rec)),
                  "undo restores the values and the Run mark")
            out = panel.run(rec, relative=True)
            check(round(toy(2).parm("ty").eval(), 4) == 0.7, "after undo, Run applies again")
        out = panel.run(rec, relative=False)
        check(not out["relative"] and round(toy(2).parm("ty").eval(), 4) == 0.6 and
              round(toy(5).parm("ty").eval(), 4) == 0.6, "with the box off, every ty gets 0.6")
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
