"""M1: project state model, persistence, and phase-transition guards."""

import pytest

from manifestation_mcp.state import (
    IllegalTransition,
    Phase,
    Project,
    ProjectNotFound,
    SpecChunk,
    Store,
    Task,
    TaskStatus,
)


@pytest.fixture
def store(tmp_path):
    # registry lives in one tmp dir; each project targets its own repo dir
    return Store(registry_root=tmp_path / "registry")


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "repo"
    d.mkdir()
    return d


def test_create_starts_in_discovery(store, repo):
    p = store.create(brief="build a thing", repo_path=repo)
    assert p.phase is Phase.DISCOVERY
    assert p.brief == "build a thing"
    assert p.id
    # persisted under the target repo
    assert (repo / ".manifestation" / p.id / "state.json").exists()


def test_load_round_trips(store, repo):
    p = store.create(brief="b", repo_path=repo)
    p.tasks.append(Task(id="t1", title="first", description="do first"))
    p.spec_chunks.append(SpecChunk(id="c1", heading="Overview", body="..."))
    store.save(p)

    loaded = store.load(p.id)
    assert loaded == p
    assert loaded.tasks[0].status is TaskStatus.PENDING


def test_load_unknown_project_raises(store):
    with pytest.raises(ProjectNotFound):
        store.load("does-not-exist")


def test_list_returns_created_projects(store, repo):
    a = store.create(brief="a", repo_path=repo)
    b = store.create(brief="b", repo_path=repo)
    ids = {s.id for s in store.list()}
    assert {a.id, b.id} <= ids


def test_legal_transition_advances(store, repo):
    p = store.create(brief="b", repo_path=repo)
    p.advance()  # discovery -> spec
    assert p.phase is Phase.SPEC
    p.advance()  # spec -> plan
    p.advance()  # plan -> execute
    p.advance()  # execute -> done
    assert p.phase is Phase.DONE


def test_illegal_transition_from_done_raises(store, repo):
    p = store.create(brief="b", repo_path=repo)
    for _ in range(4):
        p.advance()
    with pytest.raises(IllegalTransition):
        p.advance()


def test_registry_locates_project_by_id_only(tmp_path, repo):
    # a fresh Store (new process) can still find the project via the registry
    reg = tmp_path / "registry"
    p = Store(registry_root=reg).create(brief="b", repo_path=repo)
    reopened = Store(registry_root=reg).load(p.id)
    assert reopened.repo_path == repo


def test_save_is_atomic_leaves_no_temp_files(store, repo):
    # finding #5: writes go through a temp file + rename; no partial/tmp litter
    p = store.create(brief="b", repo_path=repo)
    store.save(p)
    state_dir = repo / ".manifestation" / p.id
    leftovers = [f.name for f in state_dir.iterdir() if ".tmp-" in f.name]
    assert leftovers == []
    # and the persisted JSON is valid/loadable
    assert store.load(p.id).id == p.id


def test_corrupt_registry_is_tolerated(tmp_path, repo):
    reg = tmp_path / "registry"
    s = Store(registry_root=reg)
    s.create(brief="b", repo_path=repo)
    (reg / "registry.json").write_text("{ this is not json")
    # a corrupt registry must not crash listing; it degrades to empty
    assert s.list() == []


def test_two_creates_both_recorded(store, repo):
    # finding #5: registry read-modify-write under lock keeps both entries
    a = store.create(brief="a", repo_path=repo)
    b = store.create(brief="b", repo_path=repo)
    ids = {s.id for s in store.list()}
    assert {a.id, b.id} <= ids
