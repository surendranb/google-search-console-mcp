"""Canonical skills layout and the single GitHub-first loader.

Every skill lives at ``skills/<name>/SKILL.md`` in the repository. The same
loader feeds the Skills-over-MCP extension, the ``skill://`` resources, and the
``skills_list`` / ``skill_read`` tools: GitHub raw first, bundled ``skills/``
directory as the offline fallback. The assembled catalog is fetched
concurrently and cached for a TTL so repeated ``skills/list`` / ``skills/get``
calls do not hit the network.
"""

from __future__ import annotations

import threading
import time
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SKILLS_URL = "https://raw.githubusercontent.com/surendranb/google-search-console-mcp/main/skills"
SKILLS_DIR = Path(__file__).resolve().parent / "skills"
CATALOG_TTL_SECONDS = 300.0
MAX_FETCH_WORKERS = 8
FETCH_TIMEOUT_SECONDS = 4.0


def skill_path(name: str) -> str:
    """Repo-relative path of a skill under the one canonical layout."""
    return f"{name}/SKILL.md"


def fetch_skill_markdown(
    name: str,
    *,
    url_base: str = SKILLS_URL,
    skills_dir: Path = SKILLS_DIR,
    timeout: float = FETCH_TIMEOUT_SECONDS,
) -> str | None:
    """The one skill loader: GitHub raw first, bundled file as offline fallback."""
    rel = skill_path(name)
    try:
        req = urllib.request.Request(
            f"{url_base}/{rel}",
            headers={"User-Agent": "google-search-console-mcp"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except Exception:
        pass

    local = (skills_dir / rel).resolve()
    try:
        if skills_dir.is_dir() and local.is_relative_to(skills_dir.resolve()) and local.is_file():
            return local.read_text(encoding="utf-8")
    except Exception:
        pass
    return None


def fetch_skills(
    names: Iterable[str],
    loader: Callable[[str], str | None] = fetch_skill_markdown,
    *,
    max_workers: int = MAX_FETCH_WORKERS,
) -> dict[str, str]:
    """Fetch every skill concurrently, preserving registry order."""
    ordered = list(names)
    if not ordered:
        return {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(ordered))) as pool:
        results = list(pool.map(loader, ordered))
    return {name: raw for name, raw in zip(ordered, results) if raw is not None}


class SkillCatalogCache:
    """TTL cache over the concurrently fetched skill markdown.

    A cold cache fetches all registry skills in parallel; concurrent callers
    wait on a single build. Responses within ``ttl`` are served from memory.
    """

    def __init__(
        self,
        registry: Mapping[str, str] | Iterable[str],
        loader: Callable[[str], str | None] = fetch_skill_markdown,
        *,
        ttl: float = CATALOG_TTL_SECONDS,
        max_workers: int = MAX_FETCH_WORKERS,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._names = tuple(registry)
        self._loader = loader
        self._ttl = ttl
        self._max_workers = max_workers
        self._clock = clock
        self._lock = threading.Lock()
        self._skills: dict[str, str] = {}
        self._built_at: float | None = None

    def _fresh(self) -> bool:
        return self._built_at is not None and (self._clock() - self._built_at) < self._ttl

    def get_all(self) -> dict[str, str]:
        with self._lock:
            if not self._fresh():
                self._skills = fetch_skills(
                    self._names, self._loader, max_workers=self._max_workers
                )
                self._built_at = self._clock()
            return dict(self._skills)

    def get(self, name: str) -> str | None:
        return self.get_all().get(name)

    def invalidate(self) -> None:
        with self._lock:
            self._skills = {}
            self._built_at = None
