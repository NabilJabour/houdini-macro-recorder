"""Find where a rule applies: score every network of the rule's category
(SOP by default; LOP, DOP, COP, VOP, OBJ... with match.category) against the
rule's `match`.

    from rule import matcher
    result = matcher.match_scene(rule)          # walks the whole scene
    print(matcher.format_dry_run(result))

Each container gets a status:
  exact      at least one node of the anchor type passes every selector and its
             other roles resolve; every such node is an "instance" and gets the
             edit (a network with three Blasts gets it three times)
  ambiguous  two instances would change the same node, a role has several
             candidates, or a mapped value has no equivalent: reported for the
             user, never edited automatically
  no_match   no node passes all selectors (near misses are listed), or every
             instance is already done
A rule whose recorded edit was appended after the network's output node
(match.loose_anchor = "output_node") also fits a network that has no anchor of
the recorded type: the edit goes after that network's own output node, and the
result is flagged "loose".
Nothing in the scene is changed.
"""

import copy

import hou

from . import hparms  # inline:strip
from .hparms import type_matches, NoEquivalent  # inline:strip

EXACT, AMBIGUOUS, NO_MATCH = "exact", "ambiguous", "no_match"


# ----------------------------------------------------------------- containers

def child_category(node):
    try:
        cat = node.childTypeCategory()
    except (hou.OperationFailed, AttributeError):
        return None
    return cat.name() if cat is not None else None


def is_sop_network(node):
    return child_category(node) == "Sop"


def iter_containers(root="/", container_type="*", category="Sop"):
    """Every network under root (root included) whose children are of
    `category`, skipping locked HDAs and what is inside them."""
    root_node = hou.node(root)
    if root_node is None:
        raise ValueError("no node %s" % root)
    stack = [root_node]
    while stack:
        node = stack.pop()
        if node.isLockedHDA() if hasattr(node, "isLockedHDA") else False:
            continue
        if child_category(node) == category and type_matches(node, container_type):
            yield node
        stack.extend(sorted(node.children(), key=_natural_key, reverse=True))


def _natural_key(node):
    import re
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", node.name())]


def output_node(container):
    """The node the network outputs: Output SOP #0 if any, else the display node."""
    outs = [c for c in container.children() if c.type().name() == "output"]
    for o in outs:
        p = o.parm("outputidx")
        if p is None or p.eval() == 0:
            return o
    try:
        return container.displayNode()
    except AttributeError:
        return None


# ----------------------------------------------------------------- selectors

def _check_position(node, position, out):
    if position in ("any", "", None):
        return True
    if position == "output_node":
        return out is not None and node == out
    if position == "directly_upstream_of_output":
        return out is not None and any(c.outputNode() == out for c in node.outputConnections())
    if position == "upstream_of_output":
        return out is not None and node in out.inputAncestors()
    if position == "chain_start":
        return not any(node.inputs())
    if position == "chain_end":
        return not node.outputConnections()
    if position == "has_outputs":
        return bool(node.outputConnections())
    raise ValueError("unknown position %r" % position)


def check_selector(node, sel, out):
    """List of failed selector descriptions (empty = all pass) and the number of
    selectors tested."""
    failed, tested = [], 0
    tested += 1
    if not type_matches(node, sel["node_type"]):
        failed.append("type is %s, not %s" % (node.type().name(), sel["node_type"]))
    pos = sel.get("position", "any")
    if pos not in ("any", ""):
        tested += 1
        if not _check_position(node, pos, out):
            failed.append("not %s" % pos.replace("_", " "))
    ups = sel.get("upstream_types") or []
    if ups:
        tested += 1
        inputs = node.inputs()
        src = inputs[0] if inputs else None
        if src is None or not any(type_matches(src, t) for t in ups):
            failed.append("input 0 is %s, not one of %s"
                          % (src.type().name() if src else "nothing", ups))
    downs = sel.get("downstream_types") or []
    if downs:
        tested += 1
        outs = [c.outputNode() for c in node.outputConnections()]
        if not outs or not all(any(type_matches(o, t) for t in downs) for o in outs):
            failed.append("feeds %s, not only %s"
                          % ([o.type().name() for o in outs] or "nothing", downs))
    return failed, tested


