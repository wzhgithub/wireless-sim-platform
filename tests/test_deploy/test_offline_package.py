"""The offline package of the deployment: ``deploy/make-offline-package.sh`` makes one archive.

The builder is run with a ``PATH`` that holds nothing but stubs, as the installer's tests run the
installer: Docker is a stub that answers what an image's digest is and what ``docker save``
writes, so nothing here saves a real image, and nothing is built, pulled or started. The
system's own archive and checksum tools (``tar``, ``gzip``, ``sha256sum`` and the coreutils)
are the real ones. The archive the builder makes is opened with Python's ``tarfile`` and read
member by member.

One test opens what the builder made on a server that has no internet, with the installer's own
stubs: the package is what such a server is installed from (ADR-0016, Q14 and Q41).
"""

from __future__ import annotations

import gzip
import hashlib
import shutil
import subprocess
import tarfile
from pathlib import Path

from . import test_install as installer_tests
from . import test_precheck as precheck

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
DEPLOY = REPOSITORY / "deploy"
BUILDER = DEPLOY / "make-offline-package.sh"

#: The programs on the PATH that are the system's own: the builder stages the files, saves each
#: image through gzip, digests the files and writes the archive with tar.
REAL_TOOLS = ("tar", "gzip", "sha256sum", "cp", "mkdir", "mktemp", "rm", "mv", "wc", "tr")

#: The files of the platform the package carries, as they are in the repository.
PROGRAMS = ("install.sh", "precheck.sh", "install.settings.example")

#: The digest of an image as Docker gives it: the ID of the image, the digest of its configuration.
GPU_DIGEST = f"sha256:{'a1' * 32}"
ENGINE_DIGEST = f"sha256:{'b2' * 32}"

#: What ``docker save`` writes for the two images.
GPU_IMAGE = b"the gateway with the GPU stack, as docker save wrote it"
ENGINE_IMAGE = b"the containerized engine, as docker save wrote it"

#: The record of the images in the package.
RECORD = "images/images.txt"


class Builder(precheck.Rig):
    """The builder against stubs: the precheck's rig, with the system's archive tools on the
    PATH and Docker answering that it is here."""

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        super().__init__(root)
        for tool in REAL_TOOLS:
            found = shutil.which(tool)
            assert found is not None, f"the builder uses the system's {tool}"
            (self.bin / tool).symlink_to(found)
        self.stub("docker", ["info"], "27.3.1")

    def holds(self, name: str, digest: str, saved: bytes) -> None:
        """Make Docker hold an image: the digest it answers for the image, and what ``docker
        save`` writes for it."""
        self.stub("docker", ["image", "inspect", "--format", "{{.Id}}", name], digest)
        self.stub("docker", ["save", name], saved.decode("utf-8"))

    def make(self, *arguments: str, cwd: Path | None = None) -> installer_tests.Run:
        """Run the builder once, with nothing on its PATH but the stubs and the system's tools."""
        environment = {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "TMPDIR": str(self.temporary),
            "PRECHECK_STUB_LOG": str(self.log),
            "PRECHECK_STUB_ANSWERS": str(self.answers),
            "PRECHECK_SYSROOT": str(self.system),
        }
        return installer_tests.Run(
            subprocess.run(
                [precheck.BASH, str(BUILDER), *arguments],
                env=environment,
                cwd=cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                stdin=subprocess.DEVNULL,
                timeout=180,
                check=False,
            )
        )


def files_of(package: Path) -> dict[str, bytes]:
    """The files of the archive, by name. The archive holds regular files alone: no directory,
    and no member of the archive's own for a file's attributes."""
    files: dict[str, bytes] = {}
    with tarfile.open(package) as archive:
        members = archive.getmembers()
        assert all(member.isfile() for member in members), [member.name for member in members]
        for member in members:
            held = archive.extractfile(member)
            assert held is not None, member.name
            files[member.name] = held.read()
    return files


def modes_of(package: Path) -> dict[str, int]:
    """The permissions of the archive's files, by name."""
    with tarfile.open(package) as archive:
        return {member.name: member.mode for member in archive.getmembers()}


def record_of(text: bytes) -> list[list[str]]:
    """The lines of the package's record of its images: name, digest, file and checksum."""
    return [line.split() for line in text.decode("utf-8").splitlines() if not line.startswith("#")]


def make_a_package(rig: Builder, output: Path, *images: str) -> installer_tests.Run:
    """Make Docker hold the two images and run the builder for ``images``."""
    rig.holds("wsim-gateway:gpu", GPU_DIGEST, GPU_IMAGE)
    rig.holds("wsim/ns3-lena:5.4", ENGINE_DIGEST, ENGINE_IMAGE)
    words = [word for image in images for word in ("--image", image)]
    return rig.make(*words, "--output", str(output))


