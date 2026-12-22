# Macro Recorder for Houdini

Do an edit once by hand, and repeat it on every similar network of the scene.

You have 30 GEOs, and in each one you need to replace `blast1` with a Delete, keep its group and wire it back. Press **Record**, do it in one GEO, press **Stop**, drag the other GEOs into **Targets**, press **Run**: the 29 get the same edit, each with its own settings, in **one undo step**.

![Record one edit, Run, every similar network gets it](docs/images/macro_recorder_demo.webp)

*20 GEOs need a Subdivide and a Mountain. Record, add them in one GEO, Stop, then select the other 19 GEOs and drag them into Targets. Run: the 19 others get it, in one undo step. [Video (MP4)](docs/videos/macro_recorder_demo.mp4)*

The recorder does not replay your clicks. It looks at what changed in the network (nodes, wires, parameters, flags), turns that into a rule ("the Blast that feeds the output: replace it with a Delete, carry its group over") and finds every node in the scene that fits the rule.

## What it can repeat

- **Swap a node** for another type, carrying settings over even when the parameters differ (Blast `negate` toggle → Delete `negate` menu, `grouptype` → `entity`...).
- **Insert nodes** between two existing ones, or a chain of new nodes.
- **Delete nodes**, rewire, change **display / render / bypass / template** flags.
- **Change parameters** on several nodes at once: values, menus, expressions (`$F * 10`).
- **Relative changes**: `ty + 0.5` on top of each network's own value instead of the same value everywhere.
- **Node paths** in values follow each network: an Object Merge pointing at `/obj/geo1/OUT` becomes `/obj/geo7/OUT` in geo7, `ch("../toy1/ty")` refers to each network's own toy, whatever it is called.
- **Several matches per network**: a GEO with three Blasts gets the edit three times.
- **Appended at the end**: nodes you add after a network's output node go after the output node of every other network, whatever node type ends it (a rubber toy, a pig head, a File SOP...).
- **Every level**: objects in `/obj`, OBJ subnets and what is inside them (nested too), SOP networks and SOP subnets, Solaris LOPs, DOPs, COPs, CHOPs, TOPs, materials in `/mat`, ROPs in `/out`.
- **Edits across levels**: move a subnet, hide an object in it and change a SOP inside that object, all in one macro.
- **New nodes with nodes inside**: a new GEO, subnet or camera is recreated with its contents.

## Requirements

- Houdini 22.0 (tested, Windows). Earlier versions with Python 3 and PySide6 (20.5+), Linux and macOS may work but are not tested yet.
- Nothing else: pure Python on Houdini's own API, no extra packages, no GPU, no network.

## Install

1. Download or clone this repository anywhere, e.g. `D:/tools/macro_recorder`.
2. In Houdini, open **Windows > Python Shell** and run (with your path):

   ```python
   import runpy; runpy.run_path(r"D:/tools/macro_recorder/install.py")
   ```

   This writes `$HOUDINI_USER_PREF_DIR/packages/macro_recorder.json`, adds a **Macro Recorder** shelf tab and opens the panel. From then on the shelf is there in every session.

To uninstall, delete `packages/macro_recorder.json` in your Houdini preferences folder and remove the shelf tab (right-click > **Remove Tab**; "Delete Shelf" would delete the shelf file itself).

## Use

![The Macro Recorder panel](docs/images/panel.png)

The shelf tool opens it as a floating window. To dock it in your layout instead, open a pane tab's **+** menu and pick **Macro Recorder** (a Python Panel).

