"""Repeat a recorded edit on nodes the user picked, at any network level.

The rules (derive / matcher / apply) look for a pattern inside one network. This
module is for the rest: objects in /obj, subnets and what is inside them, edits
that span several levels, new nodes with nodes inside, wires removed.

    m = mirror.Macro(recording_dict)           # raises Unsupported
    plan = m.plan(unit, hou.node("/obj/sub2")) # nothing changed yet
    if not plan.problems and not plan.done:
        m.apply(plan)

A "unit" is a node of the recording that holds the whole edit: the edited node
itself, the subnet it sits in, the subnet around that one... (Macro.units, the
smallest first). The picked node takes the place of one unit, and every recorded
node below the unit is found below the picked node: by name, else as the only
node of its type, else by its wiring. When a node has no clear counterpart the
target is reported and left alone.
"""

import posixpath
import re

import hou

from recorder import snapshot
from . import apply as rule_apply
from . import derive, hparms

FLAGS = {"display": "Display", "render": "Render", "bypass": "Bypass", "template": "Template"}


class Unsupported(ValueError):
    """The recording cannot be repeated this way (args[0] says why)."""


class Plan:
    def __init__(self, unit, target):
        self.unit, self.target = unit, target
        self.nodes = {}      # recorded path -> hou.Node (existing nodes)
        self.problems = []   # why the target does not fit
        self.done = ""       # why there is nothing left to do


def parent_of(path):
    return path.rsplit("/", 1)[0] or "/"


def name_of(path):
    return path.rsplit("/", 1)[-1]


def is_manager(path):
    """/obj, /mat, /out, /stage...: they hold targets, they are not targets."""
    return path.count("/") <= 1


def inside(path, root):
    return path == root or path.startswith(root + "/")


def _common(paths):
    split = [p.split("/") for p in paths]
    out = []
    for parts in zip(*split):
        if len(set(parts)) > 1:
            break
        out.append(parts[0])
    return "/".join(out) or "/"


def _base_type(name):
    """'ns::mountain::2.0' -> 'ns::mountain' (versions of a type count as the same)."""
    return re.sub(r"::[0-9.]+$", "", hparms.short_type(name))


def _bare(name):
    return re.sub(r"\d+$", "", name)


def _locked(node):
    return node.isLockedHDA() or node.isInsideLockedHDA()


