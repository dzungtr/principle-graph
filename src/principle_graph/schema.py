"""Graph schema: apply the packaged DDL and pre-flight a database before writes."""
from __future__ import annotations

import importlib.resources
from typing import Any, Callable

# Schema DDL ships as package data so it resolves in any install layout
# (repo checkout, wheel, or the nix-built application in /nix/store).
_SCHEMA = importlib.resources.files(__package__).joinpath("data", "neo4j-schema.cypher")


class PreflightError(RuntimeError):
    """Raised when an ingest pre-flight check fails."""

    def __init__(self, message: str, remediation: str) -> None:
        super().__init__(message)
        self.remediation = remediation


def schema_statements() -> list[str]:
    """The packaged schema split into statements, comments removed."""
    # Comments go first: a ";" inside one must not split a statement.
    ddl = "\n".join(line for line in _SCHEMA.read_text().splitlines()
                    if not line.lstrip().startswith("//"))
    return [statement.strip() for statement in ddl.split(";") if statement.strip()]


def apply_schema(driver: Any, database: str, statements: list[str] | None = None) -> None:
    """Run the schema statements; the caller owns the driver."""
    if statements is None:
        statements = schema_statements()
    with driver.session(database=database) as session:
        for statement in statements:
            session.run(statement).consume()


def check_schema_artifacts(driver: Any, database: str) -> tuple[bool, bool]:
    """Return ``(has_constraint, has_vector_index)`` for the configured database."""
    has_constraint = False
    has_vector_index = False
    with driver.session(database=database) as session:
        for row in session.run("SHOW CONSTRAINTS"):
            labels = row.get("labelsOrTypes") or []
            if isinstance(labels, list):
                label_text = ",".join(str(item) for item in labels)
            else:
                label_text = str(labels)
            props = list(row.get("properties") or [])
            if "Entity" in label_text and "name" in props and "type" in props:
                has_constraint = True
                break
        for row in session.run("SHOW INDEXES"):
            name = row.get("name") or ""
            if name == "entity_embedding":
                has_vector_index = True
                break
            labels = row.get("labelsOrTypes") or []
            if isinstance(labels, list):
                label_text = ",".join(str(item) for item in labels)
            else:
                label_text = str(labels)
            props = list(row.get("properties") or [])
            if "Entity" in label_text and "embedding" in props:
                has_vector_index = True
                break
    return has_constraint, has_vector_index


def preflight(connect: Callable[[], Any], *, uri: str, database: str) -> None:
    """Verify Neo4j is reachable and the schema is applied before any model spend.

    Closes the driver that ``connect()`` returns, so pass a factory for a
    throwaway driver, never a long-lived one.

    Raises :class:`PreflightError` with a remediation hint on failure. Gateway
    and Ollama are intentionally NOT pre-flighted; their errors surface on the
    first real call with a clear message.
    """
    try:
        driver = connect()
    except Exception as error:
        raise PreflightError(
            f"Neo4j unreachable at {uri}: {error}. Run `pg check` to verify connectivity.",
            remediation="Run `pg check` to verify connectivity.",
        ) from error

    try:
        try:
            driver.verify_connectivity()
        except Exception as error:
            raise PreflightError(
                f"Neo4j unreachable at {uri}: {error}. Run `pg check` to verify connectivity.",
                remediation="Run `pg check` to verify connectivity.",
            ) from error
        try:
            has_constraint, has_vector_index = check_schema_artifacts(driver, database)
        except Exception as error:
            raise PreflightError(
                f"Neo4j schema inspection failed: {error}. Run `pg init` to apply the schema.",
                remediation="Run `pg init` to apply the schema.",
            ) from error
    finally:
        driver.close()

    missing: list[str] = []
    if not has_constraint:
        missing.append("(name, type) uniqueness constraint")
    if not has_vector_index:
        missing.append("vector index on Entity.embedding")
    if missing:
        raise PreflightError(
            "Neo4j schema is missing: " + ", ".join(missing) + ". Run `pg init` to apply the schema.",
            remediation="Run `pg init` to apply the schema.",
        )
