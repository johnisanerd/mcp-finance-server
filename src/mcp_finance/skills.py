"""SEP-2640 skills loader and MCP extension registration."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.skills import INVALID_PARAMS, MCPError, Skills
from mcp.shared.skills import (
    GetSkillParams,
    GetSkillResult,
    ListSkillsParams,
    ListSkillsResult,
    Skill,
    SkillResource,
)

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


@dataclass(frozen=True, slots=True)
class LoadedSkill:
    """In-memory representation of a bundled skill and its raw `SKILL.md` text."""

    name: str
    uri: str
    resource_uri: str
    content: str
    skill: Skill


def _parse_frontmatter(raw_text: str) -> dict[str, Any]:
    """Parse simple `key: value` YAML frontmatter from a `SKILL.md` document."""
    lines = raw_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    frontmatter: dict[str, Any] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            frontmatter[key] = value
    return frontmatter


def load_skills(skills_dir: Path = DEFAULT_SKILLS_DIR) -> dict[str, LoadedSkill]:
    """Load all `*/SKILL.md` bundles from `skills_dir`, keyed by `skill://<name>` URI."""
    loaded: dict[str, LoadedSkill] = {}
    if not skills_dir.is_dir():
        return loaded

    for skill_file in sorted(skills_dir.glob("*/SKILL.md")):
        raw_bytes = skill_file.read_bytes()
        raw_text = raw_bytes.decode("utf-8")
        frontmatter = _parse_frontmatter(raw_text)
        name = str(frontmatter.get("name") or skill_file.parent.name)
        uri = f"skill://{name}/SKILL.md"
        resource_uri = uri
        digest = f"sha256:{hashlib.sha256(raw_bytes).hexdigest()}"
        skill = Skill(
            uri=uri,
            frontmatter=frontmatter,
            resources=[
                SkillResource(
                    uri=resource_uri,
                    digest=digest,
                    size=len(raw_bytes),
                )
            ],
        )
        loaded[uri] = LoadedSkill(
            name=name,
            uri=uri,
            resource_uri=resource_uri,
            content=raw_text,
            skill=skill,
        )
    return loaded


def get_skill_version(skills_dir: Path = DEFAULT_SKILLS_DIR) -> str:
    """Return the version string of the first bundled skill, or `'0.1.0'` if none."""
    for item in load_skills(skills_dir).values():
        version = item.skill.frontmatter.get("version")
        if version:
            return str(version)
    return "0.1.0"


def build_skills_extension(skills_dir: Path = DEFAULT_SKILLS_DIR) -> Skills:
    """Create the SEP-2640 `Skills` extension backed by `skills_dir`."""
    skills_by_uri = load_skills(skills_dir)

    async def list_skills(
        ctx: ServerRequestContext[Any, Any],
        params: ListSkillsParams,
    ) -> ListSkillsResult:
        return ListSkillsResult(skills=[item.skill for item in skills_by_uri.values()])

    async def get_skill(
        ctx: ServerRequestContext[Any, Any],
        params: GetSkillParams,
    ) -> GetSkillResult:
        item = skills_by_uri.get(params.uri)
        if item is None:
            raise MCPError(INVALID_PARAMS, f"Unknown skill URI: {params.uri}")
        return GetSkillResult(skill=item.skill)

    return Skills(list_skills=list_skills, get_skill=get_skill)


def register_skill_resources(
    mcp: MCPServer,
    skills_dir: Path = DEFAULT_SKILLS_DIR,
) -> None:
    """Register each bundled skill's `SKILL.md` as a readable MCP resource."""
    for item in load_skills(skills_dir).values():

        def _make_reader(content: str) -> Any:
            async def _read_skill() -> str:
                return content

            return _read_skill

        mcp.resource(
            item.resource_uri,
            name=f"{item.name}-skill",
            description=str(item.skill.frontmatter.get("description", "")),
            mime_type="text/markdown",
        )(_make_reader(item.content))
