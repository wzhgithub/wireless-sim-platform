"""Anti-flake — many threads, one SQLite file.

Threads save venues and scenes, and one of them seeds the whole catalog, against one
database file. Some go through a ``TwinStore`` they share and some through a store of their
own, so that the file is written through several connections at once. Whatever order the
threads run in, the file must end by holding one consistent catalog — and this must hold
when the tests are run again and again (``pytest --count=5``).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from presets_examples.venues import build_builtin_catalog
from wsim.contracts import ArtifactIntegrityError, TwinSceneBundle, TwinVenue
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import BuiltinCatalog, TwinStore, seed_builtin_twin_catalog

from .conftest import build_venue, count_rows

SHARED = "campus-small"


@pytest.fixture(scope="module")
def catalog() -> BuiltinCatalog:
    return build_builtin_catalog()


def small_campus(catalog: BuiltinCatalog) -> tuple[TwinVenue, TwinSceneBundle]:
    """The small campus and its scene, as the platform ships them."""
    venue = next(venue for venue in catalog.venues if venue.venue_id == SHARED)
    scene = next(scene for scene in catalog.bundles if scene.venue.venue_id == SHARED)
    return venue, scene


def test_threads_each_with_a_store_of_their_own_save_venues_and_scenes_while_one_seeds_the_catalog(
    store_root: Path, catalog: BuiltinCatalog
) -> None:
    threads = 12
    small, scene = small_campus(catalog)
    failures: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
                if index == 0:
                    seed_builtin_twin_catalog(twin)
                    return
                twin.save_venue(small)
                twin.save_scene_bundle(scene)
                twin.save_venue(build_venue(f"private-{index:02d}", name=f"私人园区 {index}"))
                twin.save_venue(small)
                twin.save_scene_bundle(scene)
        except BaseException as exc:  # reported by the assertion below
            failures.append(exc)

    with ThreadPoolExecutor(max_workers=threads) as pool:
        list(pool.map(worker, range(threads)))

    assert failures == []
    with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
        assert len(twin.list_venues()) == len(catalog.venues) + threads - 1
        assert len(twin.list_scene_bundles()) == len(catalog.bundles)
        assert len(twin.list_terminology_profiles()) == len(catalog.profiles)
        assert twin.get_venue(SHARED, "1.0.0") == small
        assert twin.get_scene_bundle(scene.bundle_id) == scene


def test_threads_sharing_one_store_save_the_same_venue_and_scene_over_and_over(
    twin: TwinStore, artifact_store: SqliteArtifactStore, catalog: BuiltinCatalog
) -> None:
    small, scene = small_campus(catalog)

    def worker(_: int) -> None:
        for _ in range(4):
            twin.save_venue(small)
            twin.save_scene_bundle(scene)

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(worker, range(16)))

    assert count_rows(artifact_store, "venues") == 1
    assert count_rows(artifact_store, "twin_scene_bundles") == 1
    assert twin.get_venue(SHARED, "1.0.0") == small


def test_threads_saving_different_content_under_one_venue_version_admit_exactly_one(
    twin: TwinStore,
) -> None:
    def worker(index: int) -> str:
        try:
            twin.save_venue(build_venue("shared", name=f"第 {index} 个园区"))
        except ArtifactIntegrityError:
            return "refused"
        return "stored"

    with ThreadPoolExecutor(max_workers=16) as pool:
        outcomes = list(pool.map(worker, range(16)))

    assert outcomes.count("stored") == 1
    assert outcomes.count("refused") == 15
    stored = twin.get_venue("shared", "1.0.0")
    assert stored.name == f"第 {outcomes.index('stored')} 个园区"
