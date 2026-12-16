from fastapi.testclient import TestClient


def _create_scene(client: TestClient) -> str:
    project_id = client.post("/projects", json={"name": "Jobs Project"}).json()["id"]
    return client.post(
        "/scenes",
        json={"project_id": project_id, "title": "Jobs Scene"},
    ).json()["id"]


def test_create_and_get_job(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)

    create_response = db_client.post(
        "/jobs",
        json={
            "scene_id": scene_id,
            "job_type": "SKETCH",
            "priority": 5,
            "input": {"target_object_id": "obj_1"},
        },
    )

    assert create_response.status_code == 200
    job = create_response.json()
    assert job["id"].startswith("job_")
    assert job["scene_id"] == scene_id
    assert job["status"] == "QUEUED"
    assert job["input_hash"].startswith("sha256:")

    get_response = db_client.get(f"/jobs/{job['id']}")
    assert get_response.status_code == 200
    assert get_response.json()["id"] == job["id"]


def test_list_jobs_filters_by_status(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)

    db_client.post(
        "/jobs",
        json={"scene_id": scene_id, "job_type": "SKETCH", "priority": 1, "input": {}},
    )

    queued_response = db_client.get("/jobs", params={"status": "QUEUED", "scene_id": scene_id})
    assert queued_response.status_code == 200
    jobs = queued_response.json()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "QUEUED"


def test_create_job_requires_existing_scene(db_client: TestClient) -> None:
    response = db_client.post(
        "/jobs",
        json={"scene_id": "scene_missing", "job_type": "SKETCH", "input": {}},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "Scene not found"


def test_create_job_includes_compiled_prompt_metadata(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)
    scene_spec = {
        "scene": {
            "id": scene_id,
            "title": "Prompt Compile Scene",
            "overarching_prompt": "A lively market at sunrise",
            "negative_prompt": "blurry",
            "style_preset": "cinematic",
        },
        "layers": [{"id": "layer_objects", "type": "OBJECT", "name": "Objects", "order": 1}],
        "objects": [
            {
                "id": "obj_person",
                "layer_id": "layer_objects",
                "name": "Person",
                "kind": "character",
                "prompt": "a traveler with a satchel",
                "negative_prompt": "deformed hands",
            },
            {
                "id": "obj_cart",
                "layer_id": "layer_objects",
                "name": "Cart",
                "kind": "prop",
                "prompt": "wooden fruit cart",
            },
        ],
        "relations": [
            {
                "id": "rel_1",
                "subject_object_id": "obj_person",
                "predicate": "LEFT_OF",
                "object_object_id": "obj_cart",
                "strength": 1.0,
            }
        ],
        "settings": {
            "defaults": {
                "palette_preset": "vibrant_pop",
                "lighting_profile": "golden_hour",
                "harmonization_strength": 0.65,
            }
        },
    }

    response = db_client.post(
        "/jobs",
        json={
            "scene_id": scene_id,
            "job_type": "OBJECT_RENDER",
            "input": {
                "scene_spec": scene_spec,
                "target_object_id": "obj_person",
            },
        },
    )

    assert response.status_code == 200
    job = response.json()
    metadata = job["input"]["metadata"]
    assert "compiled_prompt" in metadata
    assert "traveler" in metadata["compiled_prompt"].lower()
    assert "left_of" in " ".join(metadata["relation_hints"]).lower()
    assert "blurry" in metadata["compiled_negative_prompt"].lower()
    prompt = metadata["compiled_prompt"].lower()
    # Style knobs become plain words; the isolated render excludes scene and relations.
    assert "vibrant saturated colors" in prompt and "golden hour light" in prompt
    assert "market" not in prompt and "cart" not in prompt
    assert "cart" in metadata["compiled_negative_prompt"].lower()


def test_create_scene_level_sketch_job_uses_overarching_prompt(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)
    scene_spec = {
        "scene": {
            "id": scene_id,
            "title": "Blocking Prompt Scene",
            "overarching_prompt": "A birthday party table setup in warm evening light",
            "negative_prompt": "washed out",
            "style_preset": "cinematic",
        },
        "layers": [{"id": "layer_objects", "type": "OBJECT", "name": "Objects", "order": 1}],
        "objects": [],
        "relations": [],
    }

    response = db_client.post(
        "/jobs",
        json={
            "scene_id": scene_id,
            "job_type": "SKETCH",
            "input": {
                "scene_spec": scene_spec,
                "generation_mode": "BLOCKING",
            },
        },
    )

    assert response.status_code == 200
    job = response.json()
    metadata = job["input"]["metadata"]
    assert "compiled_prompt" in metadata
    assert "birthday party" in metadata["compiled_prompt"].lower()
    assert "full scene composition" in metadata["compiled_prompt"].lower()


def _queue(client: TestClient, scene_id: str, **extra) -> dict:
    response = client.post("/jobs", json={"scene_id": scene_id, "job_type": "SKETCH", **extra})
    assert response.status_code == 200, response.text
    return response.json()


def test_job_read_exposes_queue_fields(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)

    job = _queue(db_client, scene_id, max_attempts=5)

    assert job["attempts"] == 0
    assert job["max_attempts"] == 5
    assert job["depends_on_job_ids"] == []
    assert job["available_at"] is None


def test_create_job_with_dependencies(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)
    render = _queue(db_client, scene_id)

    composite = _queue(
        db_client,
        scene_id,
        job_type="FINAL_COMPOSITE",
        depends_on_job_ids=[render["id"], render["id"]],
    )

    assert composite["depends_on_job_ids"] == [render["id"]]  # de-duplicated


def test_create_job_rejects_unknown_or_foreign_dependencies(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)
    other_scene_job = _queue(db_client, _create_scene(db_client))

    unknown = db_client.post(
        "/jobs",
        json={"scene_id": scene_id, "job_type": "SKETCH", "depends_on_job_ids": ["job_nope"]},
    )
    foreign = db_client.post(
        "/jobs",
        json={
            "scene_id": scene_id,
            "job_type": "SKETCH",
            "depends_on_job_ids": [other_scene_job["id"]],
        },
    )

    assert unknown.status_code == 422
    assert "job_nope" in unknown.json()["detail"]
    assert foreign.status_code == 422
    assert "another scene" in foreign.json()["detail"]


def test_cancel_queued_job_and_reject_second_cancel(db_client: TestClient) -> None:
    scene_id = _create_scene(db_client)
    job = _queue(db_client, scene_id)

    canceled = db_client.post(f"/jobs/{job['id']}/cancel")
    again = db_client.post(f"/jobs/{job['id']}/cancel")
    missing = db_client.post("/jobs/job_missing/cancel")

    assert canceled.status_code == 200
    assert canceled.json()["status"] == "CANCELED"
    assert canceled.json()["finished_at"] is not None
    assert again.status_code == 409
    assert "CANCELED" in again.json()["detail"]
    assert missing.status_code == 404
