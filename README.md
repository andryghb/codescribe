# CODESCRIBE

[![CI](https://github.com/greenforge-labs/codescribe/actions/workflows/ci.yml/badge.svg)](https://github.com/greenforge-labs/codescribe/actions/workflows/ci.yml)

_/koh-DEH-skribe/_

Allows you to use version control for CODESYS projects.

## The problem

A CODESYS project is a single `.project` file in a proprietary binary format. Git can store it, but it cannot diff it, merge it, or review it since every change is an all-or-nothing binary blob. That rules out meaningful code review, parallel development and a usable change history.

CODESCRIBE exports the logic of a CODESYS project to plaintext files that git handles like any other source code, and imports those files back into CODESYS. A CODESYS project like this:

![example_project_codesys](docs/example_project_codesys.png)

becomes a plaintext project like this:

![example_project_vscode](docs/example_project_vscode.png)

## How it works

CODESCRIBE supplies five scripts that run inside the CODESYS ScriptEngine and appear as toolbar buttons. No Python installation is required to use them as CODESYS ships with its own copy of Python 2.

![toolbar](docs/toolbar.png)

- `Export To Files` exports the project to plaintext files that can be tracked in source control, as well as edited in other editors
- `Import From Files` imports plaintext files back into a CODESYS project for uploading / debugging / etc (in the default `st-only` mode only the `.st` files that differ from the project are applied, and a dialog reports what changed)
- `Save As Template` generates a "template" project by making a copy of the current project and deleting all exportable objects
- `Update From Template` updates the current working project by copying the template file and importing the plaintext files
- `Export Lib To Files` exports a library project, which keeps its objects directly under the project root rather than under a Device (see [Export Lib To Files](#export-lib-to-files))

A typical workflow:

1. Make changes in CODESYS, then click `Export To Files`.
2. Commit the exported files. Diff, review and merge them in git like any other code.
3. Pull a teammate's changes, or edit the `.st` files directly in another editor.
4. Click `Import From Files` to bring the changes back into CODESYS.

Each script reports its outcome in a dialog when it finishes. Failures show the full Python traceback, so problems do not hide in the message view.

## Export modes

CODESCRIBE has two modes. The mode is chosen per project by a `codescribe.json` file in the same folder as the `.project` file, so it travels with the project and its export in git:

```json
{"mode": "st-only"}
```

- `st-only` is the default, used when the file is absent. Only structured text is exported and imported; see [ST-only mode](#st-only-mode).
- `full` is the behaviour of earlier versions: everything the project carries (devices, communication, task configuration, graphical POUs) is exported as native xml alongside the `.st` files, and the import removes and recreates every tracked object. See [What gets exported (full mode)](#what-gets-exported-full-mode) and the sections that follow it.

The `GraphicalTesting` sample in this repository keeps a `codescribe.json` set to `full`, as its committed export was made that way.

## ST-only mode

### What gets exported

`Export To Files` writes the contents of the device's `application` folder straight into the export folder (`<project_name>/`, next to the `.project`), with no `<device>/application` levels in between. A project with more than one device gets one folder per device instead, as two applications cannot share a folder. The export holds:

- Folders
- POUs with a textual implementation, as `<name>.st` (declaration, then `// --- BEGIN IMPLEMENTATION ---`, then implementation)
- Methods as `<pou>.<name>.st`, actions as `<pou>.<name>.action.st` and transitions as `<pou>.<name>.transition.st`, when their body is structured text
- Properties as `<pou>.<name>.property.st`: the property declaration, then one section per accessor headed `// --- BEGIN Get ---` or `// --- BEGIN Set ---`, each a declaration and implementation like a method
- DUTs as `<name>.st`
- GVLs, including persistent variable lists, as `<name>.gvl.st` (declaration only, no xml)
- Visualisations as `<name>.vis.xml`, so the HMI is reviewable. Export-only: the import never reads it, and the project template carries the real object
- The task configuration as `<name>.xml` (the name full mode uses, so switching modes does not rename it), with its tasks, so cycle times and the programs they call are reviewable. Export-only as well: the import ignores it and the template carries the real object
- Each CANopen manager and slave device as `_CANOpen/<name>.xml`, wherever it sits in the device tree, so the manager's settings and each slave's node ID, SDOs and PDO mappings are reviewable. A manager is a device that slaves plug into (its parent connector is `Common.CANopen`) and is exported alone, without its slaves. A slave is any device that plugs into a manager (its child connector is `Common.CANopen`) and is exported with its modules. The CAN bus, a local CANopen device and J1939 devices are not exported. If two devices share a name, such as slaves on different managers, the second is written as `_CANOpen/<parent>.<name>.xml`. The folder is made only when there is a manager or a slave. Export-only as well: the import skips the whole folder and the template carries the real devices. `_CANOpen` is a reserved name, so the export refuses an application that has a top-level folder of that name. When no manager or slave is found, the message view lists the connector interfaces it did see

Nothing else is written: no `devices` or `communication` folders, no other device xml, no GVL or EVC xml, no library list, no visualisation manager, no graphical POU xml and no `.txt` renderings. The import also reads the `<device>/application` layout of earlier exports and of full mode, so a checkout made before this layout imports as it is; the next export rewrites it. A ladder, FBD, CFC or SFC POU is skipped, but its structured text methods and actions are still written beside where its file would be. The export dialog counts the files written and names every object it skipped.

### What the import does

`Import From Files` reads only `.st` files and ignores everything else, the visualisation and task configuration xml included, and skips the `_CANOpen` folder entirely. A directory with no `.st` file anywhere below it (an empty one, or one holding only notes) creates no folder in the project; an existing project folder of that name is kept. Each file is compared with the object it describes:

- the object is missing: it is created and the text applied (**Added**)
- the object exists but its declaration or implementation differs: the differing text is replaced in place (**Updated**)
- the text already matches: the object is not touched (**Unchanged**)
- the object is in the project but its `.st` file is gone: it is removed (**Removed**). A POU goes with its members, a member alone, a DUT or GVL alone; a folder with no directory on disk loses its tracked objects and goes once it is empty. Graphical POUs and everything else the export does not write are never removed

Line endings, a byte order mark and blank lines at the start or end of a file are not differences. Nothing is removed and recreated, so object GUIDs, network variable list settings, the accessors of a property and any graphical member of a POU stay exactly as they were. If a device's export folder holds no `.st` file at all while the project still has tracked objects, the import refuses rather than empty the project, as that is almost always the wrong folder. A file that cannot be applied - its kind clashes with the project (a `TYPE` where the project holds a POU), its parent POU does not exist, or the project object is graphical - is reported as **Failed** and the rest of the import carries on.

The import starts without asking for confirmation; full mode still asks, as it removes and recreates every tracked object. When it finishes, a dialog shows a short report (added, updated, removed, unchanged, failed; long lists are cut off) and the full report is printed to the message view. If anything failed, the dialog is an error and the script fails after it.

### Templates

`Save As Template` removes from the template copy only what the ST-only import can recreate: ST POUs whose members are all structured text, DUTs, plain GVLs, and the structured text members of POUs it has to keep. Graphical POUs, persistent variable lists, task configuration, devices, communication and visualisations stay in the template. A persistent list stays because the ScriptEngine can only create a plain GVL; the import updates the one in the template in place, so it stays a persistent list. A template saved by an earlier version holds no persistent list, and the import brings it back as a plain GVL: save the template again, from a project whose list is still a persistent list. `Update From Template` copies the template over the project and runs the same import, so it shows the same report with everything under **Added**.

`Save As Template` copies the project file on disk, so it refuses to run while the open project has unsaved changes. `Update From Template` first checks the export folder the way the import does, while the working project is still open: if the folder is missing, or holds no `.st` file while the project still has structured text, it stops and nothing is changed. Before the template goes over the project file it keeps a copy of that file, as last saved, as `<project_name>_before_update.project` beside it, replaced on every update. Nothing restores it automatically; if the update goes wrong, the error dialog names the copy to open.

### Not tracked in this mode

The project template carries all of this, and a change to it is not seen in git:

- Task configuration changes: the xml is exported so they show in a diff, but they are never imported - make them in CODESYS and carry them in the template
- Graphical POUs, actions, methods and properties (LD, FBD, CFC, SFC)
- Interfaces (not exported in either mode yet)
- CANopen manager and slave changes: like the task configuration, the xml shows them in a diff but they are never imported
- Every other device, communication, EVCs, text lists, image pools and the manager objects
- The network settings of a network variable list: an existing list is updated in place and keeps them, but one created from a template becomes a plain GVL (a persistent list, by contrast, stays in the template)

## What gets exported (full mode)

- Folders
- POUs
- GVLs (including persistent variable lists)
- EVLs
- EVCs
- Task Configurations
- DUTs
- Methods
- Properties
- Actions
- Transitions
- Communication Devices\*
- Device-tree devices\*

\*see [Exporting and Importing Communication Devices](#exporting-and-importing-communication-devices)

Items are exported in formatted structured text (`.st`) where possible, and in native CODESYS xml everywhere else. The `.st` files are written as UTF-8, so non-ASCII content (Cyrillic, accented characters, smart punctuation) exports and round-trips correctly.

Actions and Transitions export as `.st` with the kind encoded in the filename (`MyPou.MyAction.action.st`, `MyPou.MyTransition.transition.st`). The file contains the implementation text only, as these objects have no textual declaration.

Two service objects export **read-only** — written on every export, never imported (the project template carries the real objects):

- The Library Manager exports its reference list as `<name>.libraries.txt` (one line per library: name, version, vendor), so a review or bench check can see the version each library resolves to - shown where CODESYS reports it, and as the requested constraint (such as `*` for newest) where it does not.
- The Visualization Manager exports natively as `<name>.service.txt` (recursively, to take in the target and web visualization settings under it; the global hotkey/key configuration is in the manager entry itself). Importing this object raises interactive overwrite dialogs, which is why it is not round-tripped.

### Reading graphical POUs

Ladder and Function Block Diagram POUs have no textual implementation, so they export as native xml that git can store but nobody can review. Alongside that xml, CODESCRIBE writes a `.txt` holding the declaration and a diagram of each network:

```
(* Network 2: header text *)
(* Comment *)
│                   TON_0 : TON                  CTU_0 : CTU
│   PowerOn        ┌───────────┐                ┌───────────┐  PowerOff
├─────┤ ├──────────┤IN        Q├────────────────┤CU        Q├────(R)──────┤
│            T#5S──┤PT       ET│  PowerOff ┤ ├──┤RESET    CV│
│                  └───────────┘  10────────────┤PV         │
│                                               └───────────┘
```

The declaration is copied from the original CODESYS declaration source, preserving comments, pragmas, safety-qualified types, and literal spelling. The diagram is derived from PLCopen XML. On older CODESYS versions where the plaintext declaration is unavailable, the declaration is rebuilt from the structured interface. That form cannot carry comments, pragmas or attributes, so the rendering says on its first line that it is a rebuilt one, and the export summary counts how many POUs it happened to. A variable whose type the export does not carry reads `UNKNOWN` rather than being assumed to be a `BOOL`.

This file is **derived and read-only**. The native xml remains the only thing `Import From Files` reads, so editing the `.txt` changes nothing — it exists to make diffs and code review possible. Layout comes from how the elements are wired, not from their coordinates, so moving a block in the CODESYS editor produces no diff.

An equivalent-Structured-Text rendering of the same networks is available but not written by the export. The ST states the logic exactly where the diagram can only approximate it - a block read through two of its output pins is one call, and no single-wire diagram can say so - but it is a rendering, not a translation, and must never be fed back into CODESYS. `tools/ladder/write_st.py` writes one from a PLCopen export when it is wanted, and its docstring says how to put it back on the export path.

An EXECUTE box has no body of its own - the whole of it is inline ST carried alongside the box - so the rendering shows that text inside the box, below its pins, rather than an empty rectangle, and the equivalent ST guards it with the rung or pin condition that decides whether it runs.

SFC and CFC POUs are not yet rendered; they export as native xml alone.

Networks are numbered as CODESYS numbers them, so a network in the file lines up with the one in the editor. Each is headed by its title, as the editor heads it, with the network's comment on the line below; a network with no title puts its comment on the number line instead.

CODESYS leaves out of the PLCopen export every network that carries no elements: an out-commented one goes entirely, comment included, and so does an empty one. The numbering comes from the native xml written beside the rendering, which lists every network the editor shows, so those keep their number and say why they have no diagram:

```
(* Network 2: Safely power off PLC when ignition is lower than 5V *)
(* out-commented in CODESYS - does not execute; diagram not exported, see the native xml *)
```

If the two cannot be lined up, the file says so at the top and falls back to numbering in export order, rather than showing numbers that quietly disagree with the editor.

To render an exported PLCopen file by hand, to get plain ASCII instead of box drawing, or to print the equivalent Structured Text the export does not write:

```
python tools/ladder/render.py --charset ascii MyPou.xml
python tools/ladder/render.py --format st MyPou.xml
```

Visualisations export as `<name>.vis.xml`, so a `Main` visualisation cannot collide with a `Main` POU.

Exports made with older versions of CODESCRIBE use different filenames for some of these objects; they still import correctly, and re-exporting once migrates the tracked files. See [CHANGELOG.md](CHANGELOG.md) for the details.

## Export Lib To Files

Library projects keep their POUs, DUTs, GVLs and folders directly under the project root rather than under a Device, so `Export To Files` (which walks device entrypoints) exports nothing for them. `Export Lib To Files` walks the project root instead and writes the same on-disk format as `Export To Files`, without the device and application folder levels. Service objects (Library Manager, Project Information, Project Settings, and the Task/Symbol/Visualization/Alarm/Recipe manager objects) are skipped.

Importing a library export back into a project is not yet supported.

## Release

`Release` builds the open project and packs its boot application for one machine, so the machine can be updated without a download from CODESYS. It is made for controllers that load a boot application from files, such as CODESYS Control for Raspberry Pi, where a script on the machine fetches the archive and installs it.

Press the button while logged out. The script:

1. asks for the machine and the version: the serial number of the machine, then a version number or `latest`, for example `m1001 1.4`. A serial number alone means `latest`.
2. builds the active application and stops if the compiler reports an error. The errors are listed in the dialog.
3. lets CODESYS write the boot application (`Application.app`, `Application.crc`) and the visualization files into a temporary folder.
4. packs them into `<serial>_<version>.tgz` with a `MANIFEST` (serial number, version, build time, project, commit of the exported source) and `SHA256SUMS`.
5. puts the archive where `codescribe.json` says, and reports what it did in a dialog.

The settings are in the `codescribe.json` next to the `.project`, beside the mode:

```json
{
    "mode": "st-only",
    "release": {
        "repo": "D:\\Repos\\machine_releases",
        "folder": "D:\\Releases",
        "serial": "m1001",
        "version": "latest"
    }
}
```

| Setting   | Meaning                                                                                                                                                                                                  |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `repo`    | A clone of the release repository: the folder of the clone itself, a folder inside a checkout is refused. The archive is written to `<repo>/<serial>/`, committed and pushed (`git push origin HEAD`) with the git login of this PC. A numbered release is also written as `<serial>_latest.tgz`. |
| `folder`  | Any folder on this PC. The archive is written there as `<serial>_<version>.tgz`.                                                                                                                          |
| `serial`  | The serial number the question proposes.                                                                                                                                                                 |
| `version` | The version the question proposes. `latest` if not set.                                                                                                                                                  |
| `git`     | The git program, where `git` is not on the PATH.                                                                                                                                                         |

At least one of `repo` and `folder` has to be set; with both, the archive goes to both. A relative folder counts from the folder of the `.project`.

Things to know:

- The application has to be named `Application`: that is the boot application the machine loads.
- The compile information of the project is updated to the released build (`create_boot_application` with `update_compile_info`). CODESYS can then log in to a machine that runs the release without a download. A controller that still runs an earlier download gets a download instead of an online change at the next login.
- git runs without a window and cannot ask for a password or a passphrase. Clone the release repository so that a push works without a question: over HTTPS with the credential manager of Git for Windows, or over SSH with the key in an agent. If the push fails, the release stays committed in the clone and the dialog says so: run `git push` there.
- A release under a version number that exists already replaces that archive. The earlier one stays in the history of the repository.
- The `source` line of the manifest is the commit of the checkout that holds the exported source folder (`<project_name>`), with `+changes` when that folder has uncommitted changes. Export and commit before a release to make it exact.
- Visualization files are packed with their names in lower case, as the controller holds them (`GlobalTextList.txt` becomes `visu/globaltextlist.txt`). A file that kept its capitals would be put beside the one the controller reads.
- The message view lists every file CODESYS wrote. A release without visualization files is made with a warning: the machine then keeps the screens it has.

## Project Templates

CODESCRIBE exports the implementation logic of the project, not a complete copy (in `st-only` mode, only the structured text of it - see [ST-only mode](#st-only-mode)). An empty, but configured, underlying project file should also be committed to the repo to manage any other configuration that CODESYS provides (e.g. project level configuration, device configuration). For example, `Example Project_template_v1.project`:

![example_template_file](docs/example_template_file.png)

_Note, it is recommended to not source control the actual working copy of the project (`Example Project.project`) to avoid duplication._

A template file can be generated from an existing project file by using the `Save As Template` script. This script will copy the project, give it the appropriate name and delete any objects that can be imported by CODESCRIBE. If an existing project following the template naming scheme is found, the new template will use an incremented version number.

To generate a project from a template file, you need two things: the `<project_name>_template_v<X>.project` file and a folder named `<project_name>` with the files exported by the `Export To Files` script. To generate a project, copy the template project in the same location and rename it to `<project_name>.project`. Open the copy with CODESYS and use the `Import From Files` button to import the project files.

## Exporting and Importing Communication Devices

_Full mode only; `st-only` mode exports no devices at all._

Exporting communication devices has been hardcoded to create folders for top-level devices under `Communication`. Any devices under these top-level devices will be exported using native CODESYS xml. This is done because the top-level devices can not be removed from the CODESYS project.

**If this functionality is causing you problems, it can be disabled by adding a folder with the name `_NO_EXPORT` directly under `Communication`.** You can then still rely on your project template to carry your communication configurations.

Devices that have no `Communication` object at all are also supported. The communication step is skipped for that device and no `communication` folder is created in the export.

A second layout is also supported: on standard CODESYS hardware, Ethernet, Modbus and fieldbus devices often sit in the device tree as direct children of the PLC device, next to `Plc Logic`, rather than under a `Communication` node. These device-tree siblings are exported to `<device>/devices/<name>.xml` using a native recursive export, one file per top-level device. Children that contain an `Application` (for example the SafetyPLC and StandardPLC of a compound safety project) are excluded, as they are already exported through their own device entrypoint.

On import, each tracked device is removed and recreated from its exported xml. Devices fixed by the device package (for example `Local_IO` and `HMI` on IFM hardware) cannot be removed; they are skipped with a message and their configuration is carried by the project template instead.

**To disable the device-tree export, add a folder with the name `_NO_EXPORT` as a direct child of the PLC device.** The existing `_NO_EXPORT` folder under `Communication` continues to disable only the `Communication` export.

## Export folder locked (Windows)

`Export To Files` writes the export into a sibling folder named `<project_name>.codescribe_staging` and only swaps it into place once the export completes, so a mid-export failure cannot destroy the existing on-disk copy.

If the target folder is locked (an open Explorer window, IDE, git client or antivirus) and cannot be swapped, the staged files are synced into it instead and the export still succeeds. If that also fails, the error dialog reports the staging folder path; the completed export is preserved there, so nothing is lost.

If the export folder is a directory junction or symbolic link, for example `mklink /J <project_name> C:\repos\<repo>\<folder>` so that the export lands straight in a git checkout, the export writes through the link: the staged files are synced into the linked folder, files and empty directories the export did not write are removed from it, and the link itself stays in place. A `.git` entry inside the export folder is never removed, whichever path the export takes: an export folder that holds one is synced in place rather than swapped.

`.md` files in the export folder and its subfolders are kept on every export, so notes can live beside the exported code. The export never writes or imports them, and in `st-only` mode a directory holding only `.md` files creates no folder on import.

## Status

CODESCRIBE has been tested only on CODESYS V3.5 SP11, using the project structure supplied by the IFM CR711s packages. Version 0.2.0 was validated end-to-end on V3.5 SP11 (32-bit) with an IFM CR711S compound (Standard + SIL2) project: export/import round-trip, code generation, simulation and a hardware download.

See [CHANGELOG.md](CHANGELOG.md) for version history and upgrade notes.

## Installing

### Using the install script

Using the install script requires Python 3 to be installed on your system (https://www.python.org/downloads/).

Once the repo is cloned, run `install.bat` as administrator. This will in turn run `install.py`.

Once installed, proceed to [Adding the Script Toolbar to CODESYS](#adding-the-script-toolbar-to-codesys).

### Installing manually

Copy `config.json` to `C:\<CODESYS INSTALL LOCATION>\CODESYS\Script Commands`. The `Script Commands` folder may need to be created.

Open the copy of `config.json` and edit the `"Icon"` and `"Path"` fields to point to their respective locations in cloned repo (under `src` and `icons`). For example, this config:

```json
"Icon": "export_to_files.ico",
"Path": "script_export_to_files.py",
```

Should be changed to:

```json
"Icon": "<PATH TO REPO>\\icons\\export_to_files.ico",
"Path": "<PATH TO REPO>\\src\\script_export_to_files.py",
```

_NOTE: the escaped backslashes (`\\`) are required for windows paths in json_

Once installed, proceed to [Adding the Script Toolbar to CODESYS](#adding-the-script-toolbar-to-codesys).

## Adding the Script Toolbar to CODESYS

1. Select Tools -> Customize

    ![Step 1](docs/step_1.png)

2. Select Toolbars

    ![Step 2](docs/step_2.png)

3. Select the blank toolbar at the bottom of the list and click "Add toolbar". Call it `Scripts`.

    ![Step 3](docs/step_3.png)

4. Expand `Scripts`, select the blank spot and click "Add command"

    ![Step 4](docs/step_4.png)

5. Under Categories, scroll down, select ScriptEngine Commands and pick the script you want to add

    - Scripts supplied by this repo are `Export To Files`, `Export Lib To Files`, `Import From Files`, `Save As Template`, `Update From Template` and `Release`

    ![Step 5](docs/step_5.png)

6. Repeat the process to add the other scripts

    ![Step 6](docs/step_6.png)

7. Click OK to save changes

    ![Step 7](docs/step_7.png)

8. You should now have new icons available in your toolbar

    ![Step 8](docs/step_8.png)

## Development

The scripts run inside the CODESYS ScriptEngine, which embeds IronPython 2.7:

- All code in `src/` must be Python 2.7 compatible.
- Source files must be pure ASCII. IronPython enforces PEP 263 (ASCII source unless an encoding is declared), and a single stray em-dash or smart quote in a comment will make CODESYS refuse to load the file.
- `main` is protected: changes go through a pull request and the CI checks must pass.
- Changes that alter the export format or behaviour should be noted in [CHANGELOG.md](CHANGELOG.md).

CI runs three jobs on every pull request (see `.github/workflows/ci.yml` and `tools/ci/`):

- `ascii-check`: fails on any non-ASCII byte in `src/*.py`, then compiles every src file with Python 3.
- `ironpython`: compiles every src file with real IronPython 2.7.12 (catches Python 2 syntax errors), imports the library modules against a stubbed `scriptengine` (catches module-scope errors), and runs the four renderer test suites, the two ST-only test suites and the release test suite under IronPython 2.7.
- `ladder`: runs the same test suites under Python 3.

The ST-only tests (`tools/st/tests/`) drive the export, the import and the template stripping against a small fake of the ScriptEngine object tree, as CODESYS itself is not available in CI. The release tests (`tools/release/tests/`) do the same for the build steps, and pack and publish real archives into a git repository in a temporary folder.

Note that `python -m py_compile` under Python 3 is not a sufficient local check; it misses both failure classes above.

## CODESYS Scripting Docs

- https://help.codesys.com/webapp/idx-scriptingengine;product=ScriptEngine;version=3.5.10.0 (dead link)
- `C:\<CODESYS INSTALL LOCATION>\CODESYS\Online Help\en\ScriptEngine.chm`
- [ScriptEngine V3.5 SP11 API Reference (converted from CHM)](docs/references/codesys_scriptengine_v3.5_sp11_api_reference.md)

## Similar Projects

- https://github.com/18thCentury/CodeSys
