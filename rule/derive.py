"""Build a rule straight from a recording (milliseconds).

    from rule import derive
    rule, why = derive.derive(recording_dict)    # rule is None when the code cannot do it

Uses the diff and the start snapshot ("before") of the recording:
  - needed nodes: the existing nodes an action has to touch (replaced, deleted,
    parameters or flags changed, ends of a new connection, the node a new node
    is inserted after/before)
  - anchor: the needed node closest to all the others in the network graph
    (ties: deleted/replaced first, then edited, then the rarest type)
  - other roles: found from the anchor by walking inputs/outputs
    (input_of / output_of), intermediate nodes become roles too
  - actions: replace / insert_after / insert_before / delete / set_parm /
    set_flag / rewire, in the recording's order
  - parm_map for a replace: same-name parameters, menus that share labels
    (value map by label, unmatched default -> default), and toggle <-> two-token
    menu pairs whose mapping the recording shows (negate 1 -> keep)

The result still goes through generalize.validate(); when it fails (typically
a parameter the code cannot translate), the Run stops with the reason.
"""

import posixpath
import re
from collections import deque

from . import hparms

# a node path inside a parameter value: /obj/geo1/OUT, ../blast1/group, ./x
_PATH_IN_TEXT = re.compile(r"(?:\.{1,2}/|/)[A-Za-z0-9_.\-/]*")


def _path_refs(text, node_path, container):
    """(match, full path, is relative) for each node path in `text` that points
    into `container` (or at the container itself)."""
    out = []
    for m in _PATH_IN_TEXT.finditer(text or ""):
        c = m.group(0).rstrip("/")
        if not c or c in (".", ".."):
            continue
        rel = not c.startswith("/")
        full = posixpath.normpath(posixpath.join(node_path, c) if rel else c)
        if full == container or full.startswith(container + "/"):
            out.append((m, full, rel))
    return out


def _with_placeholders(text, node_path, container, role_of, known):
    """`text` with each node path of the recorded network replaced by a
    {{node:ROLE}} / {{rel:ROLE}} placeholder (rule/hparms.fill_paths), so every
    target gets its own node. Paths to nodes without a role stay as they are."""
    parts, last = [], 0
    for m, full, rel in _path_refs(text, node_path, container):
        rest = full[len(container):]
        if not rest:
            role, tail = "@net", ""
        else:
            child = container + "/" + rest.split("/")[1]
            if child not in known or child not in role_of:
                continue
            role, tail = role_of[child], full[len(child):]
        parts += [text[last:m.start()], "{{%s:%s}}%s" % ("rel" if rel else "node", role, tail)]
        last = m.start() + len(m.group(0).rstrip("/"))
    return "".join(parts) + text[last:] if parts else text

FLAGS = ("display", "render", "bypass", "template")


def _nodes(snap):
    nodes = (snap or {}).get("nodes") or {}
    return {n["path"]: n for n in nodes} if isinstance(nodes, list) else nodes


def _name(path):
    return path.rsplit("/", 1)[-1]


def _value_text(op_or_entry, kind=None):
    """Text value of a recorded parameter entry (token, 0/1, number, string).
    An expression gives a marker that equals no plain value."""
    if "expression" in op_or_entry:
        return "\x00expr:" + str(op_or_entry["expression"])
    if "token" in op_or_entry:
        return str(op_or_entry["token"])
    v = op_or_entry.get("value")
    if isinstance(v, bool) or kind == "toggle":
        return "1" if v else "0"
    if isinstance(v, float):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return None
    return "" if v is None else str(v)


class _Graph:
    def __init__(self, nodes, container):
        self.kids = {p: n for p, n in nodes.items() if n.get("parent") == container}
        self.consumers = {p: [] for p in self.kids}
        for p, n in self.kids.items():
            for i in n.get("inputs") or []:
                if i.get("node") in self.consumers:
                    self.consumers[i["node"]].append((p, int(i.get("index", 0)), int(i.get("output", 0))))

    def inputs(self, p):
        return [(i["node"], int(i.get("index", 0))) for i in self.kids[p].get("inputs") or []
                if i.get("node") in self.kids]

    def steps(self, p):
        """(neighbour, kind, index): kind relative to p (input_of p / output_of p)."""
        out = [(s, "input_of", idx) for s, idx in self.inputs(p)]
        out += [(c, "output_of", idx) for c, idx, _ in self.consumers[p]]
        return out

    def paths_from(self, start):
        prev = {start: None}
        q = deque([start])
        while q:
            cur = q.popleft()
            for nb, kind, idx in self.steps(cur):
                if nb not in prev:
                    prev[nb] = (cur, kind, idx)
                    q.append(nb)
        return prev

    def type_count(self, t):
        return sum(1 for n in self.kids.values() if hparms.short_type(n["type"]) == t)

    def relation_matches(self, base, kind, idx):
        if kind == "input_of":
            return [s for s, i in self.inputs(base) if i == idx]
        return [c for c, i, _ in self.consumers[base] if i == idx]


