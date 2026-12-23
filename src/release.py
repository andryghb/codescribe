# REMEMBER: this is python 2.7
"""Application releases: pack a boot application into an archive and publish it.

``Release`` (script_release.py) lets CODESYS write the boot application of the
open project into a folder and hands that folder to this module, which packs it
for one machine and puts the archive where ``codescribe.json`` says:

    {"release": {"repo": "D:\\\\Repos\\\\machine_releases", "folder": "D:\\\\Releases"}}

``repo``    a clone of the release repository. The archive is written to
            ``<repo>/<serial>/``, committed and pushed with the git login of
            this PC.
``folder``  any folder on this PC. The archive is written there as well.
``serial``, ``version``  what the question of the Release button proposes.
``git``     the git program, where it is not on the PATH.

At least one of ``repo`` and ``folder`` has to be set. A relative folder counts
from the folder of the ``.project`` file.

An archive is made for one machine, named by its serial number, and carries a
version number or ``latest``:

    <serial>_<version>.tgz
        MANIFEST                      serial=, version=, built=, project=, source=
        SHA256SUMS                    sha256sum format, one line per other file
        Application/Application.app
        Application/Application.crc
        visu/<screen files>           names in lower case, as the controller holds them

The update script on the machine checks the serial number and the checksums
before it installs anything. A release with a version number is written under
that number and as ``<serial>_latest.tgz``, the same bytes twice, so git stores
them once.

Nothing here imports the ScriptEngine: its objects are handed in, so the module
runs under IronPython 2.7 inside CODESYS and under Python 3 in the tests.
"""
from __future__ import print_function

import hashlib
import io
import os
import re
import shutil
import tarfile
import tempfile
import time

SETTINGS_KEY = "release"
SETTING_NAMES = ("repo", "folder", "serial", "version", "git")
LATEST = "latest"
APPLICATION_NAME = "Application"
ARCHIVE_EXTENSION = ".tgz"

# Serial numbers and versions become file names here and arguments of a shell
# script on the machine, which accepts exactly these characters.
NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# A git command that waits for input nobody can give must not freeze CODESYS.
COMMAND_TIMEOUT_S = 180

# Message category of the compiler in the CODESYS message view.
COMPILE_MESSAGES = "{97F48D64-A2A3-4856-B640-75C046E37EA9}"
MAX_ERRORS_SHOWN = 10

SETTINGS_EXAMPLE = '{"release": {"repo": "D:\\\\Repos\\\\machine_releases", "folder": "D:\\\\Releases"}}'

try:
    STRING_TYPES = (str, unicode)  # type: ignore  # noqa: F821  Python 2: json gives unicode
except NameError:
    STRING_TYPES = (str,)


class ReleaseError(ValueError):
    """A release that cannot be made. The message is shown to the user as it is."""


def _shown(text):
    # Typed text in a message: IronPython 2.7 cannot print every character.
    return '"' + text.encode("ascii", "replace").decode("ascii") + '"'


class Settings(object):
    def __init__(self, repo=None, folder=None, serial="", version=LATEST, git="git"):
        self.repo = repo
        self.folder = folder
        self.serial = serial
        self.version = version
        self.git = git


class Report(object):
    """What a release did: one line per result, and what did not work."""

    def __init__(self):
        self.lines = []
        self.warnings = []

    def text(self):
        text = "\n".join(self.lines)
        if self.warnings:
            text += "\n\nWARNING:\n" + "\n".join(self.warnings)
        return text


