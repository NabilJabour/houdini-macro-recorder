"""Build and check the rule of a recording.

    from rule import generalize
    rule, log = generalize.generalize("macro_recordings/20261216_101500.json")

The rule is built by code (rule/derive.py), then checked here before it can
touch a scene:
  - the JSON matches rule/schema.json
  - every node type exists, every parameter name exists on its type, menu
    tokens in value maps exist, roles are defined before they are used
  - the rule covers the recording: created types are created, deleted types
    are replaced/deleted, flags and new wires are reproduced, and the parm_map
    reproduces every recorded value from the old node's recorded parameters
  - matched against the recorded network as it was before the edit, the rule
    finds the nodes the user actually edited
When the code cannot build a valid rule, generalize() raises NoRule with the
reason; nothing in the scene is changed.
"""

import copy
import json
import os
import re
import time

import hou

from . import derive, hparms

HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA_PATH = os.path.join(HERE, "schema.json")

_CREATING = ("replace", "insert_after", "insert_before")
FLAG_NAMES = ("display", "render", "bypass", "template")


def load_schema():
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def load_diff(path_or_dict):
    """Accept a recording file/dict (with 'diff') or a bare diff file/dict."""
    data = path_or_dict
    if isinstance(path_or_dict, str):
        with open(path_or_dict, encoding="utf-8") as fh:
            data = json.load(fh)
    return data["diff"] if "diff" in data else data



# ----------------------------------------------------------------- helpers

def menu_equivalents(src_type, dst_type):
    """[(src parm, dst parm, shared labels)] for menus of the two types that share
    at least two item labels or tokens: probably the same setting under another
    name (e.g. blast.grouptype and delete.entity share Edges/Points/Primitives)."""
    out = []
    st, dt = hparms.parm_table(src_type), hparms.parm_table(dst_type)
    for sn, se in st.items():
        if se["kind"] != "menu":
            continue
        for dn, de in dt.items():
            if de["kind"] != "menu" or dn == sn:
                continue
            shared = sorted({l.lower() for l in se["labels"]} & {l.lower() for l in de["labels"]}) or \
                sorted(set(se["tokens"]) & set(de["tokens"]))
            if len(shared) >= 2:
                out.append((sn, dn, shared))
    return out


def check_schema(data, schema, path="rule"):
    """Small JSON-schema check for the subset used by schema.json."""
    errs = []
    t = schema.get("type")
    pytypes = {"object": dict, "array": list, "string": str, "boolean": bool}
    if t == "integer":
        if not isinstance(data, int) or isinstance(data, bool):
            return ["%s: expected an integer" % path]
    elif t == "number":
        if not isinstance(data, (int, float)) or isinstance(data, bool):
            return ["%s: expected a number" % path]
    elif t in pytypes and not isinstance(data, pytypes[t]):
        return ["%s: expected %s" % (path, t)]
    if "enum" in schema and data not in schema["enum"]:
        errs.append("%s: %r not one of %s" % (path, data, schema["enum"]))
    if "minimum" in schema and isinstance(data, (int, float)) and data < schema["minimum"]:
        errs.append("%s: below %s" % (path, schema["minimum"]))
    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in data:
                errs.append("%s: missing %s" % (path, k))
        for k, v in data.items():
            if k in props:
                errs += check_schema(v, props[k], "%s.%s" % (path, k))
            elif schema.get("additionalProperties") is False:
                errs.append("%s: unexpected field %s" % (path, k))
    if t == "array":
        if len(data) < schema.get("minItems", 0):
            errs.append("%s: needs at least %d item(s)" % (path, schema["minItems"]))
        for i, item in enumerate(data):
            errs += check_schema(item, schema.get("items", {}), "%s[%d]" % (path, i))
    return errs


def normalize(rule):
    """Strip category prefixes and whitespace from type names (harmless fixes)."""
    rule = copy.deepcopy(rule)
    if isinstance(rule.get("name"), str):
        rule["name"] = re.sub(r"[^0-9a-zA-Z]+", "_", rule["name"]).strip("_").lower() or "rule"
    m = rule.get("match", {})
    m["container_type"] = hparms.short_type(m.get("container_type", "")) or "*"
    for sel in m.get("roles", []):
        sel["node_type"] = hparms.short_type(sel.get("node_type", ""))
        sel["upstream_types"] = [hparms.short_type(t) for t in sel.get("upstream_types", []) if t.strip()]
        sel["downstream_types"] = [hparms.short_type(t) for t in sel.get("downstream_types", []) if t.strip()]
    for act in rule.get("actions", []):
        act["new_type"] = hparms.short_type(act.get("new_type", ""))
    return rule