def _resolve_relation(sel, roles, container=None):
    rel = sel.get("relation") or {}
    kind, ref, idx = rel.get("kind", "none"), rel.get("role", ""), int(rel.get("index", 0) or 0)
    if kind == "in_network":
        return [n for n in container.children() if type_matches(n, sel["node_type"])] if container else []
    base = roles.get(ref)
    if base is None:
        return []
    if kind == "input_of":
        inputs = base.inputs()
        return [inputs[idx]] if idx < len(inputs) and inputs[idx] is not None else []
    if kind == "output_of":
        return [c.outputNode() for c in base.outputConnections() if c.inputIndex() == idx]
    return []


def resolve_roles(container, rule, anchor):
    """Given the anchor node, find the other roles. Returns (roles, problems)."""
    match = rule["match"]
    out = output_node(container)
    roles = {match["roles"][0]["role"]: anchor}
    problems = []
    for sel in match["roles"][1:]:
        cands = [n for n in _resolve_relation(sel, roles, container) if not check_selector(n, sel, out)[0]]
        if len(cands) > 1 and sel.get("name"):
            named = [n for n in cands if n.name() == sel["name"]]
            cands = named or cands
        if not cands:
            problems.append("role %s: no %s %s %s" % (sel["role"], sel["node_type"],
                                                      sel["relation"]["kind"].replace("_", " "),
                                                      sel["relation"]["role"] or ""))
        elif len(cands) > 1:
            problems.append("role %s: several nodes fit (%s)" % (sel["role"], ", ".join(n.name() for n in cands)))
        else:
            roles[sel["role"]] = cands[0]
    return roles, problems


def role_types(rule):
    """{role: node type} for matched and created roles."""
    types = {sel["role"]: sel["node_type"] for sel in rule["match"]["roles"]}
    for act in rule["actions"]:
        if act["action"] in ("replace", "insert_after", "insert_before") and act.get("new_role"):
            types[act["new_role"]] = act["new_type"]
    return types


def value_problems(rule, roles):
    """Mapped parameter values that cannot be carried over (no equivalent)."""
    problems = []
    types = role_types(rule)
    for act in rule["actions"]:  # settings of a replaced node that the rule does not carry over
        node = roles.get(act["role"]) if act["action"] == "replace" else None
        if node is None:
            continue
        carried = {pm["from_parm"] for pm in rule.get("parm_map", [])
                   if pm["from_role"] == act["role"] and pm["to_parm"]}
        for p in node.parms():
            if p.name() in carried or p.parmTemplate().type().name() in hparms._SKIP_TEMPLATES:
                continue
            if not p.isAtDefault():
                problems.append("%s: %s = %s is not carried over by the rule" % (node.name(), p.name(), hparms.describe(p)))
    for pm in rule.get("parm_map", []):
        src_node = roles.get(pm["from_role"])
        if src_node is None:
            continue
        src = src_node.parm(pm["from_parm"])
        if src is None:
            problems.append("%s has no parameter %s" % (src_node.name(), pm["from_parm"]))
            continue
        if not pm["to_parm"]:
            continue
        kind, tokens = hparms.template_info(types.get(pm["to_role"], ""), pm["to_parm"])
        reason = hparms.check_copy(src, kind, tokens, pm.get("value_map"))
        if reason:
            problems.append("%s: %s" % (src_node.name(), reason))
    return problems


def written_roles(rule):
    """Matched roles the actions change (deleted, replaced, set, flagged, rewired
    into, or with a node inserted next to them)."""
    matched = {s["role"] for s in rule["match"]["roles"]}
    out = set()
    for a in rule["actions"]:
        r = a["to_role"] if a["action"] == "rewire" else a["role"]
        if r in matched:
            out.add(r)
    return out


def add_roles(rule):
    """Roles that get a relative (mode add) change."""
    return {a["role"] for a in rule["actions"] if a["action"] == "set_parm" and a.get("mode") == "add"}


def _same_text(parm, text, language=None):
    if language:
        try:
            return parm.expression().strip() == str(text).strip()
        except hou.OperationFailed:
            return False
    have = hparms.value_key(parm)
    if have == text:
        return True
    try:
        return abs(float(have) - float(text)) < 1e-6
    except (TypeError, ValueError):
        return False


