"""What each node the user picked stands for, and which engine repeats the edit on it.

    picker = targets.Picker(recording_dict, rule, why)   # rule None: `why` it has none
    for job in picker.jobs("/obj/sub2"): ...

A job is {"path", "engine", ...}:
  rule    the rule runs on the network `container` (`node`: only its matches
          that involve this node)
  mirror  the recorded edit is replayed with `path` in the place of `unit`
          (rule/mirror.py)

How a picked node is read, first that fits:
  - in SOPs, LOPs, DOPs... a node of another network stands for its network
    (a Blast dropped from geo7 is geo7)
  - a node next to the edited node, or next to one of the subnets around it,
    takes that one's place; else one of the same type at the same depth, else of
    the same type anywhere
  - a node that only holds others (a subnet full of GEOs) stands for those
"""

import hou

from . import derive, hparms, matcher, mirror

_LOOSE_NETS = ("obj", "mat", "matnet", "shop", "out", "ropnet")  # their nodes are independent of each other


class Picker:
    def __init__(self, recording, rule=None, why="", relative=False, mark=None):
        self.rule, self.why = rule, why
        self.cat = derive.recorded_category(recording)
        self.macro, self.home = None, None
        try:
            self.macro = mirror.Macro(recording, relative, **({"mark": mark} if mark else {}))
        except mirror.Unsupported as e:
            self.why = e.args[0]
        if rule is not None:
            self.home = self._home(recording)
        # at OBJ level one type (geo) is everything: a type rule would hit objects that were not dropped
        self.use_rule = rule is not None and self.cat != "Object"
        if self.macro is None and not self.use_rule:
            raise mirror.Unsupported(self.why)
        parents = {self.home} if self.home else {mirror.parent_of(u) for u in self.macro.units[:1]}
        nodes = self.macro.after if self.macro else {}
        loose = any((nodes.get(p) or {"type": p.strip("/")})["type"] in _LOOSE_NETS for p in parents)
        self.climbs = self.cat not in ("Object", "Driver") and not loose

    @staticmethod
    def _home(recording):
        """The network a rule was recorded in."""
        for o in recording["diff"]["operations"]:
            if o["op"] != "rename":
                p = (o.get("context") or {}).get("parent") or o.get("parent") or \
                    mirror.parent_of(o.get("node") or o.get("to"))
                return p
        return None

    def units(self):
        if self.macro is not None:
            return self.macro.units
        return [] if mirror.is_manager(self.home) else [self.home]

    def stands_for(self, node):
        """The node a dropped node stands for (the row in Targets), or None."""
        if node is None or mirror.is_manager(node.path()):
            return None
        parent = node.parent().path()
        if not self.climbs or parent == self.home or any(parent == mirror.parent_of(u) for u in self.units()):
            return node
        if matcher.child_category(node) == self.cat or node.type().category().name() != self.cat:
            return node
        net = node.parent()
        while net.type().category().name() == self.cat and not mirror.is_manager(net.path()):
            if any(net.path().count("/") == u.count("/") and net.type().name() == self.macro.entry(u)["type"]
                   for u in (self.units() if self.macro else ())):
                return net  # a SOP subnet like the recorded one
            net = net.parent()
        return None if mirror.is_manager(net.path()) else net

    def _unit_order(self, node, units=None):
        """Recorded units this node could stand for, best first."""
        path, t = node.path(), mirror._base_type(node.type().name())
        units = list(self.units()) if units is None else units
        kind = lambda u: mirror._base_type(self.macro.entry(u)["type"]) if self.macro else ""  # noqa: E731
        beside = [u for u in units if mirror.parent_of(u) == mirror.parent_of(path)]
        level = [u for u in units if kind(u) == t and u.count("/") == path.count("/")]
        same = [u for u in units if kind(u) == t]
        out = []
        for u in beside + level + same:
            if u not in out:
                out.append(u)
        return out

    def _try(self, node, units=None):
        """(job, reasons): job None when the node does not fit."""
        why, path = [], node.path()
        parent = node.parent().path()
        order = self._unit_order(node, units)
        if self.use_rule:
            if parent == self.home or (not self.climbs and node.type().category().name() == self.cat
                                       and matcher.child_category(node) != self.cat):
                return {"path": path, "engine": "rule", "container": parent, "node": path}, why
            wider = order and self.home in self.units() and order[0] != self.home and \
                mirror.inside(self.home, order[0])  # a holder of networks like the recorded one
            if matcher.child_category(node) == self.cat and not wider:
                return {"path": path, "engine": "rule", "container": path, "node": None}, why
        if self.macro is not None:
            for u in order:
                plan = self.macro.plan(u, node)
                if not plan.problems:
                    return {"path": path, "engine": "mirror", "unit": u, "plan": plan}, []
                why += [p for p in plan.problems if p not in why]
        return None, why

    def _within(self, node):
        """Jobs for the nodes inside a holder, from the outermost that fit."""
        jobs, level, units = [], [node], self.units()
        t = mirror._base_type(node.type().name())
        like = [k for k, u in enumerate(units) if self.macro and mirror._base_type(self.macro.entry(u)["type"]) == t]
        if like:  # a subnet like the recorded one that does not fit is no reason to edit just anything in it
            units = units[like[-1]:]
        while level and not jobs:
            kids = [c for n in level if not n.isLockedHDA() for c in n.children()]
            for c in sorted(kids, key=matcher._natural_key):
                if self.use_rule and matcher.child_category(c) == self.cat and (not like or self.home in units):
                    job = self._try(c, units)[0]
                elif self.macro is not None and self._unit_order(c, units) and mirror.parent_of(c.path()) != self.home:
                    job = self._try(c, units)[0]
                else:
                    job = None
                if job:
                    jobs.append(job)
            level = kids
        return jobs

    def jobs(self, path):
        """(jobs, reasons) for one picked node."""
        node = self.stands_for(hou.node(path))
        if node is None:
            return [], ["not a node this macro can edit"]
        job, why = self._try(node)
        if job:
            return [job], []
        inner = self._within(node)
        if inner:
            return inner, []
        return [], why or ["nothing here looks like the recorded %s" % (
            mirror.name_of(self.units()[0]) if self.units() else "network")]


