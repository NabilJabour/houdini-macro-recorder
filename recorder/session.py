"""Record one manual edit: snapshot at start(), snapshot again at stop(), diff.

    from recorder import session
    session.start()            # or start("/obj/geo1") to record one container
    ... edit the network by hand ...
    path = session.stop()      # -> $HIP/macro_recordings/<timestamp>.json

The recording file holds the metadata, both snapshots and the diff:
    {"format": "macro_recorder.recording", "root", "started", "stopped",
     "hip", "houdini_version", "before", "after", "diff"}

The start snapshot is also written to <out_dir>/.pending.json, so stop() still
works after the module is reloaded (e.g. by the shelf tool).
"""

import datetime
import json
import os

import hou

from . import diff as _diff
from . import snapshot as _snapshot

FORMAT = "macro_recorder.recording"
PENDING = ".pending.json"

_state = None  # {"root", "started", "before", "out_dir"}


def default_out_dir():
    hip = hou.text.expandString("$HIP") if hasattr(hou, "text") else hou.expandString("$HIP")
    return os.path.join(hip, "macro_recordings")


def is_recording():
    return _state is not None or os.path.exists(os.path.join(default_out_dir(), PENDING))


def start(root="/obj", out_dir=None):
    """Take the start snapshot of `root` (a container path or "/obj")."""
    global _state
    out_dir = out_dir or default_out_dir()
    os.makedirs(out_dir, exist_ok=True)
    now = datetime.datetime.now()
    before = _snapshot.take(root)
    _state = {"root": before["root"], "started": now.isoformat(timespec="seconds"),
              "stamp": now.strftime("%Y%m%d_%H%M%S"), "before": before, "out_dir": out_dir}
    with open(os.path.join(out_dir, PENDING), "w", encoding="utf-8") as fh:
        json.dump(_state, fh)
    return _state["root"]


def stop(out_dir=None):
    """Take the end snapshot, diff, write the recording; return its path."""
    global _state
    state = _state
    pending = os.path.join(out_dir or (state or {}).get("out_dir") or default_out_dir(), PENDING)
    if state is None:
        if not os.path.exists(pending):
            raise RuntimeError("Macro recorder: stop() without start()")
        with open(pending, encoding="utf-8") as fh:
            state = json.load(fh)
    after = _snapshot.take(state["root"])
    result = _diff.compute(state["before"], after)
    recording = {
        "format": FORMAT,
        "version": 1,
        "root": state["root"],
        "started": state["started"],
        "stopped": datetime.datetime.now().isoformat(timespec="seconds"),
        "hip": hou.hipFile.path(),
        "houdini_version": hou.applicationVersionString(),
        "diff": result,
        "before": state["before"],
        "after": after,
    }
    out_dir = state["out_dir"]
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, state["stamp"] + ".json")
    n = 1
    while os.path.exists(path):  # two recordings in the same second
        path = os.path.join(out_dir, "%s_%d.json" % (state["stamp"], n))
        n += 1
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(recording, indent=2, sort_keys=True, ensure_ascii=False))
        fh.write("\n")
    if os.path.exists(pending):
        os.remove(pending)
    _state = None
    return path


def cancel():
    """Drop a recording in progress without writing anything."""
    global _state
    out_dir = (_state or {}).get("out_dir") or default_out_dir()
    _state = None
    pending = os.path.join(out_dir, PENDING)
    if os.path.exists(pending):
        os.remove(pending)