def _type_ok(t, errs, where):
    if t in ("*",):
        return False
    if hparms.find_type(t) is None:
        errs.append("%s: %r is not a SOP node type" % (where, t))
        return False
    return True


def _check_value_map(pm, src, dst, where, errs):
    vm = pm.get("value_map") or []
    sk, dk = src["kind"], dst["kind"]
    src_vals = src.get("tokens") if sk == "menu" else (["0", "1"] if sk == "toggle" else None)
    dst_vals = dst.get("tokens") if dk == "menu" else (["0", "1"] if dk == "toggle" else None)
    if not vm:
        if sk == "menu" and dk == "menu":
            missing = [t for t in src["tokens"] if t not in dst["tokens"]]
            if missing:
                errs.append("%s: menu tokens differ (%s has %s, %s has %s): a value_map listing every source "
                            "token is needed" % (where, pm["from_parm"], src["tokens"], pm["to_parm"], dst["tokens"]))
        elif (sk == "toggle" and dk == "menu") or (sk == "menu" and dk == "toggle"):
            errs.append("%s: %s is a %s and %s a %s: a value_map is needed (source values %s, destination "
                        "values %s)" % (where, pm["from_parm"], sk, pm["to_parm"], dk, src_vals, dst_vals))
        return
    wildcard = any(str(e["from"]) == "*" for e in vm)  # "*": any other value copies as it is
    froms = [str(e["from"]) for e in vm if str(e["from"]) != "*"]
    if wildcard and sk != dk:
        errs.append("%s: \"*\" (copy the other values) only works between parameters of the same kind" % where)
    if src_vals is not None:
        bad = [f for f in froms if f not in src_vals]
        if bad:
            errs.append("%s: value_map 'from' values %s are not values of %s (%s)" % (where, bad, pm["from_parm"], src_vals))
        missing = [v for v in src_vals if v not in froms]
        if missing and not wildcard:
            errs.append("%s: value_map does not list the source values %s of %s (use \"\" as 'to' when there is "
                        "no equivalent)" % (where, missing, pm["from_parm"]))
    if dst_vals is not None:
        bad = [str(e["to"]) for e in vm if str(e["to"]) not in dst_vals and str(e["to"]) not in ("", "*")]
        if bad:
            errs.append("%s: value_map 'to' values %s are not values of %s (%s)" % (where, bad, pm["to_parm"], dst_vals))
    if len(set(froms)) != len(froms):
        errs.append("%s: value_map lists a source value twice" % where)


def _recorded_key(parms, name, table):
    """Text key of a recorded parameter value (default when not recorded)."""
    entry = table.get(name, {})
    rec = parms.get(name)
    if rec is None:
        return entry.get("default", "")
    if "token" in rec:
        return rec["token"]
    v = rec.get("value")
    if entry.get("kind") == "toggle":
        return "1" if v else "0"
    if entry.get("kind") == "float":
        return repr(float(v))
    return str(v)


def validate(rule, diff=None, before=None):
    """List of errors (empty = valid). Checks names against hou and, with
    `diff`, that the rule reproduces the recording. With `before` (the
    recording's start snapshot), also that the rule matches the recorded
    network as it was before the edit."""
    errs = check_schema(rule, load_schema())
    if errs:
        return errs
    with hparms.category(hparms.rule_category(rule)):
        return _validate(rule, diff, before)


