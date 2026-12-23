# REMEMBER: this must stay valid under IronPython 2.7 as well as Python 3.
"""Tests for the application releases: the settings, the question's answer, the
build steps against a fake of the ScriptEngine objects, the archive, and the
publishing into a folder and into a git repository.

    python tools/release/tests/test_release.py

The git tests make their repositories in a temporary folder and are skipped
where there is no git.
"""

from __future__ import print_function, unicode_literals

import gzip
import hashlib
import io
import os
import shutil
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.join(HERE, "..", "..", "..")
sys.path.insert(0, os.path.join(REPO, "src"))

import release  # noqa: E402

failures = []


def check(name, condition, detail=""):
    if condition:
        print("OK      " + name)
        return
    failures.append(name)
    print("FAIL    " + name + ((": " + detail) if detail else ""))


def check_equal(name, actual, expected):
    check(name, actual == expected, "expected %r, got %r" % (expected, actual))


def check_raises(name, part, fn, *args):
    try:
        fn(*args)
    except release.ReleaseError as error:
        check(name, part in str(error), "message %r lacks %r" % (str(error), part))
        return
    failures.append(name)
    print("FAIL    " + name + ": no ReleaseError")


def write_file(path, data):
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "wb") as f:
        f.write(data)


def read_file(path):
    with io.open(path, "rb") as f:
        return f.read()


def read_archive(path):
    """Member name -> bytes, plus the members that are no plain file."""
    members = {}
    odd = []
    tar = tarfile.open(path, "r:gz")
    try:
        for info in tar.getmembers():
            if not info.isfile() or info.uid != 0 or info.gid != 0 or info.mode != 0o644:
                odd.append(info.name)
            members[info.name] = tar.extractfile(info).read()
    finally:
        tar.close()
    return members, odd


TEMP = tempfile.mkdtemp(prefix="codescribe_release_test_")

# --- settings ---------------------------------------------------------------

BASE = os.path.join(TEMP, "project")

settings = release.read_settings({"mode": "full", "release": {"repo": "releases", "folder": "out"}}, BASE)
check_equal("relative repo counts from the project folder", settings.repo, os.path.join(BASE, "releases"))
check_equal("relative folder counts from the project folder", settings.folder, os.path.join(BASE, "out"))
check_equal("version proposal defaults to latest", settings.version, "latest")
check_equal("serial proposal defaults to none", settings.serial, "")
check_equal("git defaults to the PATH", settings.git, "git")

absolute = os.path.join(TEMP, "elsewhere")
settings = release.read_settings({"release": {"folder": absolute, "serial": " m1001 ", "version": "1.4"}}, BASE)
check_equal("absolute folder is kept", settings.folder, absolute)
check_equal("folder alone leaves repo unset", settings.repo, None)
check_equal("serial proposal", settings.serial, "m1001")
check_equal("version proposal", settings.version, "1.4")

check_raises("no release settings", 'no "release" settings', release.read_settings, {"mode": "full"}, BASE)
check_raises("release is no object", "must be an object", release.read_settings, {"release": "D:\\x"}, BASE)
check_raises("neither repo nor folder", "neither", release.read_settings, {"release": {"serial": "m1001"}}, BASE)
check_raises("unknown setting", "repository", release.read_settings, {"release": {"repository": "x"}}, BASE)
check_raises("empty setting", '"folder"', release.read_settings, {"release": {"folder": " "}}, BASE)
check_raises("setting that is no text", '"repo"', release.read_settings, {"release": {"repo": 5}}, BASE)

# --- the answer to the question ---------------------------------------------

check_equal("serial and version", release.parse_target("m1001 1.4"), ("m1001", "1.4"))
check_equal("serial alone is latest", release.parse_target(" M1001 "), ("m1001", "latest"))
check_equal("latest in capitals", release.parse_target("m2002 LATEST"), ("m2002", "latest"))
check_equal("comma between them", release.parse_target("m3003, v2.5-rc1"), ("m3003", "v2.5-rc1"))
check_raises("empty answer", "serial number", release.parse_target, "  ")
check_raises("three words", "serial number", release.parse_target, "m1001 1.4 final")
check_raises("slash in the serial", "cannot be a serial number", release.parse_target, "m/1001 1.4")
check_raises("version that starts with a dot", "cannot be a version", release.parse_target, "m1001 .4")
check_raises("version with a shell character", "cannot be a version", release.parse_target, "m1001 1.4;x")
check_raises("letter outside ASCII", "cannot be a serial number", release.parse_target, "m\u00e9 1.4")

