"""Skills over MCP extension (`io.modelcontextprotocol/skills`, SEP-2640).

Advertises the extension through the MCP SDK's `Skills` provider, serving
`skills/list`, `skills/get`, `resources/directory/read`, and the
`skill://<skill-name>/SKILL.md` resources. Content comes from the same
GitHub-first, TTL-cached skill catalog the `skills_list` / `skill_read` tools
serve, so skills stay updatable on GitHub without a release; those tools remain
the fallback for clients that do not implement the extension.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping

from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills

from skills_catalog import (
    CATALOG_TTL_SECONDS,
    MAX_FETCH_WORKERS,
    SkillCatalogCache,
    fetch_skill_markdown,
    fetch_skills,
)

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _skill_body(raw: str) -> str:
    """The markdown body with any legacy frontmatter stripped and one trailing newline."""
    body = _FRONTMATTER_RE.sub("", raw, count=1).lstrip("\r\n").rstrip()
    return body + "\n"


def conformant_skill_md(name: str, description: str, raw: str) -> str:
    """A spec-conformant SKILL.md: required name/description frontmatter + the skill body.

    SEP-2640 requires the frontmatter name to match the last segment of the skill's
    URI path, so the extension normalizes the legacy tool payloads (which may start
    with `title:` or with no frontmatter at all) instead of serving them verbatim.
    """
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        "---\n\n"
        f"{_skill_body(raw)}"
    )


def catalog_from_contents(
    registry: Mapping[str, str],
    contents: Mapping[str, str],
) -> SkillCatalog:
    """One skill per registry entry whose content is currently available."""
    files: dict[str, str] = {}
    for name, description in registry.items():
        raw = contents.get(name)
        if raw is not None:
            files[f"{name}/SKILL.md"] = conformant_skill_md(name, description, raw)
    return SkillCatalog(files)


def build_catalog(
    registry: Mapping[str, str],
    loader: Callable[[str], str | None] = fetch_skill_markdown,
) -> SkillCatalog:
    """One skill per registry entry, fetched concurrently through the loader."""
    return catalog_from_contents(registry, fetch_skills(registry.keys(), loader))


def build_skills_extension(
    registry: Mapping[str, str],
    loader: Callable[[str], str | None] = fetch_skill_markdown,
    *,
    cache: SkillCatalogCache | None = None,
    ttl: float = CATALOG_TTL_SECONDS,
    max_workers: int = MAX_FETCH_WORKERS,
    clock: Callable[[], float] = time.monotonic,
) -> Skills:
    """The Skills extension provider, backed by the TTL-cached skill catalog."""
    if cache is None:
        cache = SkillCatalogCache(
            registry, loader, ttl=ttl, max_workers=max_workers, clock=clock
        )

    async def _get_catalog(_ctx) -> SkillCatalog:
        return catalog_from_contents(registry, cache.get_all())

    return Skills(get_catalog=_get_catalog)
