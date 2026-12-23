# REMEMBER: this must stay valid under IronPython 2.7 as well as Python 3.
"""Tests for the ST-only export, import and template stripping.

CODESYS is not available here, so a small fake stands in for the ScriptEngine
object tree: names, type GUIDs, children, find, the create_* calls, remove,
and textual_declaration / textual_implementation documents. The tests cover
what would break a working project: which files the export writes, that the
import only touches what differs, what it reports, and what a template keeps.

    python tools/st/tests/test_st_sync.py
"""

from __future__ import print_function, unicode_literals

import io
import os
import runpy
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..", "..", "..")
sys.path.insert(0, os.path.join(REPO, "src"))
sys.path.insert(0, os.path.join(REPO, "tools", "ci"))  # stubbed scriptengine

import import_from_files  # noqa: E402
from object_type import GUID_TYPE_MAPPING, ObjectType, get_object_type  # noqa: E402
import scriptengine  # noqa: E402
import st_export  # noqa: E402
import st_files  # noqa: E402
import st_sync  # noqa: E402

failures = []


def check(name, condition, detail=""):
    if condition:
        print("OK      " + name)
        return
    failures.append(name)
    print("FAIL    " + name + ((": " + detail) if detail else ""))


def check_equal(name, actual, expected):
    check(name, actual == expected, "expected %r, got %r" % (expected, actual))


# --- a stand-in for the ScriptEngine object tree -----------------------------

TYPE_TO_GUID = dict((obj_type, guid) for guid, obj_type in GUID_TYPE_MAPPING.items())
TYPE_TO_GUID[ObjectType.UNKNOWN] = "00000000-0000-0000-0000-000000000000"


class FakeText(object):
    def __init__(self, text):
        self.text = text
        self.replace_calls = 0

    def replace(self, text):
        self.text = text
        self.replace_calls += 1


class FakeObject(object):
    def __init__(self, name, obj_type, declaration=None, implementation=None):
        self._name = name
        self.type = TYPE_TO_GUID[obj_type]
        self.children = []
        self.parent = None
        self.removed = False
        self.has_textual_declaration = declaration is not None
        self.has_textual_implementation = implementation is not None
        if declaration is not None:
            self.textual_declaration = FakeText(declaration)
        if implementation is not None:
            self.textual_implementation = FakeText(implementation)

    def get_name(self):
        return self._name

    def get_children(self):
        return list(self.children)

    def find(self, name, recursive=False):
        found = [c for c in self.children if c._name == name]
        if recursive:
            for child in self.children:
                found.extend(child.find(name, recursive=True))
        return found

    def add(self, child):
        child.parent = self
        self.children.append(child)
        return child

    def remove(self):
        self.parent.children.remove(self)
        self.removed = True

    def create_folder(self, name):
        self.add(FakeObject(name, ObjectType.FOLDER))

    def create_pou(self, name):
        return self.add(FakeObject(name, ObjectType.POU, "PROGRAM " + name + "\nVAR\nEND_VAR\n", ""))

    def create_dut(self, name):
        return self.add(FakeObject(name, ObjectType.DUT, "TYPE " + name + " :\nSTRUCT\nEND_STRUCT\nEND_TYPE\n"))

    def create_gvl(self, name):
        return self.add(FakeObject(name, ObjectType.GVL, "VAR_GLOBAL\nEND_VAR\n"))

    def create_method(self, name):
        return self.add(FakeObject(name, ObjectType.METHOD, "METHOD " + name + "\nVAR\nEND_VAR\n", ""))

    def create_action(self, name, language):
        return self.add(FakeObject(name, ObjectType.ACTION, None, ""))

    def create_transition(self, name, language):
        return self.add(FakeObject(name, ObjectType.TRANSITION, None, ""))

    def create_property(self, name, return_type, language):
        # Like the Add Object dialog: both accessors come with the property.
        prop = self.add(FakeObject(name, ObjectType.PROPERTY, "PROPERTY " + name + " : " + return_type + "\n"))
        prop.add(FakeObject("Get", ObjectType.PROPERTY_METHOD, "VAR\nEND_VAR\n", ""))
        prop.add(FakeObject("Set", ObjectType.PROPERTY_METHOD, "VAR\nEND_VAR\n", ""))
        return prop

    def export_native(self, destination, recursive=False):
        self.exported_recursive = recursive
        with io.open(destination, "w", encoding="utf-8") as f:
            # Indented like a real native export; write_native's regex expects it.
            f.write('  <Single Name="Timestamp" Type="long">1234</Single>\n  <Visu name="' + self._name + '"/>\n')