check_equal("names of a numbered release", release.archive_names("m1001", "1.4"), ["m1001_1.4.tgz", "m1001_latest.tgz"])
check_equal("names of a latest release", release.archive_names("m1001", "latest"), ["m1001_latest.tgz"])

# --- the build steps, against a fake of the ScriptEngine objects --------------


class FakeMessage(object):
    def __init__(self, text):
        self.prefix = "C"
        self.number = 46
        self.text = text


class FakeSystem(object):
    def __init__(self):
        self.calls = []
        self.messages = []

    def clear_messages(self, category):
        self.calls.append(("clear", category))
        self.messages = []

    def get_message_objects(self, category, severities):
        self.calls.append(("get", category, severities))
        return list(self.messages)


class FakeApplication(object):
    def __init__(self, system, name="Application", build_errors=(), boot_errors=()):
        self.system = system
        self.name = name
        self.build_errors = build_errors
        self.boot_errors = boot_errors
        self.boot_calls = []

    def get_name(self):
        return self.name

    def build(self):
        self.system.calls.append(("build",))
        self.system.messages = [FakeMessage(text) for text in self.build_errors]

    def create_boot_application(self, path, update_compile_info, write_visu_files):
        self.system.calls.append(("boot",))
        self.boot_calls.append((path, update_compile_info, write_visu_files))
        self.system.messages = [FakeMessage(text) for text in self.boot_errors]


class FakeOnline(object):
    def __init__(self, logged_in=False, fails=False):
        self.logged_in = logged_in
        self.fails = fails

    def create_online_application(self, application):
        if self.fails:
            raise RuntimeError("no communication path")
        online = FakeOnline(self.logged_in)
        online.is_logged_in = self.logged_in
        return online


ERRORS = 3
system = FakeSystem()
application = FakeApplication(system)
release.build_boot_application(application, system, ERRORS, os.path.join(TEMP, "b"))
check_equal(
    "build: messages cleared, built, checked, boot application, checked",
    [call[0] for call in system.calls],
    ["clear", "build", "get", "boot", "get"],
)
check_equal(
    "boot application with compile information and screen files",
    application.boot_calls,
    [(os.path.join(TEMP, "b", "Application.app"), True, True)],
)
check_equal(
    "the compiler's message category and the error severities are asked",
    system.calls[2],
    ("get", release.COMPILE_MESSAGES, ERRORS),
)

system = FakeSystem()
application = FakeApplication(system, build_errors=["Identifier 'x' not defined"] * 12)
check_raises(
    "build errors stop the release",
    "The build gave 12 error(s)",
    release.build_boot_application,
    application,
    system,
    ERRORS,
    TEMP,
)
check_equal("no boot application after build errors", application.boot_calls, [])
try:
    release.build_boot_application(application, system, ERRORS, TEMP)
except release.ReleaseError as error:
    check("an error is shown with its number and text", "C46: Identifier 'x' not defined" in str(error))
    check("a long error list is cut", "and 2 more" in str(error), str(error))

system = FakeSystem()
application = FakeApplication(system, boot_errors=["code generation failed"])
check_raises(
    "errors of the boot application stop the release",
    "Creating the boot application gave 1 error(s)",
    release.build_boot_application,
    application,
    system,
    ERRORS,
    TEMP,
)

system = FakeSystem()
application = FakeApplication(system, name="App_TC")
check_raises(
    "an application of another name is refused",
    "App_TC",
    release.build_boot_application,
    application,
    system,
    ERRORS,
    TEMP,
)
check_equal("nothing is built for an application of another name", system.calls, [])

check_equal("logged in", release.is_logged_in(FakeOnline(True), application), True)
check_equal("logged out", release.is_logged_in(FakeOnline(False), application), False)
check_equal(
    "no online application counts as logged out", release.is_logged_in(FakeOnline(fails=True), application), False
)