def read_settings(config, base_folder):
    """The settings in the "release" object of a loaded codescribe.json."""
    section = config.get(SETTINGS_KEY)
    if section is None:
        raise ReleaseError(
            'codescribe.json has no "release" settings. Say where the archives go, for example: ' + SETTINGS_EXAMPLE
        )
    if not isinstance(section, dict):
        raise ReleaseError('"release" in codescribe.json must be an object such as ' + SETTINGS_EXAMPLE)
    for name in sorted(section):
        if name not in SETTING_NAMES:
            raise ReleaseError(
                'Unknown setting "' + name + '" under "release" in codescribe.json; known: ' + ", ".join(SETTING_NAMES)
            )
        if not isinstance(section[name], STRING_TYPES) or not section[name].strip():
            raise ReleaseError('"' + name + '" under "release" in codescribe.json must be a text that is not empty')

    settings = Settings()
    for name in ("repo", "folder"):
        if name in section:
            path = os.path.expandvars(os.path.expanduser(section[name].strip()))
            setattr(settings, name, os.path.normpath(os.path.join(base_folder, path)))
    if settings.repo is None and settings.folder is None:
        raise ReleaseError(
            '"release" in codescribe.json names neither "repo" (a clone of the release repository) nor "folder"'
            + " (any folder on this PC). Example: "
            + SETTINGS_EXAMPLE
        )
    settings.serial = section.get("serial", "").strip()
    settings.version = section.get("version", LATEST).strip()
    settings.git = section.get("git", "git").strip()
    return settings


def parse_target(text):
    """Serial number and version from the answer to the Release question: "m1001 1.4", or "m1001" for latest."""
    words = text.replace(",", " ").split()
    if len(words) < 1 or len(words) > 2:
        raise ReleaseError(
            "Give the serial number of the machine, then a version number or "
            + LATEST
            + ', for example "m1001 1.4". Got: '
            + _shown(text)
        )
    serial = words[0].lower()
    version = words[1] if len(words) == 2 else LATEST
    if version.lower() == LATEST:
        version = LATEST
    for what, value in (("serial number", serial), ("version", version)):
        if not NAME_PATTERN.match(value):
            raise ReleaseError(
                _shown(value)
                + " cannot be a "
                + what
                + ": letters, digits, dots, dashes and underscores only, starting with a letter or a digit"
            )
    return serial, version


def is_logged_in(online, application):
    """True while CODESYS is logged in to the controller of the application."""
    try:
        return bool(online.create_online_application(application).is_logged_in)
    except Exception as error:
        # Without a communication path CODESYS has no online application to ask
        print("Could not ask whether CODESYS is logged in, taken as logged out: " + str(error))
        return False


def compile_errors(system, error_severities):
    """The errors the compiler left in the message view, as text."""
    errors = []
    for message in system.get_message_objects(COMPILE_MESSAGES, error_severities):
        text = getattr(message, "text", None)
        if text is None:
            text = str(message)
        errors.append(str(getattr(message, "prefix", "")) + str(getattr(message, "number", "")) + ": " + text)
    return errors


def _raise_on_compile_errors(system, error_severities, step):
    errors = compile_errors(system, error_severities)
    if not errors:
        return
    shown = errors[:MAX_ERRORS_SHOWN]
    if len(errors) > len(shown):
        shown.append("... and " + str(len(errors) - len(shown)) + " more, see the message view")
    raise ReleaseError(step + " gave " + str(len(errors)) + " error(s), no release was made:\n" + "\n".join(shown))


def build_boot_application(application, system, error_severities, build_folder):
    """Compile the application and let CODESYS write its boot application and screen files into build_folder."""
    name = application.get_name()
    if name != APPLICATION_NAME:
        raise ReleaseError(
            "The application is named "
            + _shown(name)
            + ". The machine loads a boot application named "
            + APPLICATION_NAME
            + ", so only an application of that name can be released."
        )
    system.clear_messages(COMPILE_MESSAGES)
    print("Building " + name + "...")
    application.build()
    _raise_on_compile_errors(system, error_severities, "The build")

    print("Creating the boot application in " + build_folder + "...")
    # True, True: the compile information of the project is updated to this
    # build, so CODESYS can log in to a machine that runs the release, and the
    # screen files are written too.
    application.create_boot_application(os.path.join(build_folder, name + ".app"), True, True)
    _raise_on_compile_errors(system, error_severities, "Creating the boot application")


