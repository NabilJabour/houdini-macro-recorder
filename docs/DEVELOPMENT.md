# Macro Recorder: development notes

How the tool is built and tested, with the history of the design decisions (local LLM first, then code-built rules). The user guide is the [README](../README.md).

**2026-12-17: the LLM was removed from the project.** Rules are built only by code (`rule/derive.py`) and checked by `rule/generalize.py`; when that fails, the Run stops with the reason (`generalize.NoRule`). The sections below about Ollama, Qwen, `llm/`, the LLM backup, `test_abort.py` and the threaded LLM call in the panel are history: that code is kept locally in `_dev/` (not published). Files mentioned under `examples/failed_rules`, `generalize_log_*` and the Qwen rules are kept locally in `_dev/` (not published).

Records what you do in a Houdini network as JSON operations, generalises them with a local LLM into a rule and replays the rule on every similar network. This folder holds the local LLM part (`llm/`, step 1), the recorder (`recorder/`, step 2) and the rules (`rule/`, step 3: generalise, match, apply), and the Houdini panel that drives all of it (`ui/`).

## Using it in Houdini: the Macro Recorder panel

One shelf tool, **Macro Recorder** (shelf tab "Macro Recorder"), opens a small window with three buttons:

1. **Record**: snapshot of the whole scene (`/obj`, `/stage`, `/mat`, `/out`, subnets...; locked HDAs are not entered). The status turns red.
2. Edit **one** network by hand, then **Stop**: the log lists what was recorded (`$HIP/macro_recordings/<time>.json`).
3. **Run**: the last recording becomes a rule (by code, instantly; the LLM only when the code cannot finish it, see "Code first, LLM as backup" below), then the rule is applied to every network where it fits exactly, in **one undo step**. Ambiguous networks (e.g. two Blasts) are listed in the log, not edited. The rule is cached as `<time>.rule.json` next to the recording, so pressing Run again on the same recording skips the LLM.

4. **Cancel**: during a Run, stops the LLM request (the socket is closed, so Ollama stops generating and the GPU is free at once; nothing in the scene changes and no rule is cached). While recording, drops the recording without writing a file (your edits in the scene stay; Ctrl+Z them if needed). Closing the window during a Run cancels it first. Code: `ollama_client.Aborter`, `ui/panel.RunCancelled`; tests `tests/test_abort.py` (real Ollama: aborted at 3.0 s, next request answers in 0.2 s) and `tests/test_panel_qt.py`.

5. **Relative numbers** (check box, off by default): a number you changed on a node that already existed is added as a difference instead of copied. ty 0.1 → 0.6 and ry 15 → 105 become `ty + 0.5`, `ry + 90`, so each network moves from its own value (0.3 → 0.8, 45 → 135...). Menus, toggles, text, expressions you typed and new nodes still copy the value. A parameter with an expression on the target gets `(its expression) + 0.5`; a keyframed one is left alone and named in the log. Each network a relative Run changed gets a userData mark (`macro_recorder_<recording>`, inside the same undo step), so pressing Run again adds nothing; Ctrl+Z removes the mark with the change. The relative rule is cached separately (`<time>.relative.rule.json`). Rule side: `set_parm` with `mode: "add"` (optional schema field), built by `derive.derive(..., relative=True)`, applied by `apply._add_to_parm`. Test: `tests/test_panel.py` (relative block) and `tests/try_scene_panel.py <scene> relative` (on the rubber-toy scene, the 12 toys each got their own +0.5 / +90, 2026-12-17).

The Run no longer needs Ollama when the code can build the rule; it only says Ollama is off when the LLM is actually needed.

### Macro library, several matches per network, every context, node paths (2026-12-17)