# --- what CODESYS wrote, sorted into the archive layout ---------------------

APP = b"\x00application code\r\n" * 2000
CRC = b"\x12\x34\x56\x78" * 5


def make_build(name, layout):
    folder = os.path.join(TEMP, name)
    for path, data in layout.items():
        write_file(os.path.join(folder, *path.split("/")), data)
    return folder


def names_of(folder):
    return [name for name, _path in release.collect_files(folder)]


EXPECTED = [
    "Application/Application.app",
    "Application/Application.crc",
    "visu/img/logo.png",
    "visu/main.htm",
    "visu/webvisu.js",
]
flat = make_build(
    "flat",
    {
        "Application.app": APP,
        "Application.crc": CRC,
        "main.htm": b"<html>",
        "webvisu.js": b"js",
        "img/logo.png": b"png",
    },
)
check_equal("screen files beside the application", names_of(flat), EXPECTED)
in_visu = make_build(
    "in_visu",
    {
        "Application.app": APP,
        "Application.crc": CRC,
        "visu/main.htm": b"<html>",
        "visu/webvisu.js": b"js",
        "visu/img/logo.png": b"png",
    },
)
check_equal("screen files in a visu folder", names_of(in_visu), EXPECTED)
in_plclogic = make_build(
    "in_plclogic",
    {
        "Application.app": APP,
        "Application.crc": CRC,
        "PlcLogic/Visu/main.htm": b"<html>",
        "PlcLogic/Visu/webvisu.js": b"js",
        "PlcLogic/Visu/img/logo.png": b"png",
    },
)
check_equal("screen files in PlcLogic/Visu", names_of(in_plclogic), EXPECTED)
capitals = make_build("capitals", {"APPLICATION.APP": APP, "application.CRC": CRC})
check_equal("application files in other letter case", names_of(capitals), EXPECTED[:2])
mixed_case = make_build(
    "mixed_case",
    {"Application.app": APP, "Application.crc": CRC, "Visu/GlobalTextList.txt": b"t", "Visu/Img/Lacing.PNG": b"p"},
)
check_equal(
    "screen file names and their folders are put in lower case",
    names_of(mixed_case)[2:],
    ["visu/globaltextlist.txt", "visu/img/lacing.png"],
)
check_equal("screen files are counted", release.count_screen_files(release.collect_files(flat)), 3)
check_equal("no screen files", release.count_screen_files(release.collect_files(capitals)), 0)

check_raises("no .crc", "no Application.crc", release.collect_files, make_build("no_crc", {"Application.app": APP}))
check_raises(
    "empty .app",
    "no Application.app",
    release.collect_files,
    make_build("empty_app", {"Application.app": b"", "Application.crc": CRC}),
)
check_raises(
    "nothing written", "no Application.app", release.collect_files, make_build("nothing", {"readme.txt": b"x"})
)
check_raises(
    "two files with one archive name",
    "end up as visu/main.htm",
    release.collect_files,
    make_build("twice", {"Application.app": APP, "Application.crc": CRC, "main.htm": b"a", "visu/main.htm": b"b"}),
)
check_raises(
    "two files whose names differ in letter case only",
    "end up as visu/main.htm",
    release.collect_files,
    make_build("twice_case", {"Application.app": APP, "Application.crc": CRC, "Main.HTM": b"a", "visu/main.htm": b"b"}),
)
check_raises(
    "file name outside ASCII",
    "outside ASCII",
    release.collect_files,
    make_build("umlaut", {"Application.app": APP, "Application.crc": CRC, "gr\u00fcn.png": b"a"}),
)

# --- the archive ------------------------------------------------------------

NOW = 1798020900  # 2026-12-23 10:15 UTC
folder_only = release.Settings(folder=os.path.join(TEMP, "out"))
report = release.make_release(in_visu, folder_only, "m1001", "1.4", "Machine.project", "abc1234", NOW)
archive = os.path.join(TEMP, "out", "m1001_1.4.tgz")
check("archive is in the custom folder under serial and version", os.path.isfile(archive))
check_equal("custom folder gets the one archive", os.listdir(os.path.join(TEMP, "out")), ["m1001_1.4.tgz"])
check_equal("no warning for a complete release", report.warnings, [])
check("report names the archive", ("Archive: " + archive) in report.lines, repr(report.lines))
check(
    "report names serial, version, build time, source and screen files",
    report.lines[0] == "Release m1001 1.4, built 2026-12-23 10:15 UTC, source abc1234, 3 screen files.",
    report.lines[0],
)