def archive_names(serial, version):
    """File names of one release: under its version, and as the latest one of that machine."""
    names = [serial + "_" + version + ARCHIVE_EXTENSION]
    if version != LATEST:
        names.append(serial + "_" + LATEST + ARCHIVE_EXTENSION)
    return names


def _below_visu(parts):
    # CODESYS versions differ in where they put the screen files: beside the
    # application, in a visu folder or in PlcLogic/visu. The machine has them in
    # one visu folder, so everything above it is dropped.
    for index in range(len(parts) - 2, -1, -1):
        if parts[index].lower() == "visu":
            return parts[index + 1 :]
    if len(parts) > 1 and parts[0].lower() == "plclogic":
        return parts[1:]
    return parts


def collect_files(build_folder):
    """Sort what CODESYS wrote into the layout of the archive. Returns (archive name, path) pairs in name order."""
    application = APPLICATION_NAME.lower()
    entries = {}
    for dir_path, _dir_names, file_names in os.walk(build_folder):
        for file_name in file_names:
            path = os.path.join(dir_path, file_name)
            parts = os.path.relpath(path, build_folder).replace("\\", "/").split("/")
            if len(parts) == 1 and file_name.lower() in (application + ".app", application + ".crc"):
                name = APPLICATION_NAME + "/" + APPLICATION_NAME + file_name.lower()[-4:]
            else:
                # The controller holds its screen files in lower case, whatever their names are in CODESYS. A file
                # that kept its capitals would land beside the one in use and never be read.
                name = "visu/" + "/".join(_below_visu(parts)).lower()
            try:
                name.encode("ascii")
            except UnicodeError:
                raise ReleaseError("File name with a character outside ASCII, which the archive cannot hold: " + path)
            if name in entries:
                raise ReleaseError(
                    "Two files written by CODESYS end up as " + name + ": " + entries[name] + ", " + path
                )
            entries[name] = path

    for extension in (".app", ".crc"):
        name = APPLICATION_NAME + "/" + APPLICATION_NAME + extension
        if name not in entries or os.path.getsize(entries[name]) == 0:
            raise ReleaseError(
                "CODESYS wrote no "
                + APPLICATION_NAME
                + extension
                + " into "
                + build_folder
                + ", so there is no release"
            )
    return sorted(entries.items())


def count_screen_files(entries):
    return len([name for name, _path in entries if name.startswith("visu/")])


def manifest_text(serial, version, built, project, source):
    lines = [
        "serial=" + serial,
        "version=" + version,
        "built=" + built,
        "project=" + project,
        "source=" + source,
    ]
    return "\n".join(lines) + "\n"


def _sha256_of_file(path):
    digest = hashlib.sha256()
    with io.open(path, "rb") as f:
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _add_bytes(tar, name, data, mtime):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = mtime
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def _add_file(tar, name, path, mtime):
    info = tarfile.TarInfo(name)
    # int(): the size can arrive as a .NET number, which tarfile cannot divide
    info.size = int(os.path.getsize(path))
    info.mtime = mtime
    info.mode = 0o644
    with io.open(path, "rb") as f:
        tar.addfile(info, f)


def _gzip_file_dotnet(source, destination):
    from System.IO import File  # type: ignore
    from System.IO.Compression import CompressionMode, GZipStream  # type: ignore

    source_stream = File.OpenRead(source)
    try:
        target_stream = File.Create(destination)
        try:
            packer = GZipStream(target_stream, CompressionMode.Compress)
            try:
                source_stream.CopyTo(packer)
            finally:
                packer.Close()
        finally:
            target_stream.Close()
    finally:
        source_stream.Close()


def _gzip_file(source, destination):
    try:
        import gzip
        import zlib  # noqa: F401  gzip needs it, and not every IronPython host ships it
    except ImportError:
        _gzip_file_dotnet(source, destination)
        return
    with io.open(source, "rb") as source_file:
        packed = gzip.open(destination, "wb")
        try:
            shutil.copyfileobj(source_file, packed)
        finally:
            packed.close()


