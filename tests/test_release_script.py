"""The version handling in ``scripts/release.py``."""
import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def release(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("release", _ROOT / "scripts" / "release.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in module.VERSION_LINES:
        copy = tmp_path / name
        copy.parent.mkdir(exist_ok=True)
        copy.write_text((_ROOT / name).read_text())
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


@pytest.mark.parametrize(("wanted", "expected"), [
    ("major", "2.0.0"), ("minor", "1.3.0"), ("patch", "1.2.4"), ("1.10.0", "1.10.0")])
def test_next_version(release, wanted, expected):
    assert release.next_version("1.2.3", wanted) == expected


@pytest.mark.parametrize("wanted", ["1.2.3", "1.2.2", "v1.3.0", "1.3", "next"])
def test_a_version_that_is_not_newer_or_not_valid_is_refused(release, wanted):
    with pytest.raises(SystemExit):
        release.next_version("1.2.3", wanted)


def test_bump_changes_only_the_version_line_of_each_file(release, tmp_path):
    before = {name: (tmp_path / name).read_text() for name in release.VERSION_LINES}
    old = release.version_at()

    release.bump("99.0.0")

    assert release.version_at() == "99.0.0"
    for name, text in before.items():
        changed = [pair for pair in zip(text.splitlines(), (tmp_path / name).read_text().splitlines(),
                                        strict=True) if pair[0] != pair[1]]
        assert [(a.replace(old, "99.0.0"), b) for a, b in changed] == [(changed[0][1],) * 2]


def test_files_that_disagree_are_refused(release, tmp_path):
    path = tmp_path / "pyproject.toml"
    path.write_text(path.read_text().replace(f'version = "{release.version_at()}"',
                                             'version = "98.0.0"'))

    with pytest.raises(SystemExit, match="disagree"):
        release.version_at()