members, odd = read_archive(archive)
check_equal(
    "archive members",
    sorted(members),
    [
        "Application/Application.app",
        "Application/Application.crc",
        "MANIFEST",
        "SHA256SUMS",
        "visu/img/logo.png",
        "visu/main.htm",
        "visu/webvisu.js",
    ],
)
check_equal("members are plain files of root, mode 644", odd, [])
check_equal("application is stored byte for byte", members["Application/Application.app"], APP)
check_equal("checksum file is stored byte for byte", members["Application/Application.crc"], CRC)
check_equal(
    "manifest",
    members["MANIFEST"],
    b"serial=m1001\nversion=1.4\nbuilt=2026-12-23 10:15 UTC\nproject=Machine.project\nsource=abc1234\n",
)
sums = members["SHA256SUMS"]
check("checksum list has line feeds only", b"\r" not in sums and sums.endswith(b"\n"))
listed = {}
for line in sums.decode("ascii").splitlines():
    digest, name = line.split("  ", 1)
    listed[name] = digest
check_equal(
    "checksum list names every other member", sorted(listed), sorted(name for name in members if name != "SHA256SUMS")
)
check(
    "every checksum is right",
    all(hashlib.sha256(members[name]).hexdigest() == digest for name, digest in listed.items()),
)
with io.open(archive, "rb") as f:
    check_equal("archive is gzip", f.read(2), b"\x1f\x8b")

again = release.Settings(folder=os.path.join(TEMP, "out2"))
release.make_release(in_visu, again, "m1001", "latest", "Machine.project", "abc1234", NOW)
check_equal("a latest release is named latest", os.listdir(os.path.join(TEMP, "out2")), ["m1001_latest.tgz"])
latest_members, _odd = read_archive(os.path.join(TEMP, "out2", "m1001_latest.tgz"))
check("its manifest says latest", b"version=latest\n" in latest_members["MANIFEST"])

report = release.make_release(
    capitals, release.Settings(folder=os.path.join(TEMP, "out3")), "m1001", "1.5", "Machine.project", "unknown", NOW
)
check(
    "a release without screen files is made, with a warning",
    len(report.warnings) == 1 and "no screen files" in report.warnings[0],
    repr(report.warnings),
)
report = release.make_release(
    in_visu, release.Settings(folder=os.path.join(TEMP, "out4")), "m1001", "1.4", "Gr\u00fcn.project", "x", NOW
)
umlaut_members, _odd = read_archive(os.path.join(TEMP, "out4", "m1001_1.4.tgz"))
check(
    "a project name outside ASCII is written with a question mark",
    b"project=Gr?n.project\n" in umlaut_members["MANIFEST"],
)

# The .NET packer is the fallback for an IronPython host without zlib.
try:
    import System.IO  # noqa: F401

    HAVE_DOTNET = True
except ImportError:
    HAVE_DOTNET = False
if HAVE_DOTNET:
    plain = os.path.join(TEMP, "plain.bin")
    write_file(plain, APP)
    release._gzip_file_dotnet(plain, plain + ".gz")
    unpacked = gzip.open(plain + ".gz", "rb")
    try:
        check_equal(".NET gzip unpacks to the same bytes", unpacked.read(), APP)
    finally:
        unpacked.close()
else:
    print("SKIP    .NET gzip (no .NET here)")

# --- command lines ----------------------------------------------------------

check_equal("plain argument is not quoted", release._quote_argument("commit"), "commit")
check_equal("argument with a space", release._quote_argument("m1001 1.4, built"), '"m1001 1.4, built"')
check_equal("empty argument", release._quote_argument(""), '""')
check_equal("quote inside", release._quote_argument('say "hi"'), '"say \\"hi\\""')
check_equal("path that ends in a backslash", release._quote_argument("C:\\My Repos\\"), '"C:\\My Repos\\\\"')
check_equal("backslashes without a space stay", release._quote_argument("C:\\Repos\\x"), "C:\\Repos\\x")

