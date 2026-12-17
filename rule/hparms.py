"""Parameter and node-type helpers shared by generalize, matcher and apply.

Values are compared and mapped as text "keys":
  menu   -> its token (e.g. "prims")
  toggle -> "0" or "1"
  int    -> "3", float -> "0.5", string -> the raw (unexpanded) string
"""

import contextlib
import re

import hou

CATEGORIES = {
    "Sop": hou.sopNodeTypeCategory,
    "Object": hou.objNodeTypeCategory,
}

# Where a temporary node of each category can be created to read its parameters:
# (parent path, container type to create there or None to create in the parent itself)
_TMP_PARENTS = {
    "Sop": ("/obj", "geo"),
    "Object": ("/obj", None),
    "Lop": ("/obj", "lopnet"),
    "Dop": ("/obj", "dopnet"),
    "Cop": ("/obj", "copnet"),
    "Cop2": ("/obj", "cop2net"),
    "Chop": ("/obj", "chopnet"),
    "Top": ("/obj", "topnet"),
    "Vop": ("/obj", "matnet"),
    "Driver": ("/out", None),
}

# The node category rules are read and applied in ("Sop" for SOP networks, "Lop"
# for Solaris, ...). Set per rule with `with category(...)`; single-threaded use.
_CURRENT = ["Sop"]


def _cat(category):
    return category or _CURRENT[-1]


@contextlib.contextmanager
def category(name):
    """Make `name` (e.g. "Lop") the default category of the helpers below."""
    _CURRENT.append(name or "Sop")
    try:
        yield
    finally:
        _CURRENT.pop()


def rule_category(rule):
    return ((rule or {}).get("match") or {}).get("category") or "Sop"


def category_object(name):
    cat = CATEGORIES.get(name)
    if cat is not None:
        return cat()
    return hou.nodeTypeCategories().get(name)


# ----------------------------------------------------------------- node paths in values
# A value that names a node of the edited network is stored with a placeholder,
# so each target gets the path of its own node: {{node:ROLE}} is the absolute
# path of ROLE's node, {{rel:ROLE}} the path relative to the node being set;
# ROLE "@net" is the network itself. Anything after it (e.g. /ty) stays.

PATH_PLACEHOLDER = re.compile(r"\{\{(node|rel):([^}]+)\}\}")


def fill_paths(text, node, roles, container):
    """Replace path placeholders in `text` for `node` (the node whose parameter
    is set). Raises KeyError for an unknown role."""
    if not isinstance(text, str) or "{{" not in text:
        return text

    def one(m):
        kind, role = m.group(1), m.group(2)
        target = container if role == "@net" else roles[role]
        return target.path() if kind == "node" else node.relativePathTo(target)
    return PATH_PLACEHOLDER.sub(one, text)


def placeholder_roles(text):
    return [m.group(2) for m in PATH_PLACEHOLDER.finditer(text or "")]

_SKIP_TEMPLATES = ("Folder", "FolderSet", "Separator", "Label", "Button")


class NoEquivalent(ValueError):
    """A source parameter value has no counterpart on the destination type."""


def short_type(name):
    """'Sop/blast' or 'blast::2.0' style names -> the bare type name."""
    name = (name or "").strip()
    if "/" in name:
        name = name.split("/", 1)[1]
    return name


def type_matches(node, type_name):
    """True when `node` is of `type_name` ('*' matches anything). Accepts the full
    name with namespace/version or the bare name component."""
    if type_name in ("*", ""):
        return True
    t = node.type()
    if t.name() == type_name:
        return True
    comps = t.nameComponents()  # (scope, namespace, name, version)
    return comps[2] == type_name


def find_type(type_name, category=None):
    """hou.NodeType or None (category: default the current one, see category())."""
    cat = category_object(_cat(category))
    return cat.nodeTypes().get(short_type(type_name)) if cat is not None else None


