"""Apply a rule to confirmed containers, all inside one undo group.

    from rule import matcher, apply
    result = matcher.match_scene(rule)
    report = apply.apply_rule(rule, result["exact"])            # one Ctrl+Z undoes it
    report = apply.apply_rule(rule, ["/obj/geo20"],
                              picks={"/obj/geo20": "/obj/geo20/blast2"})  # an ambiguous one, by hand
    apply.export_script(rule, "blast_to_delete.py")              # standalone shelf script

Every container is matched again just before it is edited. A container is
skipped (and reported) when it no longer matches, is ambiguous without a pick,
or has a parameter value the rule cannot carry over. Created nodes take the
position of the node they replace (inserted nodes go next to their neighbour).
"""

import json
import os

import hou

from . import hparms  # inline:strip
from . import matcher  # inline:strip
from .matcher import EXACT, AMBIGUOUS, match_container, resolve_roles, value_problems, output_node  # inline:strip

UNDO_LABEL = "Macro rule: %s"
_FLAGS = ("Display", "Render", "Bypass", "Template")


def _flags(node):
    out = {}
    for f in _FLAGS:
        getter = getattr(node, "is%sFlagSet" % f, None)
        if getter is not None:
            out[f] = getter()
    return out


def _set_flags(node, flags):
    for f, on in flags.items():
        if on:
            setter = getattr(node, "set%sFlag" % f, None)
            if setter is not None:
                setter(True)


def _apply_parm_map(rule, roles, new_role, new_node):
    for pm in rule.get("parm_map", []):
        if pm["to_role"] != new_role or pm["from_role"] not in roles or not pm["to_parm"]:
            continue
        src = roles[pm["from_role"]].parm(pm["from_parm"])
        dst = new_node.parm(pm["to_parm"])
        if src is None or dst is None:
            raise ValueError("parm_map %s.%s -> %s.%s: parameter missing"
                             % (pm["from_role"], pm["from_parm"], pm["to_role"], pm["to_parm"]))
        hparms.copy_value(src, dst, pm.get("value_map"))


def _source(conn):
    """(item, output index) feeding a connection; the subnet's own input when that is what is wired."""
    ind = conn.subnetIndirectInput()
    return (ind, 0) if ind is not None else (conn.inputNode(), conn.outputIndex())


def _replace(container, act, roles, rule):
    old = roles[act["role"]]
    new = container.createNode(hparms.short_type(act["new_type"]))
    new.setPosition(old.position())
    max_in = new.type().maxNumInputs()
    for c in old.inputConnections():
        if c.inputIndex() < max_in:
            new.setInput(c.inputIndex(), *_source(c))
    for c in old.outputConnections():
        out_idx = c.outputIndex() if c.outputIndex() < len(new.outputNames() or [0]) else 0
        c.outputNode().setInput(c.inputIndex(), new, out_idx)
    _apply_parm_map(rule, roles, act["new_role"], new)
    flags = _flags(old)
    old_name = old.name()
    old.destroy()
    _set_flags(new, flags)
    roles.pop(act["role"], None)
    roles[act["new_role"]] = new
    return "replaced %s with %s" % (old_name, new.name())