check_raises(
    "a program that does not exist", "Could not start", release.run_command, ["no_such_program_codescribe", "x"]
)
check_equal("source of a folder that does not exist", release.source_revision(os.path.join(TEMP, "nowhere")), "unknown")
check_equal("source without git", release.source_revision(TEMP, "no_such_program_codescribe"), "unknown")

# --- publishing into a git repository ----------------------------------------


def git(folder, *args):
    code, output, errors = release.run_command(["git", "-C", folder] + list(args))
    if code != 0:
        raise RuntimeError("git " + " ".join(args) + ": " + errors)
    return output.strip()


try:
    HAVE_GIT = release.run_command(["git", "--version"])[0] == 0
except release.ReleaseError:
    HAVE_GIT = False

if not HAVE_GIT:
    print("SKIP    git tests (no git here)")
else:
    server = os.path.join(TEMP, "server.git")
    os.makedirs(server)
    git(server, "init", "-q", "--bare")
    git(server, "symbolic-ref", "HEAD", "refs/heads/main")

    def clone(name):
        folder = os.path.join(TEMP, name)
        release.run_command(["git", "clone", "-q", server, folder])
        git(folder, "config", "user.name", "Release Test")
        git(folder, "config", "user.email", "release@example.invalid")
        git(folder, "config", "commit.gpgsign", "false")
        return folder

    first = clone("first")
    git(first, "checkout", "-q", "-B", "main")
    write_file(os.path.join(first, "README.md"), b"release archives\n")
    git(first, "add", "README.md")
    git(first, "commit", "-q", "-m", "first commit")
    git(first, "push", "-q", "origin", "HEAD")

    pc = clone("My Releases")
    with_repo = release.Settings(repo=pc, folder=os.path.join(TEMP, "out5"))
    report = release.make_release(in_visu, with_repo, "m1001", "1.4", "Machine.project", "abc1234", NOW)
    check_equal("publishing gives no warning", report.warnings, [])
    check("report says pushed", "Pushed to the release repository." in report.lines, repr(report.lines))
    check_equal(
        "the server holds the release under its version and as latest",
        git(server, "ls-tree", "-r", "--name-only", "main").splitlines(),
        ["README.md", "m1001/m1001_1.4.tgz", "m1001/m1001_latest.tgz"],
    )
    check_equal(
        "commit message",
        git(server, "log", "-1", "--format=%s", "main"),
        "m1001 1.4, built 2026-12-23 10:15 UTC, source abc1234",
    )
    blobs = git(server, "ls-tree", "main", "m1001/").splitlines()
    check(
        "version and latest are one blob", len(blobs) == 2 and blobs[0].split()[2] == blobs[1].split()[2], repr(blobs)
    )
    check_equal(
        "the archive in the repository is the one in the custom folder",
        read_file(os.path.join(pc, "m1001", "m1001_1.4.tgz")),
        read_file(os.path.join(TEMP, "out5", "m1001_1.4.tgz")),
    )
    check_equal("the clone is clean afterwards", git(pc, "status", "--porcelain"), "")

    # Someone else pushed in between: the release is put on top of it.
    git(first, "pull", "-q", "--ff-only", "origin", "main")
    write_file(os.path.join(first, "m2002", "m2002_latest.tgz"), b"other machine")
    git(first, "add", "-A")
    git(first, "commit", "-q", "-m", "m2002 latest")
    git(first, "push", "-q", "origin", "HEAD")
    repo_only = release.Settings(repo=pc)
    report = release.make_release(in_visu, repo_only, "m1001", "latest", "Machine.project", "abc1234+changes", NOW + 60)
    check_equal("a release after a push from elsewhere gives no warning", report.warnings, [])
    check_equal(
        "the server holds both",
        git(server, "ls-tree", "-r", "--name-only", "main").splitlines(),
        ["README.md", "m1001/m1001_1.4.tgz", "m1001/m1001_latest.tgz", "m2002/m2002_latest.tgz"],
    )
    blobs = git(server, "ls-tree", "main", "m1001/").splitlines()
    check("latest moved on, the numbered release stayed", blobs[0].split()[2] != blobs[1].split()[2], repr(blobs))

    # Other changes in the clone are left alone.
    write_file(os.path.join(pc, "notes.txt"), b"not part of a release")
    report = release.make_release(in_visu, repo_only, "m3003", "2.0", "Other.project", "x", NOW + 120)
    check_equal("a stray file in the clone is not committed", git(pc, "status", "--porcelain"), "?? notes.txt")
    os.remove(os.path.join(pc, "notes.txt"))

    check_equal("source of a clean checkout", release.source_revision(pc), git(pc, "rev-parse", "--short", "HEAD"))
    write_file(os.path.join(pc, "notes.txt"), b"x")
    check_equal(
        "source of a checkout with changes",
        release.source_revision(pc),
        git(pc, "rev-parse", "--short", "HEAD") + "+changes",
    )
    os.remove(os.path.join(pc, "notes.txt"))

    # The server cannot be reached: the release is committed and the report says so.
    git(pc, "remote", "set-url", "origin", os.path.join(TEMP, "gone.git"))
    report = release.make_release(in_visu, repo_only, "m1001", "1.6", "Machine.project", "x", NOW + 180)
    check("a failed pull and a failed push are two warnings", len(report.warnings) == 2, repr(report.warnings))
    check(
        "the push warning says where the commit is", "run git push there" in report.warnings[1], repr(report.warnings)
    )
    check_equal(
        "the release is committed locally",
        git(pc, "log", "-1", "--format=%s"),
        "m1001 1.6, built 2026-12-23 10:18 UTC, source x",
    )
    check("report does not say pushed", "Pushed to the release repository." not in report.lines)

    check_raises(
        "repo folder that does not exist",
        "does not exist",
        release.make_release,
        in_visu,
        release.Settings(repo=os.path.join(TEMP, "none")),
        "m1001",
        "1.4",
        "Machine.project",
        "x",
        NOW,
    )
    plain_folder = os.path.join(TEMP, "plain_folder")
    os.makedirs(plain_folder)
    # A folder outside any checkout: the temporary folder itself may sit inside one on a developer's PC.
    inside_checkout = release.run_command(["git", "-C", plain_folder, "rev-parse", "--show-toplevel"])[0] == 0
    if inside_checkout:
        print("SKIP    not a git checkout (the temporary folder is inside one)")
    else:
        check_raises(
            "repo folder that is no checkout",
            "is not a git checkout",
            release.make_release,
            in_visu,
            release.Settings(repo=plain_folder),
            "m1001",
            "1.4",
            "Machine.project",
            "x",
            NOW,
        )
    # "repo" is a folder inside a checkout: nothing is written, committed or pushed, and the message names the checkout.
    git(first, "pull", "-q", "--ff-only", "origin", "main")
    subfolder = os.path.join(first, "Releases")
    os.makedirs(subfolder)
    server_before = git(server, "rev-parse", "main")
    first_before = git(first, "rev-parse", "HEAD")
    try:
        release.make_release(
            in_visu, release.Settings(repo=subfolder), "m1001", "1.9", "Machine.project", "x", NOW + 240
        )
        message = "no ReleaseError"
    except release.ReleaseError as error:
        message = str(error).replace("\\", "/")
    check("repo folder inside a checkout is refused", "is a folder inside the git checkout" in message, repr(message))
    check("the message names the checkout", "/first," in message, repr(message))
    check_equal("nothing is written into that folder", os.listdir(subfolder), [])
    check_equal("nothing is committed in that checkout", git(first, "rev-parse", "HEAD"), first_before)
    check_equal("that checkout stays clean", git(first, "status", "--porcelain"), "")
    check_equal("nothing is pushed", git(server, "rev-parse", "main"), server_before)

    check_raises(
        "git program that does not exist",
        "Could not start",
        release.make_release,
        in_visu,
        release.Settings(repo=pc, git="no_such_program_codescribe"),
        "m1001",
        "1.4",
        "Machine.project",
        "x",
        NOW,
    )

shutil.rmtree(TEMP, True)

print("")
print("%d failure(s)" % len(failures))
sys.exit(1 if failures else 0)
