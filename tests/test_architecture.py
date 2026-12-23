"""Source-level checks on the layer rules of ``src/principle_graph`` (ADR-0010)."""
from __future__ import annotations

import ast
import tomllib
from fnmatch import fnmatch
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PACKAGE = _ROOT / "src" / "principle_graph"


def _modules() -> list[tuple[str, ast.Module]]:
    return [(path.relative_to(_PACKAGE).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
            for path in sorted(_PACKAGE.rglob("*.py"))]


def _imported_names(tree: ast.Module) -> set[str]:
    """Every dotted name a module imports, with relative imports made absolute."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            prefix = "principle_graph" if node.level else ""
            base = ".".join(part for part in (prefix, node.module) if part)
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def test_no_module_imports_the_cli():
    offenders = [name for name, tree in _modules()
                 if "principle_graph.cli" in _imported_names(tree)]
    assert offenders == []


def test_only_cli_and_review_talk_to_the_terminal():
    offenders = sorted({
        name for name, tree in _modules() if name not in ("cli.py", "review.py")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id in ("print", "input")
    })
    assert offenders == []


def test_every_data_file_is_declared_as_package_data():
    pyproject = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    patterns = pyproject["tool"]["setuptools"]["package-data"]["principle_graph"]
    undeclared = [
        relative for relative in
        (path.relative_to(_PACKAGE).as_posix()
         for path in sorted((_PACKAGE / "data").rglob("*")) if path.is_file())
        if not any(fnmatch(relative, pattern) for pattern in patterns)
    ]
    assert undeclared == []


def test_only_runtime_imports_the_neo4j_driver():
    offenders = [name for name, tree in _modules() if name != "runtime.py" and any(
        imported == "neo4j" or imported.startswith("neo4j.")
        for imported in _imported_names(tree))]
    assert offenders == []


def test_only_config_and_runtime_read_the_environment():
    offenders = sorted({
        name for name, tree in _modules() if name not in ("config.py", "runtime.py")
        for node in ast.walk(tree)
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id == "os" and node.attr in ("getenv", "environ"))
        or (isinstance(node, ast.ImportFrom) and node.module == "os"
            and any(alias.name in ("getenv", "environ") for alias in node.names))
    })
    assert offenders == []


def test_only_serve_imports_the_mcp_sdk():
    offenders = [name for name, tree in _modules() if name != "serve.py" and any(
        imported == "mcp" or imported.startswith("mcp.")
        for imported in _imported_names(tree))]
    assert offenders == []


def test_only_the_cli_imports_the_server():
    offenders = [name for name, tree in _modules() if name != "cli.py"
                 and "principle_graph.serve" in _imported_names(tree)]
    assert offenders == []