def _old_number(before_node, parm):
    """The number a parameter had before the edit, or None (expression,
    keyframes, not a number)."""
    entry = (before_node.get("parms") or {}).get(parm)
    if entry is None:
        try:
            e = hparms.parm_table(before_node["type"]).get(parm)
        except KeyError:
            return None
        if e is None or e["kind"] not in ("float", "int"):
            return None
        try:
            return float(e["default"])
        except (TypeError, ValueError):
            return None
    v = entry.get("value")
    if "expression" in entry or "keyframes" in entry or isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def recorded_category(recording):
    """Node category of the edited nodes ("Sop", "Lop", ...), from the snapshots."""
    ops = (recording.get("diff") or {}).get("operations") or []
    snaps = [_nodes(recording.get("before")), _nodes(recording.get("after"))]
    for o in ops:
        for k in ("node", "from", "to"):
            p = o.get(k)
            for nodes in snaps:
                if isinstance(p, str) and p in nodes and nodes[p].get("category"):
                    return nodes[p]["category"]
    return "Sop"


def derive(recording, relative=False):
    """Returns (rule, None) or (None, reason).

    relative: a number changed on a node that already existed becomes a
    set_parm with mode "add" (value = new - old), so each target gets the same
    change on top of its own value instead of the same value."""
    cat = recorded_category(recording)
    with hparms.category(cat):
        rule, why = _derive(recording, relative)
    if rule is not None:
        rule["match"]["category"] = cat
    return rule, why