def build_application():
    """The project side of a round trip, with one of everything."""
    app = FakeObject("Application", ObjectType.UNKNOWN)

    motor = app.add(
        FakeObject("FB_Motor", ObjectType.POU, "FUNCTION_BLOCK FB_Motor\nVAR\n\tx : INT;\nEND_VAR\n", "x := x + 1;\n")
    )
    motor.add(FakeObject("Start", ObjectType.METHOD, "METHOD Start : BOOL\nVAR\nEND_VAR\n", "Start := TRUE;\n"))
    motor.add(FakeObject("Reset", ObjectType.ACTION, None, "x := 0;\n"))
    speed = motor.add(FakeObject("Speed", ObjectType.PROPERTY, "PROPERTY PUBLIC Speed : INT\n"))
    speed.add(FakeObject("Get", ObjectType.PROPERTY_METHOD, "VAR\nEND_VAR\n", "Speed := x;\n"))
    speed.add(FakeObject("Set", ObjectType.PROPERTY_METHOD, "VAR\nEND_VAR\n", "x := Speed;\n"))

    app.add(FakeObject("ST_Point", ObjectType.DUT, "TYPE ST_Point :\nSTRUCT\n\tx : INT;\nEND_STRUCT\nEND_TYPE\n"))
    app.add(FakeObject("GVL", ObjectType.GVL, "VAR_GLOBAL\n\tg : INT;\nEND_VAR\n"))
    app.add(
        FakeObject("PersistentVars", ObjectType.GVL_PERSISTENT, "VAR_GLOBAL PERSISTENT RETAIN\n\tp : INT;\nEND_VAR\n")
    )

    utils = app.add(FakeObject("Utils", ObjectType.FOLDER))
    utils.add(
        FakeObject("F_Add", ObjectType.POU, "FUNCTION F_Add : INT\nVAR_INPUT\n\ta : INT;\nEND_VAR\n", "F_Add := a;\n")
    )

    # A ladder POU: declaration only, but an ST method of its own.
    ladder = app.add(FakeObject("LD_Main", ObjectType.POU, "PROGRAM LD_Main\nVAR\nEND_VAR\n", None))
    ladder.add(FakeObject("Step", ObjectType.METHOD, "METHOD Step\nVAR\nEND_VAR\n", "LD_Main();\n"))

    # An ST POU with a ladder action: the POU is text, one member is not.
    mixed = app.add(FakeObject("FB_Mixed", ObjectType.POU, "FUNCTION_BLOCK FB_Mixed\nVAR\nEND_VAR\n", ";\n"))
    mixed.add(FakeObject("Act", ObjectType.ACTION, None, None))
    mixed.add(FakeObject("Tick", ObjectType.METHOD, "METHOD Tick\nVAR\nEND_VAR\n", ";\n"))

    app.add(FakeObject("Visu", ObjectType.VISUALISATION))
    app.add(FakeObject("TaskConfig", ObjectType.TASK_CONFIGURATION))
    app.add(FakeObject("Library Manager", ObjectType.LIBRARY_MANAGER))
    return app


class FakeProject(FakeObject):
    """A project as scriptengine.projects holds it: the object tree and its file."""

    def __init__(self, path, applications):
        FakeObject.__init__(self, "Project", ObjectType.UNKNOWN)
        self.path = path
        self.dirty = False
        self.closed = False
        self.saved = False
        for device_name, application in applications:
            device = self.add(FakeObject(device_name, ObjectType.DEVICE))
            device.add(application)

    def close(self):
        self.closed = True

    def save(self):
        self.saved = True


class FakeProjects(object):
    """scriptengine.projects: the primary project, and what opening a file gives."""

    def __init__(self, primary, open_project=None):
        self.primary = primary
        self.by_path = {}
        self._open_project = open_project

    def open(self, path, primary=True):
        project = self._open_project(path)
        self.by_path[path] = project
        if primary:
            self.primary = project
        return project

    def get_by_path(self, path):
        return self.by_path[path]


class FakeUi(object):
    def __init__(self):
        self.infos = []
        self.errors = []

    def prompt(self, message, **kwargs):
        return FakePromptResult.Yes

    def info(self, message):
        self.infos.append(message)

    def error(self, message):
        self.errors.append(message)


class FakeSystem(object):
    def __init__(self):
        self.ui = FakeUi()


class FakePromptResult(object):
    Yes = "Yes"
    No = "No"


def run_script(file_name, projects):
    """Run an entry script from src/ against projects; returns (the exception it raised or None, the ui)."""
    saved = (scriptengine.projects, scriptengine.system, scriptengine.PromptResult)
    scriptengine.projects = projects
    scriptengine.system = FakeSystem()
    scriptengine.PromptResult = FakePromptResult
    ui = scriptengine.system.ui
    try:
        runpy.run_path(os.path.join(REPO, "src", file_name), run_name="__main__")
        return None, ui
    except Exception as error:
        return error, ui
    finally:
        scriptengine.projects, scriptengine.system, scriptengine.PromptResult = saved


def build_project(applications):
    """A project with one device per (device name, application) given."""
    project = FakeObject("Project", ObjectType.UNKNOWN)
    for device_name, application in applications:
        device = project.add(FakeObject(device_name, ObjectType.DEVICE))
        device.add(application)
    return project


class FakeConnector(object):
    def __init__(self, interface, role):
        self.interface = interface
        self.connector_role = role


def fake_device(name, child=(), parent=()):
    """A device with child connectors (what it plugs into) and parent connectors (what plugs into it).

    Roles alternate between the .NET enum's name and its value, as
    IronPython shows either depending on how it is read.
    """
    device = FakeObject(name, ObjectType.DEVICE)
    device.connectors = [FakeConnector(i, "Child" if n % 2 else 1) for n, i in enumerate(child)]
    device.connectors += [FakeConnector(i, "Parent" if n % 2 else 0) for n, i in enumerate(parent)]
    return device


def build_can_tree(device):
    """Two CAN buses, each with a CANopen manager; three slaves, a local device and J1939."""
    can0 = device.add(fake_device("CANbus", child=["Common.CANbusInterface"], parent=["Common.CANbus"]))
    manager = can0.add(fake_device("CANopen_Manager", child=["Common.CANbus"], parent=["Common.CANopen"]))
    drive = manager.add(fake_device("Drive_1", child=["Common.CANopen"]))
    drive.add(fake_device("Drive_1_Module", child=["Local.Module"]))
    io_node = manager.add(fake_device("IO_Node"))
    # The role as IronPython prints a qualified .NET enum value.
    io_node.connectors = [FakeConnector("Common.CANopen", "ConnectorRole.Child")]
    can0.add(fake_device("CANopen_Device", child=["Common.CANbus"]))
    can1 = device.add(fake_device("CANbus_1", child=["Common.CANbusInterface"], parent=["Common.CANbus"]))
    manager2 = can1.add(fake_device("CANopen_Manager_2"))
    # The roles as IronPython prints a qualified .NET enum value.
    manager2.connectors = [
        FakeConnector("Common.CANbus", "ConnectorRole.Child"),
        FakeConnector("Common.CANopen", "ConnectorRole.Parent"),
    ]
    manager2.add(fake_device("IO_Node", child=["Common.CANopen"]))
    j1939 = can1.add(fake_device("J1939_Manager", child=["Common.CANbus"], parent=["Common.J1939"]))
    j1939.add(fake_device("Engine_ECU", child=["Common.J1939"]))
    return {
        "bus": can0,
        "manager": manager,
        "manager2": manager2,
        "drive": drive,
        "local": can0.find("CANopen_Device")[0],
        "j1939": j1939,
        "ecu": j1939.children[0],
    }