def already_applied(rule, roles):
    """Reason string when the network already has what the rule's first insert
    would add (same node type, same typed values), else None. Keeps a second
    Run, or the recorded network itself, from getting the node twice."""
    for act in rule["actions"]:
        if act["action"] not in ("insert_after", "insert_before"):
            continue
        ref = roles.get(act["role"])
        if ref is None:
            return None
        if act["action"] == "insert_before":
            ins = ref.inputs()
            near = [ins[0]] if ins and ins[0] is not None else []
        else:
            near = [c.outputNode() for c in ref.outputConnections()]
        if not near or not all(type_matches(n, act["new_type"]) for n in near):
            return None
        consts = [a for a in rule["actions"] if a["action"] == "set_parm" and a["role"] == act["new_role"]]
        for n in near:
            for a in consts:
                p = n.parm(a["parm"])
                try:
                    want = hparms.fill_paths(a["value"], n, roles, n.parent())
                except KeyError:
                    return None
                if p is None or not _same_text(p, want, a.get("language")):
                    return None
        return "already has the %s %s %s" % (act["new_type"], "before" if act["action"] == "insert_before" else
                                              "after", ref.name())
    return None



# ----------------------------------------------------------------- loose anchor

def loose_rule(rule):
    """The rule with its anchor found by place (match.loose_anchor) instead of by
    type, or None when the rule has no loose form."""
    pos = rule["match"].get("loose_anchor") or ""
    if not pos:
        return None
    r = copy.deepcopy(rule)
    sel = r["match"]["roles"][0]
    sel["node_type"], sel["position"] = "*", pos
    sel["upstream_types"], sel["downstream_types"] = [], []
    return r


def place_rule(rule):
    """The rule with its anchor found by place (where it sat relative to the
    output node in the recording) and the output role as whatever ends the
    network: for networks the user picked that do not fit by node type. None
    when the recording gives no such place."""
    place = rule["match"].get("place") or {}
    if not place.get("anchor"):
        return None
    r = copy.deepcopy(rule)
    for sel in r["match"]["roles"]:
        if sel is r["match"]["roles"][0]:
            sel["node_type"], sel["position"] = "*", place["anchor"]
        elif sel["role"] == place.get("output_role"):
            sel["node_type"], sel["position"] = "*", "output_node"
        else:
            continue
        sel["upstream_types"], sel["downstream_types"] = [], []
    return r


def _insert_chains(rule):
    """[(action, ref role, [new types])]: each insert_before / insert_after on a
    matched role and the nodes chained after the new node."""
    out = []
    for act in rule["actions"]:
        if act["action"] not in ("insert_before", "insert_after") or act["role"].startswith("new_"):
            continue
        types, cur = [act["new_type"]], act["new_role"]
        for nxt in rule["actions"]:
            if nxt["action"] == "insert_after" and nxt["role"] == cur:
                types.append(nxt["new_type"])
                cur = nxt["new_role"]
        out.append((act["action"], act["role"], types))
    return out


def chain_in_place(rule, roles):
    """True when the nodes the rule inserts are already there, next to the same
    node (a second Run on a network matched by place)."""
    chains = _insert_chains(rule)
    if not chains:
        return False
    for kind, role, types in chains:
        node = roles.get(role)
        if node is None:
            return False
        if kind == "insert_before":  # ... -> types[0] -> ... -> types[-1] -> node
            cur = node
            for t in reversed(types):
                ins = cur.inputs()
                cur = ins[0] if ins else None
                if cur is None or not type_matches(cur, t):
                    return False
        else:  # node -> types[0] -> ... -> types[-1]
            cur = node
            for t in types:
                outs = [c.outputNode() for c in cur.outputConnections()]
                cur = outs[0] if len(outs) == 1 else None
                if cur is None or not type_matches(cur, t):
                    return False
    return True


def appended_types(rule):
    """Types of the nodes the rule chains after its anchor, first to last."""
    cur, out = rule["match"]["roles"][0]["role"], []
    for act in rule["actions"]:
        if act["action"] == "insert_after" and act["role"] == cur:
            out.append(act["new_type"])
            cur = act["new_role"]
    return out