def write_archive(archive_path, entries, manifest, mtime):
    """Write the release archive: manifest, checksum list, then the files, all owned by root and read-only for others."""
    manifest_bytes = manifest.encode("ascii")
    sums = [hashlib.sha256(manifest_bytes).hexdigest() + "  MANIFEST"]
    for name, path in entries:
        sums.append(_sha256_of_file(path) + "  " + name)
    # sha256sum on the machine reads this list: line feeds only
    sums_bytes = ("\n".join(sums) + "\n").encode("ascii")

    tar_path = archive_path + ".tar"
    tar = tarfile.open(tar_path, "w", format=tarfile.GNU_FORMAT)
    try:
        _add_bytes(tar, "MANIFEST", manifest_bytes, mtime)
        _add_bytes(tar, "SHA256SUMS", sums_bytes, mtime)
        for name, path in entries:
            _add_file(tar, name, path, mtime)
    finally:
        tar.close()
    try:
        _gzip_file(tar_path, archive_path)
    finally:
        os.remove(tar_path)


def _quote_argument(argument):
    """One argument of a Windows command line, quoted the way the C runtime of the started program reads it."""
    if argument and not re.search(r'[\s"]', argument):
        return argument
    quoted = '"'
    backslashes = 0
    for character in argument:
        if character == "\\":
            backslashes += 1
        elif character == '"':
            quoted += "\\" * (backslashes * 2 + 1) + '"'
            backslashes = 0
        else:
            quoted += "\\" * backslashes + character
            backslashes = 0
    return quoted + "\\" * (backslashes * 2) + '"'


def _run_command_dotnet(args, cwd, timeout_s):
    from System.Diagnostics import Process, ProcessStartInfo  # type: ignore

    info = ProcessStartInfo(args[0], " ".join([_quote_argument(argument) for argument in args[1:]]))
    # No console window flashing over CODESYS, and no prompt that nobody sees
    info.UseShellExecute = False
    info.CreateNoWindow = True
    info.RedirectStandardInput = True
    info.RedirectStandardOutput = True
    info.RedirectStandardError = True
    info.EnvironmentVariables["GIT_TERMINAL_PROMPT"] = "0"
    if cwd:
        info.WorkingDirectory = cwd
    try:
        process = Process.Start(info)
    except Exception as error:
        raise ReleaseError("Could not start " + args[0] + ": " + str(error))
    process.StandardInput.Close()
    # Both pipes are read while the program runs: a full pipe would stop it
    output = process.StandardOutput.ReadToEndAsync()
    errors = process.StandardError.ReadToEndAsync()
    if not process.WaitForExit(int(timeout_s * 1000)):
        try:
            process.Kill()
        except Exception:
            pass
        raise ReleaseError(" ".join(args) + " did not end within " + str(timeout_s) + " s and was stopped")
    process.WaitForExit()
    return process.ExitCode, output.Result, errors.Result


def _run_command_python(args, cwd, timeout_s):
    import subprocess

    environment = dict(os.environ)
    environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, IOError) as error:
        raise ReleaseError("Could not start " + args[0] + ": " + str(error))
    try:
        output, errors = process.communicate(b"", timeout_s)
    except TypeError:
        # Python 2 has no timeout
        output, errors = process.communicate(b"")
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise ReleaseError(" ".join(args) + " did not end within " + str(timeout_s) + " s and was stopped")
    return process.returncode, output.decode("utf-8", "replace"), errors.decode("utf-8", "replace")


def run_command(args, cwd=None, timeout_s=COMMAND_TIMEOUT_S):
    """Run a program and wait for it. Returns (exit code, output, error output) as text."""
    try:
        import System.Diagnostics  # type: ignore  # noqa: F401  IronPython only
    except ImportError:
        return _run_command_python(args, cwd, timeout_s)
    return _run_command_dotnet(args, cwd, timeout_s)


def _last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "(no message)"


