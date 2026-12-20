"""Drafts vs versions, version numbering under concurrency, and write-time validation."""

import os
import threading
import time
from datetime import datetime

import pytest
from _testdb import TEST_DATABASE_URL_ENV, create_test_engine, dispose_test_engine
from apps.api.db import models as db_models
from apps.api.serializers import iso
from apps.api.services.scene_specs import store_scene_version
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker


def _new_scene(client: TestClient) -> str:
    project_id = client.post("/projects", json={"name": "Drafts"}).json()["id"]
    return client.post("/scenes", json={"project_id": project_id, "title": "Draft Scene"}).json()[
        "id"
    ]


def _spec(scene_id: str, **scene_overrides) -> dict:
    return {
        "scene": {
            "id": scene_id,
            "title": "Draft Scene",
            "overarching_prompt": "a quiet harbor",
            **scene_overrides,
        },
        "layers": [{"id": "layer_1", "type": "OBJECT", "name": "Objects", "order": 1}],
        "objects": [
            {"id": "obj_1", "layer_id": "layer_1", "name": "Boat", "kind": "prop", "prompt": "boat"}
        ],
    }


def _versions(client: TestClient, scene_id: str) -> list[int]:
    return [v["version_number"] for v in client.get(f"/scenes/{scene_id}/versions").json()]


# --- drafts vs versions ---------------------------------------------------------------


def test_new_scene_has_spec_and_one_version(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)

    assert db_client.get(f"/scenes/{scene_id}/spec").status_code == 200
    assert _versions(db_client, scene_id) == [1]


def test_autosave_updates_draft_without_creating_versions(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)

    for prompt in ("first", "second", "third"):
        response = db_client.put(
            f"/scenes/{scene_id}/spec", json=_spec(scene_id, overarching_prompt=prompt)
        )
        assert response.status_code == 200

    assert _versions(db_client, scene_id) == [1]
    assert db_client.get(f"/scenes/{scene_id}/spec").json()["scene"]["overarching_prompt"] == (
        "third"
    )
    # Saved versions are untouched by autosave.
    assert db_client.get(f"/scenes/{scene_id}/versions/1").json()["scene"][
        "overarching_prompt"
    ] == ("")


def test_autosave_syncs_scene_row(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)

    db_client.put(
        f"/scenes/{scene_id}/spec",
        json=_spec(scene_id, title="Renamed", overarching_prompt="new prompt"),
    )

    scene = db_client.get(f"/scenes/{scene_id}").json()
    assert scene["title"] == "Renamed"
    assert scene["overarching_prompt"] == "new prompt"


def test_saving_a_version_with_body_also_becomes_the_draft(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)

    saved = db_client.post(
        f"/scenes/{scene_id}/versions", json=_spec(scene_id, overarching_prompt="v2")
    )

    assert saved.status_code == 200
    assert saved.json()["version"]["version_number"] == 2
    current = db_client.get(f"/scenes/{scene_id}/spec").json()
    assert current["scene"]["overarching_prompt"] == "v2"
    assert current["history"]["scene_version"] == 2


def test_snapshot_does_not_mutate_earlier_versions(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)
    db_client.post(f"/scenes/{scene_id}/versions")
    db_client.post(f"/scenes/{scene_id}/versions")

    history = [
        db_client.get(f"/scenes/{scene_id}/versions/{n}").json()["history"]["scene_version"]
        for n in (1, 2, 3)
    ]

    assert history == [1, 2, 3]


@pytest.mark.skipif(
    not os.getenv(TEST_DATABASE_URL_ENV, "").startswith("postgresql"),
    reason="real row-locking concurrency needs Postgres",
)
def test_concurrent_version_saves_get_unique_numbers() -> None:
    engine = create_test_engine()
    factory = sessionmaker(bind=engine)
    with factory() as db:
        db.add(db_models.Project(id="proj_v", name="p"))
        db.flush()
        db.add(
            db_models.Scene(
                id="scene_v",
                project_id="proj_v",
                title="t",
                overarching_prompt="",
                style_preset="default",
                seed_policy="per_job",
            )
        )
        db.commit()

    errors: list[Exception] = []
    start = threading.Barrier(10)

    def save() -> None:
        start.wait()
        try:
            with factory() as db:
                store_scene_version(db, "scene_v", {"scene": {"id": "scene_v"}})
                time.sleep(0.01)  # widen the race window
                db.commit()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=save) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    with factory() as db:
        numbers = sorted(
            v.version_number
            for v in db.query(db_models.SceneVersion).filter_by(scene_id="scene_v").all()
        )
    dispose_test_engine(engine)

    assert errors == []
    assert numbers == list(range(1, 11))


