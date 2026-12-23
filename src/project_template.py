# REMEMBER: this is python 2.7
import os

PROJECT_EXT = ".project"
TEMPLATE_FILEPART = "_template_v"
# Update From Template keeps the working project file under this name before
# the template goes over it. One copy, replaced on every update; it does not
# match the template naming scheme, so it is never taken for a template.
BEFORE_UPDATE_FILEPART = "_before_update"


def find_template_paths_and_versions(project):
    working_dir = os.path.dirname(project.path)
    project_name, _ = os.path.splitext(os.path.basename(project.path))

    template_name_start = project_name + TEMPLATE_FILEPART

    template_paths = []
    template_versions = []

    for child in os.listdir(working_dir):
        name, ext = os.path.splitext(child)
        if ext == PROJECT_EXT and name.startswith(template_name_start):
            version_str = name.replace(template_name_start, "")
            try:
                version = int(version_str)
            except ValueError:
                raise ValueError("Found a template with invalid version: " + version_str)

            template_paths.append(os.path.join(working_dir, child))
            template_versions.append(version)

    return template_paths, template_versions


def generate_template_path(project, version_number):
    working_dir = os.path.dirname(project.path)
    project_name, _ = os.path.splitext(os.path.basename(project.path))

    template_name_start = project_name + TEMPLATE_FILEPART

    return os.path.join(working_dir, template_name_start + str(version_number) + PROJECT_EXT)


def generate_before_update_path(project):
    working_dir = os.path.dirname(project.path)
    project_name, _ = os.path.splitext(os.path.basename(project.path))

    return os.path.join(working_dir, project_name + BEFORE_UPDATE_FILEPART + PROJECT_EXT)
