"""Serialise a Houdini network into a deterministic, JSON-ready dict.

    from recorder import snapshot
    snap = snapshot.take("/obj")          # whole /obj tree
    snap = snapshot.take("/obj/geo1")     # one container
    text = snapshot.dumps(snap)           # stable JSON text

Per node: path, name, parent, type (full name with namespace and version, plus
its components), inputs (source node and output index), parameters that differ
from their default (value or expression), display/render/bypass/template/lock
flags and the network position.

Determinism: nodes are keyed by path and written with sorted keys, so the same
scene always gives the same "nodes" text. Houdini session ids (used by diff.py
to recognise renames) are kept apart in "session_ids" because they change from
one Houdini session to the next; take(..., with_ids=False) leaves them out.

Children of locked HDAs are not walked: they belong to the asset definition.
"""

import json

import hou

FORMAT = "macro_recorder.snapshot"
VERSION = 2  # 2: subnet_input counts from 0 (version 1 wrote it one too low)

# Flags worth recording, by JSON key. Only flags the node can read are written.
_FLAGS = (
    ("display", "Display"),
    ("render", "Render"),
    ("bypass", "Bypass"),
    ("template", "Template"),
    ("lock", "Lock"),
)

_SKIP_PARM_TYPES = ("Folder", "FolderSet", "Separator", "Label", "Button", "Data")
_MULTIPARM = (hou.folderType.MultiparmBlock, hou.folderType.ScrollingMultiparmBlock,
              hou.folderType.TabbedMultiparmBlock)


def _round(v):
    """Floats rounded to 9 significant digits so tiny noise does not show."""
    if isinstance(v, float):
        r = float("%.9g" % v)
        return 0.0 if r == 0 else r
    if isinstance(v, (list, tuple)):
        return [_round(x) for x in v]
    return v


def _plain(v):
    """Make a parm value JSON-safe."""
    if isinstance(v, (bool, int, float, str)) or v is None:
        return _round(v)
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, hou.Ramp):
        return {
            "ramp": {
                "basis": [b.name() for b in v.basis()],
                "keys": _round(list(v.keys())),
                "values": _round([list(x) if isinstance(x, tuple) else x for x in v.values()]),
            }
        }
    if isinstance(v, hou.Node):
        return v.path()
    return repr(v)


def type_info(node_type):
    """Type name with namespace and version, and its components."""
    scope, namespace, name, version = node_type.nameComponents()
    return {
        "type": node_type.name(),  # e.g. "blast" or "labs::foo::2.0"
        "category": node_type.category().name(),  # e.g. "Sop", "Object"
        "namespace": namespace,
        "base_name": name,
        "version": version,
        "scope": scope,
    }


def _parm_entry(parm):
    """Value or expression of one non-default parameter."""
    tmpl = parm.parmTemplate()
    keys = parm.keyframes()
    entry = {}
    if len(keys) == 1 and keys[0].isExpressionSet():
        entry["expression"] = keys[0].expression()
        entry["language"] = keys[0].expressionLanguage().name().lower()
    elif keys:
        entry["keyframes"] = [
            {
                "frame": _round(k.frame()),
                "value": _plain(k.value()) if not isinstance(k, hou.StringKeyframe) else None,
                "expression": k.expression() if k.isExpressionSet() else None,
            }
            for k in keys
        ]
    elif tmpl.type().name() == "String":
        entry["value"] = parm.unexpandedString()
    else:
        entry["value"] = _plain(parm.eval())
    if tmpl.type().name() == "Menu":
        try:
            entry["token"] = parm.evalAsString()
        except hou.Error:
            pass
    return entry


def node_parms(node):
    """{parm name: entry} for parameters that differ from their default."""
    out = {}
    for parm in node.parms():
        tmpl = parm.parmTemplate()
        count = tmpl.type().name() == "Folder" and tmpl.folderType() in _MULTIPARM
        if tmpl.type().name() in _SKIP_PARM_TYPES and not count:
            continue
        parent = parm.parentMultiParm()
        if parent is not None and parent.parmTemplate().type().name() == "Ramp":
            continue  # written as one ramp value on the ramp parm itself
        try:
            if parm.isAtDefault(compare_temporary_defaults=True, compare_expressions=True):
                continue
        except TypeError:
            if parm.isAtDefault():
                continue
        try:
            out[parm.name()] = _parm_entry(parm)
            if count:
                out[parm.name()]["multiparm"] = True
        except hou.Error as exc:  # keep going, but say why
            out[parm.name()] = {"error": str(exc)}
    return out


def node_inputs(node):
    """Connected inputs, ordered by input index."""
    out = []
    for conn in node.inputConnections():
        item = {"index": conn.inputIndex(), "output": conn.outputIndex()}
        ind = conn.subnetIndirectInput()
        src = conn.inputNode()  # for a wired subnet input: the node outside, so `ind` comes first
        if ind is not None:
            item["subnet_input"] = ind.number()
            item["output"] = 0
        else:
            item["node"] = src.path() if src is not None else None
        out.append(item)
    out.sort(key=lambda d: d["index"])
    return out


def node_flags(node):
    out = {}
    for key, flag_name in _FLAGS:
        flag = getattr(hou.nodeFlag, flag_name, None)
        if flag is None:
            continue
        try:
            if node.isFlagReadable(flag):
                out[key] = bool(node.isGenericFlagSet(flag))
        except (hou.Error, AttributeError):
            pass
    return out


def node_entry(node):
    info = type_info(node.type())
    parent = node.parent()
    entry = {
        "path": node.path(),
        "name": node.name(),
        "parent": parent.path() if parent is not None else None,
        "parent_type": parent.type().name() if parent is not None else None,
        "inputs": node_inputs(node),
        "parms": node_parms(node),
        "flags": node_flags(node),
        "position": [_round(round(x, 4)) for x in node.position()],
    }
    entry.update(info)
    return entry


def _walk(container, nodes, ids):
    for child in container.children():
        nodes[child.path()] = node_entry(child)
        if ids is not None:
            ids[child.path()] = child.sessionId()
        if child.isLockedHDA() or child.isInsideLockedHDA():
            continue
        _walk(child, nodes, ids)


def take(root="/obj", with_ids=True):
    """Snapshot every node under `root` (the root itself is not included)."""
    root_node = hou.node(root) if isinstance(root, str) else root
    if root_node is None:
        raise ValueError("No node at %r" % (root,))
    nodes = {}
    ids = {} if with_ids else None
    _walk(root_node, nodes, ids)
    snap = {
        "format": FORMAT,
        "version": VERSION,
        "root": root_node.path(),
        "root_type": root_node.type().name(),
        "nodes": nodes,
    }
    if with_ids:
        snap["session_ids"] = ids
    return snap


def dumps(snap, indent=2):
    """Stable JSON text (sorted keys)."""
    return json.dumps(snap, indent=indent, sort_keys=True, ensure_ascii=False)


def save(snap, path):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(dumps(snap))
        fh.write("\n")