- **Macro library** (top row of the panel): the **Macro** list holds *Last recording* and every saved macro; Run repeats the chosen one. **Save...** keeps the last recording under a name, **Delete** removes a saved one. Library folder: `$MACRO_RECORDER_LIBRARY` (point it at a studio share to share macros), else `$HOUDINI_USER_PREF_DIR/macro_recorder/library`; one `<name>.json` per macro plus its cached rules. A saved macro works in any scene and session. Code: `panel.save_macro / list_macros / delete_macro / library_dir`.
- **Several matches in one network**: every node that matches the rule gets the edit (a GEO with three Blasts gets three Deletes), including the other Blasts of the network you edited; only the nodes you edited by hand are left alone (`panel.touched_nodes`, used only in the scene the macro was recorded in). Each match is found again just before it is edited. Still ambiguous (listed, not edited): two matches that would change the same node, a role with several candidates, a value with no equivalent. Code: `matcher.match_container` (`instances`, `written_roles`), `apply.apply_rule`.
- **Every context**: the rule records its node category (`match.category`: Sop, Lop, Dop, Cop, Vop, Object...) and is matched in every network of that category: Solaris LOP networks, SOP subnets inside GEOs, DOP/COP networks, and `/obj` itself (e.g. `ty + 3` on every geo object, cameras left alone). Parameter tables are read from a temporary node in a network of the right kind (`hparms.category`, `_TMP_PARENTS`).
- **Node paths in values**: a path to a node of the edited network (`ch("../toy_1/ty")`, an Object Merge `/obj/geo1/out_1`, the network itself) is stored as a placeholder (`{{rel:toy}}/ty`, `{{node:null}}`, `@net`) and filled with each target's own node at Run, whatever it is called (geo3 gets `../toy_3/ty` and `/obj/geo3/out_3`). A node referenced but not wired to the others is found with the new relation `in_network` (the one node of that type in the network; `name` breaks ties). Paths outside the edited network are kept as they are. Code: `derive._with_placeholders`, `hparms.fill_paths`.
- **Different defaults**: a parameter with the same name on the old and new type but another default (Blast `removegrp` 0, Delete `removegrp` 1) now maps old default → new default and copies any value you changed (`value_map` entry `{"from": "*", "to": "*"}` = copy the rest). Before, the swap macro gave the Deletes `removegrp` 0 while the one you created by hand had 1.

