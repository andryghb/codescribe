import os

from communication_import_export import import_communication
from device_tree_import_export import import_device_tree_siblings
from entrypoint import find_application, find_communication, get_device_entrypoints, get_src_folder
from import_export import *
from mode import is_st_only
import st_files
import st_sync
from util import *


def first_word_of_line_iter(f):
    for line in f.readlines():
        words = line.strip().split()
        if len(words) > 0:
            yield words[0]


def import_directory(dir_path, dir_parent_obj):
    children = os.listdir(dir_path)
    # this is a naughty way to ensure parent POU's are created before their children
    for child in sorted(children, key=lambda x: x.count(".")):
        import_directory_child(child, dir_path, dir_parent_obj)


def import_directory_child(child, dir_path, dir_parent_obj):
    full_path = os.path.join(dir_path, child)
    filename, ext = os.path.splitext(child)

    if os.path.isdir(full_path):
        import_folder(child, dir_path, dir_parent_obj, import_directory)

    if filename.endswith(".gvl"):
        if ext == ".xml":
            # this is just here to point out that the xml is imported alongside the st file
            pass
        if ext == ".st":
            import_gvl(child, dir_path, dir_parent_obj, import_directory)
    elif filename.endswith(".vis"):
        # Visualisations export with a .vis.xml suffix so they cannot collide with a
        # POU of the same name. Plain <name>.xml visualisations from older exports
        # still arrive through the bare-xml import below.
        if ext == ".xml":
            import_native(child, dir_path, dir_parent_obj, import_directory)
    elif "." in filename:
        # . means some sort of sub POU (method, action, transition, property)
        if ext == ".xml":
            import_sub_pou(child, dir_path, dir_parent_obj, import_directory)
        if ext == ".st":
            # Filename suffix selects the sub-POU kind. "action" / "transition" are
            # reserved IEC keywords so they can't collide with a method name.
            if filename.endswith(".action"):
                import_action_st(child, dir_path, dir_parent_obj, import_directory)
            elif filename.endswith(".transition"):
                import_transition_st(child, dir_path, dir_parent_obj, import_directory)
            else:
                import_method_st(child, dir_path, dir_parent_obj, import_directory)
    else:
        if ext == ".xml":
            import_native(child, dir_path, dir_parent_obj, import_directory)
        if ext == ".st":
            # Have to check for keywords to determine if POU or DUT.
            # Finish (close) this read before dispatching: the import functions re-open
            # the same file, and IronPython's io.open holds a .NET file lock that makes
            # a nested open of an already-open file fail with a sharing violation.
            kind = None
            with open_utf8(full_path, "r") as f:
                for word in first_word_of_line_iter(f):
                    if word == "TYPE":
                        kind = "dut"
                        break

                    if word in ["PROGRAM", "FUNCTION_BLOCK", "FUNCTION"]:
                        kind = "pou"
                        break

            if kind == "dut":
                import_dut(child, dir_path, dir_parent_obj, import_directory)
            elif kind == "pou":
                import_pou_st(child, dir_path, dir_parent_obj, import_directory)


def import_from_files(project):
    """Import the export folder into the project.

    In ST-only mode (see mode.py) returns the st_sync.SyncReport of what was
    added, updated, left alone and skipped; in full mode returns None.
    """
    src_folder = get_src_folder(project)
    print("Reading from: " + src_folder)
    assert_path_exists(src_folder)

    if is_st_only(project):
        return import_st_only(project, src_folder)

    for device_obj in get_device_entrypoints(project):
        device_folder = os.path.join(src_folder, device_obj.get_name())
        assert_path_exists(device_folder)

        application = find_application(device_obj)
        application_folder = os.path.join(device_folder, "application")
        remove_tracked_objects(application.get_children())
        import_directory(application_folder, application)

        communication = find_communication(device_obj)
        if communication is not None:
            import_communication(communication, device_folder)

        import_device_tree_siblings(device_obj, device_folder)

    return None


def check_source_folder(project):
    """Raise where import_from_files would refuse the export folder or miss part of it.

    Changes nothing. Update From Template runs it while the working project is
    still open, as the template is copied over the project file before the
    import starts and the import's own checks would come too late.
    """
    src_folder = get_src_folder(project)
    assert_path_exists(src_folder)
    st_only = is_st_only(project)
    devices = list(get_device_entrypoints(project))
    for device_obj in devices:
        if st_only:
            _st_only_device_folder(src_folder, device_obj, find_application(device_obj), len(devices))
            continue
        device_folder = os.path.join(src_folder, device_obj.get_name())
        assert_path_exists(device_folder)
        assert_path_exists(os.path.join(device_folder, "application"))


def _st_only_device_folder(src_folder, device_obj, application, device_count):
    """(folder, legacy) the ST-only import reads for one device, once it is there and safe to apply."""
    folder, legacy = st_files.device_import_folder(src_folder, device_obj.get_name(), device_count == 1)
    assert_path_exists(folder)

    # An export folder with no .st file at all would remove every tracked
    # object from the project, and is almost always the wrong folder (an
    # empty checkout, a mistyped project name). Refuse rather than empty
    # the project; a project with nothing to remove goes through.
    if st_sync.has_tracked_objects(application) and not st_sync.folder_has_st_files(folder):
        raise ValueError(
            "No .st file found under "
            + folder
            + ", so importing it would remove every POU, DUT and GVL from the project. Nothing was changed."
            + " Export To Files writes the folder; if the project really has no structured text left,"
            + " delete the objects in CODESYS."
        )
    return folder, legacy


def import_st_only(project, src_folder):
    # Only the applications are read, from where the ST-only export writes
    # them (st_files.device_import_folder). Devices, communication and every
    # non-.st file are the template's business in this mode.
    report = st_sync.SyncReport()
    devices = list(get_device_entrypoints(project))
    for device_obj in devices:
        application = find_application(device_obj)
        folder, legacy = _st_only_device_folder(src_folder, device_obj, application, len(devices))
        if legacy:
            print(
                "Reading "
                + folder
                + " (the <device>/application layout of earlier exports);"
                + " the next export writes the application's contents directly into the export folder."
            )

        # The device name only disambiguates when there is more than one.
        label_prefix = device_obj.get_name() + "/" if len(devices) > 1 else ""
        # The CANopen folder is export-only; the template carries the devices.
        st_sync.sync_directory(folder, application, label_prefix, report, st_files.is_canopen_folder)
    return report