def build_template_application():
    """What a template holds in ST-only mode: everything the export skips."""
    app = FakeObject("Application", ObjectType.UNKNOWN)
    app.add(FakeObject("LD_Main", ObjectType.POU, "PROGRAM LD_Main\nVAR\nEND_VAR\n", None))
    mixed = app.add(FakeObject("FB_Mixed", ObjectType.POU, "FUNCTION_BLOCK FB_Mixed\nVAR\nEND_VAR\n", ";\n"))
    mixed.add(FakeObject("Act", ObjectType.ACTION, None, None))
    app.add(FakeObject("Visu", ObjectType.VISUALISATION))
    app.add(FakeObject("TaskConfig", ObjectType.TASK_CONFIGURATION))
    app.add(FakeObject("Library Manager", ObjectType.LIBRARY_MANAGER))
    return app


def list_files(folder):
    found = []
    for dir_path, _dir_names, file_names in os.walk(folder):
        for file_name in file_names:
            relative = os.path.relpath(os.path.join(dir_path, file_name), folder)
            found.append(relative.replace(os.sep, "/"))
    return sorted(found)


def read(path):
    with io.open(path, "r", encoding="utf-8") as f:
        return f.read()


def write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def find(obj, *names):
    for name in names:
        obj = obj.find(name)[0]
    return obj


def total_replace_calls(obj):
    count = 0
    for attr in ("textual_declaration", "textual_implementation"):
        doc = getattr(obj, attr, None)
        if doc is not None:
            count += doc.replace_calls
    for child in obj.get_children():
        count += total_replace_calls(child)
    return count


EXPECTED_FILES = [
    "FB_Mixed.Tick.st",
    "FB_Mixed.st",
    "FB_Motor.Reset.action.st",
    "FB_Motor.Speed.property.st",
    "FB_Motor.Start.st",
    "FB_Motor.st",
    "GVL.gvl.st",
    "LD_Main.Step.st",
    "PersistentVars.gvl.st",
    "ST_Point.st",
    "TaskConfig.xml",
    "Utils/F_Add.st",
    "Visu.vis.xml",
]

