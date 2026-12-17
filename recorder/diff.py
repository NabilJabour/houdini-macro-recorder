"""Compare two snapshots (see snapshot.py) and list the operations between them.

Pure Python, no `hou` import: it also runs outside Houdini on saved snapshots.

    ops = diff.compute(before, after)["operations"]

Operations, in replay order:
    rename       a node kept its identity but changed name
    delete_node  only the top-most deleted node (its children go with it)
    create_node  parents before children
    set_parm     changed, new or reverted parameters (also every non-default
                 parameter of a created node)
    disconnect   an input that is now empty and whose source still exists
                 (inputs lost because their source was deleted are implied by
                 delete_node and not listed)
    connect      a new or re-pointed input
    set_flag     a flag that changed (for created nodes: flags that are on)

Every operation has a "context" with what is needed to generalise it: node
types, names, upstream and downstream neighbours and the position of the node
in its input-0 chain. Paths in operations are those of the "after" snapshot,
except delete_node and rename.from, which use the "before" path.
"""

FORMAT = "macro_recorder.diff"
VERSION = 1

OP_ORDER = ("rename", "delete_node", "create_node", "set_parm", "disconnect", "connect", "set_flag")


# --------------------------------------------------------------------------
# neighbourhood helpers
# --------------------------------------------------------------------------

def _brief(node):
    return {"name": node["name"], "type": node["type"], "path": node["path"]}


def _consumers(nodes, path):
    """Nodes that take `path` as an input: list of (consumer, input item)."""
    out = []
    for other in nodes.values():
        for inp in other["inputs"]:
            if inp.get("node") == path:
                out.append((other, inp))
    out.sort(key=lambda x: (x[0]["path"], x[1]["index"]))
    return out


def _chain(nodes, path):
    """The input-0 chain through `path`: walk up input 0 to the first node,
    walk down while the node has exactly one consumer, on its input 0."""
    up = []
    seen = {path}
    cur = nodes[path]
    while True:
        first = next((i for i in cur["inputs"] if i["index"] == 0 and i.get("node")), None)
        if first is None or first["node"] not in nodes or first["node"] in seen:
            break
        cur = nodes[first["node"]]
        seen.add(cur["path"])
        up.append(cur)
    up.reverse()
    down = []
    cur = nodes[path]
    while True:
        cons = _consumers(nodes, cur["path"])
        if len(cons) != 1 or cons[0][1]["index"] != 0 or cons[0][0]["path"] in seen:
            break
        cur = cons[0][0]
        seen.add(cur["path"])
        down.append(cur)
    chain = up + [nodes[path]] + down
    return {
        "index": len(up),
        "length": len(chain),
        "nodes": [{"name": n["name"], "type": n["type"]} for n in chain],
        "is_first": not up,
        "is_last": not down,
    }


def neighbours(snap, path):
    """Upstream and downstream neighbours of a node, plus its chain position."""
    nodes = snap["nodes"]
    node = nodes[path]
    upstream = []
    for inp in node["inputs"]:
        item = {"input": inp["index"], "output": inp["output"]}
        src = nodes.get(inp.get("node")) if inp.get("node") else None
        if src is not None:
            item.update(_brief(src))
        elif "subnet_input" in inp:
            item["subnet_input"] = inp["subnet_input"]
        else:
            item["path"] = inp.get("node")
        upstream.append(item)
    downstream = []
    for other, inp in _consumers(nodes, path):
        item = _brief(other)
        item.update({"input": inp["index"], "output": inp["output"]})
        item["flags_on"] = sorted(k for k, v in other["flags"].items() if v)
        downstream.append(item)
    siblings = [n for n in nodes.values() if n["parent"] == node["parent"]]
    return {
        "parent": node["parent"],
        "parent_type": node["parent_type"],
        "upstream": upstream,
        "downstream": downstream,
        "chain": _chain(nodes, path),
        "same_type_siblings": sorted(
            n["name"] for n in siblings if n["type"] == node["type"] and n["path"] != path
        ),
    }


# --------------------------------------------------------------------------
# matching (renames)
# --------------------------------------------------------------------------