def _result(path, status, reasons=(), notes=(), plan=()):
    return {"container": path, "container_type": "", "output_node": None, "candidates": [], "roles": {},
            "instances": [], "reasons": list(reasons), "notes": list(notes), "plan": list(plan), "status": status}


def match(picker, paths, skip_nodes=None, mark=None):
    """matcher.match_scene for picked nodes: one result per node or network that
    would change, plus "targets": {picked path: [results]}."""
    by_path, by_target, order = {}, {}, []
    skip_nodes = set(skip_nodes or ())
    with hparms.category(picker.cat):
        for p in paths:
            if hou.node(p) is None:
                continue
            jobs, why = picker.jobs(p)
            found = []
            for job in jobs or [None]:
                key = job["path"] if job else p
                r = by_path.get(key)
                if r is None:
                    if job is None:
                        r = _result(p, matcher.NO_MATCH, why)
                    elif job["engine"] == "rule":
                        r = matcher.match_container(hou.node(job["container"]), picker.rule, skip_nodes, mark,
                                                    forced=not job["node"], node=job["node"])
                        r["container"] = key
                    else:
                        r = _mirror_result(picker, job, skip_nodes)
                    r["job"] = job
                    by_path[key] = r
                    order.append(r)
                found.append(r)
            by_target[p] = found
    out = {"rule": picker.rule["name"] if picker.rule else "replay", "category": picker.cat, "containers": order,
           "not_networks": [p for p in paths if hou.node(p) is None], "pickable": [], "targets": by_target,
           "loose": [r["container"] for r in order if r.get("loose") and r["status"] != matcher.NO_MATCH],
           "place": [r["container"] for r in order if r.get("place") and r["status"] != matcher.NO_MATCH]}
    for status in (matcher.EXACT, matcher.AMBIGUOUS, matcher.NO_MATCH):
        out[status] = [r["container"] for r in order if r["status"] == status]
    return out


def _mirror_result(picker, job, skip_nodes):
    plan = job["plan"]
    if skip_nodes and job["path"] == job["unit"]:
        r = _result(job["path"], matcher.NO_MATCH, notes=["you edited it by hand in the recording, left as it is"])
        r["hand"] = True
        return r
    if plan.done:
        return _result(job["path"], matcher.NO_MATCH, notes=[plan.done])
    return _result(job["path"], matcher.EXACT)