def ends_with(container, types):
    """True when the network's output node and the nodes above it (input 0) are of
    `types`, last type at the output: a loose rule already ran there."""
    node = output_node(container)
    for t in reversed(types):
        if node is None or not type_matches(node, t):
            return False
        ins = node.inputs()
        node = ins[0] if ins else None
    return bool(types)


# ----------------------------------------------------------------- matching

def match_container(container, rule, skip_nodes=None, mark=None, loose=True, forced=False, node=None):
    """Score one container. Returns a result dict (see module doc).

    skip_nodes: node paths the user edited by hand in the recording: an instance
                that would change one of them is left alone.
    mark:       userData key of a relative rule: an instance whose relative
                targets carry it already got the change (a second Run).
    loose:      when no node of the anchor type fits and the rule has a loose
                anchor, match by place (res["loose"] = True; apply with
                loose_rule(rule)).
    forced:     the user picked this network: when nothing fits by type, put the
                edit at the same place as in the recording (res["place"] = True;
                apply with place_rule(rule)).
    node:       path of a node in the network: only the matches that change it."""
    if node:
        return _match_container(container, rule, skip_nodes, mark, node)
    res = _match_loose(container, rule, skip_nodes, mark, loose)
    if not forced or res["status"] != NO_MATCH or res["notes"] or any(c["score"] >= 1.0 for c in res["candidates"]):
        return res
    pr = place_rule(rule)
    if pr is None:
        return res
    pres = _match_container(container, pr, skip_nodes, mark)
    if pres["status"] == NO_MATCH:
        return res
    a_role = rule["match"]["roles"][0]["role"]
    keep = []
    for inst in pres["instances"]:
        roles = {k: hou.node(v) for k, v in inst.items()}
        if chain_in_place(pr, roles):
            pres["notes"].append("%s: already has it" % roles[a_role].name())
        else:
            keep.append(inst)
    if not keep:
        res["notes"] += pres["notes"]
        res["reasons"] = list(res["notes"])
        return res
    pres["instances"] = keep
    pres["roles"] = keep[0]
    pres["place"] = True
    return pres


def _match_loose(container, rule, skip_nodes, mark, loose):
    res = _match_container(container, rule, skip_nodes, mark)
    if not loose or res["status"] != NO_MATCH or res["notes"] or any(c["score"] >= 1.0 for c in res["candidates"]):
        return res
    lr = loose_rule(rule)
    if lr is None:
        return res
    types = appended_types(rule)
    if ends_with(container, types):
        res["notes"].append("already ends with %s" % " > ".join(types))
        res["reasons"] = list(res["notes"])
        return res
    lres = _match_container(container, lr, skip_nodes, mark)
    if lres["status"] == NO_MATCH:
        return res
    lres["loose"] = True
    return lres


