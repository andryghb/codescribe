# REMEMBER: this is python 2.7
from __future__ import print_function

import os
import shutil

import scriptengine  # type: ignore

from import_from_files import check_source_folder, import_from_files
from project_template import find_template_paths_and_versions, generate_before_update_path
from util import *


def get_newest_template_path(template_paths, template_versions):
    newest_version = max(template_versions)
    newest_idx = template_versions.index(newest_version)
    newest_path = template_paths[newest_idx]
    print("Found template version " + str(newest_version) + " at " + newest_path)
    return newest_path


report = None
before_update_path = None
try:
    print_python_version()
    assert_project_open()

    template_paths, template_versions = find_template_paths_and_versions(scriptengine.projects.primary)
    newest_template_path = get_newest_template_path(template_paths, template_versions)

    # Checked while the working project is still open: the template goes over
    # its file below, so a missing or empty export folder found by the import
    # itself would only show once the code was gone.
    check_source_folder(scriptengine.projects.primary)

    ui_continue = scriptengine.system.ui.prompt(
        "Update From Template will overwrite unexported changes in the current project!\n\nDo you want to continue?",
        choice=scriptengine.PromptChoice.YesNo,
        default_result=scriptengine.PromptResult.No,
        store_description="Don't show again",
        store_key="update_from_template_confirm",
    )

    if ui_continue == scriptengine.PromptResult.Yes:
        project_path = scriptengine.projects.primary.path

        # The file as last saved, kept until the next update. Nothing restores
        # it; it is there to open if the import goes wrong.
        copy_path = generate_before_update_path(scriptengine.projects.primary)
        shutil.copyfile(project_path, copy_path)
        before_update_path = copy_path
        print("Kept a copy of the working project at " + before_update_path)

        scriptengine.projects.primary.close()
        shutil.copyfile(newest_template_path, project_path)
        scriptengine.projects.open(project_path)

        report = import_from_files(scriptengine.projects.primary)

        scriptengine.projects.primary.save()
        if report is None:
            ui_info("Update From Template complete.")
        else:
            report.show_dialog("Update From Template")
    else:
        print("Update cancelled.")
except Exception as e:
    print(e)
    message = "Update From Template failed!"
    if before_update_path is not None:
        message += "\n\nThe working project as last saved before the update is kept at " + before_update_path
    ui_error_with_traceback(message)
    raise e

if report is not None and report.has_failures():
    raise ValueError(
        str(len(report.failed))
        + " file(s) could not be imported; see the message view."
        + " The working project as last saved before the update is kept at "
        + before_update_path
    )

print("Done!")
