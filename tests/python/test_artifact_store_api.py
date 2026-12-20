from pathlib import Path

from apps.api import main
from apps.api.dependencies import get_artifact_store
from apps.api.routers import artifacts as artifacts_router
from apps.api.services.artifact_store import LocalArtifactStore
from fastapi.testclient import TestClient


def _client_with_temp_store(
    tmp_path: Path, monkeypatch, db_client: TestClient, *, immutable_mode: bool = False
) -> tuple[TestClient, str]:
    """Patch in a temp artifact store; return the client and a real scene id."""
    store = LocalArtifactStore(tmp_path, immutable_mode)
    # Cleared by the db_client fixture on teardown.
    main.app.dependency_overrides[get_artifact_store] = lambda: store
    project_id = db_client.post("/projects", json={"name": "Artifacts"}).json()["id"]
    scene_id = db_client.post(
        "/scenes", json={"project_id": project_id, "title": "Artifact Scene"}
    ).json()["id"]
    return db_client, scene_id


def test_upload_and_retrieve_artifact(tmp_path: Path, monkeypatch, db_client: TestClient) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)

    response = client.post(
        "/artifacts/upload",
        data={"scene_id": scene_id, "artifact_type": "IMAGE", "subtype": "WIRE"},
        files={"file": ("wireframe.png", b"fake-image-data", "image/png")},
    )

    assert response.status_code == 200
    payload = response.json()
    artifact_id = payload["id"]

    assert payload["scene_id"] == scene_id
    assert payload["type"] == "IMAGE"
    assert payload["subtype"] == "WIRE"
    assert payload["uri"].startswith("artifact://local/art_")
    assert payload["filename"].endswith(".png")
    assert payload["size_bytes"] == len(b"fake-image-data")
    assert len(payload["checksum_sha256"]) == 64

    metadata_response = client.get(f"/artifacts/{artifact_id}/meta")
    assert metadata_response.status_code == 200
    assert metadata_response.json()["id"] == artifact_id
    assert metadata_response.json()["checksum_sha256"] == payload["checksum_sha256"]

    file_response = client.get(f"/artifacts/{artifact_id}")
    assert file_response.status_code == 200
    assert file_response.content == b"fake-image-data"


def test_missing_artifact_returns_404(tmp_path: Path, monkeypatch, db_client: TestClient) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)

    metadata_response = client.get("/artifacts/art_missing/meta")
    assert metadata_response.status_code == 404

    file_response = client.get("/artifacts/art_missing")
    assert file_response.status_code == 404


def test_tampered_artifact_returns_409(tmp_path: Path, monkeypatch, db_client: TestClient) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)

    response = client.post(
        "/artifacts/upload",
        data={"scene_id": scene_id, "artifact_type": "IMAGE", "subtype": "WIRE"},
        files={"file": ("wireframe.png", b"original-bytes", "image/png")},
    )
    assert response.status_code == 200
    payload = response.json()

    tampered_file = tmp_path / payload["filename"]
    tampered_file.write_bytes(b"tampered-bytes")

    file_response = client.get(f"/artifacts/{payload['id']}")
    assert file_response.status_code == 409
    # Generic message: checksums are logged server-side, not returned to clients.
    assert file_response.json()["detail"] == "Artifact failed integrity verification"


def test_upload_artifact_immutable_mode_sets_read_only_files(
    tmp_path: Path, monkeypatch, db_client: TestClient
) -> None:
    client, scene_id = _client_with_temp_store(
        tmp_path, monkeypatch, db_client, immutable_mode=True
    )

    response = client.post(
        "/artifacts/upload",
        data={"scene_id": scene_id, "artifact_type": "IMAGE", "subtype": "WIRE"},
        files={"file": ("wireframe.png", b"immutable-bytes", "image/png")},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["immutable"] is True

    file_path = tmp_path / payload["filename"]
    meta_path = tmp_path / f"{payload['id']}.json"
    assert file_path.exists()
    assert meta_path.exists()
    assert file_path.stat().st_mode & 0o222 == 0
    assert meta_path.stat().st_mode & 0o222 == 0


def test_upload_rejects_unknown_scene_and_artifact_type(
    tmp_path: Path, monkeypatch, db_client: TestClient
) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)
    file = {"file": ("x.png", b"data", "image/png")}

    unknown_scene = client.post("/artifacts/upload", data={"scene_id": "scene_nope"}, files=file)
    bad_type = client.post(
        "/artifacts/upload", data={"scene_id": scene_id, "artifact_type": "EXE"}, files=file
    )

    assert unknown_scene.status_code == 404
    assert bad_type.status_code == 422


def test_upload_rejects_oversized_file(tmp_path: Path, monkeypatch, db_client: TestClient) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)
    monkeypatch.setattr(artifacts_router, "MAX_UPLOAD_BYTES", 10)

    response = client.post(
        "/artifacts/upload",
        data={"scene_id": scene_id},
        files={"file": ("big.png", b"x" * 11, "image/png")},
    )

    assert response.status_code == 413
    assert list(tmp_path.glob("art_*")) == []


def test_upload_sanitizes_extension_and_content_type(
    tmp_path: Path, monkeypatch, db_client: TestClient
) -> None:
    client, scene_id = _client_with_temp_store(tmp_path, monkeypatch, db_client)

    response = client.post(
        "/artifacts/upload",
        data={"scene_id": scene_id},
        files={"file": ("evil." + "x" * 300, b"<html>", "text/html; charset=utf-8")},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["filename"] == f"{payload['id']}.bin"
    assert payload["content_type"] == "text/html"

    download = client.get(f"/artifacts/{payload['id']}")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["content-disposition"].startswith("attachment")