def _validate(rule, diff, before):
    errs = []
    if errs:
        return errs
    m = rule["match"]
    ct = m["container_type"]
    # managers (/obj, /stage, /mat...) are not listed in their category's nodeTypes()
    managers = ("obj", "out", "shop", "img", "ch", "vex", "mat", "stage", "tasks")
    if ct not in ("*",) + managers and not any(hparms.short_type(ct) in c.nodeTypes()
                                    for c in hou.nodeTypeCategories().values()):
        errs.append("match.container_type: %r is not a node type" % ct)

    role_type = {}
    for i, sel in enumerate(m["roles"]):
        where = "match.roles[%d] (%s)" % (i, sel["role"])
        if not sel["role"]:
            errs.append("%s: empty role name" % where)
        if sel["role"] in role_type:
            errs.append("%s: role defined twice" % where)
        if i == 0 and sel["node_type"] == "*":
            errs.append("%s: the anchor needs a real node_type" % where)
        _type_ok(sel["node_type"], errs, where + ".node_type")
        for k in ("upstream_types", "downstream_types"):
            for t in sel[k]:
                _type_ok(t, errs, "%s.%s" % (where, k))
        rel = sel["relation"]
        if i == 0 and rel["kind"] != "none":
            errs.append("%s: the anchor's relation must be kind none" % where)
        if i > 0:
            if rel["kind"] == "none":
                errs.append("%s: a non-anchor role needs a relation (input_of / output_of / in_network)" % where)
            elif rel["kind"] == "in_network":
                if sel["node_type"] == "*":
                    errs.append("%s: an in_network role needs a real node_type" % where)
            elif rel["role"] not in role_type:
                errs.append("%s: relation refers to %r, not an earlier role" % (where, rel["role"]))
        role_type[sel["role"]] = sel["node_type"]

    created = {}
    for i, act in enumerate(rule["actions"]):
        where = "actions[%d] (%s)" % (i, act["action"])
        kind = act["action"]
        refs = [act["from_role"], act["to_role"]] if kind == "rewire" else [act["role"]]
        for r in refs:
            if r not in role_type:
                errs.append("%s: role %r is not defined (known: %s)" % (where, r, sorted(role_type)))
        if kind in _CREATING:
            if not act["new_role"]:
                errs.append("%s: new_role is empty" % where)
            elif act["new_role"] in role_type:
                errs.append("%s: new_role %r already used" % (where, act["new_role"]))
            if _type_ok(act["new_type"], errs, where + ".new_type"):
                role_type[act["new_role"]] = act["new_type"]
                created[act["new_role"]] = act
        if kind == "set_parm":
            for r in hparms.placeholder_roles(act["value"]):
                if r != "@net" and r not in role_type:
                    errs.append("%s: the value names role %r, which is not defined" % (where, r))
        if kind == "set_parm" and act["role"] in role_type and role_type[act["role"]] != "*":
            try:
                table = hparms.parm_table(role_type[act["role"]])
            except KeyError:
                table = None
            if table is not None:
                if act["parm"] not in table:
                    errs.append("%s: %s has no parameter %r" % (where, role_type[act["role"]], act["parm"]))
                elif act.get("mode") == "add" and table[act["parm"]]["kind"] not in ("float", "int"):
                    errs.append("%s: mode add needs a number parameter; %s is a %s"
                                % (where, act["parm"], table[act["parm"]]["kind"]))
                elif (table[act["parm"]]["kind"] == "menu" and not act.get("language")
                      and act["value"] not in table[act["parm"]]["tokens"]
                      and act["value"] not in table[act["parm"]].get("labels", [])
                      and not str(act["value"]).isdigit()):
                    errs.append("%s: %r is not a token of %s (%s)" % (where, act["value"], act["parm"],
                                                                     table[act["parm"]]["tokens"]))
        if act.get("language") and kind != "set_parm":
            errs.append("%s: language is only for set_parm actions; leave it empty" % where)
        if act.get("mode") == "add":
            if kind != "set_parm":
                errs.append("%s: mode add is only for set_parm actions; leave it empty" % where)
            elif act.get("language"):
                errs.append("%s: mode add takes a number, not an expression; leave language empty" % where)
            else:
                try:
                    float(act["value"])
                except (TypeError, ValueError):
                    errs.append("%s: mode add needs a number to add as value, got %r" % (where, act["value"]))
        if kind == "set_flag":
            if act["parm"].strip().lower() not in FLAG_NAMES:
                errs.append("%s: parm must be a flag name, one of %s (got %r)" % (where, list(FLAG_NAMES), act["parm"]))
            if str(act["value"]).strip() not in ("0", "1"):
                errs.append("%s: value must be \"1\" (on) or \"0\" (off), got %r" % (where, act["value"]))
        if kind == "rewire" and act["to_role"] in role_type and role_type[act["to_role"]] != "*":
            mx = hparms.type_info(role_type[act["to_role"]])["max_inputs"]
            if act["to_input"] >= mx:
                errs.append("%s: %s has only %d input(s)" % (where, role_type[act["to_role"]], mx))

    seen = set()
    for i, pm in enumerate(rule["parm_map"]):
        where = "parm_map[%d] (%s.%s -> %s.%s)" % (i, pm["from_role"], pm["from_parm"], pm["to_role"], pm["to_parm"])
        ft, tt = role_type.get(pm["from_role"]), role_type.get(pm["to_role"])
        if ft is None or ft == "*":
            errs.append("%s: from_role must be a matched role with a node type" % where)
            continue
        if pm["to_role"] not in created:
            errs.append("%s: to_role must be a node created by an action (%s)" % (where, sorted(created) or "none"))
            continue
        try:
            st, dt = hparms.parm_table(ft), hparms.parm_table(tt)
        except KeyError:
            continue
        if pm["from_parm"] not in st:
            errs.append("%s: %s has no parameter %r" % (where, ft, pm["from_parm"]))
        if pm["to_parm"] == "":
            if pm.get("value_map"):
                errs.append("%s: a 'no equivalent' entry (to_parm \"\") takes no value_map" % where)
            if pm["to_role"] in created and ft != "*":
                for sp, dp, shared in menu_equivalents(ft, created[pm["to_role"]]["new_type"]):
                    if sp == pm["from_parm"]:
                        errs.append("%s: says %s has no equivalent, but %s.%s is a menu with the same items (%s); "
                                    "map it there with a value_map" % (where, sp, tt, dp, ", ".join(shared)))
            continue
        if pm["to_parm"] not in dt:
            errs.append("%s: %s has no parameter %r" % (where, tt, pm["to_parm"]))
        if pm["from_parm"] in st and pm["to_parm"] in dt:
            _check_value_map(pm, st[pm["from_parm"]], dt[pm["to_parm"]], where, errs)
        if (pm["to_role"], pm["to_parm"]) in seen:
            errs.append("%s: %s.%s is mapped twice" % (where, pm["to_role"], pm["to_parm"]))
        seen.add((pm["to_role"], pm["to_parm"]))
        if pm["from_parm"] in st and pm.get("value_map"):
            default = str(st[pm["from_parm"]].get("default", ""))
            if any(str(e["from"]) == default and str(e["to"]) == "" for e in pm["value_map"]):
                errs.append("%s: the value_map sends %s's default value %r to \"\" (no equivalent), so every target "
                            "left at the default would be skipped; map it to the closest %s value"
                            % (where, pm["from_parm"], default, pm["to_parm"]))
        const = [a for a in rule["actions"] if a["action"] == "set_parm" and a["role"] == pm["to_role"]
                 and a["parm"] == pm["to_parm"]]
        if const:
            errs.append("%s: a set_parm action also sets %s.%s to the constant %r, which overrides the value "
                        "parm_map carries over from each target; remove that set_parm action"
                        % (where, pm["to_role"], pm["to_parm"], const[0]["value"]))

    used = set()
    for act in rule["actions"]:
        used.update([act["from_role"], act["to_role"]] if act["action"] == "rewire" else [act["role"]])
    used.update(pm["from_role"] for pm in rule["parm_map"])
    for act in rule["actions"]:  # nodes named in a value ({{rel:toy}}/ty)
        if act["action"] == "set_parm":
            used.update(hparms.placeholder_roles(act["value"]))
    # a role that a used role is found from (an intermediate node) counts as used
    changed = True
    while changed:
        before_n = len(used)
        used.update(sel["relation"]["role"] for sel in m["roles"][1:] if sel["role"] in used)
        changed = len(used) != before_n
    for i, sel in enumerate(m["roles"][1:], 1):
        if sel["role"] not in used:
            errs.append("match.roles[%d] (%s): no action or parm_map uses this role; remove it (extra roles only "
                        "narrow the match)" % (i, sel["role"]))
    errs += unmapped_same_name(rule, role_type, created)

    if diff is not None:
        diff = load_diff(diff)
        errs += recording_errors(rule, diff)
        errs += lost_settings_errors(rule, diff)
        if not errs:
            errs += coverage_errors(rule, diff, role_type, created)
        if not errs and before is not None:
            errs += snapshot_errors(rule, diff, before)
    return errs