def source_revision(folder, git="git"):
    """The commit the exported source of the project stands at, marked when the folder holds changes beyond it."""
    if not os.path.isdir(folder):
        return "unknown"
    try:
        code, output, _errors = run_command([git, "-C", folder, "rev-parse", "--short", "HEAD"])
        if code != 0:
            return "unknown"
        revision = output.strip()
        code, output, _errors = run_command([git, "-C", folder, "status", "--porcelain", "--", "."])
        if code == 0 and output.strip():
            revision += "+changes"
        return revision
    except ReleaseError:
        return "unknown"


def copy_to_folder(folder, name, archive_path):
    if not os.path.isdir(folder):
        os.makedirs(folder)
    destination = os.path.join(folder, name)
    shutil.copyfile(archive_path, destination)
    return destination


def publish_to_repo(settings, serial, names, archive_path, message, report):
    """Put the archive into the clone of the release repository, commit it and push it."""
    repo = settings.repo

    def git(*args):
        return run_command([settings.git, "-C", repo] + list(args))

    if not os.path.isdir(repo):
        raise ReleaseError(
            "The folder of the release repository does not exist: "
            + repo
            + ' ("repo" under "release" in codescribe.json). Clone the release repository there first.'
        )
    code, output, errors = git("rev-parse", "--show-toplevel")
    if code != 0:
        raise ReleaseError(repo + " is not a git checkout: " + _last_line(errors))
    # A folder inside a checkout would put the archives into that checkout and push them to its server.
    code, prefix, _errors = git("rev-parse", "--show-prefix")
    if code != 0 or prefix.strip():
        raise ReleaseError(
            repo
            + " is a folder inside the git checkout "
            + _last_line(output)
            + ', not the clone of the release repository itself ("repo" under "release" in codescribe.json).'
        )

    code, _output, errors = git("pull", "--ff-only")
    if code != 0:
        report.warnings.append(
            "git pull did not work, so the release was committed on the local state of "
            + repo
            + ": "
            + _last_line(errors)
        )

    paths = []
    for name in names:
        copy_to_folder(os.path.join(repo, serial), name, archive_path)
        paths.append(serial + "/" + name)
    code, _output, errors = git("add", "--", *paths)
    if code != 0:
        raise ReleaseError("git add failed in " + repo + ": " + _last_line(errors))
    code, output, errors = git("commit", "-m", message, "--", *paths)
    if code != 0:
        raise ReleaseError("git commit failed in " + repo + ": " + _last_line(errors or output))
    report.lines.append("Committed in " + repo + ": " + ", ".join(paths))

    code, _output, errors = git("push", "origin", "HEAD")
    if code != 0:
        report.warnings.append(
            "git push did not work: "
            + _last_line(errors)
            + ". The release is committed in "
            + repo
            + " and not on the server yet: run git push there."
        )
        return
    report.lines.append("Pushed to the release repository.")


def make_release(build_folder, settings, serial, version, project, source, now=None):
    """Pack the files CODESYS wrote into build_folder as a release for one machine and publish it. Returns a Report."""
    entries = collect_files(build_folder)
    if now is None:
        now = time.time()
    mtime = int(now)
    built = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(mtime))
    project = project.encode("ascii", "replace").decode("ascii")
    names = archive_names(serial, version)

    report = Report()
    screen_files = count_screen_files(entries)
    report.lines.append(
        "Release "
        + serial
        + " "
        + version
        + ", built "
        + built
        + ", source "
        + source
        + ", "
        + str(screen_files)
        + " screen files."
    )
    if screen_files == 0:
        report.warnings.append(
            "CODESYS wrote no screen files, so the release has none: the machine keeps the screens it has."
        )

    work_folder = tempfile.mkdtemp(prefix="codescribe_release_")
    try:
        archive_path = os.path.join(work_folder, names[0])
        write_archive(archive_path, entries, manifest_text(serial, version, built, project, source), mtime)
        if settings.folder is not None:
            report.lines.append("Archive: " + copy_to_folder(settings.folder, names[0], archive_path))
        if settings.repo is not None:
            message = serial + " " + version + ", built " + built + ", source " + source
            publish_to_repo(settings, serial, names, archive_path, message, report)
    finally:
        shutil.rmtree(work_folder, True)
    return report