def _match(before, after):
    """Map before-path -> after-path for nodes present in both.

    Session ids decide when both snapshots have them; otherwise nodes match by
    path, and an unmatched deleted/created pair with the same parent, type,
    parameters and (mapped) inputs is taken as a rename."""
    b_nodes, a_nodes = before["nodes"], after["nodes"]
    b_ids, a_ids = before.get("session_ids"), after.get("session_ids")
    mapping = {}
    if b_ids and a_ids:
        by_id = {sid: p for p, sid in a_ids.items()}
        for p, sid in b_ids.items():
            if sid in by_id and p in b_nodes and by_id[sid] in a_nodes:
                mapping[p] = by_id[sid]
        return mapping
    for p in b_nodes:
        if p in a_nodes and b_nodes[p]["type"] == a_nodes[p]["type"]:
            mapping[p] = p
    # rename heuristic, shallowest first so parents map before children
    gone = sorted((p for p in b_nodes if p not in mapping), key=lambda p: (p.count("/"), p))
    taken = set(mapping.values())
    for p in gone:
        bn = b_nodes[p]
        parent = _map_path(bn["parent"], mapping)
        for q in sorted(a_nodes):
            if q in taken:
                continue
            an = a_nodes[q]
            if an["parent"] != parent or an["type"] != bn["type"] or an["parms"] != bn["parms"]:
                continue
            if _mapped_inputs(bn["inputs"], mapping) != an["inputs"]:
                continue
            mapping[p] = q
            taken.add(q)
            break
    return mapping


def _map_path(path, mapping):
    """Map a before-path through renames, also for paths below a renamed node."""
    if path is None:
        return None
    if path in mapping:
        return mapping[path]
    parts = path.split("/")
    for cut in range(len(parts) - 1, 1, -1):
        head = "/".join(parts[:cut])
        if head in mapping:
            return mapping[head] + "/" + "/".join(parts[cut:])
    return path


def _mapped_inputs(inputs, mapping):
    out = []
    for inp in inputs:
        inp = dict(inp)
        if inp.get("node"):
            inp["node"] = _map_path(inp["node"], mapping)
        out.append(inp)
    return out


# --------------------------------------------------------------------------
# diff
# --------------------------------------------------------------------------

def _value_fields(entry):
    """The value/expression part of a parm entry (for set_parm)."""
    if entry is None:
        return {"revert_to_default": True}
    return dict(entry)


def _node_context(snap, path):
    node = snap["nodes"][path]
    ctx = {"node_name": node["name"], "node_type": node["type"]}
    ctx.update(neighbours(snap, path))
    return ctx


def _top_level(paths):
    """Paths whose parent is not itself in `paths`."""
    s = set(paths)
    return sorted(p for p in paths if not any(p.startswith(q + "/") for q in s if q != p))