def unmapped_same_name(rule, role_type, created):
    """A parameter that exists with the same name and kind on the replaced and
    the new type is almost always the same setting: it must be mapped (its
    defaults may differ, e.g. removegrp is on for Delete and off for Blast)."""
    errs = []
    for act in rule["actions"]:
        if act["action"] != "replace" or act["new_role"] not in created or role_type.get(act["role"], "*") == "*":
            continue
        try:
            st, dt = hparms.parm_table(role_type[act["role"]]), hparms.parm_table(act["new_type"])
        except KeyError:
            continue
        mapped = {pm["to_parm"] for pm in rule["parm_map"] if pm["to_role"] == act["new_role"]}
        mapped |= {a["parm"] for a in rule["actions"] if a["action"] == "set_parm" and a["role"] == act["new_role"]}
        sources = {pm["from_parm"] for pm in rule["parm_map"] if pm["from_role"] == act["role"]}
        for name, e in st.items():
            d = dt.get(name)
            if d is None or name in mapped or name in sources or d["kind"] != e["kind"]:
                continue
            if e["kind"] == "menu" and e["tokens"] != d["tokens"]:
                continue
            errs.append("parm_map: %s.%s and %s.%s have the same name and kind (defaults %s / %s) but are not "
                        "mapped; add a parm_map entry for %s"
                        % (role_type[act["role"]], name, act["new_type"], name, json.dumps(e["default"]),
                           json.dumps(d["default"]), name))
    return errs