1. **Record**, then make the edit **once** by hand, the way you want it everywhere.
2. **Stop**. The log lists what was recorded.
3. **Drop** what to change into **Targets**: select GEOs, subnets, objects or nodes in the Network Editor and drag them in, or select them and press **Add selected**.
4. **Run**. The nodes in Targets get the edit, in one undo step: **Ctrl+Z** undoes the whole run. The log lists what changed, and why a network was left alone (won't fit, ambiguous, already done).

The nodes you edited by hand are never edited again, and running a macro twice never doubles it (no second Delete, no second `+ 0.5`).

**Targets.** Run only touches what you drop into **Targets**; nothing is picked for you. What a dropped node stands for:

| You edited | Drop | What changes |
| --- | --- | --- |
| SOPs in a GEO | another GEO, or any node in it | that GEO |
| SOPs in a GEO | another node of the same GEO | that node only |
| an object, a material or a ROP | another object, material or ROP | that node only |
| something inside an OBJ subnet | another subnet | the same node inside it |
| anything | a subnet holding several GEOs or subnets like the edited one | each of them |

Inside a dropped subnet, each node you edited is looked up by name, else as the only node of its type, else by its wiring. If two nodes could be the one, that target is left alone and the log says why.

Each row says what Run would do there: fits, fits after its output, same place (built differently), has it already, edited by hand, won't fit (the reason is in the tooltip). **×** removes a row, **Clear** empties the list, and a new **Record** starts with an empty list.

**Macro library.** The **Macro** list at the top holds the last recording and your saved macros. **Save...** keeps the last recording under a name; **Delete** removes a saved one. Saved macros work in any scene and any session. They live in `$HOUDINI_USER_PREF_DIR/macro_recorder/library`; set `MACRO_RECORDER_LIBRARY` to a shared folder to share them with a team.

**Relative numbers.** Off: every network gets the exact value you typed. On: a number you changed on an existing node is added as a difference (you moved `ty` from 0.1 to 0.6, every network gets `ty + 0.5`). Menus, toggles, text and new nodes always copy the value.

**When is a network left alone?** When the rule does not fit (e.g. no Blast feeding the output), or when it is ambiguous: two matches would change the same node, or a value of the old node has no equivalent on the new one. Those are listed in the log, never edited by guesswork.

## When a macro cannot be repeated

Rules are built in milliseconds, then checked against Houdini's node types and against the network you recorded before anything changes. When an edit cannot be turned into a safe rule (for example a parameter that has no equivalent on the new node type, or something listed under Limits), the Run stops, says why in the log, and leaves the scene as it is. Recording the edit in smaller steps usually helps.

## Export a macro as a standalone tool

A rule can be written out as one self-contained Python script and a `.shelf` file, needing only `hou`:

```python
from rule import apply
apply.export_script(rule, "blast_to_delete_rule.py")
```

In Houdini it lists the matching networks (ticked) and applies the rule to the ones you keep. See [examples/blast_to_delete_rule.py](examples/blast_to_delete_rule.py).

## Limits

- Keyframes are not repeated yet; the Run says so instead of guessing.
- In `/obj` itself, record the edit on one object (its new parents or children included). To edit several objects together, or to add an object wired to nothing, do it inside a subnet and drop the other subnets.
- Spare parameters added to a node are not recreated.
- Record takes a snapshot of the whole scene, so Record and Stop get slower on very large scenes.
- Nodes inside locked HDAs are not recorded or edited.
- Values are copied as typed, except in relative mode (no "×2" for scales yet).

## How it works

| Folder | What it does |
| --- | --- |
| `recorder/` | Snapshot of the scene at Record and Stop, diffed into operations (create, delete, set_parm, connect, set_flag...) with their context. |
| `rule/derive.py` | Builds a rule from the recording: which node to look for (the anchor), how the other nodes are found from it, the actions and how parameters carry over. |
| `rule/generalize.py` | Builds the rule with `derive` and checks it against Houdini's node types and against the recorded network itself. |
| `rule/matcher.py` | Finds every match in the scene (dry run, nothing changed). |
| `rule/apply.py` | Applies the rule in one undo group; exports standalone scripts. |
| `rule/targets.py` | Reads what each dropped node stands for, and picks the rule or the replay for it. |
| `rule/mirror.py` | Replays an edit node by node on a dropped target: objects, subnets, several levels, new nodes with contents. |
| `ui/panel.py` | The panel (PySide). Its `record()`, `stop()` and `run()` also work without a window, in `hython`. |

Rule format: [rule/schema.json](rule/schema.json). Design notes and test history: [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Tests

Run with `hython` from Houdini's `bin` folder; the test scene is built on first use.

```
hython tests/test_recorder.py   # snapshots, diff, shelf, install
hython tests/test_rule.py       # 30-GEO scene: rule, dry run, apply, undo, exported script
hython tests/test_panel.py      # panel logic: swap, insert, parameters, relative numbers
hython tests/test_features.py   # several matches, node paths, LOP / subnet / OBJ, macro library, appended at the end, picked targets
hython tests/test_levels.py     # dropped targets at every level: objects, subnets, nested, /mat, /out, LOPs, refusals
hython tests/test_panel_qt.py   # the window: buttons, Cancel, dropped Targets, Run, a refused edit
```


## License

[MIT](LICENSE)