def test_the_package_holds_the_installer_the_precheck_the_example_and_the_images_and_nothing_else(
    tmp_path: Path,
) -> None:
    rig = Builder(tmp_path)
    package = tmp_path / "wsim-offline-package.tar"

    made = make_a_package(rig, package, "wsim-gateway:gpu", "wsim/ns3-lena:5.4")

    assert made.status == 0, made.text
    files = files_of(package)
    assert sorted(files) == sorted(
        [
            *PROGRAMS,
            RECORD,
            "images/wsim-gateway-gpu.tar.gz",
            "images/wsim-ns3-lena-5.4.tar.gz",
        ]
    )
    for program in PROGRAMS:
        assert files[program] == (DEPLOY / program).read_bytes(), program
    # The installer is still what it is in the repository: a program that runs.
    assert modes_of(package)["install.sh"] & 0o111, modes_of(package)
    # Each image is the archive docker save wrote, compressed.
    assert gzip.decompress(files["images/wsim-gateway-gpu.tar.gz"]) == GPU_IMAGE + b"\n"
    assert gzip.decompress(files["images/wsim-ns3-lena-5.4.tar.gz"]) == ENGINE_IMAGE + b"\n"
    # Docker was asked what it is, what the images are and to save them, and for nothing else:
    # nothing is built, pulled or started.
    asked = [call[:2] for call in rig.calls() if call[0] == "docker"]
    assert asked == [
        ["docker", "info"],
        ["docker", "image"],
        ["docker", "save"],
        ["docker", "image"],
        ["docker", "save"],
    ], asked
    for name, digest in (("wsim-gateway:gpu", GPU_DIGEST), ("wsim/ns3-lena:5.4", ENGINE_DIGEST)):
        assert name in made.out and digest in made.out
    assert "IMAGE_ARCHIVES" in made.out and "bash install.sh install" in made.out


def test_each_image_is_recorded_with_its_digest_and_the_checksum_of_its_file(
    tmp_path: Path,
) -> None:
    rig = Builder(tmp_path)
    package = tmp_path / "package.tar"

    assert make_a_package(rig, package, "wsim-gateway:gpu", "wsim/ns3-lena:5.4").status == 0

    files = files_of(package)
    recorded = record_of(files[RECORD])
    assert [(name, digest) for name, digest, _, _ in recorded] == [
        ("wsim-gateway:gpu", GPU_DIGEST),
        ("wsim/ns3-lena:5.4", ENGINE_DIGEST),
    ]
    # The file of each image is recorded with the sha256 of what the package holds: by it the
    # installer finds a package that was damaged on its way to the server.
    for _, _, file, checksum in recorded:
        assert checksum == hashlib.sha256(files[f"images/{file}"]).hexdigest(), file


def test_an_image_that_is_not_on_the_machine_is_named_and_nothing_is_made(tmp_path: Path) -> None:
    rig = Builder(tmp_path)
    rig.holds("wsim-gateway:gpu", GPU_DIGEST, GPU_IMAGE)
    rig.stub(
        "docker",
        ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:local"],
        "",
        status=1,
        error="Error: No such image: wsim-gateway:local",
    )
    output = tmp_path / "output"
    output.mkdir()

    made = make_a_package(
        rig, output / "wsim-offline-package.tar", "wsim-gateway:gpu", "wsim-gateway:local"
    )

    assert made.status == 1, made.text
    # The image that is missing is named, with what to do next.
    assert "找不到镜像 wsim-gateway:local" in made.text and "下一步：" in made.text
    assert "No such image" in made.text
    # Nothing is made, and nothing is left of the attempt: not under the name of the package,
    # not beside it, and not in the temporary directory of the machine.
    assert list(output.iterdir()) == []
    assert list(rig.temporary.iterdir()) == []


def test_an_image_whose_digest_docker_does_not_give_is_named_and_nothing_is_made(
    tmp_path: Path,
) -> None:
    # Docker answered, but not with a digest: the image is not recorded with a digest that is
    # not one.
    rig = Builder(tmp_path)
    rig.stub(
        "docker", ["image", "inspect", "--format", "{{.Id}}", "wsim-gateway:gpu"], "sha256:short"
    )

    made = rig.make("--image", "wsim-gateway:gpu", cwd=tmp_path)

    assert made.status == 1, made.text
    assert "wsim-gateway:gpu" in made.text and "sha256:short" in made.text
    assert not [call for call in rig.calls() if "save" in call], rig.calls()
    assert not (tmp_path / "wsim-offline-package.tar").exists()