def _derive(recording, relative):
    diff = recording.get("diff") or {}
    ops = diff.get("operations") or []
    before, after = _nodes(recording.get("before")), _nodes(recording.get("after"))
    if not ops:
        return None, "empty recording"
    if not before:
        return None, "the recording has no start snapshot"

    created = {o["node"]: o for o in ops if o["op"] == "create_node"}
    deleted = {o["node"]: o for o in ops if o["op"] == "delete_node"}
    replaced_by = {}  # deleted path -> created path
    for c, o in created.items():
        for r in (o.get("context") or {}).get("replaces", []):
            if r.get("path") in deleted and r["path"] not in replaced_by:
                replaced_by[r["path"]] = c
                break

    parents = {(o.get("context") or {}).get("parent") or o.get("parent")
               or (o.get("node") or o.get("to") or "").rsplit("/", 1)[0] for o in ops if o["op"] != "rename"}
    parents.discard("")
    if len(parents) != 1:
        return None, "the recording edits %d networks; record one network at a time" % len(parents)
    container = parents.pop()
    g = _Graph(before, container)
    if not g.kids:
        return None, "the recorded network is not in the start snapshot"

    for o in ops:
        if o["op"] == "disconnect" and o.get("from") not in deleted and o.get("to") not in deleted \
                and o.get("from") not in created and o.get("to") not in created:
            # an input left empty: a rewire cannot express it
            nxt = [c for c in ops if c["op"] == "connect" and c.get("to") == o.get("to")
                   and c.get("to_input") == o.get("to_input")]
            if not nxt:
                return None, "a connection was removed without a replacement (not supported yet)"
        if o["op"] == "set_parm" and "keyframes" in o:
            return None, "keyframes were set (not supported yet)"

    # ---- plan the creates: replace, insert_after, insert_before
    create_plan = {}  # created path -> (action, ref path)
    insert_src = {}   # created path -> existing node it was inserted after (anchor candidate)

    def after_input0(p):
        return next((i["node"] for i in (after.get(p) or {}).get("inputs") or [] if int(i.get("index", 0)) == 0), None)

    def after_consumers(p):
        return [(q, int(i.get("index", 0))) for q, n in after.items() for i in n.get("inputs") or []
                if i.get("node") == p]

    # creates in chain order (a new node fed by another new node comes after it)
    order, seen = [], set()

    def visit(c):
        if c in seen:
            return
        seen.add(c)
        s = after_input0(c)
        if s in created:
            visit(s)
        order.append(c)

    for c in created:
        visit(c)
    created = {c: created[c] for c in order}

    for c, o in created.items():
        r = next((d for d, cc in replaced_by.items() if cc == c), None)
        if r:
            create_plan[c] = ("replace", r)
            continue
        src = after_input0(c)
        if src and src in created:
            create_plan[c] = ("insert_after", src)
            continue
        if src and src in g.kids and src not in deleted:
            # follow the new nodes down to the existing node they now feed: if src fed it directly
            # before, the edit only cut that one link -> insert_before that node, not after src
            cur, dst = c, None
            for _ in range(len(created) + 1):
                cons = after_consumers(cur)
                if len(cons) != 1:
                    break
                nxt, idx = cons[0]
                if nxt in created:
                    cur = nxt
                    continue
                if nxt in g.kids and idx == 0 and any(s == src and i == 0 for s, i in g.inputs(nxt)):
                    dst = nxt
                break
            if dst is not None:
                create_plan[c] = ("insert_before", dst)
                insert_src[c] = src
            else:
                create_plan[c] = ("insert_after", src)
            continue
        outs = [p for p, n in after.items() if any(i.get("node") == c for i in n.get("inputs") or [])]
        if len(outs) == 1 and (outs[0] in g.kids or outs[0] in created):
            create_plan[c] = ("insert_before", outs[0])
            continue
        return None, "cannot tell where the new %s %s goes" % (o["type"], _name(c))

    # connections a replace/insert/delete already makes are not rewires
    implied = set()
    for d in deleted:
        if d in replaced_by:
            continue
        src = next((s for s, i in g.inputs(d) if i == 0), None)
        for cons, idx, _ in g.consumers[d]:
            implied.add((src, cons, idx))
    rewires = []
    for o in ops:
        if o["op"] != "connect":
            continue
        f, t = o["from"], o["to"]
        if f in created or t in created:
            plan_f, plan_t = create_plan.get(f), create_plan.get(t)
            if (plan_t and plan_t[0] == "insert_after" and int(o["to_input"]) == 0) or \
               (plan_f and plan_f[0] in ("insert_after", "insert_before", "replace")) or \
               (plan_t and plan_t[0] in ("insert_before", "replace")):
                continue
            rewires.append(o)
            continue
        if (f, t, int(o["to_input"])) in implied:
            continue
        rewires.append(o)

    # ---- nodes the rule must find (existing before the edit)
    needed = []

    def need(p):
        if p in g.kids and p not in needed:
            needed.append(p)

    for d in deleted:
        need(d)
    for c, (kind, ref) in create_plan.items():
        if kind != "replace":
            need(ref)
    for src in insert_src.values():
        need(src)  # the rule then requires the src -> dst link the new nodes were put into
    for o in ops:
        if o["op"] in ("set_parm", "set_flag") and o["node"] not in created:
            if o["op"] == "set_flag" and o["flag"] in ("display", "render") and not o["value"]:
                continue
            need(o["node"])
    for o in rewires:
        need(o["from"])
        need(o["to"])
    # nodes of this network named in a parameter value (ch("../toy/ty"), an Object Merge path...)
    for o in ops:
        if o["op"] == "set_parm" and o["node"] not in deleted:
            text = o.get("expression") if "expression" in o else o.get("value")
            if isinstance(text, str):
                for _, full, _ in _path_refs(text, o["node"], container):
                    rest = full[len(container):]
                    if rest:
                        need(container + "/" + rest.split("/")[1])
    if not needed:
        return None, "no existing node to anchor the rule on"

    def priority(p):
        if p in deleted:
            return 0
        if any(o["op"] in ("set_parm", "set_flag") and o.get("node") == p for o in ops):
            return 1
        if p in insert_src.values():
            return 2  # anchor on the node something was inserted after; the other end becomes a role
        return 3

    best = None
    for a in needed:
        prev = g.paths_from(a)
        dists = []
        for p in needed:
            d, cur = 0, p
            while cur in prev and prev[cur] is not None:
                cur = prev[cur][0]
                d += 1
            dists.append(d if p in prev else None)
        reach = [d for d in dists if d is not None]
        key = (len(dists) - len(reach), max(reach), sum(reach), priority(a),
               g.type_count(hparms.short_type(g.kids[a]["type"])), a)
        if best is None or key < best[0]:
            best = (key, a, prev)
    _, anchor, prev = best

    # ---- roles
    role_of, roles, used_names = {}, [], set()

    def role_name(p):
        base = hparms.short_type(g.kids[p]["type"]) if p in g.kids else "node"
        name, n = base, 2
        while name in used_names:
            name, n = "%s%d" % (base, n), n + 1
        used_names.add(name)
        return name

    def add_role(p, kind, base_path, idx):
        name = role_name(p)
        t = hparms.short_type(g.kids[p]["type"])
        same = g.relation_matches(base_path, kind, idx)
        # typed when "*" could pick the wrong node: several fit, its parameters are set, or new nodes go in
        # front of it (after a first Run the inserted node sits in that slot: "*" would insert again)
        typed = t if (len(same) > 1 or any(o["op"] == "set_parm" and o.get("node") == p for o in ops)
                      or any(k == "insert_before" and r == p for k, r in create_plan.values())) else "*"
        roles.append({"role": name, "node_type": typed, "position": "has_outputs" if g.consumers[p] else "any",
                      "relation": {"kind": kind, "role": role_of[base_path], "index": idx},
                      "upstream_types": [], "downstream_types": []})
        role_of[p] = name

    a_name = role_name(anchor)
    role_of[anchor] = a_name
    # a node that fed something in the recording: skip dead ends (leftover, disconnected copies)
    a_pos = "has_outputs" if g.consumers[anchor] else "any"
    roles.append({"role": a_name, "node_type": hparms.short_type(g.kids[anchor]["type"]), "position": a_pos,
                  "relation": {"kind": "none", "role": "", "index": 0},
                  "upstream_types": [], "downstream_types": []})
    for p in needed:
        if p not in prev:
            # not wired to the anchor: found as the one node of its type in the network (name to break ties)
            name = role_name(p)
            roles.append({"role": name, "node_type": hparms.short_type(g.kids[p]["type"]), "position": "any",
                          "relation": {"kind": "in_network", "role": "", "index": 0},
                          "name": g.kids[p]["name"], "upstream_types": [], "downstream_types": []})
            role_of[p] = name
            continue
        chain, cur = [], p
        while prev[cur] is not None:
            chain.append(cur)
            cur = prev[cur][0]
        for q in reversed(chain):
            if q not in role_of:
                base, kind, idx = prev[q]
                # prev[q] = (from, kind of the step seen from `from`): q is input_of / output_of `from`
                add_role(q, kind, base, idx)

    # ---- actions
    def blank(action, **kw):
        a = {"action": action, "role": "", "new_type": "", "new_role": "", "parm": "", "value": "",
             "from_role": "", "from_output": 0, "to_role": "", "to_input": 0}
        a.update(kw)
        return a

    actions, parm_map = [], []
    for c, o in created.items():
        kind, ref = create_plan[c]
        new_type = hparms.short_type(o["type"])
        new_role = "new_" + new_type
        n = 2
        while new_role in used_names:
            new_role, n = "new_%s%d" % (new_type, n), n + 1
        used_names.add(new_role)
        actions.append(blank(kind, role=role_of[ref], new_type=new_type, new_role=new_role))
        role_of[c] = new_role
        if kind == "replace":
            parm_map += _parm_map(deleted[ref], o, role_of[ref], new_role, ops)
    for d in deleted:
        if d not in replaced_by:
            actions.append(blank("delete", role=role_of[d]))

    mapped = {(pm["to_role"], pm["to_parm"]) for pm in parm_map if pm["to_parm"]}
    all_nodes = set(before) | set(after)
    for o in ops:
        if o["op"] == "set_parm":
            if o["node"] in deleted:
                continue
            r = role_of.get(o["node"])
            if r is None or (r, o["parm"]) in mapped or o.get("revert_to_default"):
                if o.get("revert_to_default") and r is not None and (r, o["parm"]) not in mapped:
                    return None, "a parameter was reverted to its default (not supported yet)"
                continue
            if "expression" in o:
                actions.append(blank("set_parm", role=r, parm=o["parm"],
                                     value=_with_placeholders(o["expression"], o["node"], container, role_of, all_nodes),
                                     language=o.get("language") or "hscript"))
                continue
            if relative and o["node"] not in created and o["node"] in before:
                kind = (hparms.parm_table(before[o["node"]]["type"]).get(o["parm"]) or {}).get("kind")
                new, old = o.get("value"), _old_number(before[o["node"]], o["parm"])
                if kind in ("float", "int") and old is not None and isinstance(new, (int, float)) \
                        and not isinstance(new, bool):
                    actions.append(blank("set_parm", role=r, parm=o["parm"],
                                         value=hparms.number_text(float(new) - old), mode="add"))
                    continue
            text = _value_text(o)
            if text is None:
                return None, "a multi-value parameter (multiparm or ramp) was set (not supported yet)"
            if isinstance(o.get("value"), str):
                text = _with_placeholders(text, o["node"], container, role_of, all_nodes)
            actions.append(blank("set_parm", role=r, parm=o["parm"], value=text))
        elif o["op"] == "set_flag":
            if o["flag"] not in FLAGS or o["node"] in deleted:
                continue
            if o["flag"] in ("display", "render") and not o["value"]:
                continue
            plan = create_plan.get(o["node"])
            if plan and plan[0] == "replace":
                continue  # replace carries the flags over
            actions.append(blank("set_flag", role=role_of[o["node"]], parm=o["flag"],
                                 value="1" if o["value"] else "0"))
    for o in rewires:
        actions.append(blank("rewire", from_role=role_of[o["from"]], from_output=int(o.get("from_output", 0)),
                             to_role=role_of[o["to"]], to_input=int(o["to_input"])))
    if not actions:
        return None, "nothing to repeat"

    ctype = hparms.short_type(g.kids[anchor].get("parent_type") or "") or "*"
    a_type = roles[0]["node_type"]
    verbs = sorted({a["action"] for a in actions})
    rule = {"name": "%s_%s" % (a_type, "_".join(verbs))[:60],
            "description": "Recorded edit around a %s node, repeated by code: %s."
                           % (a_type, "; ".join(_describe(a) for a in actions)),
            "match": {"container_type": ctype, "roles": roles,
                      "loose_anchor": "output_node" if _appended_at_output(g, anchor, a_name, actions) else "",
                      "place": _place(g, anchor, role_of)},
            "actions": actions, "parm_map": parm_map}
    return rule, None


