"""End-to-end hython test: record -> rule -> dry run -> apply -> undo.

    hython macro_recorder/tests/test_rule.py                   # rule built from the recording
    hython macro_recorder/tests/test_rule.py --rule file.json  # rule loaded from a file

Works on a copy of tests/test_scene.<ext> in a temp folder:
  1. cooks every GEO's output (point/prim/vertex counts, bbox, sum of P) = baseline
  2. records the blast -> delete swap on geo1 (recorder session over /obj)
  3. builds the rule from the recording (or loads --rule), validates it; a
     rule missing a parameter mapping must be refused (NoRule), not applied
  4. dry run: geo20 (two Blasts in a row) is exact with two matches (each Blast
     gets the swap), geo25 (no Blast) no match, every other GEO with a Blast
     right before OUT exact
  5. applies to the exact ones in one undo group, then checks: same cooked
     result in every GEO, no Blast left there, a Delete where the Blast was,
     ambiguous/no-match GEOs untouched
  6. one hou.undos.performUndo() restores the whole scene
  7. the exported standalone script, run in a separate hython on the restored
     scene, gives the same result
The rule goes to tests/output/ and the exported script to examples/.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

import hou

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from build_test_scene import scene_ext  # noqa: E402

EXT = scene_ext()  # .hip / .hiplc / .hipnc, whatever this licence saves

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, PKG)
sys.path.insert(0, HERE)

from recorder import session, snapshot  # noqa: E402
from rule import apply, generalize, matcher  # noqa: E402
from test_recorder import swap_blast_for_delete  # noqa: E402

sys.path.insert(0, HERE)
import build_test_scene  # noqa: E402

SCENE = build_test_scene.ensure_scene()
EXAMPLES = os.path.join(PKG, "examples")
OUTPUT = os.path.join(HERE, "output")  # the rule of each run (not part of the repo)
FAILS = []


def check(cond, msg):
    print(("  ok    " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def geos():
    return sorted(hou.node("/obj").children(), key=lambda n: int(n.name()[3:]))


def cooked(geo):
    node = matcher.output_node(geo)
    g = node.geometry()
    bb = g.boundingBox()
    psum = [0.0, 0.0, 0.0]
    for p in g.points():
        v = p.position()
        psum = [psum[i] + v[i] for i in range(3)]
    return {"points": len(g.points()), "prims": len(g.prims()), "vertices": g.intrinsicValue("vertexcount"),
            "bbox": [round(x, 5) for x in (tuple(bb.minvec()) + tuple(bb.maxvec()))] if g.points() else None,
            "psum": [round(x, 4) for x in psum]}


def cooked_all():
    return {g.path(): cooked(g) for g in geos()}


def container_nodes(snap, path):
    return {k: v for k, v in snap["nodes"].items() if k == path or k.startswith(path + "/")}


def main(argv):
    rule_file = None
    if "--rule" in argv:
        rule_file = argv[argv.index("--rule") + 1]

    tmp = tempfile.mkdtemp(prefix="macro_rule_")
    hip = os.path.join(tmp, os.path.basename(SCENE)).replace("\\", "/")
    shutil.copy(SCENE, hip)
    hou.hipFile.load(hip, suppress_save_prompt=True, ignore_load_warnings=True)
    print("scene copy:", hip)

    print("1. baseline")
    base = cooked_all()
    check(len(base) == 30, "30 GEOs cooked")

    print("2. record the blast -> delete swap on geo1")
    session.start("/obj")
    swap_blast_for_delete(hou.node("/obj/geo1"))
    rec_path = session.stop()
    with open(rec_path, encoding="utf-8") as fh:
        rec = json.load(fh)
    check([o["op"] for o in rec["diff"]["operations"]] ==
          ["delete_node", "create_node", "set_parm", "set_parm", "connect", "connect"], "recording has the 6 ops")

    print("3. generalise")
    if rule_file:
        with open(rule_file, encoding="utf-8") as fh:
            rule = generalize.normalize(json.load(fh))
        errors = generalize.validate(rule, rec)
        print("  rule from", rule_file)
    else:
        try:
            rule, log = generalize.generalize(rec_path)
            errors = []
            print("  rule built in %s s" % log["seconds"])
        except generalize.NoRule as e:
            rule, errors = None, [e.args[0]]
        if rule:
            os.makedirs(OUTPUT, exist_ok=True)
            with open(os.path.join(OUTPUT, "blast_to_delete.rule.json"), "w", encoding="utf-8") as fh:
                json.dump(rule, fh, indent=1)
        # a parameter the code could not translate: the rule must be refused, never applied half right
        from rule import derive
        real = derive._parm_map
        derive._parm_map = lambda *a, **k: [pm for pm in real(*a, **k) if pm["from_parm"] != "grouptype"]
        try:
            generalize.generalize(rec_path)
            refused = None
        except generalize.NoRule as e:
            refused = e.args[0]
        finally:
            derive._parm_map = real
        check(bool(refused) and "grouptype" in refused, "a rule missing the grouptype mapping is refused: %s"
              % (refused or "it was accepted")[:160])
    check(rule is not None and not errors, "valid rule (%s)" % (errors or "no errors"))
    if rule is None or errors:
        return finish()
    print(json.dumps(rule, indent=1))

    print("4. dry run")
    res = matcher.match_scene(rule)
    print(matcher.format_dry_run(res))
    g20 = next(r for r in res["containers"] if r["container"] == "/obj/geo20")
    check(g20["status"] == "exact" and len(g20["instances"]) == 2,
          "geo20 (two Blasts) is exact with 2 matches (%s, %d)" % (g20["status"], len(g20["instances"])))
    check("/obj/geo25" in res["no_match"], "geo25 (no Blast) is no match")
    check("/obj/geo1" in res["no_match"], "geo1 (already swapped) is no match")
    must = ["/obj/geo%d" % i for i in range(2, 31) if i not in (20, 25, 28)]
    check(all(p in res["exact"] for p in must), "the 26 GEOs with a Blast right before OUT are exact (missing: %s)"
          % [p for p in must if p not in res["exact"]])
    print("  geo28 (Blast before a transform) is", next(r["status"] for r in res["containers"]
                                                       if r["container"] == "/obj/geo28"))
    before_apply = snapshot.take("/obj", with_ids=False)
    a_role = rule["match"]["roles"][0]["role"]
    blast_pos = {r["container"]: sorted(tuple(hou.node(i[a_role]).position()) for i in r["instances"])
                 for r in res["containers"] if r["status"] == "exact"}

    print("5. apply to the exact matches")
    undo_before = len(hou.undos.undoLabels())
    report = apply.apply_rule(rule, res["exact"])
    check(sorted(report["applied"]) == sorted(res["exact"]) and not report["skipped"],
          "applied to all %d exact GEOs, none skipped (%s)" % (len(res["exact"]), report["skipped"]))
    labels = hou.undos.undoLabels()
    check(len(labels) == undo_before + 1 and labels[0] == apply.UNDO_LABEL % rule["name"],
          "one undo entry added: %r" % (labels[0] if labels else None))
    after = cooked_all()
    bad = [p for p in base if after[p] != base[p]]
    check(not bad, "every GEO cooks exactly as the original Blast scene (points, prims, vertices, bbox, sum of P)")
    for p in bad:
        print("      %s: before %s, after %s" % (p, base[p], after[p]))
    no_blast, near = [], []
    for p in res["exact"]:
        geo = hou.node(p)
        no_blast.append(not [n for n in geo.children() if n.type().name() == "blast"])
        dels = [n for n in geo.children() if n.type().name() == "delete"]
        near.append(sorted(tuple(d.position()) for d in dels) == blast_pos[p])
    check(all(no_blast), "no Blast left in the changed GEOs")
    check(all(near), "each changed GEO has a Delete at each old Blast position (geo20: two)")
    snap_after = snapshot.take("/obj", with_ids=False)
    untouched = [p for p in res["ambiguous"] + res["no_match"]]
    changed = [p for p in untouched if container_nodes(before_apply, p) != container_nodes(snap_after, p)]
    check(not changed, "ambiguous and no-match GEOs untouched (%d checked, changed: %s)" % (len(untouched), changed))
    res2 = matcher.match_scene(rule)
    check(not res2["exact"] and res2["ambiguous"] == res["ambiguous"], "a second dry run finds nothing left to do")

    print("6. one undo")
    hou.undos.performUndo()
    restored = snapshot.take("/obj", with_ids=False)
    check(snapshot.dumps(restored) == snapshot.dumps(before_apply), "one performUndo restores the whole scene")
    check(cooked_all() == base, "cooked results back to the baseline")

    print("7. exported standalone script")
    script = os.path.join(EXAMPLES, "blast_to_delete_rule.py")
    written = apply.export_script(rule, script)
    print("  wrote", written)
    restored_hip = os.path.join(tmp, "restored" + EXT).replace("\\", "/")
    hou.hipFile.save(restored_hip)
    driver = os.path.join(tmp, "run_script.py")
    out_json = os.path.join(tmp, "script_result.json").replace("\\", "/")
    with open(driver, "w", encoding="utf-8") as fh:
        fh.write("import hou, json, sys\n"
                 "sys.path.insert(0, %r)\n"
                 "hou.hipFile.load(%r, suppress_save_prompt=True, ignore_load_warnings=True)\n"
                 "ns = {'__name__': '__main__'}\n"
                 "exec(compile(open(%r, encoding='utf-8').read(), %r, 'exec'), ns)\n"
                 "from test_rule import cooked_all\n"
                 "json.dump({'cooked': cooked_all(), 'applied': sorted(ns['REPORT']['applied']),\n"
                 "           'undo': hou.undos.undoLabels()[:1]}, open(%r, 'w'))\n"
                 % (HERE, restored_hip, script, script, out_json))
    exe = "hython.exe" if os.name == "nt" else "hython"
    hython = os.path.join(os.path.dirname(sys.executable), exe)
    if not os.path.exists(hython):
        hython = os.path.join(hou.text.expandString("$HFS"), "bin", exe)
    proc = subprocess.run([hython, driver], capture_output=True, text=True, timeout=600)
    print("\n".join("  | " + l for l in proc.stdout.splitlines()[-8:]))
    check(proc.returncode == 0 and os.path.exists(out_json),
          "script runs in a separate hython (rc %d) %s" % (proc.returncode, proc.stderr[-500:]))
    if os.path.exists(out_json):
        with open(out_json) as fh:
            sres = json.load(fh)
        check(sres["applied"] == sorted(res["exact"]), "script changed the same %d GEOs" % len(sres["applied"]))
        check(sres["cooked"] == base, "script result cooks like the original Blast scene")
        check(sres["undo"] == [apply.UNDO_LABEL % rule["name"]], "script made one undo entry %s" % sres["undo"])
    return finish()


def finish():
    print("\n%d failure(s)" % len(FAILS))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