def test_a_docker_that_does_not_answer_is_named_and_nothing_is_saved(tmp_path: Path) -> None:
    rig = Builder(tmp_path)
    rig.stub(
        "docker",
        ["info"],
        "",
        status=1,
        error="Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
    )

    made = rig.make("--image", "wsim-gateway:gpu", cwd=tmp_path)

    assert made.status == 1, made.text
    assert "Docker 没有应答" in made.text and "Cannot connect to the Docker daemon" in made.text
    assert not [call for call in rig.calls() if "save" in call], rig.calls()
    assert not (tmp_path / "wsim-offline-package.tar").exists()


def test_the_builder_refuses_what_it_cannot_put_in_a_package(tmp_path: Path) -> None:
    rig = Builder(tmp_path)
    rig.holds("wsim-gateway:gpu", GPU_DIGEST, GPU_IMAGE)

    # No image named.
    nothing = rig.make("--output", str(tmp_path / "a.tar"), cwd=tmp_path)
    assert nothing.status == 2 and "--image" in nothing.text
    # An option it does not know.
    unknown = rig.make("--image", "wsim-gateway:gpu", "--pull", cwd=tmp_path)
    assert unknown.status == 2 and "--pull" in unknown.text
    # A name that is not an image's.
    odd = rig.make("--image", "not an image", cwd=tmp_path)
    assert odd.status == 1 and "not an image" in odd.text
    # A package that is there already is left as it is.
    package = tmp_path / "wsim-offline-package.tar"
    package.write_bytes(b"the package of an earlier run")
    again = rig.make("--image", "wsim-gateway:gpu", cwd=tmp_path)
    assert again.status == 1 and "./wsim-offline-package.tar" in again.text
    assert package.read_bytes() == b"the package of an earlier run"
    # None of them reached Docker.
    assert rig.calls() == [], rig.calls()


def test_an_image_named_by_its_digest_keeps_the_digest_out_of_its_file_name(tmp_path: Path) -> None:
    rig = Builder(tmp_path)
    package = tmp_path / "package.tar"
    named = f"wsim/ns3-lena:5.4@sha256:{'c3' * 32}"
    rig.holds(named, ENGINE_DIGEST, ENGINE_IMAGE)

    made = rig.make("--image", named, "--output", str(package))

    assert made.status == 0, made.text
    files = files_of(package)
    assert sorted(files) == sorted([*PROGRAMS, RECORD, "images/wsim-ns3-lena-5.4.tar.gz"])
    assert record_of(files[RECORD]) == [
        [
            named,
            ENGINE_DIGEST,
            "wsim-ns3-lena-5.4.tar.gz",
            hashlib.sha256(files["images/wsim-ns3-lena-5.4.tar.gz"]).hexdigest(),
        ]
    ]


def test_a_package_made_here_installs_a_server_that_imports_into_each_of_its_nodes(
    tmp_path: Path,
) -> None:
    # The whole way of the offline package: made where the images are, carried to a server that
    # has no internet, and installed there by the one command, its images imported into the
    # runtime of each node of the cluster (Q41).
    builder = Builder(tmp_path / "builder")
    package = builder.root / "wsim-offline-package.tar"
    assert make_a_package(builder, package, "wsim-gateway:gpu").status == 0
    server = installer_tests.Installer(tmp_path / "server")
    installer_tests.server_with_a_gpu(server)
    installer_tests.answer_the_nodes(server, "node-1|10.0.0.11|amd64|True|containerd://1.7.22")
    server.stub("ssh", ["-o", "BatchMode=yes"], "unpacking wsim-gateway:gpu...done")
    unpacked = server.root / "wsim-offline"
    with tarfile.open(package) as archive:
        archive.extractall(unpacked, filter="data")
    settings = installer_tests.write_settings(
        server, IMAGE_ARCHIVES=str(unpacked / "images"), NODE_SSH_USER="root"
    )

    run = server.install("install", settings=settings, installer=unpacked / "install.sh")

    assert run.status == 0, run.text
    assert installer_tests.calls_matching(server.calls(), "ssh") == [
        ["ssh", "-o", "BatchMode=yes", "-T", "root@10.0.0.11", "ctr -n k8s.io images import -"]
    ]
    # What the node's runtime read begins as the image file of the package does: the archive
    # docker save wrote, compressed by the builder. (The stubs record what a command read line by
    # line, so the bytes of the compressed file are not kept whole.)
    fed = server.fed_log.read_bytes()
    assert fed.startswith(
        b"ssh\x1f-o\x1fBatchMode=yes\x1f-T\x1froot@10.0.0.11\x1f"
        b"ctr -n k8s.io images import -\x1e\x1f\x8b\x08"
    ), fed
    assert installer_tests.record(server.output / "install.record")["IMAGES"] == "archives"