def _match_container(container, rule, skip_nodes=None, mark=None, only_node=None):
    anchor_sel = rule["match"]["roles"][0]
    out = output_node(container)
    cands = []
    for node in container.children():
        if not type_matches(node, anchor_sel["node_type"]):
            continue
        failed, tested = check_selector(node, anchor_sel, out)
        roles, problems = ({}, [])
        if not failed:
            roles, problems = resolve_roles(container, rule, node)
        score = (tested - len(failed)) / float(tested)
        if problems:
            score = min(score, 0.99)
        cands.append({"node": node.path(), "score": round(score, 3),
                      "failed": failed + problems,
                      "roles": {k: v.path() for k, v in roles.items()}})
    cands.sort(key=lambda c: (-c["score"], c["node"]))
    if only_node:
        a_role, edits = anchor_sel["role"], written_roles(rule)
        cands = [c for c in cands if c["node"] == only_node or
                 any(p == only_node and (r in edits or r == a_role) for r, p in c["roles"].items())]
    full = [c for c in cands if c["score"] >= 1.0]
    res = {"container": container.path(), "container_type": container.type().name(),
           "output_node": out.path() if out is not None else None,
           "candidates": cands, "roles": {}, "instances": [], "reasons": [], "notes": [], "plan": []}
    if not full:
        res["status"] = NO_MATCH
        res["reasons"] = ["no %s passes the selectors" % anchor_sel["node_type"]] if cands else \
                         ["no %s in this network" % anchor_sel["node_type"]]
        return res
    written, adds, skip_nodes = written_roles(rule), add_roles(rule), set(skip_nodes or ())
    instances, problems = [], []
    for c in full:
        roles = {k: hou.node(v) for k, v in c["roles"].items()}
        name = hou.node(c["node"]).name()
        done = already_applied(rule, roles)
        if done:
            res["notes"].append("%s: %s" % (name, done))
            continue
        if any(roles[r].path() in skip_nodes for r in written if r in roles):
            res["notes"].append("%s: you edited it by hand in the recording, left as it is" % name)
            continue
        if mark and any(roles[r].userData(mark) for r in adds if r in roles):
            res["notes"].append("%s: already got this relative change from an earlier Run" % name)
            continue
        vp = value_problems(rule, roles)
        if vp:
            problems += ["%s: %s" % (name, p) for p in vp]
        instances.append(c)
    if not instances:
        res["status"] = NO_MATCH
        res["reasons"] = list(res["notes"])
        return res
    # two instances must not change the same node
    seen = {}
    for c in instances:
        for r in written:
            p = c["roles"].get(r)
            if p is None:
                continue
            if p in seen and seen[p] != c["node"]:
                problems.append("%s and %s would both change %s" % (hou.node(seen[p]).name(),
                                                                    hou.node(c["node"]).name(), hou.node(p).name()))
            seen.setdefault(p, c["node"])
    res["roles"] = instances[0]["roles"]
    res["instances"] = [c["roles"] for c in instances]
    if problems:
        res["status"] = AMBIGUOUS
        res["reasons"] = problems
    else:
        res["status"] = EXACT
    for c in instances:
        lines = plan_lines(rule, {k: hou.node(v) for k, v in c["roles"].items()})
        if len(instances) > 1:
            lines = ["[%s] %s" % (hou.node(c["node"]).name(), l) for l in lines]
        res["plan"] += lines
    return res


def container_of(node, category):
    """The network a picked node stands for: the node itself when its children are
    of `category` (a GEO for SOPs), else the network it sits in."""
    while node is not None:
        locked = node.isLockedHDA() if hasattr(node, "isLockedHDA") else False
        if child_category(node) == category and not locked:
            return node
        node = node.parent()
    return None


def match_scene(rule, root="/", skip_nodes=None, mark=None, only=None):
    """Match every network of the rule's category under root, or only the networks
    in `only` (paths of networks or of nodes in them, picked by the user). Returns
    {"rule", "containers": [...], "exact": [paths], "ambiguous": [paths],
    "no_match": [paths], "loose": [paths], "not_networks": [paths]}."""
    ctype = rule["match"].get("container_type") or "*"
    cat = hparms.rule_category(rule)
    bad = []
    with hparms.category(cat):
        if only is None:
            conts = list(iter_containers(root, ctype, cat))
        else:
            conts, seen = [], set()
            for p in only:
                c = container_of(hou.node(p), cat)
                if c is None:
                    bad.append(p)
                elif c.path() not in seen:
                    seen.add(c.path())
                    conts.append(c)
        results = [match_container(c, rule, skip_nodes, mark, forced=only is not None) for c in conts]
        pickable = []
        if only is None:  # networks Auto leaves alone that a pick would change (edit put at the same place)
            for c, r in zip(conts, results):
                if r["status"] == NO_MATCH and not r["notes"] and \
                        match_container(c, rule, skip_nodes, mark, forced=True).get("place"):
                    r["pickable"] = True
                    pickable.append(r["container"])
    out = {"rule": rule["name"], "category": cat, "containers": results, "not_networks": bad,
           "loose": [r["container"] for r in results if r.get("loose") and r["status"] != NO_MATCH],
           "place": [r["container"] for r in results if r.get("place") and r["status"] != NO_MATCH],
           "pickable": pickable}
    for status in (EXACT, AMBIGUOUS, NO_MATCH):
        out[status] = [r["container"] for r in results if r["status"] == status]
    return out


# ----------------------------------------------------------------- dry run

def _wiring(node):
    ins = ["%s[%d]" % (c.inputNode().name(), c.outputIndex()) for c in node.inputConnections()]
    outs = ["%s.in%d" % (c.outputNode().name(), c.inputIndex()) for c in node.outputConnections()]
    return "inputs %s, outputs %s" % (", ".join(ins) or "-", ", ".join(outs) or "-")