def parm_kind(parm):
    pt = parm.parmTemplate()
    t = pt.type().name()
    if t == "Menu":
        return "menu"
    if t == "Toggle":
        return "toggle"
    if t == "String":
        return "string"
    if t == "Int":
        return "int"
    if t == "Float":
        return "float"
    return "other"


def menu_tokens(parm):
    try:
        return list(parm.menuItems())
    except hou.OperationFailed:
        return []


def value_key(parm):
    """The text key of a parameter's current value (see module doc)."""
    kind = parm_kind(parm)
    if kind == "menu":
        return parm.evalAsString()
    if kind == "toggle":
        return "1" if parm.eval() else "0"
    if kind == "int":
        return str(parm.evalAsInt())
    if kind == "float":
        return repr(parm.evalAsFloat())
    if kind == "string":
        return parm.unexpandedString()
    return str(parm.eval())


def describe(parm):
    """Human-readable current value for dry runs: token(label) for menus."""
    kind = parm_kind(parm)
    if kind == "menu":
        tok = parm.evalAsString()
        try:
            label = parm.menuLabels()[parm.menuItems().index(tok)]
            return "%s (%s)" % (tok, label)
        except (ValueError, IndexError):
            return tok
    return repr(value_key(parm)) if kind == "string" else value_key(parm)


def number_text(x):
    """Short text for a number: 0.5, 2, -1.25 (no float noise like 0.30000000000000004)."""
    x = float("%.10g" % float(x))
    return str(int(x)) if x.is_integer() else repr(x)


def set_from_text(parm, text):
    """Set `parm` from a text value (menu token, label or index; 0/1; number;
    string). Raises ValueError when the text is not valid for the parameter."""
    kind = parm_kind(parm)
    text = "" if text is None else str(text)
    if kind == "menu":
        items = menu_tokens(parm)
        if text in items:
            parm.set(items.index(text))
            return
        labels = list(parm.menuLabels())
        if text in labels:
            parm.set(labels.index(text))
            return
        if text.isdigit():  # an index; may lie outside menuItems() (dynamic menus, set by index)
            parm.set(int(text))
            return
        raise ValueError("%r is not a token of menu %s %s" % (text, parm.name(), items))
    if kind == "toggle":
        low = text.strip().lower()
        if low in ("1", "on", "true", "yes"):
            parm.set(1)
        elif low in ("0", "off", "false", "no", ""):
            parm.set(0)
        else:
            parm.set(1 if float(low) else 0)
        return
    if kind == "int":
        parm.set(int(float(text)))
        return
    if kind == "float":
        parm.set(float(text))
        return
    parm.set(text)


def text_valid_for(parm, text):
    """Would set_from_text accept this text? (without changing the parm)"""
    kind = parm_kind(parm)
    if kind == "menu":
        items = menu_tokens(parm)
        return text in items or text in list(parm.menuLabels()) or text.isdigit()
    if kind == "toggle":
        if text.strip().lower() in ("1", "on", "true", "yes", "0", "off", "false", "no", ""):
            return True
    if kind in ("toggle", "int", "float"):
        try:
            float(text)
            return True
        except ValueError:
            return False
    return True


def mapped_text(src, value_map):
    """What text `src`'s current value becomes on the destination, or None to copy
    the value as is. Raises NoEquivalent when the map says there is none."""
    if not value_map:
        return None
    key = value_key(src)
    table = {str(e["from"]): str(e["to"]) for e in value_map}
    if key in table:
        if table[key] == "":
            raise NoEquivalent("%s = %s has no equivalent" % (src.name(), describe(src)))
        return table[key]
    if "*" in table:  # {"from": "*", "to": "*"}: any other value copies as it is
        return None
    raise NoEquivalent("%s = %s is not in the rule's value map %s"
                       % (src.name(), describe(src), sorted(table)))


