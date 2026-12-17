"""Install the Macro Recorder in Houdini: writes a Houdini package that points
at this folder, loads the shelf now and opens the panel.

In Houdini, Windows > Python Shell, paste (with your path):

    import runpy; runpy.run_path(r"/path/to/macro_recorder/install.py")

The package file goes to $HOUDINI_USER_PREF_DIR/packages/macro_recorder.json,
so the "Macro Recorder" shelf loads by itself in every later session. To
uninstall, delete that file and the "Macro Recorder" shelf tab.
"""

import json
import os

import hou

ROOT = os.path.dirname(os.path.abspath(__file__))
PACKAGE_NAME = "macro_recorder.json"


def write_package(root=ROOT, pkg_dir=None):
    """Write the package file; returns its path."""
    pkg_dir = pkg_dir or os.path.join(hou.text.expandString("$HOUDINI_USER_PREF_DIR"), "packages")
    os.makedirs(pkg_dir, exist_ok=True)
    path = os.path.join(pkg_dir, PACKAGE_NAME)
    data = {
        "env": [{"MACRO_RECORDER_ROOT": root.replace("\\", "/")}],
        "hpath": "$MACRO_RECORDER_ROOT",
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=4)
    return path


def load_shelf(root=ROOT):
    """Load the shelf in this session and add its tab to the shelf bar."""
    os.environ["MACRO_RECORDER_ROOT"] = root
    hou.putenv("MACRO_RECORDER_ROOT", root)
    shelf_file = os.path.join(root, "toolbar", "macro_recorder.shelf")
    hou.shelves.loadFile(shelf_file)
    shelf = hou.shelves.shelves().get("macro_recorder")
    if shelf is None:
        raise RuntimeError("macro_recorder shelf not found in %s" % shelf_file)
    if hou.isUIAvailable():
        sets = hou.ui.shelfDock().shelfSets()
        if sets and shelf not in sets[0].shelves():
            sets[0].setShelves(sets[0].shelves() + (shelf,))
    return shelf


def main():
    pkg = write_package()
    print("Macro Recorder: package written to %s" % pkg)
    load_shelf()
    print("Macro Recorder: shelf tab 'Macro Recorder' added.")
    if hou.isUIAvailable():
        exec(hou.shelves.tool("macro_recorder_panel").script(), {"hou": hou, "__name__": "__main__"})


if __name__ in ("__main__", "<run_path>"):
    main()
