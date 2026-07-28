from __future__ import annotations

import json
from pathlib import Path

import pytest

from openharness.projects.manager import (
    MANIFEST_NAME,
    ProjectExistsError,
    ProjectNotFoundError,
    ProjectStore,
    default_projects_root,
    slugify_project_name,
)


def test_default_root_env_override(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("OPENHARNESS_PROJECTS_DIR", str(tmp_path / "myprojects"))
    assert default_projects_root() == tmp_path / "myprojects"


def test_default_root_fallback(monkeypatch):
    monkeypatch.delenv("OPENHARNESS_PROJECTS_DIR", raising=False)
    assert default_projects_root() == Path("~/openharness-projects").expanduser()


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Neon Snake", "neon-snake"),
        ("My  Cool!! Game", "my-cool-game"),
        ("  ---  ", "project"),
        ("already-slug", "already-slug"),
    ],
)
def test_slugify(name, expected):
    assert slugify_project_name(name) == expected


def test_create_writes_manifest(tmp_path: Path):
    store = ProjectStore(tmp_path)
    project = store.create("Neon Snake")

    assert project == tmp_path / "neon-snake"
    manifest = json.loads((project / MANIFEST_NAME).read_text())
    assert manifest["name"] == "Neon Snake"
    assert manifest["builds"] == []
    assert manifest["created_at"] > 0


def test_create_refuses_nonempty_dir(tmp_path: Path):
    store = ProjectStore(tmp_path)
    project = store.create("game")
    (project / "index.html").write_text("<html>")
    with pytest.raises(ProjectExistsError, match="update"):
        store.create("game")


def test_create_with_explicit_dir(tmp_path: Path):
    store = ProjectStore(tmp_path / "root")
    target = tmp_path / "elsewhere" / "here"
    project = store.create("x", dir=target)
    assert project == target.resolve()
    assert (project / MANIFEST_NAME).exists()


def test_record_build_appends_history(tmp_path: Path):
    store = ProjectStore(tmp_path)
    project = store.create("game")
    store.record_build(project, action="new", prompt="build it", model="gemini-2.5-pro", provider="antigravity-subscription")
    store.record_build(project, action="update", prompt="add sound", model="gemini-2.5-pro", provider="antigravity-subscription")

    manifest = store.read_manifest(project)
    assert [b["action"] for b in manifest["builds"]] == ["new", "update"]
    assert manifest["builds"][0]["prompt"] == "build it"
    assert manifest["builds"][1]["model"] == "gemini-2.5-pro"
    assert manifest["updated_at"] >= manifest["created_at"]


def test_record_build_never_raises_on_bad_dir(tmp_path: Path):
    store = ProjectStore(tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("x")  # a file where a project dir would be
    # Must swallow the OSError rather than crash the build.
    store.record_build(blocker / "sub", action="new", prompt="p")


def test_open_for_update_requires_existing(tmp_path: Path):
    store = ProjectStore(tmp_path)
    with pytest.raises(ProjectNotFoundError):
        store.open_for_update("missing")
    project = store.create("game")
    assert store.open_for_update("game") == project


def test_open_for_update_rejects_non_project_dir(tmp_path: Path):
    # An existing directory without a manifest is not an oh project.
    store = ProjectStore(tmp_path)
    unrelated = tmp_path / "not-a-project"
    unrelated.mkdir()
    (unrelated / "important.txt").write_text("keep")
    with pytest.raises(ProjectNotFoundError, match="not an oh project"):
        store.open_for_update(str(unrelated))


def test_open_for_update_rejects_manifestless_name_under_root(tmp_path: Path):
    # Name branch of resolve(): a bare dir at root/<slug> with no manifest is
    # still not an oh project.
    store = ProjectStore(tmp_path)
    (tmp_path / "game").mkdir()  # looks like a project dir but has no manifest
    with pytest.raises(ProjectNotFoundError, match="not an oh project"):
        store.open_for_update("game")


def test_name_with_separator_round_trips(tmp_path: Path):
    # A name containing a separator must resolve back to the same slugified dir
    # create() stored it in, not an unrelated path.
    store = ProjectStore(tmp_path)
    created = store.create("Sci-Fi/Game")
    assert created == tmp_path / "sci-fi-game"
    assert store.resolve("Sci-Fi/Game") == created
    assert store.open_for_update("Sci-Fi/Game") == created


def test_record_build_tolerates_malformed_builds_field(tmp_path: Path):
    store = ProjectStore(tmp_path)
    project = store.create("game")
    # Hand-corrupt the manifest so `builds` is not a list.
    (project / MANIFEST_NAME).write_text(json.dumps({"name": "game", "created_at": 1, "builds": None}))
    # Must not raise, and must repair the field.
    store.record_build(project, action="update", prompt="x")
    manifest = store.read_manifest(project)
    assert isinstance(manifest["builds"], list)
    assert manifest["builds"][-1]["action"] == "update"


def test_resolve_by_name_and_path(tmp_path: Path):
    store = ProjectStore(tmp_path)
    assert store.resolve("game") == tmp_path / "game"
    explicit = tmp_path / "somewhere" / "proj"
    assert store.resolve(str(explicit)) == explicit.resolve()


def test_list_projects_sorted_by_updated(tmp_path: Path):
    store = ProjectStore(tmp_path)
    a = store.create("alpha")
    b = store.create("beta")
    store.record_build(b, action="new", prompt="p")  # bumps beta's updated_at
    # a non-project dir (no manifest) is ignored
    (tmp_path / "not-a-project").mkdir()

    names = [i.name for i in store.list_projects()]
    assert names == ["beta", "alpha"]
    assert all(i.path.exists() for i in store.list_projects())
    del a


def test_list_projects_empty_root(tmp_path: Path):
    assert ProjectStore(tmp_path / "nope").list_projects() == []


def test_adopt_existing_dir_writes_manifest(tmp_path: Path):
    store = ProjectStore(tmp_path)
    existing = tmp_path / "legacy-app"
    existing.mkdir()
    (existing / "app.py").write_text("print('hi')", encoding="utf-8")

    project = store.adopt("legacy-app")

    assert project == existing
    manifest = store.read_manifest(project)
    assert manifest["name"] == "legacy-app"
    assert manifest["adopted"] is True
    assert manifest["builds"] == []
    # Contents are untouched.
    assert (existing / "app.py").read_text() == "print('hi')"
    # It is now updatable.
    assert store.open_for_update("legacy-app") == existing


def test_adopt_custom_display_name(tmp_path: Path):
    store = ProjectStore(tmp_path)
    (tmp_path / "x-agent").mkdir()
    project = store.adopt("x-agent", name="X Agent")
    assert store.read_manifest(project)["name"] == "X Agent"


def test_adopt_refuses_missing_dir(tmp_path: Path):
    store = ProjectStore(tmp_path)
    with pytest.raises(ProjectNotFoundError):
        store.adopt("nope")


def test_adopt_refuses_existing_project(tmp_path: Path):
    store = ProjectStore(tmp_path)
    store.create("already")
    with pytest.raises(ProjectExistsError, match="already an oh project"):
        store.adopt("already")