def plan_lines(rule, roles):
    """What apply would do in this container, as text."""
    lines = []
    known = {k: v.name() for k, v in roles.items()}
    for act in rule["actions"]:
        kind = act["action"]
        if kind in ("replace", "insert_after", "insert_before"):
            ref = roles.get(act["role"])
            ref_name = known.get(act["role"], act["role"])
            known[act["new_role"]] = "<new %s>" % act["new_type"]
            parms = []
            for pm in rule.get("parm_map", []):
                if pm["to_role"] != act["new_role"] or pm["from_role"] not in roles or not pm["to_parm"]:
                    continue
                src = roles[pm["from_role"]].parm(pm["from_parm"])
                if src is None:
                    continue
                try:
                    text = hparms.mapped_text(src, pm.get("value_map"))
                except NoEquivalent:
                    text = "<no equivalent>"
                parms.append("%s=%s" % (pm["to_parm"], text if text is not None else hparms.describe(src)))
            verb = {"replace": "replace %s (%s) with a new %s",
                    "insert_after": "insert a new %s after %s",
                    "insert_before": "insert a new %s before %s"}[kind]
            if kind == "replace":
                head = verb % (ref_name, ref.type().name() if ref else "?", act["new_type"])
            else:
                head = verb % (act["new_type"], ref_name)
            if ref is not None and kind == "replace":
                head += " [%s]" % _wiring(ref)
            lines.append(head + (": " + ", ".join(parms) if parms else ""))
        elif kind == "delete":
            lines.append("delete %s, wiring its input 0 to its outputs" % known.get(act["role"], act["role"]))
        elif kind == "set_parm":
            if (act.get("mode") or "") == "add":
                d = float(act["value"])
                lines.append("add %s%s to %s.%s" % ("-" if d < 0 else "", hparms.number_text(abs(d)),
                                                    known.get(act["role"], act["role"]), act["parm"]))
            elif act.get("language"):
                lines.append("set %s.%s = `%s` (%s expression)" % (known.get(act["role"], act["role"]), act["parm"],
                                                                  act["value"], act["language"]))
            else:
                value, node = act["value"], roles.get(act["role"])
                if node is not None:
                    try:
                        value = hparms.fill_paths(value, node, roles, node.parent())
                    except KeyError:
                        pass
                lines.append("set %s.%s = %r" % (known.get(act["role"], act["role"]), act["parm"], value))
        elif kind == "set_flag":
            on = str(act["value"]).strip().lower() in ("1", "true", "on")
            lines.append("%s %s flag %s" % ("set" if on else "clear", known.get(act["role"], act["role"]),
                                            act["parm"]))
        elif kind == "rewire":
            lines.append("connect %s[%d] -> %s.in%d" % (known.get(act["from_role"], act["from_role"]),
                                                       act["from_output"],
                                                       known.get(act["to_role"], act["to_role"]),
                                                       act["to_input"]))
    return lines


def format_dry_run(result, show_no_match=True):
    """Readable per-container report of what would change."""
    lines = ["Rule %s: %d exact, %d ambiguous, %d no match"
             % (result["rule"], len(result[EXACT]), len(result[AMBIGUOUS]), len(result[NO_MATCH]))]
    for status, title in ((EXACT, "Would change"), (AMBIGUOUS, "Ambiguous (not changed unless you pick a node)"),
                          (NO_MATCH, "No match")):
        rows = [r for r in result["containers"] if r["status"] == status]
        if not rows or (status == NO_MATCH and not show_no_match):
            continue
        lines.append("")
        lines.append("%s:" % title)
        for r in rows:
            lines.append("  %s" % r["container"])
            for p in r["plan"] if status == EXACT else []:
                lines.append("      - " + p)
            for reason in r["reasons"]:
                lines.append("      ! " + reason)
            if status != EXACT:
                for c in r["candidates"]:
                    lines.append("      ? %s score %.2f%s" % (c["node"], c["score"],
                                                            (": " + "; ".join(c["failed"])) if c["failed"] else ""))
    return "\n".join(lines)
