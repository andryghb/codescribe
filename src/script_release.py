# REMEMBER: this is python 2.7
from __future__ import print_function

import os
import shutil
import tempfile

import scriptengine  # type: ignore

from entrypoint import get_src_folder
from mode import load_config
import release
from util import *


def ask_target(settings):
    """Ask which machine and version the release is for. Returns (serial, version), or None when cancelled."""
    proposal = (settings.serial + " " + settings.version).strip()
    answer = scriptengine.system.ui.query_string(
        "Release for which machine?\n\nSerial number of the machine, then a version number or "
        + release.LATEST
        + ', for example "m1001 1.4":',
        proposal,
        False,
        True,
    )
    if answer is None:
        return None
    return release.parse_target(answer)


def make_release():
    project = scriptengine.projects.primary
    settings = release.read_settings(load_config(project), os.path.dirname(project.path))

    application = project.active_application
    if application is None:
        raise release.ReleaseError("The project has no active application.")
    if release.is_logged_in(scriptengine.online, application):
        raise release.ReleaseError("CODESYS is logged in to the controller. Log out, then press Release again.")

    target = ask_target(settings)
    if target is None:
        return None
    serial, version = target

    build_folder = tempfile.mkdtemp(prefix="codescribe_build_")
    try:
        error_severities = scriptengine.Severity.FatalError | scriptengine.Severity.Error
        release.build_boot_application(application, scriptengine.system, error_severities, build_folder)
        for dir_path, _dir_names, file_names in os.walk(build_folder):
            for file_name in sorted(file_names):
                print("CODESYS wrote: " + os.path.relpath(os.path.join(dir_path, file_name), build_folder))

        source = release.source_revision(get_src_folder(project), settings.git)
        return release.make_release(build_folder, settings, serial, version, os.path.basename(project.path), source)
    finally:
        shutil.rmtree(build_folder, True)


try:
    print_python_version()
    assert_project_open()
    report = make_release()
except release.ReleaseError as e:
    # Something the user can put right: the message alone, without a traceback
    print(e)
    scriptengine.system.ui.error("Release failed!\n\n" + str(e))
    raise e
except Exception as e:
    print(e)
    ui_error_with_traceback("Release failed!")
    raise e

if report is None:
    print("Release cancelled.")
else:
    print(report.text())
    print("Done!")
    if report.warnings:
        scriptengine.system.ui.warning("Release made, with a warning.\n\n" + report.text())
    else:
        ui_info("Release complete.\n\n" + report.text())