def _output_before(g):
    """The network's output node before the edit: Output SOP #0, else the display node."""
    outs = [p for p, n in g.kids.items() if hparms.short_type(n["type"]) == "output"]
    for p in outs:
        idx = ((g.kids[p].get("parms") or {}).get("outputidx") or {}).get("value", 0)
        if not idx:
            return p
    shown = [p for p, n in g.kids.items() if (n.get("flags") or {}).get("display")]
    return shown[0] if len(shown) == 1 else None


def _place(g, anchor, role_of):
    """Where the anchor sat relative to the network's output node before the edit."""
    out = _output_before(g)
    if out is None:
        return {"anchor": "", "output_role": ""}
    if anchor == out:
        where = "output_node"
    elif any(c == out for c, _i, _o in g.consumers[anchor]):
        where = "directly_upstream_of_output"
    else:
        where = ""
    return {"anchor": where, "output_role": role_of.get(out, "") if where else ""}


def _appended_at_output(g, anchor, a_name, actions):
    """True when the edit only appended new nodes after the network's output node
    (the anchor) and left the anchor itself alone: then where the edit goes matters,
    not the anchor's type, and networks ending in another node type take it too."""
    if anchor != _output_before(g) or g.consumers[anchor]:
        return False
    for a in actions:
        if a["action"] == "insert_after" and a["role"] == a_name:
            continue
        if a_name in (a["role"], a["from_role"], a["to_role"]):
            return False
    return any(a["action"] == "insert_after" and a["role"] == a_name for a in actions)


