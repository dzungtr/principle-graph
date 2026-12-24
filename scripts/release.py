#!/usr/bin/env python3.12
"""Bump, build, publish and verify a release. RELEASING.md gives the order.

Standard library only. ``build`` needs macOS on Apple Silicon and Docker.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "dzungtr/principle-graph"
PYINSTALLER = "pyinstaller==6.22.3"
# PyInstaller does not bundle glibc, so this image sets the oldest one supported (2.36).
LINUX_IMAGE = "python:3.12-slim-bookworm"
LINUX = {"linux-amd64": "linux/amd64", "linux-arm64": "linux/arm64"}
MAC = "darwin-arm64"
IMAGE = "ghcr.io/dzungtr/principle-graph"
LAST_VERSION_WITHOUT_IMAGE = (0, 2, 0)
VERSION_LINES = {
    "pyproject.toml": re.compile(r'(?m)^(version = ")([^"]+)(")$'),
    "nix/package.nix": re.compile(
        r'(pname = "principle-graph";\n\s*version = ")([^"]+)(";)'),
}
INSTALL_NOTES = """
## Install

### Standalone binary (no Python needed)
| Platform | Asset |
|---|---|
| macOS, Apple Silicon | `pg-v{v}-darwin-arm64.tar.gz` |
| Linux x86_64 (glibc 2.36+) | `pg-v{v}-linux-amd64.tar.gz` |
| Linux arm64 (glibc 2.36+) | `pg-v{v}-linux-arm64.tar.gz` |

```sh
tar -xzf pg-v{v}-<platform>.tar.gz && ./pg --help
```
The macOS binary is not signed or notarised. If macOS blocks a browser download, run `xattr -d com.apple.quarantine pg`. Checksums are in `SHA256SUMS`.

### Python or Nix
```sh
pip install https://github.com/{repo}/releases/download/v{v}/principle_graph-{v}-py3-none-any.whl
# or
nix run github:{repo}/v{v} -- --help
```

