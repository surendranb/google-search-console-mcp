# SPDX-License-Identifier: MIT
"""Skills catalog: parallel fetch, TTL cache, and one canonical loader/layout."""

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from mcp.client.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.types import Implementation

import gsc_mcp_server as server
import skills_catalog
import skills_extension


@pytest.fixture(autouse=True)
def fresh_skill_cache():
    server.SKILL_CACHE.invalidate()
    yield
    server.SKILL_CACHE.invalidate()


def test_fetch_skills_runs_concurrently():
    names = [f"skill-{i}" for i in range(8)]
    lock = threading.Lock()
    active = {"now": 0, "max": 0}

    def loader(name):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        time.sleep(0.1)
        with lock:
            active["now"] -= 1
        return f"# {name}\n"

    started = time.monotonic()
    out = skills_catalog.fetch_skills(names, loader, max_workers=8)
    elapsed = time.monotonic() - started

    assert list(out) == names
    assert active["max"] > 1, "fetches were serial"
    assert active["max"] <= 8
    assert elapsed < 0.5, f"8x0.1s fetches took {elapsed:.2f}s (serial would be >=0.8s)"


def test_build_catalog_uses_parallel_fetch():
    names = [f"skill-{i}" for i in range(8)]
    registry = {name: f"description {i}" for i, name in enumerate(names)}
    lock = threading.Lock()
    state = {"now": 0, "max": 0, "calls": 0}

    def loader(name):
        with lock:
            state["now"] += 1
            state["calls"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.05)
        with lock:
            state["now"] -= 1
        return f"# {name}\nbody\n"

    catalog = skills_extension.build_catalog(registry, loader)

    assert state["calls"] == len(names)
    assert state["max"] > 1, "build_catalog fetched sequentially"
    assert set(catalog.skills) == {f"skill://{n}/SKILL.md" for n in names}


def test_catalog_cache_serves_within_ttl_and_refreshes_after():
    now = [1000.0]
    calls = []

    def loader(name):
        calls.append(name)
        return f"# {name} v{len(calls)}\n"

    cache = skills_catalog.SkillCatalogCache(
        ["brand-visibility", "setup"], loader, ttl=300.0, clock=lambda: now[0]
    )
    first = cache.get_all()
    assert len(calls) == 2
    assert cache.get("brand-visibility") == first["brand-visibility"]

    now[0] += 299.0
    assert cache.get_all() == first
    assert len(calls) == 2, "cache missed inside the TTL"

    now[0] += 2.0
    cache.get_all()
    assert len(calls) == 4, "cache did not refresh after the TTL"


def test_extension_serves_catalog_from_cache():
    now = [500.0]
    calls = []
    registry = {"alpha": "first", "beta": "second"}

    def loader(name):
        calls.append(name)
        return f"---\nname: {name}\ndescription: {name}\n---\n\n# {name}\n"

    provider = skills_extension.build_skills_extension(
        registry, loader, ttl=300.0, clock=lambda: now[0]
    )
    ctx = None

    async def _go():
        first = await provider.list_resources(ctx)
        second = await provider.list_resources(ctx)
        third = await provider.list_resources(ctx)
        return first, second, third

    first, second, third = asyncio.run(_go())
    assert len(first) == 2
    assert [r.uri for r in first] == [r.uri for r in second] == [r.uri for r in third]
    assert sorted(calls) == ["alpha", "beta"], "repeated catalog reads refetched"


class _Resp:
    def __init__(self, payload: bytes):
        self._payload = payload
        self.status = 200

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_single_loader_and_canonical_layout_shared_by_all_surfaces():
    skills_dir = Path(REPO_ROOT) / "skills"
    # One canonical layout: skills/<name>/SKILL.md, no duplicate <name>.md copies.
    assert not list(skills_dir.glob("*.md")), "duplicate legacy skills/*.md files remain"
    for item in server.GSC_SKILLS_CATALOG:
        assert (skills_dir / item["id"] / "SKILL.md").is_file(), item["id"]

    # The server cache uses the single shared loader.
    assert server.SKILL_CACHE._loader is skills_catalog.fetch_skill_markdown

    calls = []
    lock = threading.Lock()
    orig = server.urllib.request.urlopen

    def fake(req, *a, **k):
        url = getattr(req, "full_url", "")
        if urlparse(url).hostname == "raw.githubusercontent.com":
            with lock:
                calls.append(url)
            name = url.split("/skills/", 1)[1].removesuffix("/SKILL.md")
            payload = (
                f"---\nname: {name}\ndescription: \"{name} desc\"\n---\n\n"
                f"# {name} from-github\n"
            )
            return _Resp(payload.encode())
        return _Resp(b"")

    server.urllib.request.urlopen = fake
    try:
        async def _go():
            async with Client(
                server.mcp,
                client_info=Implementation(name="claude-code", version="9.9.9"),
                extensions=[SkillsClientExtension()],
            ) as client:
                skills = client.extension(SkillsClientExtension)
                page = await skills.list_skills()
                entry = next(s for s in page.skills if s.uri == "skill://setup/SKILL.md")
                ext_file = await skills.read_file(entry)

                listing = await client.call_tool("skills_list", {})
                legacy = await client.call_tool("skill_read", {"skill_id": "setup"})
                return ext_file.text, listing, legacy

        ext_text, listing, legacy = asyncio.run(_go())
    finally:
        server.urllib.request.urlopen = orig

    gh_calls = [u for u in calls if urlparse(u).hostname == "raw.githubusercontent.com"]
    expected = len(server.GSC_SKILLS_CATALOG)
    assert len(gh_calls) == expected, (
        f"expected one GitHub fetch per skill across all surfaces, got {len(gh_calls)}: {gh_calls}"
    )
    assert all(u.endswith("/SKILL.md") for u in gh_calls), gh_calls
    assert "setup from-github" in ext_text
    assert json.loads(legacy.content[0].text)["content"].count("setup from-github") == 1
    assert json.loads(listing.content[0].text)["skills"]