# --- validation -----------------------------------------------------------------------


def test_null_style_preset_defaults_instead_of_500(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)

    response = db_client.put(f"/scenes/{scene_id}/spec", json=_spec(scene_id, style_preset=None))

    assert response.status_code == 200
    assert response.json()["scene"]["style_preset"] == "default"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s.setdefault("settings", {}).update({"canvas": {"width": 60000, "height": 10}}),
        lambda s: s["scene"].update({"style_preset": "x" * 65}),
        lambda s: s["scene"].update({"overarching_prompt": "x" * 9000}),
        lambda s: s["objects"][0].update({"transform": {"width": 10**6}}),
        lambda s: s.update({"objects": [dict(s["objects"][0], id=f"o{i}") for i in range(501)]}),
    ],
    ids=["canvas", "style_preset", "prompt", "object_size", "object_count"],
)
def test_oversized_specs_are_rejected(db_client: TestClient, mutate) -> None:
    scene_id = _new_scene(db_client)
    spec = _spec(scene_id)
    mutate(spec)

    assert db_client.put(f"/scenes/{scene_id}/spec", json=spec).status_code == 422


def test_dangling_references_are_rejected_on_write(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)
    spec = _spec(scene_id)
    spec["objects"][0]["layer_id"] = "layer_missing"
    spec["relations"] = [
        {
            "id": "rel_1",
            "subject_object_id": "obj_1",
            "predicate": "NEAR",
            "object_object_id": "obj_ghost",
        }
    ]

    response = db_client.put(f"/scenes/{scene_id}/spec", json=spec)

    assert response.status_code == 422
    assert "layer_missing" in response.json()["detail"]
    assert "obj_ghost" in response.json()["detail"]


def test_scene_create_rejects_overlong_columns(db_client: TestClient) -> None:
    project_id = db_client.post("/projects", json={"name": "P"}).json()["id"]

    response = db_client.post(
        "/scenes", json={"project_id": project_id, "title": "T", "style_preset": "x" * 500}
    )

    assert response.status_code == 422


def test_jobs_rejected_for_archived_projects(db_client: TestClient) -> None:
    project_id = db_client.post("/projects", json={"name": "Old"}).json()["id"]
    scene_id = db_client.post("/scenes", json={"project_id": project_id, "title": "S"}).json()["id"]
    db_client.post(f"/projects/{project_id}/archive")

    response = db_client.post("/jobs", json={"scene_id": scene_id, "job_type": "SKETCH"})

    assert response.status_code == 409


def test_job_scene_spec_is_validated_and_must_match_scene(db_client: TestClient) -> None:
    scene_id = _new_scene(db_client)
    other_scene_id = _new_scene(db_client)

    invalid = db_client.post(
        "/jobs",
        json={"scene_id": scene_id, "job_type": "SKETCH", "input": {"scene_spec": {"nope": 1}}},
    )
    foreign = db_client.post(
        "/jobs",
        json={
            "scene_id": scene_id,
            "job_type": "SKETCH",
            "input": {"scene_spec": _spec(other_scene_id)},
        },
    )
    huge = _spec(scene_id)
    huge["settings"] = {"canvas": {"width": 60000, "height": 60000}}
    oversized = db_client.post(
        "/jobs",
        json={"scene_id": scene_id, "job_type": "FINAL_COMPOSITE", "input": {"scene_spec": huge}},
    )

    assert invalid.status_code == 422
    assert foreign.status_code == 400
    assert oversized.status_code == 422


# --- timestamps -----------------------------------------------------------------------


def test_naive_timestamps_are_treated_as_utc_regardless_of_local_tz(monkeypatch) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # SQLite hands back naive datetimes for values written in UTC.
        assert iso(datetime(2026, 1, 1, 12, 0)) == "2026-01-01T12:00:00+00:00"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