work = tempfile.mkdtemp()
try:
    # --- export -------------------------------------------------------------
    export_folder = os.path.join(work, "export")
    os.mkdir(export_folder)
    exporter = st_export.StExporter()
    source_app = build_application()
    exporter.export_children(source_app, export_folder)

    check_equal(
        "export writes the .st files and the visualisation, nothing else", list_files(export_folder), EXPECTED_FILES
    )
    check_equal("export counts .st files", exporter.stats.st_files, 11)
    check_equal("export counts visualisations", exporter.stats.visualisations, 1)
    check_equal("export counts task configurations", exporter.stats.task_configurations, 1)
    check("task configuration is exported with its tasks", find(source_app, "TaskConfig").exported_recursive is True)
    check("visualisation is exported alone", find(source_app, "Visu").exported_recursive is False)
    check_equal("export names what has no ST body", exporter.stats.graphical, ["LD_Main", "FB_Mixed.Act"])
    check_equal(
        "export names what is not ST",
        exporter.stats.other,
        [("Library Manager", ObjectType.LIBRARY_MANAGER)],
    )
    check_equal(
        "POU file is declaration, delimiter, implementation",
        read(os.path.join(export_folder, "FB_Motor.st")),
        "FUNCTION_BLOCK FB_Motor\nVAR\n\tx : INT;\nEND_VAR\n"
        + st_files.IMPLEMENTATION_DELIMITER_INSERT
        + "x := x + 1;\n",
    )
    check_equal(
        "action file is the implementation alone",
        read(os.path.join(export_folder, "FB_Motor.Reset.action.st")),
        "x := 0;\n",
    )
    check_equal(
        "GVL file is the declaration alone",
        read(os.path.join(export_folder, "GVL.gvl.st")),
        "VAR_GLOBAL\n\tg : INT;\nEND_VAR\n",
    )
    check(
        "visualisation xml has its timestamp zeroed like the full export",
        '<Single Name="Timestamp" Type="long">0</Single>' in read(os.path.join(export_folder, "Visu.vis.xml")),
    )
    summary = exporter.stats.summary()
    check(
        "summary counts",
        "Wrote 11 .st file(s), 1 visualisation(s), 1 task configuration(s), 0 CANopen manager(s)"
        + " and 0 CANopen slave(s)."
        in summary,
        summary,
    )
    check("summary names the graphical POU", "LD_Main" in summary, summary)

    # --- import into a template: everything is added ---------------------------
    app = build_template_application()
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)

    check_equal(
        "fresh import adds every .st file and the folder",
        sorted(report.added),
        sorted(
            [
                "FB_Mixed.Tick.st",
                "FB_Motor.Reset.action.st",
                "FB_Motor.Speed.property.st",
                "FB_Motor.Start.st",
                "FB_Motor.st",
                "GVL.gvl.st",
                "LD_Main.Step.st",
                "PersistentVars.gvl.st",
                "ST_Point.st",
                "Utils/",
                "Utils/F_Add.st",
            ]
        ),
    )
    check_equal("fresh import: the ST POU in the template is unchanged", report.unchanged, ["FB_Mixed.st"])
    check_equal("fresh import updates nothing", report.updated, [])
    check_equal("fresh import ignores the xml", report.ignored, ["TaskConfig.xml", "Visu.vis.xml"])
    check_equal("fresh import removes nothing", report.removed, [])
    check_equal("fresh import has no failures", report.failed, [])
    check_equal("imported POU implementation", find(app, "FB_Motor").textual_implementation.text, "x := x + 1;\n")
    check_equal(
        "imported POU declaration",
        find(app, "FB_Motor").textual_declaration.text,
        "FUNCTION_BLOCK FB_Motor\nVAR\n\tx : INT;\nEND_VAR\n",
    )
    check_equal("imported action", find(app, "FB_Motor", "Reset").textual_implementation.text, "x := 0;\n")
    check_equal(
        "imported property keeps both accessors",
        [c.get_name() for c in find(app, "FB_Motor", "Speed").get_children()],
        ["Get", "Set"],
    )
    check_equal(
        "imported property Set", find(app, "FB_Motor", "Speed", "Set").textual_implementation.text, "x := Speed;\n"
    )
    check_equal(
        "imported method of the ladder POU", find(app, "LD_Main", "Step").textual_implementation.text, "LD_Main();\n"
    )
    check("the ladder POU is still graphical", not find(app, "LD_Main").has_textual_implementation)
    check("the ladder action survived", not find(app, "FB_Mixed", "Act").removed)
    check_equal(
        "imported function in its folder", find(app, "Utils", "F_Add").textual_implementation.text, "F_Add := a;\n"
    )
    check("task configuration is untouched", find(app, "TaskConfig") is not None)

    # --- a second export of the imported project is byte-identical --------------
    second_folder = os.path.join(work, "second")
    os.mkdir(second_folder)
    st_export.StExporter().export_children(app, second_folder)
    check_equal("re-export writes the same files", list_files(second_folder), EXPECTED_FILES)
    identical = True
    for relative in EXPECTED_FILES:
        if relative.endswith(".st") and read(os.path.join(export_folder, relative)) != read(
            os.path.join(second_folder, relative)
        ):
            identical = False
            print("        differs: " + relative)
    check("re-export is byte-identical", identical)

    # --- a second import changes nothing -----------------------------------------
    before = total_replace_calls(app)
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("second import adds nothing", report.added, [])
    check_equal("second import updates nothing", report.updated, [])
    check_equal("second import leaves every file unchanged", len(report.unchanged), 11)
    check_equal("second import writes no text", total_replace_calls(app), before)

    # --- only the file that differs is applied ------------------------------------
    write(
        os.path.join(export_folder, "Utils", "F_Add.st"),
        "FUNCTION F_Add : INT\nVAR_INPUT\n\ta : INT;\nEND_VAR\n"
        + st_files.IMPLEMENTATION_DELIMITER_INSERT
        + "F_Add := a + 1;\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("edited file is updated", report.updated, ["Utils/F_Add.st"])
    check_equal("other files are unchanged", len(report.unchanged), 10)
    check_equal(
        "edited implementation applied", find(app, "Utils", "F_Add").textual_implementation.text, "F_Add := a + 1;\n"
    )
    check_equal("unedited declaration not rewritten", find(app, "Utils", "F_Add").textual_declaration.replace_calls, 1)

    # --- line endings, a BOM and trailing blank lines are not changes --------------
    write(
        os.path.join(export_folder, "FB_Motor.st"),
        "\ufeffFUNCTION_BLOCK FB_Motor\r\nVAR\r\n\tx : INT;\r\nEND_VAR\r\n\r\n"
        + st_files.IMPLEMENTATION_DELIMITER
        + "\r\n\r\nx := x + 1;\r\n\r\n\r\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check("CRLF, BOM and trailing newlines are not a change", "FB_Motor.st" in report.unchanged, repr(report.updated))

    # --- an object whose file is gone is removed from the project -----------------------
    os.remove(os.path.join(export_folder, "GVL.gvl.st"))
    os.remove(os.path.join(export_folder, "FB_Motor.Start.st"))
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal(
        "objects whose file is gone are removed", sorted(report.removed), ["FB_Motor.Start (METHOD)", "GVL (GVL)"]
    )
    check_equal("the GVL is gone from the project", app.find("GVL"), [])
    check_equal("the method is gone from the project", find(app, "FB_Motor").find("Start"), [])
    check("the POU that lost a method stays", not find(app, "FB_Motor").removed)
    check("a graphical POU is never removed", not find(app, "LD_Main").removed)
    check("the task configuration is never removed", not find(app, "TaskConfig").removed)
    check_equal("removal leaves the rest unchanged", report.failed, [])

    # --- a member file left behind by a deleted POU fails, the POU goes -----------------
    os.remove(os.path.join(export_folder, "FB_Mixed.st"))
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("deleted POU is removed with its members", report.removed, ["FB_Mixed (POU)"])
    check_equal("the POU is gone", app.find("FB_Mixed"), [])
    check(
        "the member file left behind fails",
        "FB_Mixed.Tick.st" in [label for label, _error in report.failed],
        repr(report.failed),
    )
    check("the failure says the POU is missing", "not in the project" in report.failed[0][1], report.failed[0][1])
    os.remove(os.path.join(export_folder, "FB_Mixed.Tick.st"))

    # --- a folder with no directory loses its tracked objects, keeps the rest -----------
    folder_obj = app.add(FakeObject("Diagrams", ObjectType.FOLDER))
    folder_obj.add(FakeObject("LD_Only", ObjectType.POU, "PROGRAM LD_Only\n", None))
    folder_obj.add(FakeObject("ST_Gone", ObjectType.POU, "PROGRAM ST_Gone\n", ";\n"))
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("the ST POU in the missing folder is removed", report.removed, ["Diagrams/ST_Gone (POU)"])
    check("the folder holding a ladder POU stays", not folder_obj.removed)
    folder_obj.find("LD_Only")[0].remove()
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("an emptied folder with no directory goes", report.removed, ["Diagrams/ (folder)"])
    check("the folder is gone", folder_obj.removed)

    # --- a file whose kind clashes with the project fails, nothing is created -------
    write(
        os.path.join(export_folder, "ST_Point.st"),
        "FUNCTION_BLOCK ST_Point\nVAR\nEND_VAR\n" + st_files.IMPLEMENTATION_DELIMITER_INSERT + ";\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check_equal("kind clash is a failure", [label for label, _error in report.failed], ["ST_Point.st"])
    check(
        "kind clash names the existing kind", "exists in the project as DUT" in report.failed[0][1], report.failed[0][1]
    )
    check_equal("kind clash creates nothing", [get.get_name() for get in app.find("ST_Point")], ["ST_Point"])
    check("a failure makes the dialog an error", report.has_failures())
    check("summary lists the failure", "ST_Point.st:" in report.summary(), report.summary())

    # --- a method file whose POU is missing fails ------------------------------------
    write(
        os.path.join(export_folder, "FB_Gone.Run.st"),
        "METHOD Run\nVAR\nEND_VAR\n" + st_files.IMPLEMENTATION_DELIMITER_INSERT + ";\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check("missing parent POU is a failure", "FB_Gone.Run.st" in [label for label, _error in report.failed])
    os.remove(os.path.join(export_folder, "FB_Gone.Run.st"))

    # --- properties -------------------------------------------------------------------
    write(
        os.path.join(export_folder, "FB_Motor.Speed.property.st"),
        st_files.format_property_file(
            "PROPERTY PUBLIC Speed : INT\n", [("Get", "VAR\nEND_VAR\n", "Speed := x * 2;\n")]
        ),
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check(
        "property with a dropped accessor is updated",
        "FB_Motor.Speed.property.st" in report.updated,
        repr(report.failed),
    )
    check_equal(
        "dropped accessor is removed", [c.get_name() for c in find(app, "FB_Motor", "Speed").get_children()], ["Get"]
    )
    check_equal(
        "kept accessor is updated",
        find(app, "FB_Motor", "Speed", "Get").textual_implementation.text,
        "Speed := x * 2;\n",
    )

    write(
        os.path.join(export_folder, "FB_Motor.Speed.property.st"),
        st_files.format_property_file(
            "PROPERTY PUBLIC Speed : INT\n",
            [("Get", "VAR\nEND_VAR\n", "Speed := x * 2;\n"), ("Set", "VAR\nEND_VAR\n", "x := Speed;\n")],
        ),
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check(
        "an accessor the project lacks is a failure",
        "FB_Motor.Speed.property.st" in [label for label, _error in report.failed],
    )
    check(
        "the failure says to add the accessor in CODESYS",
        "add it in CODESYS" in report.failed[-1][1],
        report.failed[-1][1],
    )

    write(
        os.path.join(export_folder, "FB_Motor.Count.property.st"),
        st_files.format_property_file(
            "{attribute 'monitoring' := 'variable'}\nPROPERTY Count : DINT\n",
            [("Get", "VAR\nEND_VAR\n", "Count := 1;\n")],
        ),
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check("a new property is added", "FB_Motor.Count.property.st" in report.added, repr(report.failed))
    check_equal(
        "new property keeps only the listed accessor",
        [c.get_name() for c in find(app, "FB_Motor", "Count").get_children()],
        ["Get"],
    )
    check_equal(
        "new property carries the file's declaration",
        find(app, "FB_Motor", "Count").textual_declaration.text,
        "{attribute 'monitoring' := 'variable'}\nPROPERTY Count : DINT\n",
    )

    write(os.path.join(export_folder, "FB_Motor.Broken.property.st"), "PROPERTY Broken\n")
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check(
        "a property without a return type cannot be created",
        "FB_Motor.Broken.property.st" in [label for label, _error in report.failed],
    )
    check_equal("no property created without a return type", find(app, "FB_Motor").find("Broken"), [])

    # --- a .st file for a graphical POU is refused ---------------------------------------
    write(
        os.path.join(export_folder, "LD_Main.st"),
        "PROGRAM LD_Main\nVAR\nEND_VAR\n" + st_files.IMPLEMENTATION_DELIMITER_INSERT + ";\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(export_folder, app, "", report)
    check("a .st file for a graphical POU is a failure", "LD_Main.st" in [label for label, _error in report.failed])
    check("the ladder POU stays graphical", not find(app, "LD_Main").has_textual_implementation)

    # --- the report text ------------------------------------------------------------------
    report = st_sync.SyncReport()
    for i in range(12):
        report.added.append("Pou%d.st" % i)
    report.updated.append("X.st")
    report.removed.append("Old (POU)")
    summary = report.summary()
    check("summary caps long lists", "... and 4 more (see the message view)" in summary, summary)
    check("summary lists what was removed", "Old (POU)" in summary, summary)
    check("summary without failures has no failed line", "Failed" not in summary, summary)
    check("details list everything", "Pou11.st" in report.details())

    # --- template stripping ----------------------------------------------------------------
    app = build_application()
    removed = st_sync.remove_tracked_objects(app.get_children())
    check_equal(
        "template loses what the import recreates",
        sorted(removed),
        sorted(["FB_Motor", "ST_Point", "GVL", "Utils/F_Add", "Utils/", "LD_Main.Step", "FB_Mixed.Tick"]),
    )
    check_equal(
        "template keeps the rest",
        sorted(c.get_name() for c in app.get_children()),
        sorted(["LD_Main", "FB_Mixed", "PersistentVars", "Visu", "TaskConfig", "Library Manager"]),
    )
    check_equal(
        "template keeps the persistent list as one",
        get_object_type(find(app, "PersistentVars")),
        ObjectType.GVL_PERSISTENT,
    )
    check_equal("the ladder POU keeps no ST method", [c.get_name() for c in find(app, "LD_Main").get_children()], [])
    check_equal(
        "a POU with a graphical member keeps the member and loses the ST one",
        [c.get_name() for c in find(app, "FB_Mixed").get_children()],
        ["Act"],
    )

    # --- a persistent list survives the template round trip as a persistent list ------------
    round_folder = os.path.join(work, "round")
    os.mkdir(round_folder)
    st_export.StExporter().export_children(build_application(), round_folder)
    report = st_sync.SyncReport()
    st_sync.sync_directory(round_folder, app, "", report)
    check_equal("round trip: nothing failed", report.failed, [])
    check("round trip: the persistent list is not created", "PersistentVars.gvl.st" in report.unchanged, repr(report))
    check_equal(
        "round trip: the persistent list keeps its type",
        get_object_type(find(app, "PersistentVars")),
        ObjectType.GVL_PERSISTENT,
    )
    write(
        os.path.join(round_folder, "PersistentVars.gvl.st"),
        "VAR_GLOBAL PERSISTENT RETAIN\n\tp : INT;\n\tq : INT;\nEND_VAR\n",
    )
    report = st_sync.SyncReport()
    st_sync.sync_directory(round_folder, app, "", report)
    check_equal("round trip: a changed persistent list is updated in place", report.updated, ["PersistentVars.gvl.st"])
    check_equal(
        "round trip: and keeps its type",
        get_object_type(find(app, "PersistentVars")),
        ObjectType.GVL_PERSISTENT,
    )

    # --- the export folder holds the application's contents directly ------------------------
    flat_folder = os.path.join(work, "flat")
    os.mkdir(flat_folder)
    stats = st_export.export_project(build_project([("CODESYS_SoftPLC", build_application())]), flat_folder)
    check_equal("one device: the application's contents are the export folder", list_files(flat_folder), EXPECTED_FILES)
    check_equal("one device: the stats come back", stats.st_files, 11)
    check_equal(
        "one device without a CAN bus: no CANopen device", (stats.canopen_managers, stats.canopen_slaves), (0, 0)
    )

    project = build_project([("CODESYS_SoftPLC", build_template_application())])
    report = import_from_files.import_st_only(project, flat_folder)
    app = find(project, "CODESYS_SoftPLC", "Application")
    check("one device: import reads the flat layout", "FB_Motor.st" in report.added, repr(report.failed))
    check(
        "one device: labels carry no device prefix",
        all("/" not in label or label.startswith("Utils/") for label in report.added),
        repr(report.added),
    )
    check_equal("one device: nothing failed", report.failed, [])

    # --- the previous <device>/application layout still imports ------------------------------
    legacy_folder = os.path.join(work, "legacy")
    os.makedirs(os.path.join(legacy_folder, "CODESYS_SoftPLC", "application"))
    st_export.StExporter().export_children(
        build_application(), os.path.join(legacy_folder, "CODESYS_SoftPLC", "application")
    )
    project = build_project([("CODESYS_SoftPLC", build_template_application())])
    report = import_from_files.import_st_only(project, legacy_folder)
    app = find(project, "CODESYS_SoftPLC", "Application")
    check("legacy layout: import reads <device>/application", "FB_Motor.st" in report.added, repr(report.failed))
    check_equal("legacy layout: no folder named after the device is created", app.find("CODESYS_SoftPLC"), [])
    check_equal("legacy layout: nothing failed", report.failed, [])

    # --- several devices get a folder each ------------------------------------------------------
    multi_folder = os.path.join(work, "multi")
    os.mkdir(multi_folder)
    project = build_project([("SafetyPLC", build_application()), ("StandardPLC", build_application())])
    st_export.export_project(project, multi_folder)
    check_equal(
        "two devices: one folder per device, no application level",
        list_files(multi_folder),
        sorted(["SafetyPLC/" + f for f in EXPECTED_FILES] + ["StandardPLC/" + f for f in EXPECTED_FILES]),
    )
    project = build_project(
        [("SafetyPLC", build_template_application()), ("StandardPLC", build_template_application())]
    )
    report = import_from_files.import_st_only(project, multi_folder)
    check(
        "two devices: labels carry the device name", "StandardPLC/FB_Motor.st" in report.added, repr(report.added[:5])
    )
    check(
        "two devices: both applications filled",
        find(project, "SafetyPLC", "Application").find("FB_Motor") != []
        and find(project, "StandardPLC", "Application").find("FB_Motor") != [],
    )
    check_equal("two devices: nothing failed", report.failed, [])

    # --- CANopen managers and slaves are exported to _CANOpen, which the import skips --------
    can_folder = os.path.join(work, "can")
    os.mkdir(can_folder)
    project = build_project([("CODESYS_SoftPLC", build_application())])
    can = build_can_tree(find(project, "CODESYS_SoftPLC"))
    stats = st_export.export_project(project, can_folder)
    check_equal(
        "CANopen: one xml per manager and slave in _CANOpen, a repeated name prefixed by its manager",
        list_files(can_folder),
        sorted(
            EXPECTED_FILES
            + [
                "_CANOpen/CANopen_Manager.xml",
                "_CANOpen/CANopen_Manager_2.IO_Node.xml",
                "_CANOpen/CANopen_Manager_2.xml",
                "_CANOpen/Drive_1.xml",
                "_CANOpen/IO_Node.xml",
            ]
        ),
    )
    check_equal(
        "CANopen: the stats count the managers and slaves", (stats.canopen_managers, stats.canopen_slaves), (2, 3)
    )
    check(
        "CANopen: the summary counts them",
        "2 CANopen manager(s) and 3 CANopen slave(s)." in stats.summary(),
        stats.summary(),
    )
    check("CANopen: a slave is exported with its modules", getattr(can["drive"], "exported_recursive", None) is True)
    check(
        "CANopen: a manager is exported without its slaves",
        getattr(can["manager"], "exported_recursive", None) is False,
    )
    check(
        "CANopen: a manager is found by either form of the role",
        getattr(can["manager2"], "exported_recursive", None) is False,
    )
    check("CANopen: the CAN bus is not exported", not hasattr(can["bus"], "exported_recursive"))
    check("CANopen: a local CANopen device is not exported", not hasattr(can["local"], "exported_recursive"))
    check("CANopen: a J1939 manager is not exported", not hasattr(can["j1939"], "exported_recursive"))
    check("CANopen: a J1939 ECU is not exported", not hasattr(can["ecu"], "exported_recursive"))
    check(
        "CANopen: the xml has its timestamp zeroed",
        '<Single Name="Timestamp" Type="long">0</Single>' in read(os.path.join(can_folder, "_CANOpen", "Drive_1.xml")),
    )
    # A .st file in the CANopen folder proves the import does not read it at all.
    write(os.path.join(can_folder, "_CANOpen", "Sneaky.st"), "PROGRAM Sneaky\nVAR\nEND_VAR\n")
    # The folder of earlier exports holds only xml, so it creates nothing either.
    os.mkdir(os.path.join(can_folder, "CANOpen_Slaves"))
    write(os.path.join(can_folder, "CANOpen_Slaves", "Drive_1.xml"), "<xml/>\n")
    project = build_project([("CODESYS_SoftPLC", build_template_application())])
    report = import_from_files.import_st_only(project, can_folder)
    app = find(project, "CODESYS_SoftPLC", "Application")
    check("CANopen: the import skips the CANopen folder", "_CANOpen/" in report.ignored, repr(report.ignored))
    check_equal("CANopen: no folder is created for it", app.find("_CANOpen"), [])
    check("CANopen: the old slaves folder is ignored", "CANOpen_Slaves/" in report.ignored, repr(report.ignored))
    check_equal("CANopen: no folder is created for the old one", app.find("CANOpen_Slaves"), [])
    check_equal("CANopen: a .st file inside it is not imported", app.find("Sneaky", recursive=True), [])
    check("CANopen: the rest still imports", "FB_Motor.st" in report.added, repr(report.failed))
    check_equal("CANopen: nothing failed on import", report.failed, [])

    # An application folder of the reserved name would be skipped on import.
    project = build_project([("CODESYS_SoftPLC", build_application())])
    find(project, "CODESYS_SoftPLC", "Application").add(FakeObject("_canopen", ObjectType.FOLDER))
    refused_folder = os.path.join(work, "refused")
    os.mkdir(refused_folder)
    try:
        st_export.export_project(project, refused_folder)
        check("CANopen: an application folder of the reserved name is refused", False, "no ValueError")
    except ValueError as error:
        check("CANopen: an application folder of the reserved name is refused", "reserves" in str(error), str(error))

    # --- a directory with nothing to import creates no folder ------------------------------
    sparse_folder = os.path.join(work, "sparse")
    os.mkdir(sparse_folder)
    st_export.StExporter().export_children(build_application(), sparse_folder)
    os.mkdir(os.path.join(sparse_folder, "EmptyDir"))
    os.makedirs(os.path.join(sparse_folder, "Utils", "Inner"))
    os.mkdir(os.path.join(sparse_folder, "NotesOnly"))
    write(os.path.join(sparse_folder, "NotesOnly", "README.md"), "notes\n")
    os.mkdir(os.path.join(sparse_folder, "KeptEmpty"))
    os.mkdir(os.path.join(sparse_folder, "Emptied"))
    app = build_template_application()
    app.add(FakeObject("KeptEmpty", ObjectType.FOLDER))
    emptied = app.add(FakeObject("Emptied", ObjectType.FOLDER))
    emptied.add(FakeObject("ST_Gone", ObjectType.POU, "PROGRAM ST_Gone\n", ";\n"))
    report = st_sync.SyncReport()
    st_sync.sync_directory(sparse_folder, app, "", report)
    check_equal("an empty directory creates no folder", app.find("EmptyDir"), [])
    check_equal("a directory holding only notes creates no folder", app.find("NotesOnly"), [])
    check_equal("a nested empty directory creates no folder", find(app, "Utils").find("Inner"), [])
    check(
        "the skipped directories are listed as ignored",
        all(label in report.ignored for label in ("EmptyDir/", "NotesOnly/", "Utils/Inner/")),
        repr(report.ignored),
    )
    check("an existing folder with an empty directory stays", app.find("KeptEmpty") != [])
    check("an existing folder whose files are all gone stays", app.find("Emptied") != [])
    check_equal("its objects whose files are gone are removed", emptied.find("ST_Gone"), [])
    check_equal("nothing failed with empty directories", report.failed, [])

    # --- an export folder with no .st file at all is refused, not applied ------------------
    empty_folder = os.path.join(work, "empty")
    os.mkdir(empty_folder)
    project = build_project([("CODESYS_SoftPLC", build_application())])
    try:
        import_from_files.import_st_only(project, empty_folder)
        check("a folder without .st files is refused", False, "no ValueError")
    except ValueError as error:
        check("a folder without .st files is refused", "would remove every POU" in str(error), str(error))
    check(
        "nothing was removed by the refused import",
        not find(project, "CODESYS_SoftPLC", "Application", "FB_Motor").removed,
    )
    # The template application still holds FB_Mixed (kept for its ladder
    # action), so only an application with nothing the export writes passes.
    bare = FakeObject("Application", ObjectType.UNKNOWN)
    bare.add(FakeObject("LD_Main", ObjectType.POU, "PROGRAM LD_Main\n", None))
    bare.add(FakeObject("TaskConfig", ObjectType.TASK_CONFIGURATION))
    project = build_project([("CODESYS_SoftPLC", bare)])
    report = import_from_files.import_st_only(project, empty_folder)
    check_equal(
        "a project with nothing tracked imports an empty folder quietly", (report.removed, report.failed), ([], [])
    )

    # --- a folder that holds something untracked stays --------------------------------------
    app = FakeObject("Application", ObjectType.UNKNOWN)
    folder = app.add(FakeObject("Diagrams", ObjectType.FOLDER))
    folder.add(FakeObject("LD_One", ObjectType.POU, "PROGRAM LD_One\n", None))
    folder.add(FakeObject("ST_One", ObjectType.POU, "PROGRAM ST_One\n", ";\n"))
    removed = st_sync.remove_tracked_objects(app.get_children())
    check_equal("only the ST POU leaves a mixed folder", removed, ["Diagrams/ST_One"])
    check_equal("the folder with the ladder POU stays", [c.get_name() for c in app.get_children()], ["Diagrams"])

    # --- Update From Template checks the export folder before the template goes over the project
    updates = os.path.join(work, "updates")
    os.mkdir(updates)
    project_path = os.path.join(updates, "Machine.project")
    template_path = os.path.join(updates, "Machine_template_v1.project")
    copy_path = os.path.join(updates, "Machine_before_update.project")
    machine_folder = os.path.join(updates, "Machine")
    write(project_path, "working project\n")
    write(template_path, "template\n")

    def open_stripped(path):
        stripped = build_application()
        st_sync.remove_tracked_objects(stripped.get_children())
        return FakeProject(path, [("CODESYS_SoftPLC", stripped)])

    working = FakeProject(project_path, [("CODESYS_SoftPLC", build_application())])
    error, ui = run_script("script_update_from_template.py", FakeProjects(working, open_stripped))
    check("update: a missing export folder is refused", "does not exist" in str(error), repr(error))
    check_equal("update: then the project file is untouched", read(project_path), "working project\n")
    check("update: and the project stays open", not working.closed)
    check("update: and no copy is made", not os.path.exists(copy_path))

    os.mkdir(machine_folder)
    working = FakeProject(project_path, [("CODESYS_SoftPLC", build_application())])
    error, ui = run_script("script_update_from_template.py", FakeProjects(working, open_stripped))
    check("update: an export folder without .st files is refused", "No .st file" in str(error), repr(error))
    check_equal("update: then too the project file is untouched", read(project_path), "working project\n")
    check("update: and the project stays open too", not working.closed)

    st_export.export_project(build_project([("CODESYS_SoftPLC", build_application())]), machine_folder)
    working = FakeProject(project_path, [("CODESYS_SoftPLC", build_application())])
    projects = FakeProjects(working, open_stripped)
    error, ui = run_script("script_update_from_template.py", projects)
    check("update: a good export folder goes through", error is None, repr(error))
    check_equal("update: the working project file is kept beside it", read(copy_path), "working project\n")
    check_equal("update: the template is copied over the project file", read(project_path), "template\n")
    check("update: the updated project is saved", projects.primary is not working and projects.primary.saved)
    check_equal(
        "update: the persistent list is still one",
        get_object_type(find(projects.primary, "CODESYS_SoftPLC", "Application", "PersistentVars")),
        ObjectType.GVL_PERSISTENT,
    )
    check_equal("update: no error dialog", ui.errors, [])

    # A file the import cannot apply: the error names the copy of the working project.
    write(
        os.path.join(machine_folder, "FB_Ghost.Run.st"),
        "METHOD Run\nVAR\nEND_VAR\n// --- BEGIN IMPLEMENTATION ---\n\n;\n",
    )
    write(project_path, "working project\n")
    working = FakeProject(project_path, [("CODESYS_SoftPLC", build_application())])
    error, ui = run_script("script_update_from_template.py", FakeProjects(working, open_stripped))
    check("update: a failed import names the copy", copy_path in str(error), repr(error))
    check_equal("update: the copy holds the working project", read(copy_path), "working project\n")
    os.remove(os.path.join(machine_folder, "FB_Ghost.Run.st"))

    # --- Save As Template refuses a project with unsaved changes ----------------------------
    new_template_path = os.path.join(updates, "Machine_template_v2.project")
    write(project_path, "working project\n")

    def open_copy(path):
        return FakeProject(path, [("CODESYS_SoftPLC", build_application())])

    working = FakeProject(project_path, [("CODESYS_SoftPLC", build_application())])
    working.dirty = True
    error, ui = run_script("script_save_as_template.py", FakeProjects(working, open_copy))
    check("save as template: unsaved changes are refused", "unsaved changes" in str(error), repr(error))
    check("save as template: then no template is written", not os.path.exists(new_template_path))
    check("save as template: and the old one stays", os.path.exists(template_path))

    working.dirty = False
    projects = FakeProjects(working, open_copy)
    error, ui = run_script("script_save_as_template.py", projects)
    check("save as template: a saved project goes through", error is None, repr(error))
    template = projects.get_by_path(new_template_path)
    check("save as template: the template is saved", template.saved)
    template_app = find(template, "CODESYS_SoftPLC", "Application")
    check_equal(
        "save as template: the persistent list stays in the template as one",
        get_object_type(find(template_app, "PersistentVars")),
        ObjectType.GVL_PERSISTENT,
    )
    check_equal("save as template: a plain GVL goes", template_app.find("GVL"), [])
    check("save as template: the old template is deleted", not os.path.exists(template_path))
finally:
    shutil.rmtree(work)

print()
if failures:
    print("%d failure(s): %s" % (len(failures), ", ".join(failures)))
    sys.exit(1)
print("all passed")
