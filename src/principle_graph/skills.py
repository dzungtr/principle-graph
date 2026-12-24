"""Agent skills shipped with the package, and where they are installed."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PlannedSkill:
    name: str
    target: Path
    content: bytes
    status: str  # "new", "unchanged" or "differs"


def packaged_skills_dir() -> Path:
    return Path(__file__).parent / "data" / "skills"


def install_dir() -> Path:
    return Path.home() / ".agents" / "skills"


def plan_install() -> list[PlannedSkill]:
    """Compare each packaged skill with its installed copy; writes nothing."""
    plan = []
    for source in sorted(packaged_skills_dir().glob("*/SKILL.md")):
        name = source.parent.name
        target = install_dir() / name / "SKILL.md"
        content = source.read_bytes()
        if not target.exists():
            status = "new"
        else:
            status = "unchanged" if target.read_bytes() == content else "differs"
        plan.append(PlannedSkill(name, target, content, status))
    return plan


def write_skill(skill: PlannedSkill) -> None:
    skill.target.parent.mkdir(parents=True, exist_ok=True)
    skill.target.write_bytes(skill.content)