def check_copy(src, dst_kind, dst_tokens, value_map):
    """Reason string if copying src to a parm of kind dst_kind would fail, else None."""
    try:
        text = mapped_text(src, value_map)
    except NoEquivalent as e:
        return str(e)
    if text is not None:
        return None
    if dst_kind == "menu" and parm_kind(src) == "menu" and value_key(src) not in dst_tokens:
        return "%s = %s has no matching token in %s" % (src.name(), describe(src), dst_tokens)
    return None


def copy_value(src, dst, value_map):
    """Copy src's value onto dst, through value_map when given. Expressions and
    keyframes are carried over when no value map applies."""
    text = mapped_text(src, value_map)
    if text is not None:
        set_from_text(dst, text)
        return
    try:
        keys = src.keyframes()
    except hou.OperationFailed:
        keys = ()
    if keys:
        dst.setKeyframes(keys)
        return
    try:
        expr = src.expression()
        lang = src.expressionLanguage()
    except hou.OperationFailed:
        expr = None
    if expr is not None:
        dst.setExpression(expr, lang)
        return
    sk, dk = parm_kind(src), parm_kind(dst)
    if sk == "menu" and dk == "menu":
        set_from_text(dst, src.evalAsString())
    elif sk == "string" or dk == "string":
        dst.set(src.unexpandedString() if sk == "string" else str(src.eval()))
    elif dk in ("int", "toggle", "menu"):
        dst.set(int(src.eval()))
    else:
        dst.set(src.eval())


def template_info(type_name, parm_name, category=None):
    """(kind, menu tokens) of a parameter, read from the node type's parameter
    templates without creating a node. ("", []) when unknown."""
    nt = find_type(type_name, category) if type_name not in ("", "*") else None
    if nt is None:
        return "", []
    group = nt.parmTemplateGroup()
    pt = group.find(parm_name)
    if pt is None and len(parm_name) > 1:
        pt = group.find(parm_name[:-1])  # tuple component, e.g. sizex -> size
    if pt is None:
        return "", []
    kind = {"Menu": "menu", "Toggle": "toggle", "String": "string",
            "Int": "int", "Float": "float"}.get(pt.type().name(), "other")
    tokens = list(pt.menuItems()) if kind == "menu" else []
    return kind, tokens


def parm_table(type_name, category=None):
    """{parm name: {label, kind, default, tokens, labels}} for a node type, read
    from a temporary node (created and destroyed with undos disabled)."""
    category = _cat(category)
    key = (category, short_type(type_name))
    if key in _TABLE_CACHE:
        return _TABLE_CACHE[key]
    if find_type(type_name, category) is None:
        raise KeyError("no %s node type %r" % (category, type_name))
    table = {}
    with hou.undos.disabler():
        root, net_type = _TMP_PARENTS.get(category, ("/obj", None))
        obj = hou.node(root)
        tmp_parent = obj.createNode(net_type, "__macro_rule_tmp") if net_type else None
        node = None
        try:
            parent = tmp_parent if tmp_parent is not None else obj
            node = parent.createNode(short_type(type_name))
            for p in node.parms():
                pt = p.parmTemplate()
                if pt.type().name() in _SKIP_TEMPLATES or pt.isHidden():
                    continue
                kind = parm_kind(p)
                entry = {"label": p.description(), "kind": kind, "default": value_key(p)}
                if kind == "menu":
                    entry["tokens"] = list(p.menuItems())
                    entry["labels"] = list(p.menuLabels())
                table[p.name()] = entry
            info = {"max_inputs": node.type().maxNumInputs(),
                    "outputs": max(1, len(node.outputNames()) if hasattr(node, "outputNames") else 1)}
            if node is not None and tmp_parent is None:
                node.destroy()
        finally:
            if tmp_parent is not None:
                tmp_parent.destroy()
    _TABLE_CACHE[key] = table
    _INFO_CACHE[key] = info
    return table


def type_info(type_name, category=None):
    """{max_inputs, outputs} of a node type."""
    category = _cat(category)
    parm_table(type_name, category)
    return _INFO_CACHE[(category, short_type(type_name))]


_TABLE_CACHE = {}
_INFO_CACHE = {}