def _insert_after(container, act, roles, rule):
    ref = roles[act["role"]]
    outs = list(ref.outputConnections())
    new = container.createNode(hparms.short_type(act["new_type"]))
    if outs:
        a, b = ref.position(), outs[0].outputNode().position()
        new.setPosition(hou.Vector2((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
    else:
        new.setPosition(ref.position() + hou.Vector2(0, -1))
    new.setInput(0, ref)
    for c in outs:
        c.outputNode().setInput(c.inputIndex(), new, 0)
    _apply_parm_map(rule, roles, act["new_role"], new)
    if not outs:  # appended at the end of a chain: take over the display/render flags
        _set_flags(new, {k: v for k, v in _flags(ref).items() if k in ("Display", "Render")})
    roles[act["new_role"]] = new
    return "inserted %s after %s" % (new.name(), ref.name())


def _insert_before(container, act, roles, rule):
    ref = roles[act["role"]]
    conns = [c for c in ref.inputConnections() if c.inputIndex() == 0]
    new = container.createNode(hparms.short_type(act["new_type"]))
    if conns:
        a, b = _source(conns[0])[0].position(), ref.position()
        new.setPosition(hou.Vector2((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
        new.setInput(0, *_source(conns[0]))
    else:
        new.setPosition(ref.position() + hou.Vector2(0, 1))
    ref.setInput(0, new)
    _apply_parm_map(rule, roles, act["new_role"], new)
    roles[act["new_role"]] = new
    return "inserted %s before %s" % (new.name(), ref.name())


def _delete(container, act, roles, rule):
    node = roles.pop(act["role"])
    conns = [c for c in node.inputConnections() if c.inputIndex() == 0]
    src = _source(conns[0]) if conns else (None, 0)
    flags = _flags(node)
    for c in node.outputConnections():
        c.outputNode().setInput(c.inputIndex(), src[0], src[1])
    name = node.name()
    node.destroy()
    if isinstance(src[0], hou.Node):
        _set_flags(src[0], {k: v for k, v in flags.items() if k in ("Display", "Render")})
    return "deleted %s" % name


def _set_parm(container, act, roles, rule):
    node = roles[act["role"]]
    parm = node.parm(act["parm"])
    if parm is None:
        raise ValueError("%s has no parameter %s" % (node.path(), act["parm"]))
    if (act.get("mode") or "").strip().lower() == "add":
        return _add_to_parm(node, parm, act["value"])
    value = hparms.fill_paths(act["value"], node, roles, container)  # node paths of this network
    lang = (act.get("language") or "").strip().lower()
    if lang:
        parm.deleteAllKeyframes()
        parm.setExpression(value, hou.exprLanguage.Python if lang == "python" else hou.exprLanguage.Hscript)
        return "set %s.%s = `%s` (%s expression)" % (node.name(), act["parm"], value, lang)
    hparms.set_from_text(parm, value)
    return "set %s.%s = %s" % (node.name(), act["parm"], value)


def _add_to_parm(node, parm, delta_text):
    """Relative change: add a number to the parameter's current value. An
    expression becomes (expression) + delta; keyframed parameters are left alone."""
    delta = float(delta_text)
    label = "%s.%s %s %s" % (node.name(), parm.name(), "-" if delta < 0 else "+", hparms.number_text(abs(delta)))
    keys = parm.keyframes()
    if len(keys) > 1 or (keys and not keys[0].isExpressionSet()):
        return "left %s: keyframed, relative change not applied" % label.split(" ")[0]
    if keys:
        expr, lang = parm.expression(), parm.expressionLanguage()
        if "\n" in expr.strip() or "return" in expr:
            return "left %s: multi-line expression, relative change not applied" % label.split(" ")[0]
        parm.setExpression("(%s) %s %s" % (expr.strip(), "-" if delta < 0 else "+", hparms.number_text(abs(delta))),
                           lang)
        return "set %s (on its expression)" % label
    if hparms.parm_kind(parm) == "int":
        parm.set(int(round(parm.eval() + delta)))
    else:
        parm.set(parm.eval() + delta)
    return "set %s" % label


FLAG_NAMES = ("display", "render", "bypass", "template")


def _set_flag(container, act, roles, rule):
    node = roles[act["role"]]
    flag = act["parm"].strip().lower()
    if flag not in FLAG_NAMES:
        raise ValueError("unknown flag %r" % act["parm"])
    on = str(act["value"]).strip().lower() in ("1", "true", "on")
    if flag == "bypass":
        node.bypass(on)
    else:
        getattr(node, "set%sFlag" % flag.capitalize())(on)
    return "set %s %s flag %s" % (node.name(), flag, "on" if on else "off")


def _rewire(container, act, roles, rule):
    src, dst = roles[act["from_role"]], roles[act["to_role"]]
    dst.setInput(int(act["to_input"]), src, int(act["from_output"]))
    return "connected %s[%d] -> %s.in%d" % (src.name(), act["from_output"], dst.name(), act["to_input"])


_ACTIONS = {"replace": _replace, "insert_after": _insert_after, "insert_before": _insert_before,
            "delete": _delete, "set_parm": _set_parm, "set_flag": _set_flag, "rewire": _rewire}


def _instance_roles(container, rule, anchor_path):
    """Roles of one instance, found again from its anchor right before it is
    edited (an earlier instance may have changed the network). (roles, reason)."""
    anchor = hou.node(anchor_path)
    if anchor is None or anchor.parent() != container:
        return None, "%s is no longer in %s" % (anchor_path, container.path())
    failed, _ = matcher.check_selector(anchor, rule["match"]["roles"][0], output_node(container))
    if failed:
        return None, "%s: %s" % (anchor.name(), "; ".join(failed))
    roles, problems = resolve_roles(container, rule, anchor)
    if problems:
        return None, "%s: %s" % (anchor.name(), "; ".join(problems))
    vp = value_problems(rule, roles)
    return (None, "%s: %s" % (anchor.name(), "; ".join(vp))) if vp else (roles, None)


def _anchors_for(container, rule, pick, skip_nodes, mark, forced=False, node=None):
    """Anchor paths to apply the rule to in this container, and the rule to apply
    there (the loose form when the network matched by place). (anchors, rule, reason)."""
    if pick:
        return [pick], rule, None
    res = match_container(container, rule, skip_nodes, mark, forced=forced, node=node)
    if res["status"] != EXACT:
        return None, rule, "%s: %s" % (res["status"], "; ".join(res["reasons"]))
    used = matcher.place_rule(rule) if res.get("place") else matcher.loose_rule(rule) if res.get("loose") else rule
    a_role = rule["match"]["roles"][0]["role"]
    return [inst[a_role] for inst in res["instances"]], used, None


def apply_rule(rule, containers, picks=None, label=None, mark=None, skip_nodes=None, forced=False, nodes=None):
    """Apply `rule` to the container paths in one undo group. Every instance
    of the rule in a container (e.g. each of three Blasts) gets the edit.

    picks:      {container path: anchor node path} for ambiguous containers the
                user resolved by hand (only that instance is edited).
    mark:       userData key set to "1" on each node a relative change was added
                to, inside the same undo group (a second Run skips them).
    skip_nodes: node paths the user edited by hand in the recording.
    forced:     the containers were picked by the user: one that does not fit by
                node type gets the edit at the same place (matcher.place_rule).
    nodes:      {path in `containers`: network}: that path is a node of the network, and
                only the matches that change it are edited.
    Returns {"applied": {container: [lines]}, "skipped": {container: reason}}.
    """
    picks = picks or {}
    report = {"applied": {}, "skipped": {}}
    adds = matcher.add_roles(rule)
    with hparms.category(hparms.rule_category(rule)), hou.undos.group(label or UNDO_LABEL % rule["name"]):
        for path in containers:
            node = path if nodes and path in nodes else None
            container = hou.node(nodes[path] if node else path)
            if container is None:
                report["skipped"][path] = "container not found"
                continue
            anchors, used, reason = _anchors_for(container, rule, picks.get(path), skip_nodes, mark, forced, node)
            if anchors is None:
                report["skipped"][path] = reason
                continue
            done, notes = [], []
            for anchor in anchors:
                roles, reason = _instance_roles(container, used, anchor)
                if roles is None:
                    notes.append(reason)
                    continue
                lines = [_ACTIONS[act["action"]](container, act, roles, used) for act in used["actions"]]
                if mark:
                    for r in adds:
                        if r in roles:
                            roles[r].setUserData(mark, "1")
                if len(anchors) > 1:
                    lines = ["[%s] %s" % (anchor.rsplit("/", 1)[-1], l) for l in lines]
                done += lines
            if done:
                report["applied"][path] = done + ["skipped " + n for n in notes]
            else:
                report["skipped"][path] = "; ".join(notes)
    return report


# ----------------------------------------------------------------- shelf script

_HERE = os.path.dirname(os.path.abspath(__file__))

_MAIN = r'''

# ---------------------------------------------------------------- run
def main():
    result = match_scene(RULE)
    print(format_dry_run(result))
    exact = result[EXACT]
    if hou.isUIAvailable():
        rows = [r for r in result["containers"] if r["status"] in (EXACT, AMBIGUOUS)]
        if not rows:
            hou.ui.displayMessage("Rule %s: nothing to change." % RULE["name"])
            return
        labels = []
        for r in rows:
            if r["status"] == EXACT:
                labels.append("%s   %s" % (r["container"], " / ".join(r["plan"])))
            else:
                labels.append("%s   AMBIGUOUS, would use %s: %s" % (
                    r["container"], r["roles"].get(RULE["match"]["roles"][0]["role"], "?"),
                    "; ".join(r["reasons"])))
        chosen = hou.ui.selectFromList(
            labels, default_choices=[i for i, r in enumerate(rows) if r["status"] == EXACT],
            message="%s\n%s\nPick the networks to change (one undo step)." % (RULE["name"], RULE["description"]),
            title="Macro rule: " + RULE["name"], column_header="Network", width=900, height=600)
        if not chosen:
            return
        targets, picks = [], {}
        for i in chosen:
            r = rows[i]
            targets.append(r["container"])
            if r["status"] == AMBIGUOUS:
                picks[r["container"]] = r["roles"].get(RULE["match"]["roles"][0]["role"])
    else:
        targets, picks = exact, {}
    report = apply_rule(RULE, targets, picks=picks)
    msg = "Rule %s: changed %d network(s), skipped %d, %d ambiguous left for you." % (
        RULE["name"], len(report["applied"]), len(report["skipped"]),
        len([p for p in result[AMBIGUOUS] if p not in report["applied"]]))
    for path, reason in report["skipped"].items():
        msg += "\n  skipped %s: %s" % (path, reason)
    print(msg)
    if hou.isUIAvailable():
        hou.ui.setStatusMessage(msg.splitlines()[0])
    return report


REPORT = main()
'''


def _inline(module_file):
    with open(os.path.join(_HERE, module_file), encoding="utf-8") as fh:
        lines = [l for l in fh.read().splitlines() if not l.rstrip().endswith("# inline:strip")]
    return "\n".join(lines)


def script_source(rule):
    """Source of a self-contained Python script that matches and applies `rule`
    (needs only hou): the rule as JSON plus this package's hparms, matcher and
    apply code."""
    parts = [
        '"""Macro rule %s: %s\n\nGenerated by macro_recorder/rule/apply.py. Self-contained: run it from a\n'
        'shelf tool or with hython. In Houdini it lists the matching networks (exact\n'
        'ones ticked, ambiguous ones unticked) and applies the rule to the ones you\n'
        'keep, in one undo step. In hython it applies to the exact matches only.\n"""\n'
        % (rule["name"], rule["description"]),
        "import contextlib\nimport json\nimport os\nimport re\n\nimport hou\n",
        "RULE = json.loads(%r)\n" % json.dumps(rule, sort_keys=True),
        "\n# ---------------------------------------------------------------- hparms",
        _inline("hparms.py"),
        "\nclass _Ns(object):\n    pass\n\nhparms = _Ns()\nfor _k, _v in list(globals().items()):\n"
        "    if callable(_v) or _k.isupper():\n        setattr(hparms, _k, _v)\n",
        "\n# ---------------------------------------------------------------- matcher",
        _inline("matcher.py"),
        "\nmatcher = _Ns()\nfor _k, _v in list(globals().items()):\n"
        "    if callable(_v) or _k.isupper():\n        setattr(matcher, _k, _v)\n",
        "\n# ---------------------------------------------------------------- apply",
        _inline("apply.py").split("# ----------------------------------------------------------------- shelf script")[0],
        _MAIN,
    ]
    return "\n".join(parts)


def export_script(rule, path, shelf=True):
    """Write the standalone script to `path` and, with shelf=True, a .shelf file
    next to it holding the same script as a tool. Returns the written paths."""
    src = script_source(rule)
    compile(src, path, "exec")  # syntax check before writing
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(src)
    written = [path]
    if shelf:
        shelf_path = os.path.splitext(path)[0] + ".shelf"
        tool = "macro_rule_" + rule["name"]
        body = src.replace("]]>", "]]]]><![CDATA[>")
        xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<shelfDocument>\n'
               '  <toolshelf name="%s" label="Macro Rules">\n    <memberTool name="%s"/>\n  </toolshelf>\n'
               '  <tool name="%s" label="%s" icon="BUTTONS_list_info">\n'
               '    <helpText><![CDATA[%s]]></helpText>\n'
               '    <script scriptType="python"><![CDATA[%s]]></script>\n  </tool>\n</shelfDocument>\n'
               % ("macro_rules_" + rule["name"], tool, tool, rule["name"].replace("_", " ").title(),
                  rule["description"].replace("]]>", ""), body))
        with open(shelf_path, "w", encoding="utf-8") as fh:
            fh.write(xml)
        written.append(shelf_path)
    return written