Tests: `tests/test_features.py` (A: 4 GEOs with two chains each, all 8 Blasts swapped, geo1's second one too; B: placeholders, geo3 reads its own `out_3` and `toy_3`; C: LOP networks get a Transform LOP, SOP subnets, `/obj` level relative move; D: save, list, run in another scene, delete). `tests/test_rule.py` now expects geo20 (two Blasts in a row) to be exact with two matches. All suites pass, and every rubber-toy scenario (swap, skip, insert, insert2, params, params_expr, relative) still makes rubbertoy3–12 equal to the edited rubbertoy2.

Install: the Houdini package `~/Documents/houdini22.0/packages/macro_recorder.json` sets `MACRO_RECORDER_ROOT` and puts this folder on `HOUDINI_PATH`, so `toolbar/macro_recorder.shelf` loads at startup. Show the tab with the **+** at the end of the shelf tabs → Shelves → Macro Recorder. Without restarting Houdini: `hou.shelves.loadFile(r"<this folder>\toolbar\macro_recorder.shelf")`.

### Code first, LLM as backup (since 2026-12-16)

`rule/derive.py` builds the rule from the recording and its start snapshot without any LLM, in milliseconds: it picks the anchor (the edited node closest to all other edited nodes), finds the other roles by walking inputs/outputs, turns the operations into actions and builds the `parm_map` of a replace (same-name parameters; menus sharing labels, with the source default sent to the destination default when its label has no match; a toggle ↔ two-token menu of the same name using the value pair the recording shows, e.g. `negate 1 → keep`). If `validate()` accepts the draft, that is the rule (`log["source"] == "code"`). Otherwise the LLM gets the draft and the errors and is asked to fix them (up to 3 answers).

The backup model is **qwen3.5:9b** (about 6 GB of VRAM, 65–105 tok/s next to Houdini), set by `MACRO_RECORDER_MODEL`. The 27B (16 GB) does not fit next to Houdini + other apps on the 24 GB card: it fell under 1 tok/s on 2026-12-16 (one Run would take over 10 minutes). The panel gives up on an LLM answer after 30 minutes (`ui/panel.LLM_TIMEOUT`).

Results on 2026-12-16 (Houdini 22.0.368):

| Case | Code alone | qwen3.5:9b |
|---|---|---|
| The user's 3 rubber-toy recordings (rewire + flags) | valid rule, 0.0 s | not needed |
| Blast → Delete on test_scene (parameter translation) | valid rule, 20/20 checks, same 27 GEOs as the 27B | — |
| same, LLM alone without the draft (`test_rule.py --no-code --model qwen3.5:9b`) | — | fails 3 times (wrong roles, overfitting), ~50 s |
| draft without the grouptype mapping (`--hide-parm grouptype`) | — | fixed on the 3rd answer (~19 s), 20/20 checks |
| draft without the negate mapping (`--hide-parm negate`) | — | first added a constant `negate=keep` that overrode the mapping (wrong on half the GEOs); the validator now rejects that, and the 9B then fails 3 times, so the Run stops instead of doing it wrong |

On the user's rubber-toy scene (`tests/try_scene_panel.py <macro_test.hiplc> swap|skip`, the real panel window offscreen, 2026-12-17): **swap** (blast1 → a Delete with a typed group `0-500`) and **skip** (rewire + flags) both build their rule by code in under 0.2 s and change rubbertoy3–12 exactly like the edited rubbertoy2 (same wiring, flags and cooked counts); rubbertoy1 (already done by hand, blast1 left dangling) is left alone. Two fixes came from it: a value the user types on the new node becomes a `set_parm` constant instead of a mapping from the old node, and the anchor gets `position: has_outputs` when the recorded node fed something, so dead-end leftovers are skipped.

Inserts (2026-12-17, `try_scene_panel.py ... insert|insert2`: a Transform between blast1 and null1; a Color + Transform chained between the toy and blast1): built by code, rubbertoy3–12 match the edited network (wiring, flags, values, cooked bbox and Cd). Fixes from it:
- a node put into an existing link A → B becomes `insert_before B` (anchor A, role B `output_of` A), so only that link changes, not every output of A; chained new nodes follow with `insert_after` the previous new node;
- Run never applies the rule to the network(s) the recording edited (`panel.recorded_networks`);
- a second Run does not insert again: the role in front of which nodes are inserted is typed (after a Run the inserted node sits in that slot), and `matcher.already_applied` skips a network whose ref node already has the new type with the same typed values next to it;
- roles whose recorded node fed something get `position: has_outputs` too (dead-end leftovers are skipped).

Parameters on several nodes at once (2026-12-17, `try_scene_panel.py ... params|params_expr`; permanent check in `tests/test_panel.py`): **params** sets 7 values on 3 nodes (toy ty/ry/uniformscale/difficulty, blast1 group/negate, null1 cacheinput), **params_expr** puts the expression `$F * 10` on the toy's ry and a backtick `ch()` reference in blast1's group. Both build by code in 0.03 s, apply to rubbertoy3–12 in one undo step, and every one equals the edited rubbertoy2 (values, expressions, cooked bbox). Each value is a constant: the other networks get the value typed, not a relative change (`ty + 0.5`); parameters the user did not touch keep each network's own value. Fixes from it:
- a menu set by index outside its menu items (`difficulty` lists only `hard` but was set to 1) is carried as the index `"1"`: the validator and `hparms.set_from_text` accept a digit for any menu (before, the code draft was rejected and the 9B "fixed" it to `hard`, wrong on every GEO);
- expressions: a `set_parm` action may carry `language` (`hscript` / `python`, optional schema field); `value` is then the expression, set with `parm.setExpression`. derive builds it from the recorded `expression`; only keyframes are still left to the LLM.

So the 9B cannot write rules on its own but can patch a draft; everything that touches the scene is still checked by the validator.

Note: on this PC the `qwen3.5:9b` and `qwen3.5-9b` Ollama entries had lost their weights (missing blob); `ollama pull qwen3.5:9b` fixed it.

Code: `ui/panel.py`. Its `record()`, `stop()`, `run()` and `latest_recording()` work without a window. The LLM request runs in a worker thread while a local Qt event loop keeps Houdini responsive; every `hou` call stays on the main thread (`generalize(..., llm=...)` takes the threaded caller).

## Local LLM (Ollama)

Model: **Qwen3.8 27B**, official instruct weights from lmstudio-community, Q4_K_M (15.7 GB file, 17 GB in `ollama list`):

```
ollama pull hf.co/lmstudio-community/Qwen3.8-27B-GGUF:Q4_K_M
```

(The `HauhauCS ... Aggressive-MTP-GGUF` entry is only a 1.8 GB MTP draft head, not the 27B. LM Studio's `Qwen3.8-27B-GGUF` folder holds only the mmproj file. Neither was changed.)

### Files

- `llm/ollama_client.py` — standard library only (urllib), works inside Houdini's Python.
  - `generate_json(prompt, schema, model=DEFAULT_MODEL, think=False)` returns the parsed JSON. Calls `POST http://127.0.0.1:11434/api/chat` with `format=<schema>`, `stream=false`, `temperature=0`, `think=<bool>`.
  - `generate_json_full(...)` also returns the thinking text, token counts and tokens/s.
  - Raises `OllamaError` on a connection or HTTP error, or when the reply is not valid JSON.
- `llm/smoke_test.py [model]` — asks for a Houdini "box SOP" description against a small schema (object, array of objects, number, boolean), validates the answer, prints time, tokens/s and VRAM (nvidia-smi), thinking off and on, two runs each (the first run includes loading the model).

### Smoke test results (RTX 4090 24 GB, 2026-12-16, context 8192)

All four runs returned valid JSON matching the schema (box, sizex/sizey/sizez = 2/3/4, ty = 1.5, is_generator true).

| Mode | Wall time | Output tokens | Speed |
|---|---|---|---|
| thinking off, first call (loads model) | 80.6 s (32.6 s load) | 119 | 8.5 tok/s |
| thinking off, warm | 9.0 s | 119 | 13.5 tok/s |
| thinking on, warm | 28.6–29.7 s | 396 (about 1,070 characters of reasoning) | 13.4–14.0 tok/s |

VRAM: 9.2 GB used before loading, **23.4–23.5 GB** with the model loaded (about +14.2 GB; `ollama ps` shows 100% GPU).

Notes:
- 13–14 tok/s is low for a 4090. Other programs already hold about 9 GB of VRAM, so the 27B plus its KV cache fills the card to 23.4 of 24.5 GB and Windows probably spills part into shared memory. Closing GPU-heavy apps (browser, Houdini viewport, LM Studio) before a run should raise the speed; this was not measured.
- Thinking on costs about 3x the time here for the same answer. Use `think=False` for the simple structured tasks and keep thinking for the harder generalisation step.
- Run `python macro_recorder/llm/smoke_test.py` again to refresh these numbers.

## Recorder (snapshot + diff)

A recording is the diff between two snapshots, one at Record and one at Stop, not node event callbacks.

- `recorder/snapshot.py` — `take(root="/obj", with_ids=True)` serialises every node under a container (or the whole `/obj` tree): path, name, parent, type (full name with namespace/version plus its components and category), inputs (source node and output index, or subnet input), parameters that differ from default (`value`, `expression` + `language`, or `keyframes`; menus also get `token`; ramps as one value), display/render/bypass/template/lock flags, position. `dumps()` gives stable JSON (sorted keys, floats rounded to 9 digits). Houdini session ids, which change between sessions, are kept apart in `session_ids`. Locked HDAs are not entered.
- `recorder/diff.py` — `compute(before, after)` (pure Python, no `hou`) returns operations in replay order: `rename`, `delete_node` (top-most only), `create_node` (parents first), `set_parm`, `disconnect`, `connect`, `set_flag`. Renames are found by session id, or without ids by the same parent, type, parms and inputs. Inputs lost because their source was deleted are implied by `delete_node`, not listed. Every operation has a `context`: node type and name, upstream/downstream neighbours (name, type, path, input/output index), the input-0 `chain` it sits in (index, length, names and types), same-type siblings; `delete_node` also carries the deleted node's parms and flags, `create_node` a `replaces` list (deleted nodes that shared a neighbour), `connect` the `previous` source, `set_parm` the `old` value.
- `recorder/session.py` — `start(root="/obj")` / `stop()` write `$HIP/macro_recordings/<timestamp>.json` with the diff and both snapshots; `cancel()` drops a recording. The start snapshot is also kept in `macro_recordings/.pending.json`, so Stop works after a module reload.
- `toolbar/macro_recorder.shelf` — the one Macro Recorder tool that opens the panel (see the top of this file). It finds the code through `MACRO_RECORDER_ROOT`, falling back to this project's path. (It replaced the separate Macro Record / Macro Stop tools on 2026-12-16.)

Example output of the geo1 swap: `examples/geo1_blast_to_delete.json` (delete_node blast1, create_node delete1, set_parm group and negate, connect box1→delete1 and delete1→OUT).

### Tests

```
hython macro_recorder/tests/build_test_scene.py   # -> tests/test_scene.hip / .hiplc / .hipnc (the tests build it when missing)
hython macro_recorder/tests/test_recorder.py
```

`test_scene.hiplc` has 30 GEO objects ending in a null `OUT`: different generators upstream (sometimes with a transform or color in between), Blasts with different groups, group types and negate; `geo5/10/15/30` call it `blast2`, `geo20` has two Blasts in a row, `geo25` has none, `geo28` has the Blast before a transform instead of right before OUT. `geo1` is box1 → blast1 (group `0-5`, prims, negate on) → OUT.

`test_recorder.py` works on a copy in a temp folder and checks (37 checks, all passing on Houdini 22.0.368): determinism of snapshots, an empty diff when nothing changed, the blast→delete swap on geo1 recorded over all of `/obj` (exactly delete_node, create_node, 2 set_parm, 2 connect, with neighbour and chain context), rename (with and without session ids), set_parm with an expression, set_flag, disconnect, and the two shelf scripts.

## Rules: generalise, dry run, replay (`rule/`)

The LLM never writes code. It fills in one JSON rule constrained by `rule/schema.json`; everything that touches the scene is deterministic Python.

### Workflow

1. **Record**: Macro Record, edit one network by hand (e.g. swap geo1's Blast for a Delete), Macro Stop. You get `$HIP/macro_recordings/<timestamp>.json`.
2. **Generalise** (in Houdini or hython, the parameter lists are read from `hou`):
   ```python
   import sys; sys.path.insert(0, r"C:\...\macro_recorder")
   from rule import generalize, matcher, apply
   rule, log = generalize.generalize(r"$HIP/macro_recordings/<timestamp>.json")   # think=False by default
   ```
3. **Dry run**: `res = matcher.match_scene(rule); print(matcher.format_dry_run(res))`. This lists every SOP network as *would change* (with the exact edit and the parameter values the new node will get), *ambiguous* (with the reason and the scored candidates) or *no match* (with near misses). Nothing is changed.
4. **Replay**: `apply.apply_rule(rule, res["exact"])`. Everything goes into one undo group (`Macro rule: <name>`), so one Ctrl+Z undoes all of it. To also do an ambiguous network, pick its node yourself: `apply.apply_rule(rule, ["/obj/geo20"], picks={"/obj/geo20": "/obj/geo20/blast2"})`.
5. **Keep it as a shelf tool**: `apply.export_script(rule, "blast_to_delete_rule.py")` writes a self-contained script (the rule as JSON plus the matcher/apply code, needing only `hou`) and a `.shelf` file with the same script as a tool. In Houdini, the tool shows a list with the exact matches ticked and the ambiguous ones unticked, and applies to what you keep in one undo step. In hython it applies to the exact matches. Example: `examples/blast_to_delete_rule.py` / `.shelf`.

### The rule (`rule/schema.json`)

- `match.container_type` (`geo`, `subnet`, `*`) and `match.roles`. Role 0 is the **anchor**, the node the edit is centred on. It is described by `node_type`, `position` (`any`, `output_node`, `directly_upstream_of_output`, `upstream_of_output`, `chain_start`, `chain_end`; the output node is the Output SOP #0, else the display node) and optional `upstream_types` / `downstream_types`. Further roles are found from earlier ones with `relation` (`input_of` / `output_of`, input index). Names are never used.
- `actions`, by role: `replace` (new node takes the old one's inputs, outputs, display/render/bypass/template flags and position), `insert_after`, `insert_before` (placed halfway between the neighbours), `delete` (input 0 reconnected to the outputs), `set_parm` (`value` as text; with `language` hscript/python the value is an expression), `set_flag` (`parm` = display/render/bypass/template, `value` 1/0), `rewire` (connect two matched roles).

Example without any new node: `examples/skip_blast.hand.rule.json`, the edit recorded in `macro_test.hip` (rubber toy wired straight into null1, blast1 bypassed and templated, render flag on null1): roles blast (anchor), source (`input_of` blast) and after (`output_of` blast), one rewire and three set_flag actions.
- `parm_map`: `from_role.from_parm → to_role.to_parm`, applied to every target whatever its values, with an optional `value_map` (menu token or toggle 0/1 → token or 0/1; `""` = no equivalent). `to_parm: ""` says that the new type has no equivalent of a parameter. Expressions and keyframes are copied when no value map applies.

### Files

- `rule/generalize.py`: builds the prompt from the diff (operations with neighbour, chain and `replaces` context, positions stripped) plus the parameter list of every node type involved (name, kind, label, default, menu tokens and labels, read from a temporary node created with undos disabled). It also adds **menu hints**, i.e. menus of the old and new type that share at least two item labels (`blast.grouptype ~ delete.entity`). Then it calls Qwen with the schema as `format`, normalises type names and validates. On errors it retries once with the previous answer and the error list (`retries=1`).
- `rule/matcher.py`: walks every SOP network under `/obj` (locked HDAs skipped) and scores each node of the anchor type against the selectors.
  - **exact**: exactly one node of the anchor type in the network, it passes every selector, the other roles resolve, and the rule can carry all its settings over.
  - **ambiguous**: several nodes of the anchor type, even if only one passes the selectors (geo20). Also ambiguous: a mapped value with no equivalent (e.g. Blast group type `breakpoints`), or a non-default parameter of the replaced node that the rule does not carry over.
  - **no match**: everything else.
- `rule/apply.py`: `apply_rule` matches each container again right before editing it and skips (and reports) any that are no longer exact. `export_script` builds the standalone script.
- `rule/hparms.py`: parameter helpers shared by the three (value keys, value maps, menu tokens, parameter tables).

### What the validator checks (Python, after every answer)

- The JSON matches the schema.
- All names are real: container type, node types, parameter names on both types, menu tokens on both sides of a value map, and roles defined before use.
- A `value_map` is complete when one is needed: toggle↔menu, or menus with different tokens.
- No unused extra roles.
- The parameters that need mapping are mapped:
  - a same-name, same-kind parameter on the old and new type (`removegrp`, whose default is 0 on Blast and 1 on Delete)
  - every non-default parameter of the recorded old node (`grouptype = prims`)
  - a menu that a hint pairs with a menu on the new type cannot be declared "no equivalent"
- **The anchor selects the recorded node** (its position, upstream and downstream types are checked against the recording's context).
- **No overfitting:** `upstream_types` / `downstream_types` that only repeat the one recorded neighbour are rejected. A single recording cannot show that the Box upstream matters, and the user narrows the targets in the dry run instead.
- **The parm_map reproduces the recording:** for every recorded `set_parm` on the new node, the value mapped from the deleted node's recorded parameters equals the recorded value (`negate 1 → keep`).
- **Flags and wires are covered:** every recorded flag turned on (and bypass/template turned off) on an existing node has a `set_flag` action on a role of that type; every recorded connection between existing nodes has a `rewire` between roles of those types. Display/render turned off need nothing (they move with the flag).
- **No constant over a mapping, no default dropped:** a `set_parm` constant on a parameter that `parm_map` already carries over is rejected (it would overwrite every target's own value), and so is a `value_map` that sends the source parameter's default value to `""` (every target left at default would be skipped).
- **The rule matches the recorded network as it was** (`snapshot_errors`, from the recording's start snapshot, no `hou`): the anchor must be a node the user edited and pass its selectors there, and every other role must resolve to exactly one node the user edited. The prompt also shows that network (one line per node: type, inputs, flags).

Panel tests: `hython tests/test_panel.py` (Record/Stop/Run on 6 rubber-toy GEOs with the hand rule, validator negatives, undo, cached rule; `--llm` to use Qwen) and `hython tests/test_panel_qt.py` (the real window offscreen, buttons clicked, fake 2 s LLM in the worker thread). `hython tests/try_recording.py <scene.hip> <recording.json> [--rule r.json]` runs any recording on a copy of its scene.

### Test

```
hython macro_recorder/tests/test_rule.py                       # Qwen, thinking off (about 45 s)
hython macro_recorder/tests/test_rule.py --rule examples/blast_to_delete.rule.json   # no LLM
```

The test runs on a temp copy of `test_scene.hiplc`:
1. Cooks every GEO's output: point, prim and vertex counts, bbox and sum of P.
2. Records the blast→delete swap on geo1 with the recorder session.
3. Generalises the recording, or loads `--rule`.
4. Dry run: geo20 must be ambiguous, geo25 and geo1 (already swapped) no match, and the 26 GEOs with a Blast right before OUT exact.
5. Applies to the exact matches and checks:
   - all of them changed, with exactly one new undo entry
   - **every GEO cooks exactly as the original Blast scene**
   - no Blast left, and the Delete sits at the old Blast's position
   - the ambiguous and no-match GEOs are untouched (snapshot compare)
   - a second dry run finds nothing left
6. One `hou.undos.performUndo()` restores the whole scene: byte-identical snapshot and baseline cook.
7. Runs the exported script in a **separate hython** on the restored scene and checks the same GEOs, the same cooked results and one undo entry.

Results on Houdini 22.0.368, 2026-12-16:

| Rule | Exact | Ambiguous | No match | Checks |
|---|---|---|---|---|
| Qwen (thinking off) | 27 (geo2–30 except 20 and 25; includes geo28) | geo20 | geo1, geo25 | 20/20 ok, run twice with identical output |
| hand-written (`position: directly_upstream_of_output`) | 26 | geo20 | geo1, geo25, geo28 | 20/20 ok |

Qwen chose `position: any`, so geo28 (Blast → Transform → OUT) is also changed, with an identical cooked result. The hand rule is stricter and leaves geo28 alone. In both cases geo20 (two Blasts in a row) is listed, not edited. Undo was tested with `performUndo` in hython. Ctrl+Z in the Houdini UI uses the same undo group, but it has not been clicked by hand.

The rule Qwen produced (`_dev/examples/blast_to_delete.nothink.rule.json`) maps `group → group`, `negate` 0/1 → `dele`/`keep`, `grouptype → entity` (`guess→primitive`, `breakpoints→""`, `edges→edge`, `points→point`, `prims→primitive`) and `removegrp → removegrp`. It declares `computenorms` and `fillhole` to have no equivalent. A target with Recompute Normals or Fill Holes on is therefore reported, not converted.

### Qwen3.8 27B here: timings and what it is good and bad at

Timings (RTX 4090, prompt about 2,600 tokens, the model already loaded; a cold start adds 30–80 s, see above):

| Mode | Result |
|---|---|
| thinking off, attempt 1 | 22–23 s, 812 output tokens, rejected (3 errors) |
| thinking off, retry with the errors | 20 s, 705 tokens, valid → about **45 s in total** |
| thinking on, `num_ctx` 8192 | 173 s, 5,686 tokens of reasoning, hit the context limit, **no JSON** (twice in the test: 202 s and 170 s) |
| thinking on, `num_ctx` 16384 | 432 s, 13,878 tokens (56K characters) of reasoning, hit the limit again, **no JSON** |

With thinking on, the model keeps re-checking every parameter and never gets to the answer, so `generalize()` defaults to `think=False`. Speed was 33–44 tok/s in these runs, against 13–14 tok/s in the step-1 smoke test, when other programs held more VRAM.

Good at:
- Producing schema-valid JSON every time (constrained decoding).
- Recognising a delete+create with `replaces` as one `replace` action.
- Writing value maps once it knows which parameters correspond. `negate` 0/1 → `dele`/`keep` was right in every answer, and `grouptype → entity`, including `breakpoints → ""`, was right whenever it mapped it.
- Fixing the exact errors it is given on the retry.

Bad at (all seen in real answers, kept in `_dev/examples/failed_rules/`):
- **Overfitting the match.** First answers always copied the recorded neighbours: `upstream_types: ["box"]`, `downstream_types: ["null"]`, plus an extra role for the null. One early answer also gave the wrong position (`chain_end` for a node that feeds OUT), so the rule would not even have matched the recorded node. These are caught by the "selects the recorded node" and "only repeats the recorded neighbour" checks and fixed on the retry.
- **Missing parameters whose names differ.**
  - One answer left out `grouptype → entity` altogether. The validator at that time only checked names, so the rule passed, and the test then showed wrong geometry in the five point-group GEOs (geo5/9/13/21/29). That is why the "recorded non-default parameters must be carried over" check and the matcher guard exist. With that rule the guard now reports 20 GEOs instead of editing them wrongly.
  - The next answer declared `grouptype` to have **no equivalent** on Delete (`to_parm: ""`). That is legal and safe, but it left 20 GEOs ambiguous. Python now adds the menu hint `blast.grouptype ~ delete.entity` (shared labels Edges/Points/Primitives) to the prompt and rejects a "no equivalent" claim that contradicts it. From then on, Qwen maps it on the first attempt.
  - `removegrp` (same name, different defaults) was also left out until the same-name check asked for it.
- **Judgement calls it cannot know about.** It maps Blast `guess → primitive`. That is right for every pattern in this scene (ad-hoc patterns guess primitives), but wrong for a *named point group* with Group Type "Guess". The cooked-result test would catch that on such a scene, and the dry run shows `entity=primitive` for each target.

In short, Qwen does the semantic mapping (which parameter means what, and how menu values translate), and Python supplies the facts and catches its mistakes: names, defaults, menu similarity, what the recording shows, and what each target actually has. Without the validator and the retry, none of its first answers would have been correct on the whole scene.