def _selector_vs_recording(sel, ctx, own_flags):
    """Why a selector would not select the recorded node (list of reasons)."""
    why = []
    ups = ctx.get("upstream") or []
    downs = ctx.get("downstream") or []
    up0 = next((u for u in ups if u.get("input") == 0), None)
    to_output = any("display" in (d.get("flags_on") or []) or d.get("type") == "output" for d in downs)
    chain = ctx.get("chain") or {}
    pos = sel["position"]
    if pos == "output_node" and "display" not in own_flags:
        why.append("position output_node, but it has no display flag")
    if pos == "directly_upstream_of_output" and not to_output:
        why.append("position directly_upstream_of_output, but it does not feed the output node")
    if pos == "upstream_of_output" and not (to_output or chain.get("index", 0) < chain.get("length", 0) - 1):
        why.append("position upstream_of_output, but nothing below it reaches the output")
    if pos == "chain_start" and ups:
        why.append("position chain_start, but it has an input (%s)" % ", ".join(u["type"] for u in ups))
    if pos == "has_outputs" and not downs:
        why.append("position has_outputs, but nothing is wired to its output")
    if pos == "chain_end" and downs:
        why.append("position chain_end, but it feeds %s" % ", ".join("%s (%s)" % (d["name"], d["type"]) for d in downs))
    if sel["upstream_types"] and (up0 is None or up0["type"] not in sel["upstream_types"]):
        why.append("upstream_types %s, but input 0 is %s" % (sel["upstream_types"], up0["type"] if up0 else "empty"))
    if sel["downstream_types"] and (not downs or any(d["type"] not in sel["downstream_types"] for d in downs)):
        why.append("downstream_types %s, but it feeds %s" % (sel["downstream_types"], [d["type"] for d in downs]))
    return why


def recording_errors(rule, diff):
    """The anchor must select the recorded node, and its neighbour-type filters
    must not just repeat the one recorded neighbour (one example cannot tell
    whether that type matters; the user narrows the targets in the dry run)."""
    errs = []
    anchor = rule["match"]["roles"][0]
    rec = next((op for op in diff["operations"] if op["op"] == "delete_node"
                and hparms.short_type(op["type"]) == anchor["node_type"]), None)
    if rec is None:
        return errs
    ctx = rec.get("context") or {}
    own_flags = [k for k, v in (rec.get("flags") or {}).items() if v]
    why = _selector_vs_recording(anchor, ctx, own_flags)
    if why:
        errs.append("match.roles[0] would not select the recorded node %s (%s): %s"
                    % (rec["name"], rec["type"], "; ".join(why)))
    ups = sorted({u["type"] for u in ctx.get("upstream") or [] if u.get("input") == 0})
    downs = sorted({d["type"] for d in ctx.get("downstream") or []})
    if anchor["upstream_types"] and sorted(anchor["upstream_types"]) == ups:
        errs.append("match.roles[0].upstream_types %s only repeats the type of the one recorded input; a single "
                    "recording cannot show that it matters, leave upstream_types empty" % anchor["upstream_types"])
    if anchor["downstream_types"] and sorted(anchor["downstream_types"]) == downs:
        errs.append("match.roles[0].downstream_types %s only repeats the recorded neighbour; use position for the "
                    "structure and leave downstream_types empty" % anchor["downstream_types"])
    return errs


