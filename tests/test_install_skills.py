"""``pg install-skills``: writes the packaged skills only when confirmed."""
from __future__ import annotations

import io
from pathlib import Path

import pytest

from principle_graph.cli import main

NAMES = ("pg-query", "pg-research")


class _Stdin(io.StringIO):
    def __init__(self, text: str = "", *, tty: bool = True) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path
    return tmp_path


def _target(home: Path, name: str) -> Path:
    return home / ".agents" / "skills" / name / "SKILL.md"


def _run(monkeypatch, argv=(), stdin: _Stdin | None = None) -> int:
    monkeypatch.setattr("sys.stdin", stdin or _Stdin())
    return main(["install-skills", *argv])


def test_yes_at_the_prompt_writes_both_skills(home, monkeypatch, capsys):
    assert _run(monkeypatch, stdin=_Stdin("y\n")) == 0
    out = capsys.readouterr().out
    for name in NAMES:
        assert f"name: {name}" in _target(home, name).read_text()
        assert str(_target(home, name)) in out


@pytest.mark.parametrize("stdin", [
    _Stdin("n\n"), _Stdin("\n"), _Stdin(""), _Stdin("y\n", tty=False),
], ids=["no", "default", "eof", "not-a-terminal"])
def test_nothing_is_written_without_consent(home, monkeypatch, stdin):
    assert _run(monkeypatch, stdin=stdin) == 1
    assert list(home.iterdir()) == []


def test_yes_flag_writes_without_a_terminal(home, monkeypatch):
    assert _run(monkeypatch, ["--yes"], _Stdin(tty=False)) == 0
    assert all(_target(home, name).is_file() for name in NAMES)


def test_modified_skill_is_flagged_and_kept_on_no(home, monkeypatch, capsys):
    _run(monkeypatch, ["--yes"])
    _target(home, "pg-query").write_text("my edits\n")
    capsys.readouterr()
    assert _run(monkeypatch, stdin=_Stdin("n\n")) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any("pg-query" in line and "OVERWRITE" in line for line in lines)
    assert any("pg-research" in line and "up to date" in line for line in lines)
    assert _target(home, "pg-query").read_text() == "my edits\n"


def test_up_to_date_install_does_not_prompt(home, monkeypatch, capsys):
    _run(monkeypatch, ["--yes"])
    capsys.readouterr()
    assert _run(monkeypatch, stdin=_Stdin(tty=False)) == 0
    assert "Nothing to write." in capsys.readouterr().out


def test_symlinked_skill_shows_where_the_write_lands(home, monkeypatch, capsys):
    elsewhere = home / "elsewhere"
    elsewhere.mkdir()
    (home / ".agents" / "skills").mkdir(parents=True)
    (home / ".agents" / "skills" / "pg-query").symlink_to(elsewhere)
    _run(monkeypatch, stdin=_Stdin("n\n"))
    assert f"symlink to {elsewhere.resolve() / 'SKILL.md'}" in capsys.readouterr().out


def test_unwritable_target_fails_without_a_traceback(home, monkeypatch, capsys):
    (home / ".agents").write_text("a file, not a directory")
    assert _run(monkeypatch, ["--yes"]) == 1
    assert "Skill install failed" in capsys.readouterr().err