def compute(before, after):
    b_nodes, a_nodes = before["nodes"], after["nodes"]
    mapping = _match(before, after)
    matched_after = set(mapping.values())
    inverse = {q: p for p, q in mapping.items()}
    deleted = [p for p in b_nodes if p not in mapping]
    created = [p for p in a_nodes if p not in matched_after]
    ops = []

    # renames ---------------------------------------------------------------
    for bp in sorted(mapping):
        ap = mapping[bp]
        bn, an = b_nodes[bp], a_nodes[ap]
        if bn["name"] != an["name"]:
            ctx = _node_context(after, ap)
            ctx["old_name"] = bn["name"]
            ops.append({"op": "rename", "from": bp, "node": ap, "old_name": bn["name"],
                        "new_name": an["name"], "type": an["type"], "context": ctx})

    # deletions -------------------------------------------------------------
    for bp in _top_level(deleted):
        bn = b_nodes[bp]
        ctx = _node_context(before, bp)
        ctx["deleted_children"] = sorted(p for p in deleted if p.startswith(bp + "/"))
        op = {"op": "delete_node", "node": bp, "name": bn["name"], "parent": bn["parent"],
              "type": bn["type"], "category": bn["category"], "namespace": bn["namespace"],
              "version": bn["version"], "parms": bn["parms"], "flags": bn["flags"],
              "position": bn["position"], "context": ctx}
        ops.append(op)

    # creations (parents first) --------------------------------------------
    created_sorted = sorted(created, key=lambda p: (p.count("/"), p))
    for ap in created_sorted:
        an = a_nodes[ap]
        ctx = _node_context(after, ap)
        ctx["replaces"] = _replaced(before, after, ap, deleted, mapping)
        ops.append({"op": "create_node", "node": ap, "name": an["name"], "parent": an["parent"],
                    "type": an["type"], "category": an["category"], "namespace": an["namespace"],
                    "version": an["version"], "position": an["position"], "context": ctx})

    # parameters ------------------------------------------------------------
    parm_ops = []
    for ap in created_sorted:
        an = a_nodes[ap]
        for name in sorted(an["parms"]):
            op = {"op": "set_parm", "node": ap, "parm": name}
            op.update(_value_fields(an["parms"][name]))
            op["context"] = {"node_name": an["name"], "node_type": an["type"],
                             "node_created": True, "old": None}
            parm_ops.append(op)
    for bp in sorted(mapping):
        ap = mapping[bp]
        bparms, aparms = b_nodes[bp]["parms"], a_nodes[ap]["parms"]
        for name in sorted(set(bparms) | set(aparms)):
            if bparms.get(name) == aparms.get(name):
                continue
            op = {"op": "set_parm", "node": ap, "parm": name}
            op.update(_value_fields(aparms.get(name)))
            op["context"] = {"node_name": a_nodes[ap]["name"], "node_type": a_nodes[ap]["type"],
                             "node_created": False, "old": bparms.get(name)}
            parm_ops.append(op)
    ops.extend(parm_ops)

    # connections -----------------------------------------------------------
    disc, conn = [], []
    deleted_set = set(deleted)
    for ap in sorted(a_nodes):
        an = a_nodes[ap]
        new_in = {i["index"]: i for i in an["inputs"]}
        if ap in matched_after:
            bp = inverse[ap]
            old_in = {i["index"]: i for i in _mapped_inputs(b_nodes[bp]["inputs"], mapping)}
            raw_old = {i["index"]: i for i in b_nodes[bp]["inputs"]}
        else:
            old_in, raw_old = {}, {}
        for idx in sorted(set(old_in) | set(new_in)):
            o, n = old_in.get(idx), new_in.get(idx)
            if o == n:
                continue
            if n is None:
                if raw_old[idx].get("node") in deleted_set:
                    continue  # implied by delete_node
                disc.append(_conn_op("disconnect", before, raw_old[idx], b_nodes[bp], ap, idx))
            else:
                op = _conn_op("connect", after, n, an, ap, idx)
                if o is not None:
                    op["context"]["previous"] = _src_brief(before, raw_old[idx])
                conn.append(op)
    # wire created nodes' inputs first, so a chain reads top to bottom
    conn.sort(key=lambda o: (o["to"] in matched_after, o["to"], o["to_input"]))
    ops.extend(disc)
    ops.extend(conn)

    # flags -----------------------------------------------------------------
    for ap in sorted(a_nodes):
        an = a_nodes[ap]
        if ap in matched_after:
            bp = inverse[ap]
            old = b_nodes[bp]["flags"]
        else:
            old = None
        for flag in sorted(an["flags"]):
            val = an["flags"][flag]
            if old is None:
                if not val:
                    continue
                prev = None
            else:
                prev = old.get(flag)
                if prev == val:
                    continue
            ops.append({"op": "set_flag", "node": ap, "flag": flag, "value": val,
                        "context": {"node_name": an["name"], "node_type": an["type"],
                                    "node_created": old is None, "old": prev,
                                    "parent": an["parent"]}})

    ops.sort(key=lambda o: OP_ORDER.index(o["op"]))  # stable: keeps order within a kind
    summary = {}
    for o in ops:
        summary[o["op"]] = summary.get(o["op"], 0) + 1
    return {"format": FORMAT, "version": VERSION,
            "root": after.get("root"), "operations": ops, "summary": summary}


def _src_brief(snap, inp):
    src = snap["nodes"].get(inp.get("node")) if inp.get("node") else None
    item = {"output": inp["output"]}
    if src is not None:
        item.update(_brief(src))
    elif "subnet_input" in inp:
        item["subnet_input"] = inp["subnet_input"]
    else:
        item["path"] = inp.get("node")
    return item


def _conn_op(kind, snap, inp, dest_node, dest_path, idx):
    op = {"op": kind, "from": inp.get("node"), "from_output": inp["output"],
          "to": dest_path, "to_input": idx}
    if "subnet_input" in inp:
        op["from_subnet_input"] = inp["subnet_input"]
    op["context"] = {"from": _src_brief(snap, inp),
                     "to": {"name": dest_node["name"], "type": dest_node["type"],
                            "path": dest_node["path"]}}
    return op


def _replaced(before, after, ap, deleted, mapping):
    """Deleted nodes in the same parent that shared a neighbour with the created
    node: the created node most likely took their place."""
    an = after["nodes"][ap]
    a_up = {i.get("node") for i in an["inputs"] if i.get("node")}
    a_down = {c["path"] for c, _ in _consumers(after["nodes"], ap)}
    out = []
    for bp in sorted(deleted):
        bn = before["nodes"][bp]
        if _map_path(bn["parent"], mapping) != an["parent"]:
            continue
        b_up = {_map_path(i.get("node"), mapping) for i in bn["inputs"] if i.get("node")}
        b_down = {_map_path(c["path"], mapping) for c, _ in _consumers(before["nodes"], bp)}
        if (a_up & b_up) or (a_down & b_down):
            out.append({"name": bn["name"], "type": bn["type"], "path": bp,
                        "same_upstream": sorted(a_up & b_up),
                        "same_downstream": sorted(a_down & b_down)})
    return out