def lost_settings_errors(rule, diff):
    """Every non-default parameter of a recorded node that the rule replaces must
    be carried over by parm_map (or declared as having no equivalent)."""
    errs = []
    ops = diff["operations"]
    role_type = {sel["role"]: sel["node_type"] for sel in rule["match"]["roles"]}
    created = {a["new_role"]: a for a in rule["actions"] if a["action"] in _CREATING and a["new_role"]}
    replaced_types = {}
    for a in rule["actions"]:
        if a["action"] == "replace" and role_type.get(a["role"], "*") != "*":
            replaced_types[role_type[a["role"]]] = a["role"]
    for op in ops:
        role = replaced_types.get(hparms.short_type(op.get("type", "")))
        if op["op"] != "delete_node" or role is None:
            continue
        carried = {pm["from_parm"] for pm in rule["parm_map"] if pm["from_role"] == role}
        # a setting the user overwrote with a typed value on the new node is not lost
        carried |= {a["parm"] for a in rule["actions"] if a["action"] == "set_parm" and a["role"] in created}
        for name, rec in sorted((op.get("parms") or {}).items()):
            if name not in carried:
                errs.append("the recorded %s %s had %s = %s (not its default) but no parm_map entry with from_parm "
                            "%s: the rule would lose that setting on every target. Map it to the %s parameter with "
                            "the same meaning (with a value_map if the tokens differ), or use to_parm \"\" if %s has "
                            "no equivalent" % (op["type"], op["name"], name, json.dumps(rec.get("token", rec.get("value"))),
                                               name, ", ".join(sorted(a["new_type"] for a in created.values())),
                                               ", ".join(sorted(a["new_type"] for a in created.values()))))

    return errs


def coverage_errors(rule, diff, role_type, created):
    """Does the rule do what the recording did?"""
    errs = []
    ops = diff["operations"]
    new_types = {a["new_type"] for a in created.values()}
    for op in ops:
        if op["op"] == "create_node" and hparms.short_type(op["type"]) not in new_types:
            errs.append("the recording creates a %s node but no action creates one" % op["type"])
    removed = {role_type.get(a["role"]) for a in rule["actions"] if a["action"] in ("replace", "delete")}
    for op in ops:
        if op["op"] == "delete_node" and hparms.short_type(op["type"]) not in removed:
            errs.append("the recording deletes a %s node but no replace/delete action removes one" % op["type"])

    created_ops = {op["node"]: op for op in ops if op["op"] == "create_node"}
    deleted_ops = {op["node"]: op for op in ops if op["op"] == "delete_node"}
    for op in ops:
        if op["op"] != "set_parm" or op["node"] not in created_ops:
            continue
        cop = created_ops[op["node"]]
        new_roles = [r for r, a in created.items() if a["new_type"] == hparms.short_type(cop["type"])]
        rec_val = op.get("token", op.get("value"))
        if isinstance(rec_val, bool) or isinstance(rec_val, (int, float)):
            rec_val = str(int(rec_val)) if float(rec_val).is_integer() else repr(float(rec_val))
        const = [a for a in rule["actions"] if a["action"] == "set_parm" and a["role"] in new_roles
                 and a["parm"] == op["parm"]]
        maps = [pm for pm in rule["parm_map"] if pm["to_role"] in new_roles and pm["to_parm"] == op["parm"]]
        if not const and not maps:
            errs.append("the recording sets %s.%s = %s but neither parm_map nor a set_parm action sets %s"
                        % (cop["type"], op["parm"], rec_val, op["parm"]))
            continue
        for pm in maps:
            replaced = [r["path"] for r in (cop.get("context") or {}).get("replaces", [])]
            dop = next((deleted_ops[p] for p in replaced if p in deleted_ops), None)
            if dop is None:
                continue
            st = hparms.parm_table(role_type[pm["from_role"]])
            key = _recorded_key(dop.get("parms", {}), pm["from_parm"], st)
            vm = {str(e["from"]): str(e["to"]) for e in pm.get("value_map") or []}
            got = vm.get(key, key) if vm else key
            if str(got) != str(rec_val):
                errs.append("parm_map gives %s.%s = %r for the recorded %s (%s = %r), but the recording set %r. "
                            "If the user typed that value by hand, remove this parm_map entry and add a set_parm "
                            "action on %s with parm %s and value %r instead"
                            % (cop["type"], op["parm"], got, dop["type"], pm["from_parm"], key, rec_val,
                               pm["to_role"], op["parm"], rec_val))
    errs += _flag_and_wire_coverage(rule, ops, role_type, created_ops, deleted_ops)
    return errs