def _describe(a):
    k = a["action"]
    if k in ("replace", "insert_after", "insert_before"):
        return "%s %s with a %s" % (k.replace("_", " "), a["role"], a["new_type"])
    if k == "set_parm":
        if a.get("mode") == "add":
            return "%s.%s %s %s" % (a["role"], a["parm"], "-" if a["value"].startswith("-") else "+",
                                    a["value"].lstrip("-"))
        return "set %s.%s = %s" % (a["role"], a["parm"], a["value"])
    if k == "set_flag":
        return "%s %s flag %s" % (a["role"], a["parm"], "on" if a["value"] == "1" else "off")
    if k == "rewire":
        return "connect %s -> %s input %d" % (a["from_role"], a["to_role"], a["to_input"])
    return "%s %s" % (k, a["role"])


def _parm_map(del_op, create_op, from_role, to_role, ops):
    """parm_map entries for replacing del_op's node with create_op's type."""
    st = hparms.parm_table(del_op["type"])
    dt = hparms.parm_table(create_op["type"])
    old_parms = del_op.get("parms") or {}
    new_vals = {o["parm"]: _value_text(o) for o in ops if o["op"] == "set_parm" and o["node"] == create_op["node"]}
    out, used_dst = [], set()

    def add(sp, dp, vm=None):
        out.append({"from_role": from_role, "from_parm": sp, "to_role": to_role, "to_parm": dp,
                    "value_map": vm or []})
        if dp:
            used_dst.add(dp)

    def key(name):
        e = st[name]
        rec = old_parms.get(name)
        if rec is None:
            return e.get("default", "")
        return _value_text(rec, e["kind"])

    for sp, se in st.items():
        de = dt.get(sp)
        if de is None or de["kind"] != se["kind"]:
            continue
        if se["kind"] == "menu" and se["tokens"] != de["tokens"]:
            continue
        if se.get("default") != de.get("default"):
            # a setting left at the old type's default becomes the new type's default (as on the node the
            # user created); a value the user changed is carried over
            add(sp, sp, [{"from": se.get("default"), "to": de.get("default")}, {"from": "*", "to": "*"}])
        else:
            add(sp, sp)

    for sp, se in st.items():
        if any(pm["from_parm"] == sp for pm in out):
            continue
        for dp, de in dt.items():
            if dp in used_dst:
                continue
            if se["kind"] == "menu" and de["kind"] == "menu":
                sl = {l.lower(): t for t, l in zip(se["tokens"], se["labels"])}
                dl = {l.lower(): t for t, l in zip(de["tokens"], de["labels"])}
                shared = set(sl) & set(dl)
                if len(shared) < 2:
                    continue
                vm = []
                for t, l in zip(se["tokens"], se["labels"]):
                    to = dl.get(l.lower(), t if t in de["tokens"] else "")
                    if not to and t == se.get("default"):
                        to = de.get("default", "")
                    vm.append({"from": t, "to": to})
                add(sp, dp, vm)
                break
            pair = (se["kind"], de["kind"])
            if pair in (("toggle", "menu"), ("menu", "toggle")) and sp == dp:
                menu = de if de["kind"] == "menu" else se
                if len(menu["tokens"]) != 2 or dp not in new_vals:
                    continue
                if pair == ("toggle", "menu"):
                    src_now, dst_now = key(sp), new_vals[dp]
                    if dst_now not in menu["tokens"]:
                        continue
                    other = [t for t in menu["tokens"] if t != dst_now][0]
                    vm = [{"from": src_now, "to": dst_now}, {"from": "1" if src_now == "0" else "0", "to": other}]
                else:
                    src_now, dst_now = key(sp), new_vals[dp]
                    other = [t for t in menu["tokens"] if t != src_now][0]
                    vm = [{"from": src_now, "to": dst_now}, {"from": other, "to": "1" if dst_now == "0" else "0"}]
                add(sp, dp, vm)
                break
    # a value the user typed on the new node (not what the old node had): drop the mapping, so the
    # caller turns that recorded set_parm into a constant
    def mapped_value(pm):
        k = key(pm["from_parm"])
        vm = {str(e["from"]): str(e["to"]) for e in pm["value_map"]}
        return vm.get(k, k) if vm else k

    out = [pm for pm in out if not (pm["to_parm"] in new_vals and new_vals[pm["to_parm"]] is not None
                                    and str(mapped_value(pm)) != str(new_vals[pm["to_parm"]]))]
    # recorded settings with no equivalent found stay unmapped: the validator flags them and the Run stops
    return out