class Macro:
    def __init__(self, recording, relative=False, mark="macro_recorder_replay"):
        self.relative, self.mark = relative, mark
        self.ops = (recording.get("diff") or {}).get("operations") or []
        self.before, self.after = derive._nodes(recording.get("before")), derive._nodes(recording.get("after"))
        if not self.before or not self.after:
            raise Unsupported("the recording has no snapshots")
        # snapshots before version 2 wrote the subnet input one too low
        self.first_input = 1 if (recording.get("after") or {}).get("version", 1) < 2 else 0
        self.renamed = [(o["from"], o["node"]) for o in self.ops if o["op"] == "rename"]
        self.created = {o["node"]: o for o in self.ops if o["op"] == "create_node"}
        self.new_tops = [c for c in self.created if parent_of(c) not in self.created]
        self.deleted = {self._to_after(o["node"]): o for o in self.ops if o["op"] == "delete_node"}
        # edits of nodes that were there before the recording
        self.parms = [o for o in self.ops if o["op"] == "set_parm" and o["node"] not in self.created]
        self.flags = [o for o in self.ops if o["op"] == "set_flag" and o["node"] not in self.created
                      and o["flag"] in FLAGS]
        self.wires = [o for o in self.ops if o["op"] in ("connect", "disconnect") and o["to"] not in self.created]
        if not (self.created or self.deleted or self.parms or self.flags or self.wires):
            raise Unsupported("nothing to repeat (a rename alone is not repeated)")
        for o in self.ops:
            if o["op"] == "set_parm" and "keyframes" in o:
                raise Unsupported("keyframes were set (not supported yet)")
        self.units = self._units()
        self.replaces = {}  # created path -> deleted path it took the place of
        for c in self.new_tops:
            for r in (self.created[c].get("context") or {}).get("replaces", []):
                d = self._to_after(r["path"])
                if d in self.deleted and d not in self.replaces.values():
                    self.replaces[c] = d
                    break

    # ------------------------------------------------------------- recorded side

    def _to_after(self, path):
        """A path of the start snapshot, with the renames of the recording."""
        for old, new in sorted(self.renamed, key=lambda r: -len(r[0])):
            if inside(path, old):
                return new + path[len(old):]
        return path

    def _to_before(self, path):
        for old, new in sorted(self.renamed, key=lambda r: -len(r[1])):
            if inside(path, new):
                return old + path[len(new):]
        return path

    def entry(self, path):
        """Snapshot entry of a recorded node, before the edit when it existed."""
        return self.before.get(self._to_before(path)) or self.after.get(path)

    def structural(self):
        return bool(self.created or self.deleted)

    def _units(self):
        edited = {o["node"] for o in self.parms + self.flags} | {o["to"] for o in self.wires} | set(self.deleted)
        homes = {parent_of(c) for c in self.new_tops}
        if not edited:  # only new nodes: the one existing node they are wired to stands for the edit
            fed = {i["node"] for c in self.new_tops for i in self.after[c]["inputs"]
                   if i.get("node") and i["node"] not in self.created}
            if len(fed) == 1:
                edited = fed
        if edited:
            top = _common(sorted(edited))
            if any(not inside(h, top) and h != parent_of(top) for h in homes):
                top = _common(sorted({top} | homes))
        else:
            top = _common(sorted(homes))
        if is_manager(top):
            names = ", ".join(sorted(name_of(p) for p in edited)[:4])
            if not edited:
                raise Unsupported("the new node is not wired to anything in %s, so there is no node to repeat it on; "
                                  "wire it, or create it inside a subnet" % top)
            raise Unsupported("the recording edits several nodes of %s (%s); record it on one of them, or inside "
                              "one subnet" % (top, names))
        out = []
        while not is_manager(top):
            out.append(top)
            top = parent_of(top)
        return out

    def edited(self, plan):
        """Existing nodes of the target an apply changes, as paths."""
        paths = {o["node"] for o in self.parms + self.flags} | {o["to"] for o in self.wires} | set(self.deleted)
        return {plan.nodes[p].path() for p in paths if plan.nodes.get(p) is not None}

    def _texts(self):
        """(node, text) of every recorded value that may name a node."""
        for o in self.ops:
            if o["op"] == "set_parm":
                t = o.get("expression") if "expression" in o else o.get("value")
                if isinstance(t, str):
                    yield o["node"], t

    def _refs(self, text, node):
        """(match, recorded node, rest of the path, is relative) for each node named in `text`."""
        for m in derive._PATH_IN_TEXT.finditer(text):
            c = m.group(0).rstrip("/")
            if not c or c in (".", ".."):
                continue
            rel = not c.startswith("/")
            full = posixpath.normpath(posixpath.join(node, c) if rel else c)
            head = full
            while head.count("/") > 1 and head not in self.after:
                head = parent_of(head)
            if head in self.after:
                yield m, head, full[len(head):], rel

    def _needed(self, unit):
        need = {o["node"] for o in self.parms + self.flags} | {o["to"] for o in self.wires} | set(self.deleted)
        need |= {parent_of(c) for c in self.new_tops}
        need |= {o["from"] for o in self.wires if o["op"] == "connect" and o.get("from")}
        need |= {i["node"] for c in self.new_tops for i in self.after[c]["inputs"] if i.get("node")}
        need |= {ref for node, text in self._texts() for _m, ref, _t, _r in self._refs(text, node)}
        return sorted((p for p in need if inside(p, unit) and p not in self.created),
                      key=lambda p: (p.count("/"), p))

    # ------------------------------------------------------------- target side

    def _counterpart(self, path, parent):
        """The child of `parent` that plays the part of the recorded node `path`. (node, problem)."""
        e = self.entry(path)
        want, label = _base_type(e["type"]), hparms.short_type(e["type"])
        kids = [c for c in parent.children() if _base_type(c.type().name()) == want
                and not (c.userData(self.mark) or "").startswith("new:")]
        named = [c for c in kids if c.name() == e["name"]]
        if named:
            return named[0], None
        if not kids:
            return None, "no %s in %s (for %s)" % (label, parent.path(), e["name"])
        if len(kids) > 1:
            close = [c for c in kids if _bare(c.name()) == _bare(e["name"])]
            kids = close or kids
        if len(kids) > 1:
            kids = [c for c in kids if self._wiring(c) == self._recorded_wiring(path)] or kids
        if len(kids) > 1:
            return None, "several %s nodes in %s could be %s (%s)" % (
                label, parent.path(), e["name"], ", ".join(c.name() for c in kids[:5]))
        return kids[0], None

    @staticmethod
    def _wiring(node):
        ins = sorted((c.inputIndex(), _base_type(c.inputNode().type().name())
                      if c.inputNode() and c.subnetIndirectInput() is None else "")
                     for c in node.inputConnections())
        outs = sorted((c.inputIndex(), _base_type(c.outputNode().type().name()))
                      for c in node.outputConnections() if c.outputNode())
        return ins, outs

    def _recorded_wiring(self, path):
        p = self._to_before(path)
        t = lambda q: _base_type(self.before[q]["type"]) if q in self.before else ""  # noqa: E731
        ins = sorted((i["index"], t(i.get("node"))) for i in self.before[p]["inputs"])
        outs = sorted((i["index"], t(q)) for q, n in self.before.items() for i in n["inputs"] if i.get("node") == p)
        return ins, outs

    def plan(self, unit, target):
        """What a Run would do with `target` in the place of `unit`."""
        plan = Plan(unit, target)
        plan.nodes[unit] = target

        def find(path):
            if path in plan.nodes:
                return plan.nodes[path]
            parent = find(parent_of(path))
            if parent is None:
                return None
            node, why = self._counterpart(path, parent)
            if node is None:
                if why not in plan.problems:
                    plan.problems.append(why)
            elif node in plan.nodes.values():
                plan.problems.append("%s would stand for two recorded nodes" % node.path())
                node = None
            plan.nodes[path] = node
            return node

        marked = target.userData(self.mark) is not None
        if marked and self.structural() and (not self.created or self._has_marked(target)):
            plan.done = "already got this macro"
            return plan
        for p in self._needed(unit):
            find(p)
        if plan.problems:
            return plan

        for c in self.new_tops:
            home = plan.nodes.get(parent_of(c)) or target.parent()
            if hparms.category_object(self.after[c]["category"]) != home.childTypeCategory():
                plan.problems.append("%s cannot hold a %s" % (home.path(), hparms.short_type(self.after[c]["type"])))
            elif _locked(home):
                plan.problems.append("%s is a locked asset" % home.path())
        for node in {n for n in plan.nodes.values() if n is not None}:
            if node.isInsideLockedHDA():
                plan.problems.append("%s is inside a locked asset" % node.path())
        for o in self.parms:
            node = plan.nodes[o["node"]]
            if node.parm(o["parm"]) is None and node.parmTuple(o["parm"]) is None and \
                    not self._multiparm_child(o):
                plan.problems.append("%s has no parameter %s" % (node.path(), o["parm"]))
        for o in self.wires:
            node = plan.nodes[o["to"]]
            if o["op"] == "connect" and o["to_input"] >= node.type().maxNumInputs():
                plan.problems.append("%s has no input %d" % (node.path(), o["to_input"]))
        if plan.problems:
            return plan
        if self.relative and any(plan.nodes[o["node"]].userData(self.mark) is not None for o in self.parms
                                 if self._delta(o) is not None):
            plan.done = "already got this relative change from an earlier Run"
        elif self._nothing_left(plan):
            plan.done = "already has it"
        return plan

    def _multiparm_child(self, op):
        """A parameter that shows up once the recorded multiparm count is set."""
        return any(o["node"] == op["node"] and o.get("multiparm") for o in self.parms)

    def _has_marked(self, target):
        homes = [target] + ([target.parent()] if target.parent() is not None else [])
        value = "new:" + target.userData(self.mark)
        for home in homes:
            for n in (home.allSubChildren(recurse_in_locked_nodes=False) if home is target else home.children()):
                if n is not target and n.userData(self.mark) == value:
                    return True
        return False

    def _nothing_left(self, plan):
        if self.deleted:
            return False
        for c in self.new_tops:  # the same node, by name and type, already wired the same way
            home = plan.nodes.get(parent_of(c)) or plan.target.parent()
            e = self.after[c]
            twin = home.node(e["name"])
            if inside(c, plan.unit) is False or twin is None or \
                    _base_type(twin.type().name()) != _base_type(e["type"]):
                return False
            plan.nodes[c] = twin
        try:
            for c in self.new_tops:
                twin = plan.nodes[c]
                for i in self.after[c]["inputs"]:
                    if self._source_now(twin, i["index"]) != self._source(plan, i, twin):
                        return False
                for name, e in self.after[c]["parms"].items():
                    if not self._same_value(plan, twin, dict(e, node=c, parm=name)):
                        return False
            for o in self.parms:
                if self._delta(o) is not None or not self._same_value(plan, plan.nodes[o["node"]], o):
                    return False
            for o in self.wires:
                node = plan.nodes[o["to"]]
                want = self._source(plan, self._wire_input(o), node) if o["op"] == "connect" else None
                if self._source_now(node, o["to_input"]) != want:
                    return False
            for o in self.flags:
                node = plan.nodes[o["node"]]
                if self._flag_applies(node, o["flag"], o["value"]) and \
                        node.isGenericFlagSet(getattr(hou.nodeFlag, FLAGS[o["flag"]])) != bool(o["value"]):
                    return False
            return True
        finally:
            for c in self.new_tops:
                plan.nodes.pop(c, None)

    def _same_value(self, plan, node, op):
        parm = node.parm(op["parm"])
        if parm is None:
            return False
        if op.get("revert_to_default"):
            return parm.isAtDefault()
        want = {k: op[k] for k in ("expression", "language", "value", "token") if k in op}
        for k in ("expression", "value"):
            if isinstance(want.get(k), str):
                want[k] = self._translate(plan, want[k], op["node"], node)
        have = {k: v for k, v in snapshot._parm_entry(parm).items() if k in want or k == "expression"}
        return have == want

    # ------------------------------------------------------------- wires

    @staticmethod
    def _wire_input(op):
        i = {"node": op.get("from"), "output": op.get("from_output", 0), "index": op["to_input"]}
        if "from_subnet_input" in op:
            i["subnet_input"] = op["from_subnet_input"]
        return i

    @staticmethod
    def _source_now(node, index):
        """What feeds an input now: (node or subnet input, output index) or None."""
        for c in node.inputConnections():
            if c.inputIndex() == index:
                if c.subnetIndirectInput() is not None:  # first: inputNode() is then the node outside the subnet
                    return c.subnetIndirectInput(), 0
                return c.inputNode(), c.outputIndex()
        return None

    def _source(self, plan, inp, node):
        """Where a recorded input comes from for this target, as (item, output index) or None."""
        if "subnet_input" in inp:
            items = node.parent().indirectInputs()
            k = inp["subnet_input"] + self.first_input
            return (items[k], 0) if 0 <= k < len(items) else None
        src = inp.get("node")
        if not src:
            return None
        if plan.nodes.get(src) is not None:
            return plan.nodes[src], inp["output"]
        own = self._own_input(plan, src)
        if own is not None:
            return own[0]
        outer = hou.node(src)  # a node outside the unit, shared by every target (e.g. one master null)
        if outer is not None and outer.parent() == node.parent():
            return outer, inp["output"]
        return None

    def _own_input(self, plan, src):
        """[source] when `src` fed the unit before the edit: each target keeps its own parent there."""
        e = self.before.get(self._to_before(plan.unit))
        for i in (e or {}).get("inputs", []):
            if i.get("node") and self._to_after(i["node"]) == src:
                return [plan.inputs.get(i["index"]) if hasattr(plan, "inputs")
                        else self._source_now(plan.target, i["index"])]
        return None

    # ------------------------------------------------------------- values

    def _translate(self, plan, text, src_node, node):
        """`text` with the recorded nodes it names replaced by this target's own."""
        parts, last = [], 0
        for m, ref, tail, rel in self._refs(text, src_node):
            to = plan.nodes.get(ref)
            if to is None:
                own = self._own_input(plan, ref)
                to = own[0][0] if own and own[0] and isinstance(own[0][0], hou.Node) else None
            if to is None or ref == src_node:
                continue
            raw = m.group(0).rstrip("/")
            parts += [text[last:m.start()], (node.relativePathTo(to) if rel else to.path()) + tail]
            last = m.start() + len(raw)
        return "".join(parts) + text[last:]

    def _delta(self, op):
        """The number to add in relative mode, or None (the value is copied)."""
        new = op.get("value")
        if not self.relative or "expression" in op or isinstance(new, bool) or not isinstance(new, (int, float)) \
                or "token" in op:
            return None
        with hparms.category(self.entry(op["node"])["category"]):
            old = derive._old_number(self.entry(op["node"]), op["parm"])
        return None if old is None else float(new) - old

    def _set(self, plan, node, op):
        parm = node.parm(op["parm"])
        label = "%s.%s" % (node.name(), op["parm"])
        if op.get("revert_to_default"):
            parm.revertToDefaults()
            return "reverted %s to its default" % label
        if "expression" in op:
            text = self._translate(plan, op["expression"], op["node"], node)
            parm.deleteAllKeyframes()
            parm.setExpression(text, hou.exprLanguage.Python if op.get("language") == "python"
                               else hou.exprLanguage.Hscript)
            return "set %s = `%s`" % (label, text)
        value = op.get("value")
        parm.deleteAllKeyframes()
        if isinstance(value, dict) and "ramp" in value:
            r = value["ramp"]
            parm.set(hou.Ramp([getattr(hou.rampBasis, b) for b in r["basis"]], r["keys"], r["values"]))
            return "set the ramp %s" % label
        if "token" in op:
            hparms.set_from_text(parm, op["token"])
            return "set %s = %s" % (label, op["token"])
        if isinstance(value, str):
            value = self._translate(plan, value, op["node"], node)
        parm.set(value)
        return "set %s = %s" % (label, value)

    def _set_all(self, plan, jobs):
        """[(node, op)] in passes: a multiparm count first makes its entries appear."""
        lines, jobs = [], sorted(jobs, key=lambda j: not j[1].get("multiparm"))
        while jobs:
            left = []
            for node, op in jobs:
                if node.parm(op["parm"]) is None:
                    left.append((node, op))
                else:
                    lines.append(self._set(plan, node, op))
            if len(left) == len(jobs):
                lines += ["left %s.%s: no such parameter here" % (n.name(), o["parm"]) for n, o in left]
                break
            jobs = left
        return lines

    # ------------------------------------------------------------- apply

    @staticmethod
    def _flag_applies(node, flag, on):
        """In SOPs, LOPs... the display flag goes off by going on somewhere else."""
        f = getattr(hou.nodeFlag, FLAGS[flag])
        return node.isFlagWritable(f) and (on or flag not in ("display", "render")
                                           or node.type().category() == hou.objNodeTypeCategory())

    def _set_flag(self, node, flag, on):
        f = getattr(hou.nodeFlag, FLAGS[flag])
        if self._flag_applies(node, flag, on) and node.isGenericFlagSet(f) != bool(on):
            node.setGenericFlag(f, bool(on))
            return True
        return False

    def _create(self, plan, path, home):
        """A recorded new node and everything inside it."""
        e = self.after[path]
        node = home.createNode(e["type"], e["name"])
        plan.nodes[path] = node
        self._fill(plan, path, node)
        return node

    def _fill(self, plan, path, node):
        """Make the inside of a new node like the recorded one (its type may come with nodes inside)."""
        if _locked(node):
            return
        want = {p: self.after[p] for p in self.created if parent_of(p) == path}
        have = {c.name(): c for c in node.children()}
        by_name = {e["name"]: p for p, e in want.items()}
        for name, child in have.items():
            p = by_name.get(name)
            if p is None or child.type().name() != want[p]["type"]:
                child.destroy()
                continue
            plan.nodes[p] = child
            for parm in child.parms():
                if parm.name() not in want[p]["parms"] and not parm.isLocked() and not parm.isAtDefault() and \
                        parm.parmTemplate().type().name() not in snapshot._SKIP_PARM_TYPES:
                    parm.revertToDefaults()
            self._fill(plan, p, child)
        for p in sorted(want):
            if p not in plan.nodes:
                self._create(plan, p, node)

    def _place(self, plan, path, node):
        """Next to the counterpart of a neighbour, at the recorded distance."""
        pos = hou.Vector2(self.after[path]["position"])
        near = [i["node"] for i in self.after[path]["inputs"] if i.get("node")]
        near += [q for q, n in self.after.items() if any(i.get("node") == path for i in n["inputs"])]
        near.append(plan.unit)
        for q in near:
            there = plan.nodes.get(q)
            if there is not None and q in self.after and q not in self.created and there.parent() == node.parent():
                node.setPosition(there.position() + pos - hou.Vector2(self.after[q]["position"]))
                return
        node.setPosition(pos)

    def apply(self, plan):
        """Change the scene as planned (call inside an undo group). Returns text lines."""
        target, lines = plan.target, []
        plan.inputs = {c.inputIndex(): self._source_now(target, c.inputIndex()) for c in target.inputConnections()}
        homes = {c: plan.nodes.get(parent_of(c)) or target.parent() for c in self.new_tops}

        # settings the user carried over to a node that takes another one's place: each target keeps its own
        kept = {}
        for c, d in self.replaces.items():
            for name, e in self.after[c]["parms"].items():
                parm = plan.nodes[d].parm(name)
                if parm is not None and self.deleted[d]["parms"].get(name) == e:
                    kept[(c, name)] = snapshot._parm_entry(parm)

        for c in self.new_tops:
            node = self._create(plan, c, homes[c])
            self._place(plan, c, node)
            lines.append("created %s (%s)" % (node.name(), hparms.short_type(self.after[c]["type"])))
        jobs = []
        for p in self.created:
            node = plan.nodes.get(p)
            if node is None:
                continue
            if parent_of(p) in self.created:
                node.setPosition(hou.Vector2(self.after[p]["position"]))
            for name, e in self.after[p]["parms"].items():
                if "error" not in e:
                    own = kept.get((p, name))
                    jobs.append((node, dict(own or e, node=p, parm=name)))
        made = self._set_all(plan, jobs)
        lines += [l for l in made if l.startswith("left ")]

        plain = []
        for o in self.parms:
            node, delta = plan.nodes[o["node"]], self._delta(o)
            if delta is None:
                plain.append((node, o))
            else:
                lines.append(rule_apply._add_to_parm(node, node.parm(o["parm"]), hparms.number_text(delta)))
        lines += self._set_all(plan, plain)

        for p in self.created:
            node = plan.nodes.get(p)
            if node is None:
                continue
            want = {i["index"]: i for i in self.after[p]["inputs"]}
            for c in node.inputConnections():
                if c.inputIndex() not in want:
                    node.setInput(c.inputIndex(), None)
            for idx, i in sorted(want.items()):
                self._wire(node, idx, self._source(plan, i, node))
        for o in self.wires:
            node = plan.nodes[o["to"]]
            src = self._source(plan, self._wire_input(o), node) if o["op"] == "connect" else None
            self._wire(node, o["to_input"], src)
            lines.append("connected %s -> %s input %d" % (src[0].name() if isinstance(src[0], hou.Node) else
                                                         "the subnet input", node.name(), o["to_input"]) if src
                         else "disconnected input %d of %s" % (o["to_input"], node.name()))

        for d in self.deleted:
            node = plan.nodes[d]
            new = next((plan.nodes[c] for c, r in self.replaces.items() if r == d), None)
            src = (new, 0) if new is not None else self._source_now(node, 0)
            for c in node.outputConnections():  # consumers the recorded network did not have
                if c.outputNode() is not None:
                    self._wire(c.outputNode(), c.inputIndex(), src)
            lines.append("deleted %s" % node.name())
            if node == target:
                target = None
            node.destroy()

        for p in self.created:
            node = plan.nodes.get(p)
            if node is not None:
                for flag, on in self.after[p]["flags"].items():
                    if flag in FLAGS:
                        self._set_flag(node, flag, on)
        for o in self.flags:
            node = plan.nodes[o["node"]]
            if self._set_flag(node, o["flag"], o["value"]):
                lines.append("%s: %s flag %s" % (node.name(), o["flag"], "on" if o["value"] else "off"))

        # what a second Run checks (undone with the rest)
        if self.structural() or self.relative:
            stamp = target.path() if target is not None else "1"
            if target is not None:
                target.setUserData(self.mark, stamp)
            for o in self.parms:
                if self._delta(o) is not None:
                    plan.nodes[o["node"]].setUserData(self.mark, stamp)
            for c in self.new_tops:
                plan.nodes[c].setUserData(self.mark, "new:" + stamp)
        return lines

    @staticmethod
    def _wire(node, index, src):
        if src is None or src[0] is None:
            if any(c.inputIndex() == index for c in node.inputConnections()):
                node.setInput(index, None)
        else:
            node.setInput(index, src[0], src[1])