def _flag_and_wire_coverage(rule, ops, role_type, created_ops, deleted_ops):
    """Recorded flags and connections between nodes that already existed must
    be done by set_flag / rewire actions (a replace carries its own flags and
    wires, so ops touching created or deleted nodes are skipped)."""
    errs = []
    acts = rule["actions"]
    new_nodes = set(created_ops) | set(deleted_ops)
    for op in ops:
        if op["op"] == "set_flag" and op["node"] not in new_nodes:
            flag, on = op["flag"], bool(op["value"])
            if flag in ("display", "render") and not on:
                continue  # implied: the flag moved to another node
            if flag not in FLAG_NAMES:
                continue
            ntype = hparms.short_type((op.get("context") or {}).get("node_type", ""))
            want = "1" if on else "0"
            hit = [a for a in acts if a["action"] == "set_flag" and a["parm"].strip().lower() == flag
                   and str(a["value"]).strip() == want and role_type.get(a["role"]) in (ntype, "*")]
            if not hit:
                errs.append("the recording turns the %s flag %s on the %s node %s, but no set_flag action does that "
                            "(set_flag with role = the %s role, parm \"%s\", value \"%s\")"
                            % (flag, "on" if on else "off", ntype, op["node"].rsplit("/", 1)[-1], ntype, flag, want))
        if op["op"] == "connect" and op["from"] not in new_nodes and op["to"] not in new_nodes:
            ctx = op.get("context") or {}
            ft = hparms.short_type((ctx.get("from") or {}).get("type", ""))
            tt = hparms.short_type((ctx.get("to") or {}).get("type", ""))
            hit = [a for a in acts if a["action"] == "rewire" and role_type.get(a["from_role"]) in (ft, "*")
                   and role_type.get(a["to_role"]) in (tt, "*") and int(a["to_input"]) == int(op["to_input"])
                   and int(a["from_output"]) == int(op["from_output"])]
            if not hit:
                errs.append("the recording connects %s (%s) output %d to input %d of %s (%s), but no rewire action "
                            "does that: add roles for both nodes (relation input_of / output_of the anchor) and a "
                            "rewire from_role -> to_role"
                            % (op["from"].rsplit("/", 1)[-1], ft, op["from_output"], op["to_input"],
                               op["to"].rsplit("/", 1)[-1], tt))
    return errs


# ----------------------------------------------------------------- check against the recorded network

def _snap_type_ok(node, t):
    return t in ("*", "") or hparms.short_type(node["type"]) == hparms.short_type(t)


