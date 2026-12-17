"""hython test for the macro recorder.

    hython macro_recorder/tests/test_recorder.py

Loads tests/test_scene.<ext> (built by build_test_scene.py), saves a copy into a temp
folder (so $HIP/macro_recordings is a temp folder too) and checks:
  1. snapshots are deterministic
  2. recording nothing gives no operations
  3. the blast -> delete swap on geo1, recorded on the whole /obj tree, gives
     exactly delete_node, create_node, 2 x set_parm, 2 x connect, with context
  4. rename, set_parm, set_flag and disconnect on other GEOs
  5. the Macro Recorder shelf tool opens the panel, and the panel's record()/stop() write a recording
The geo1 diff is also written to macro_recorder/examples/geo1_blast_to_delete.json.
"""

import json
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

import hou

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_test_scene import scene_ext  # noqa: E402

EXT = scene_ext()  # .hip / .hiplc / .hipnc, whatever this licence saves

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, PKG)

from recorder import diff, session, snapshot  # noqa: E402

sys.path.insert(0, HERE)
import build_test_scene  # noqa: E402

SCENE = build_test_scene.ensure_scene()
FAILS = []


def check(cond, msg):
    print(("  ok    " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def ops_of(rec):
    return rec["diff"]["operations"]


def swap_blast_for_delete(geo):
    """What a user does by hand: delete blast1 (the UI reconnects box1 -> OUT),
    drop a Delete SOP in its place, copy the group and wire it in."""
    blast = geo.node("blast1")
    up = blast.inputs()[0]
    out = geo.node("OUT")
    pos = blast.position()
    group = blast.parm("group").eval()
    negate = blast.parm("negate").eval()
    blast.destroy()
    out.setInput(0, up)  # the UI's automatic reconnect on delete
    dele = geo.createNode("delete", "delete1")
    dele.setPosition(pos)
    dele.setInput(0, up)
    out.setInput(0, dele)
    dele.parm("group").set(group)
    dele.parm("negate").set(dele.parm("negate").menuItems().index("keep" if negate else "dele"))


def test_determinism():
    print("determinism")
    a = snapshot.dumps(snapshot.take("/obj", with_ids=False))
    b = snapshot.dumps(snapshot.take("/obj", with_ids=False))
    check(a == b, "two snapshots of the same scene are byte-identical")
    snap = json.loads(a)
    check(len([p for p, n in snap["nodes"].items() if n["parent"] == "/obj"]) == 30, "30 GEO objects")
    blast = snap["nodes"]["/obj/geo1/blast1"]
    check(blast["type"] == "blast" and blast["category"] == "Sop", "type and category recorded")
    check(blast["inputs"] == [{"index": 0, "node": "/obj/geo1/box1", "output": 0}], "inputs recorded")
    check(blast["parms"]["group"] == {"value": "0-5"}, "string parm recorded")
    check(blast["parms"]["negate"] == {"value": 1}, "toggle parm recorded")
    check(blast["parms"]["grouptype"] == {"value": 4, "token": "prims"}, "menu parm with token")
    check(snap["nodes"]["/obj/geo1/OUT"]["flags"].get("display") is True, "display flag recorded")
    check("tx" not in snap["nodes"]["/obj/geo1"]["parms"], "default parms left out")


def test_no_change():
    print("no change")
    session.start("/obj")
    rec = load(session.stop())
    check(ops_of(rec) == [], "no operations when nothing changed")


def test_swap():
    print("blast -> delete swap on geo1 (recorded on /obj)")
    session.start("/obj")
    swap_blast_for_delete(hou.node("/obj/geo1"))
    path = session.stop()
    rec = load(path)
    ops = ops_of(rec)
    hip = hou.text.expandString("$HIP")
    check(os.path.normcase(os.path.normpath(os.path.dirname(path)))
          == os.path.normcase(os.path.normpath(os.path.join(hip, "macro_recordings"))),
          "written to $HIP/macro_recordings")
    kinds = [o["op"] for o in ops]
    check(kinds == ["delete_node", "create_node", "set_parm", "set_parm", "connect", "connect"],
          "exactly delete, create, 2 set_parm, 2 connect: %s" % kinds)

    d = ops[0]
    check(d["node"] == "/obj/geo1/blast1" and d["type"] == "blast", "delete_node blast1 (blast)")
    check(d["parms"] == {"group": {"value": "0-5"}, "grouptype": {"value": 4, "token": "prims"},
                         "negate": {"value": 1}}, "deleted node keeps its parameters")
    ctx = d["context"]
    check([(u["name"], u["type"], u["input"], u["output"]) for u in ctx["upstream"]] == [("box1", "box", 0, 0)],
          "deleted node upstream: box1 (box)")
    check([(u["name"], u["type"], u["input"]) for u in ctx["downstream"]] == [("OUT", "null", 0)],
          "deleted node downstream: OUT (null)")
    check(ctx["chain"]["index"] == 1 and ctx["chain"]["length"] == 3
          and [n["name"] for n in ctx["chain"]["nodes"]] == ["box1", "blast1", "OUT"],
          "deleted node chain position 1 of box1 -> blast1 -> OUT")
    check(ctx["parent"] == "/obj/geo1" and ctx["parent_type"] == "geo", "parent context")

    c = ops[1]
    check(c["node"] == "/obj/geo1/delete1" and c["type"] == "delete" and c["category"] == "Sop",
          "create_node delete1 (delete)")
    check([r["name"] for r in c["context"]["replaces"]] == ["blast1"], "create_node says it replaces blast1")
    check(c["context"]["chain"]["index"] == 1 and c["context"]["upstream"][0]["name"] == "box1"
          and c["context"]["downstream"][0]["name"] == "OUT", "created node context: box1 -> delete1 -> OUT")

    parms = {o["parm"]: o for o in ops if o["op"] == "set_parm"}
    check(set(parms) == {"group", "negate"} and all(o["node"] == "/obj/geo1/delete1" for o in parms.values()),
          "set_parm group and negate on delete1")
    check(parms["group"].get("value") == "0-5", "group = 0-5")
    check(parms["negate"].get("value") == 1 and parms["negate"].get("token") == "keep",
          "negate = 1 (keep, Delete Non-Selected)")

    conns = [(o["from"], o["from_output"], o["to"], o["to_input"]) for o in ops if o["op"] == "connect"]
    check(conns == [("/obj/geo1/box1", 0, "/obj/geo1/delete1", 0), ("/obj/geo1/delete1", 0, "/obj/geo1/OUT", 0)],
          "connect box1 -> delete1 and delete1 -> OUT")
    out_conn = [o for o in ops if o["op"] == "connect" and o["to"] == "/obj/geo1/OUT"][0]
    check(out_conn["context"]["previous"]["name"] == "blast1", "OUT connect remembers blast1 was there before")
    check(out_conn["context"]["from"]["type"] == "delete" and out_conn["context"]["to"]["type"] == "null",
          "connect context has types")

    os.makedirs(os.path.join(PKG, "examples"), exist_ok=True)
    example = os.path.join(PKG, "examples", "geo1_blast_to_delete.json")
    with open(example, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec["diff"], indent=2, sort_keys=True))
        fh.write("\n")
    print("  diff written to", example)


def test_other_ops():
    print("rename, set_parm, set_flag, disconnect")
    session.start("/obj/geo2")
    hou.node("/obj/geo2/blast1").setName("cut_top")
    session_ops = ops_of(load(session.stop()))
    check([o["op"] for o in session_ops] == ["rename"] and session_ops[0]["new_name"] == "cut_top"
          and session_ops[0]["old_name"] == "blast1", "rename only (no delete/create)")

    # rename heuristic without session ids
    before = snapshot.take("/obj/geo4", with_ids=False)
    hou.node("/obj/geo4/blast1").setName("blast_b")
    after = snapshot.take("/obj/geo4", with_ids=False)
    hops = diff.compute(before, after)["operations"]
    check([o["op"] for o in hops] == ["rename"], "rename found without session ids")

    session.start("/obj")
    hou.node("/obj/geo3/blast1").parm("group").set("0-9")
    hou.node("/obj/geo3/blast1").bypass(True)
    hou.node("/obj/geo7/OUT").setInput(0, None)
    hou.node("/obj/geo9/transform1").parm("tx").setExpression("$F*0.1")
    ops = ops_of(load(session.stop()))
    got = [(o["op"], o.get("node") or o.get("to"), o.get("parm") or o.get("flag")) for o in ops]
    check(got == [("set_parm", "/obj/geo3/blast1", "group"),
                  ("set_parm", "/obj/geo9/transform1", "tx"),
                  ("disconnect", "/obj/geo7/OUT", None),
                  ("set_flag", "/obj/geo3/blast1", "bypass")], "ops: %s" % got)
    tx = [o for o in ops if o.get("parm") == "tx"][0]
    check(tx.get("expression") == "$F*0.1" and tx.get("language") == "hscript", "expression recorded")
    grp = [o for o in ops if o.get("parm") == "group"][0]
    check(grp["value"] == "0-9" and grp["context"]["old"] == {"value": "0-3 10-12"}, "set_parm keeps old value")
    dc = [o for o in ops if o["op"] == "disconnect"][0]
    check(dc["from"] == "/obj/geo7/blast1" and dc["context"]["from"]["type"] == "blast", "disconnect context")


def test_install():
    print("install.py")
    import importlib.util
    import tempfile
    spec = importlib.util.spec_from_file_location("mr_install", os.path.join(PKG, "install.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # defines the functions; main() only runs when executed as a script
    d = tempfile.mkdtemp(prefix="mr_pkg_")
    path = mod.write_package(PKG, pkg_dir=d)
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    check(data["env"][0]["MACRO_RECORDER_ROOT"] == PKG.replace("\\", "/") and data["hpath"] == "$MACRO_RECORDER_ROOT",
          "install.py writes a package pointing at this folder")
    shutil.rmtree(d, ignore_errors=True)


def test_shelf():
    print("shelf tools")
    shelf = os.path.join(PKG, "toolbar", "macro_recorder.shelf")
    tree = ET.parse(shelf)
    tools = {t.get("name"): t for t in tree.getroot().iter("tool")}
    check(set(tools) == {"macro_recorder_panel"}, "shelf has the one Macro Recorder tool")
    check(tools["macro_recorder_panel"].get("label") == "Macro Recorder", "tool label")
    os.environ["MACRO_RECORDER_ROOT"] = PKG
    # the shelf script imports ui.panel and calls panel.show(); no Qt window in hython
    # the script drops every module loaded from this folder, then imports ui.panel; a stand-in
    # module without __file__ survives that purge and records the show() call (no Qt in hython)
    import types
    shown = []
    session_mod = sys.modules.get("recorder.session")
    real_panel = sys.modules.get("ui.panel")
    fake = types.ModuleType("ui.panel")
    fake.show = lambda: shown.append(True)
    sys.modules["ui.panel"] = fake
    try:
        exec(tools["macro_recorder_panel"].find("script").text, {"hou": hou})
    finally:
        sys.modules.pop("ui.panel", None)
        if real_panel is not None:
            sys.modules["ui.panel"] = real_panel
    check(shown == [True], "shelf script opens the panel")
    check(session_mod is not sys.modules.get("recorder.session"),
          "shelf script drops code loaded earlier in the session (stale modules)")
    from ui import panel
    rec_dir = session.default_out_dir()
    before = set(os.listdir(rec_dir)) if os.path.isdir(rec_dir) else set()
    panel.record()
    hou.node("/obj/geo11/blast1").parm("negate").set(0)
    path, lines = panel.stop()
    check(lines == ["reverted blast1.negate to its default"],
          "panel describes the recording: %s" % lines)
    new = sorted(set(os.listdir(rec_dir)) - before)
    check(len(new) == 1 and new[0].endswith(".json"), "shelf wrote one recording: %s" % new)
    if new:
        ops = ops_of(load(os.path.join(rec_dir, new[0])))
        check([(o["op"], o["node"], o["parm"]) for o in ops] == [("set_parm", "/obj/geo11/blast1", "negate")],
              "shelf recording holds the negate change")


def main():
    if not os.path.exists(SCENE):
        raise SystemExit("Build the scene first: hython build_test_scene.py")
    tmp = tempfile.mkdtemp(prefix="macro_rec_")
    try:
        hou.hipFile.load(SCENE.replace("\\", "/"), suppress_save_prompt=True, ignore_load_warnings=True)
        hou.hipFile.save(os.path.join(tmp, "test_scene" + EXT).replace("\\", "/"))
        test_determinism()
        test_no_change()
        test_swap()
        test_other_ops()
        test_install()
        test_shelf()
    finally:
        session.cancel()
        hou.hipFile.clear(suppress_save_prompt=True)
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILS:
        print("FAILED: %d check(s)" % len(FAILS))
        sys.exit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