### Container (linux/amd64 and linux/arm64)
```sh
docker run --rm {image}:{v} --help
# the server, reachable from this machine only; it has no authentication
docker run --rm --env-file .env -v pg_data:/data -p 127.0.0.1:8420:8420 {image}:{v} serve --host 0.0.0.0
```
"""


def run(*command: object, **options) -> None:
    subprocess.run([str(part) for part in command], check=True, **options)


def output(*command: object) -> str:
    return subprocess.run([str(part) for part in command], check=True, cwd=ROOT,
                          text=True, stdout=subprocess.PIPE).stdout.strip()


def version_at(commit: str | None = None) -> str:
    """The version both files agree on, in the working tree or at ``commit``."""
    found = {}
    for name, pattern in VERSION_LINES.items():
        text = output("git", "show", f"{commit}:{name}") if commit else (ROOT / name).read_text()
        matches = pattern.findall(text)
        if len(matches) != 1:
            sys.exit(f"{name}: expected one version line, found {len(matches)}")
        found[name] = matches[0][1]
    if len(set(found.values())) != 1:
        sys.exit(f"Versions disagree: {found}")
    return found["pyproject.toml"]


def next_version(current: str, wanted: str) -> str:
    major, minor, patch = (int(part) for part in current.split("."))
    steps = {"major": (major + 1, 0, 0), "minor": (major, minor + 1, 0),
             "patch": (major, minor, patch + 1)}
    if wanted in steps:
        return ".".join(map(str, steps[wanted]))
    if not re.fullmatch(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}", wanted):
        sys.exit(f"Not a version, major, minor or patch: {wanted}")
    if tuple(map(int, wanted.split("."))) <= (major, minor, patch):
        sys.exit(f"{wanted} is not newer than {current}")
    return wanted


def asset_names(version: str) -> list[str]:
    return [*(f"pg-v{version}-{name}.tar.gz" for name in (MAC, *LINUX)),
            f"principle_graph-{version}-py3-none-any.whl"]


def release_dir(version: str) -> Path:
    return ROOT / "build" / f"release-v{version}"


def check_sums(folder: Path, version: str) -> None:
    lines = (folder / "SHA256SUMS").read_text().splitlines()
    sums = {name: digest for digest, name in (line.split() for line in lines)}
    if sorted(sums) != sorted(asset_names(version)):
        sys.exit(f"SHA256SUMS lists the wrong files: {sorted(sums)}")
    for name, digest in sums.items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            sys.exit(f"Checksum mismatch: {name}")


def bump(wanted: str) -> None:
    new = next_version(version_at(), wanted)
    for name, pattern in VERSION_LINES.items():
        path = ROOT / name
        path.write_text(pattern.sub(rf"\g<1>{new}\g<3>", path.read_text()))
    print(new)


def smoke(binary: Path) -> None:
    """Run ``pg`` away from the checkout, with no backend reachable."""
    with tempfile.TemporaryDirectory() as home:
        env = {"HOME": home, "PATH": os.defpath, "NEO4J_URI": "bolt://127.0.0.1:1"}
        run(binary, "--help", env=env, cwd=home, stdout=subprocess.DEVNULL)
        run(binary, "install-skills", "--yes", env=env, cwd=home, stdout=subprocess.DEVNULL)
        if not list(Path(home).glob(".agents/skills/*/SKILL.md")):
            sys.exit("Smoke test: the binary has no packaged data files")
        # A process group, because a one-file binary runs as a parent and a child.
        server = subprocess.Popen([binary, "serve", "--port", "0"], env=env, cwd=home,
                                  text=True, stdout=subprocess.PIPE, start_new_session=True)
        try:
            address = re.search(r"http://127\.0\.0\.1:\d+", server.stdout.readline())
            if address is None:
                sys.exit("Smoke test: pg serve did not print its address")
            request = urllib.request.Request(
                f"{address[0]}/api/no-such-method", b"{}", {"Content-Type": "application/json"})
            deadline = time.monotonic() + 60
            while True:
                try:
                    status = urllib.request.urlopen(request, timeout=10).status
                except urllib.error.HTTPError as error:
                    status = error.code
                except OSError:
                    if server.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.2)
                        continue
                    sys.exit("Smoke test: pg serve did not answer")
                break
            if status != 404:
                sys.exit(f"Smoke test: expected 404 for an unknown method, got {status}")
        finally:
            try:
                os.killpg(server.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            server.wait()


def freeze(wheel: Path, archive: Path) -> None:
    """Freeze ``wheel`` for the current platform into ``archive``, then smoke-test it."""
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        run(sys.executable, "-m", "venv", work / "venv")
        python = work / "venv/bin/python"
        run(python, "-m", "pip", "install", "-q", "--disable-pip-version-check",
            PYINSTALLER, wheel)
        entry = work / "pg_entry.py"
        entry.write_text("from principle_graph.cli import main\nraise SystemExit(main())\n")
        run(python, "-m", "PyInstaller", "--onefile", "--clean", "--noconfirm",
            "--log-level", "WARN", "--name", "pg", "--collect-data", "principle_graph",
            "--distpath", work / "out", "--workpath", work / "work", "--specpath", work, entry)
        smoke(work / "out/pg")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(work / "out/pg", "pg")


def freeze_linux(name: str, wheel: Path, archive: Path) -> None:
    shell = ("apt-get update -qq && apt-get install -qq -y binutils >/dev/null && "
             f"python /scripts/release.py freeze /out/{wheel.name} /out/{archive.name}")
    run("docker", "run", "--rm", "--platform", LINUX[name],
        "-v", f"{ROOT / 'scripts'}:/scripts:ro", "-v", f"{wheel.parent}:/out",
        LINUX_IMAGE, "sh", "-c", shell)


def image_tag(version: str, name: str) -> str:
    return f"{IMAGE}:{version}-{name.removeprefix('linux-')}"


def build_image(name: str, wheel: Path, version: str, commit: str) -> None:
    """Build the image for one platform into the local Docker store, then smoke-test it."""
    tag = image_tag(version, name)
    labels = {"source": f"https://github.com/{REPO}", "version": version, "revision": commit,
              "description": "Principle Graph: a local knowledge graph, as the pg command"}
    # Without provenance each tag is one plain manifest, which publish joins into an index.
    run("docker", "buildx", "build", "--quiet", "--load", "--pull", "--provenance=false",
        "--platform", LINUX[name], "--build-arg", f"WHEEL={wheel.name}",
        *(part for key, value in labels.items()
          for part in ("--label", f"org.opencontainers.image.{key}={value}")),
        "-t", tag, "-f", ROOT / "Dockerfile", wheel.parent)
    run("docker", "run", "--rm", "--platform", LINUX[name], tag, "--help",
        stdout=subprocess.DEVNULL)
    run("docker", "run", "--rm", "--platform", LINUX[name],
        "-v", f"{ROOT / 'scripts'}:/scripts:ro", "--entrypoint", "sh", tag, "-c",
        "mkdir .pg && python /scripts/release.py smoke /usr/local/bin/pg")


def image_ids(version: str) -> dict[str, str]:
    return {tag: output("docker", "image", "inspect", tag, "--format", "{{.Id}}")
            for tag in (image_tag(version, name) for name in LINUX)}


def published_image(version: str) -> dict:
    """The image index as someone who is not logged in sees it."""
    path = IMAGE.removeprefix("ghcr.io/")
    try:
        with urllib.request.urlopen(
                f"https://ghcr.io/token?scope=repository:{path}:pull", timeout=30) as response:
            token = json.load(response)["token"]
        request = urllib.request.Request(f"https://ghcr.io/v2/{path}/manifests/{version}", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.index.v1+json, "
                      "application/vnd.docker.distribution.manifest.list.v2+json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        sys.exit(f"{IMAGE}:{version} cannot be pulled without logging in (HTTP {error.code}). "
                 "If it was pushed, the package is private: see RELEASING.md, Verify.")


def verify_image(version: str) -> None:
    platforms = {"{os}/{architecture}".format(**manifest["platform"])
                 for manifest in published_image(version)["manifests"]}
    if platforms != set(LINUX.values()):
        sys.exit(f"{IMAGE}:{version} has the wrong platforms: {sorted(platforms)}")
    for name in LINUX:
        run("docker", "run", "--rm", "--pull", "always", "--quiet", "--platform", LINUX[name],
            f"{IMAGE}:{version}", "--help", stdout=subprocess.DEVNULL)


def run_tests(source: Path, work: Path) -> None:
    run(sys.executable, "-m", "venv", work / "test-venv")
    python = work / "test-venv/bin/python"
    run(python, "-m", "pip", "install", "-q", "--disable-pip-version-check", "pytest", source)
    run(python, "-m", "pytest", "-q", cwd=source)


def build() -> None:
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        sys.exit("build needs macOS on Apple Silicon, for the darwin-arm64 binary")
    if output("git", "status", "--porcelain"):
        sys.exit("The working tree has uncommitted changes")
    run("docker", "info", stdout=subprocess.DEVNULL)
    commit = output("git", "rev-parse", "HEAD")
    version = version_at(commit)
    target = release_dir(version)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as temporary:
        work = Path(temporary)
        # Built from the commit, so stale files under build/ cannot enter the wheel.
        for name in ("source", "test-source"):
            run("git", "archive", "-o", work / f"{name}.tar", commit, cwd=ROOT)
            with tarfile.open(work / f"{name}.tar") as tar:
                tar.extractall(work / name, filter="data")
        run(sys.executable, "-m", "pip", "wheel", "-q", "--disable-pip-version-check",
            "--no-deps", "-w", target, work / "source")
        archives = {name: target / f"pg-v{version}-{name}.tar.gz" for name in (MAC, *LINUX)}
        wheel = target / f"principle_graph-{version}-py3-none-any.whl"
        with ThreadPoolExecutor() as pool:
            jobs = [pool.submit(run_tests, work / "test-source", work),
                    pool.submit(freeze, wheel, archives[MAC]),
                    *(pool.submit(freeze_linux, name, wheel, archives[name]) for name in LINUX),
                    *(pool.submit(build_image, name, wheel, version, commit) for name in LINUX)]
        for job in jobs:
            job.result()
    (target / "SHA256SUMS").write_text("".join(
        f"{hashlib.sha256((target / name).read_bytes()).hexdigest()}  {name}\n"
        for name in asset_names(version)))
    (target / "IMAGES.json").write_text(json.dumps(image_ids(version), indent=2) + "\n")
    (target / "COMMIT").write_text(commit + "\n")
    print(f"Built and tested v{version} from {commit[:7]} in {target}")


def publish(notes: Path) -> None:
    changes = notes.read_text().strip()
    if not changes:
        sys.exit(f"{notes} is empty")
    run("git", "fetch", "-q", "origin", "main", "--tags", cwd=ROOT)
    commit = output("git", "rev-parse", "HEAD")
    version = version_at(commit)
    tag, folder = f"v{version}", release_dir(version)
    if version_at(f"{commit}^") == version:
        sys.exit(f"HEAD is not the commit that set the version to {version}")
    if subprocess.run(["git", "merge-base", "--is-ancestor", commit, "origin/main"],
                      cwd=ROOT).returncode:
        sys.exit("HEAD is not on origin/main")
    if not (folder / "COMMIT").exists() or (folder / "COMMIT").read_text().strip() != commit:
        sys.exit(f"{folder} was not built from HEAD; run build first")
    check_sums(folder, version)
    if image_ids(version) != json.loads((folder / "IMAGES.json").read_text()):
        sys.exit("The local images are not the ones build tested; run build again")

    releases = json.loads(output("gh", "release", "list", "-R", REPO, "--limit", "1000",
                                 "--json", "tagName,isDraft"))
    existing = next((release for release in releases if release["tagName"] == tag), None)
    if existing and not existing["isDraft"]:
        sys.exit(f"{tag} is already published")

    # Before the git tag, so a missing registry login stops the release with nothing announced.
    images = [image_tag(version, name) for name in LINUX]
    for image in images:
        run("docker", "push", "--quiet", image)

    if not output("git", "tag", "--list", tag):
        run("git", "tag", tag, commit, cwd=ROOT)
    if output("git", "rev-parse", f"{tag}^{{commit}}") != commit:
        sys.exit(f"{tag} already points at another commit")
    run("git", "push", "origin", f"refs/tags/{tag}", cwd=ROOT)

    if existing is None:
        body = changes + "\n" + INSTALL_NOTES.format(v=version, repo=REPO, image=IMAGE)
        run("gh", "release", "create", tag, "-R", REPO, "--draft", "--verify-tag",
            "--title", tag, "--notes-file", "-", input=body, text=True)
    # Uploaded to a draft, so nobody sees a release with files missing.
    run("gh", "release", "upload", tag, "-R", REPO, "--clobber",
        *(folder / name for name in (*asset_names(version), "SHA256SUMS")))
    run("docker", "buildx", "imagetools", "create",
        "-t", f"{IMAGE}:{version}", "-t", f"{IMAGE}:latest", *images)
    run("gh", "release", "edit", tag, "-R", REPO, "--draft=false")


def verify(version: str) -> None:
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        run("gh", "release", "download", f"v{version}", "-R", REPO, "-D", folder)
        check_sums(folder, version)
        with tarfile.open(folder / f"pg-v{version}-{MAC}.tar.gz") as tar:
            tar.extractall(folder, filter="data")
        run(folder / "pg", "--help", stdout=subprocess.DEVNULL)
    print(f"v{version} is available: four assets match SHA256SUMS and the macOS binary runs")
    if tuple(map(int, version.split("."))) <= LAST_VERSION_WITHOUT_IMAGE:
        print(f"v{version} predates the container image")
        return
    verify_image(version)
    print(f"{IMAGE}:{version} is public and runs on {' and '.join(LINUX.values())}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("bump", help="set the version in every file that carries it")
    command.add_argument("wanted", nargs="?", default="patch",
                         help="X.Y.Z, major, minor or patch (default: patch)")
    commands.add_parser("build", help="test the commit and build all release files")
    command = commands.add_parser("publish", help="tag HEAD and publish the built files")
    command.add_argument("notes", type=Path, help="Markdown file describing the changes")
    command = commands.add_parser("verify", help="download a published release and check it")
    command.add_argument("version", help="X.Y.Z")
    command = commands.add_parser("freeze", help="used by build, for one platform")
    command.add_argument("wheel", type=Path)
    command.add_argument("archive", type=Path)
    command = commands.add_parser("smoke", help="used by build, inside the container image")
    command.add_argument("binary", type=Path)
    options = vars(parser.parse_args())
    globals()[options.pop("command")](**options)


if __name__ == "__main__":
    main()