def snapshot_errors(rule, diff, before):
    """Match the rule against the recorded network as it was before the edit
    (from the start snapshot, no hou needed) and check that it finds the nodes
    the user actually edited. Catches a wrong position or relation."""
    nodes = (before or {}).get("nodes") or {}
    if isinstance(nodes, list):
        nodes = {n["path"]: n for n in nodes}
    ops = diff["operations"]
    touched = set()
    for op in ops:
        for k in ("node", "from", "to"):
            if isinstance(op.get(k), str):
                touched.add(op[k])
        prev = (op.get("context") or {}).get("previous")
        if isinstance(prev, dict) and prev.get("path"):
            touched.add(prev["path"])
    touched &= set(nodes)
    containers = sorted({nodes[p]["parent"] for p in touched})
    if len(containers) != 1:
        return []
    cpath = containers[0]
    kids = {p: n for p, n in nodes.items() if n.get("parent") == cpath}
    consumers = {p: [] for p in kids}
    for p, n in kids.items():
        for i in n.get("inputs") or []:
            if i.get("node") in consumers:
                consumers[i["node"]].append((p, i.get("index", 0), i.get("output", 0)))
    outs = [p for p, n in kids.items() if hparms.short_type(n["type"]) == "output"]
    out = outs[0] if outs else next((p for p, n in kids.items() if (n.get("flags") or {}).get("display")), None)

    def ancestors(p, seen=None):
        seen = set() if seen is None else seen
        for i in kids.get(p, {}).get("inputs") or []:
            src = i.get("node")
            if src in kids and src not in seen:
                seen.add(src)
                ancestors(src, seen)
        return seen

    def input0(p):
        return next((i["node"] for i in kids[p].get("inputs") or [] if i.get("index", 0) == 0 and i.get("node") in kids), None)

    def check(p, sel):
        why = []
        n = kids[p]
        if not _snap_type_ok(n, sel["node_type"]):
            why.append("type is %s, not %s" % (n["type"], sel["node_type"]))
        pos = sel.get("position") or "any"
        ok = {"any": True,
              "output_node": p == out,
              "directly_upstream_of_output": out is not None and any(i.get("node") == p for i in kids[out].get("inputs") or []),
              "upstream_of_output": out is not None and p in ancestors(out),
              "chain_start": not any(i.get("node") for i in n.get("inputs") or []),
              "chain_end": not consumers[p],
              "has_outputs": bool(consumers[p])}.get(pos, True)
        if not ok:
            why.append("it is not %s (the network's output node was %s)"
                       % (pos.replace("_", " "), out.rsplit("/", 1)[-1] if out else "none"))
        if sel["upstream_types"]:
            src = input0(p)
            if src is None or not any(_snap_type_ok(kids[src], t) for t in sel["upstream_types"]):
                why.append("input 0 was %s" % (kids[src]["type"] if src else "empty"))
        if sel["downstream_types"]:
            outs_ = [c[0] for c in consumers[p]]
            if not outs_ or not all(any(_snap_type_ok(kids[o], t) for t in sel["downstream_types"]) for o in outs_):
                why.append("it fed %s" % ([kids[o]["type"] for o in outs_] or "nothing"))
        return why

    anchor = rule["match"]["roles"][0]
    cands = [p for p in kids if _snap_type_ok(kids[p], anchor["node_type"]) and p in touched]
    if not cands:
        return ["match.roles[0] is a %s, but the recording edits no %s node in %s; the anchor must be one of the "
                "nodes the user edited (%s)" % (anchor["node_type"], anchor["node_type"], cpath,
                ", ".join(sorted("%s (%s)" % (p.rsplit("/", 1)[-1], kids[p]["type"]) for p in touched if p in kids)))]
    errs = []
    for a in cands:
        why = check(a, anchor)
        if why:
            errs.append("match.roles[0] would not select the recorded %s %s: %s"
                        % (kids[a]["type"], a.rsplit("/", 1)[-1], "; ".join(why)))
            continue
        roles = {anchor["role"]: a}
        role_errs = []
        for sel in rule["match"]["roles"][1:]:
            rel = sel["relation"]
            base = roles.get(rel["role"])
            if rel["kind"] == "in_network":
                found = [f for f in kids if not check(f, sel)]
                if len(found) > 1 and sel.get("name"):
                    found = [f for f in found if kids[f]["name"] == sel["name"]] or found
                if len(found) != 1:
                    role_errs.append("role %s (%s in_network) finds %s in the recorded network"
                                     % (sel["role"], sel["node_type"],
                                        ", ".join(f.rsplit("/", 1)[-1] for f in found) or "nothing"))
                    continue
                roles[sel["role"]] = found[0]
                continue
            if base is None:
                role_errs.append("role %s: its relation role %s was not found" % (sel["role"], rel["role"]))
                continue
            idx = int(rel.get("index", 0) or 0)
            if rel["kind"] == "input_of":
                found = [i["node"] for i in kids[base].get("inputs") or [] if i.get("index", 0) == idx and i.get("node") in kids]
            elif rel["kind"] == "output_of":
                found = [c[0] for c in consumers[base] if c[1] == idx]
            else:
                found = []
            found = [f for f in found if not check(f, sel)]
            if len(found) != 1:
                role_errs.append("role %s (%s %s of %s, index %d) finds %s in the recorded network"
                                 % (sel["role"], sel["node_type"], rel["kind"], rel["role"], idx,
                                    ", ".join(f.rsplit("/", 1)[-1] for f in found) or "nothing"))
                continue
            roles[sel["role"]] = found[0]
        if not role_errs:
            off = [r for r, p in roles.items() if p not in touched and any(
                act["action"] != "set_parm" and r in (act["role"], act["from_role"], act["to_role"])
                for act in rule["actions"])]
            if off:
                role_errs.append("roles %s resolve to %s, which the user did not edit"
                                 % (off, ", ".join(roles[r].rsplit("/", 1)[-1] for r in off)))
        if not role_errs:
            return []
        errs += role_errs
    return errs


# ----------------------------------------------------------------- main entry


# ----------------------------------------------------------------- main entry

class NoRule(ValueError):
    """The recording cannot be turned into a valid rule (the reason is args[0])."""


def generalize(recording, relative=False):
    """Rule for a recording (path or dict). Returns (rule, log); log has the
    build time and the category. Raises NoRule when the code cannot build a
    valid rule, ValueError when the recording is empty.

    relative: numbers changed on existing nodes become relative changes
    (set_parm mode "add", value = new - old) instead of the same value."""
    data = recording
    if isinstance(recording, str):
        with open(recording, encoding="utf-8") as fh:
            data = json.load(fh)
    diff = load_diff(data)
    before = data.get("before") if isinstance(data, dict) else None
    if not diff.get("operations"):
        raise ValueError("the recording is empty: nothing was changed between Record and Stop")
    if not before:
        raise NoRule("the recording has no start snapshot")
    cat = derive.recorded_category(data)
    t0 = time.time()
    with hparms.category(cat):
        rule, why = derive.derive(data, relative=relative)
        if rule is None:
            raise NoRule(why)
        rule = normalize(rule)
        errs = validate(rule, diff, before)
    if errs:
        raise NoRule("; ".join(errs))
    return rule, {"seconds": round(time.time() - t0, 2), "category": cat, "rule": rule}
