import io
import json
import stat
import zipfile

import pytest
from conftest import register

from markov.models import ArtifactVersion
from markov.security import sha256


def publish(client, team, files, deleted=None):
    draft_response = client.post(
        f"/v1/workspaces/{team['workspace']['id']}/checkpoint-drafts",
        headers=team["alice"]["headers"],
        json={
            "title": "Archive fixture",
            "summary": "Selected source snapshot, not a complete repository.",
            "files": files,
            "deleted_paths": deleted or [],
            "base_commit": "a" * 40,
        },
    )
    draft_response.raise_for_status()
    draft = draft_response.json()["draft"]
    result = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=team["alice"]["headers"],
        json={"manifest_sha256": draft["manifest_sha256"]},
    )
    result.raise_for_status()
    return result.json()


def test_archive_preserves_paths_modes_contents_hashes_and_version(client, team):
    files = [
        {"path": "src/check.py", "content": "print('example')\n", "kind": "code", "mode": "100755"},
        {"path": "docs/笔记.md", "content": "# 共享资料\n", "kind": "document"},
        {"path": "manifest.json", "content": '{"author_file":true}'},
        {"path": "checkpoint.json", "content": "An author's selected file."},
        {"path": "empty.txt", "content": ""},
    ]
    checkpoint = publish(client, team, files, ["obsolete.py"])
    path = f"/v1/checkpoints/{checkpoint['id']}/download.zip"
    response = client.get(path, headers=team["bob"]["headers"])
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "application/zip"
    assert 'attachment; filename="checkpoint-c' in response.headers["Content-Disposition"]
    assert response.headers["Cache-Control"] == "no-store"
    assert int(response.headers["Content-Length"]) == len(response.content)
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            "manifest.json",
            "checkpoint.json",
            *(f"files/{file['path']}" for file in files),
        }
        manifest = archive.read("manifest.json")
        assert sha256(manifest) == checkpoint["manifest_sha256"]
        assert json.loads(manifest)["deleted_paths"] == ["obsolete.py"]
        assert json.loads(manifest)["base_commit"] == "a" * 40
        metadata = json.loads(archive.read("checkpoint.json"))
        assert metadata["checkpoint_id"] == checkpoint["id"]
        assert metadata["sequence"] == checkpoint["sequence"]
        assert metadata["manifest_sha256"] == checkpoint["manifest_sha256"]
        assert metadata["files_prefix"] == "files/"
        for file in files:
            assert archive.read(f"files/{file['path']}") == file["content"].encode("utf-8")
            mode = archive.getinfo(f"files/{file['path']}").external_attr >> 16
            assert stat.S_ISREG(mode)
            assert stat.S_IMODE(mode) == int(file.get("mode", "100644"), 8) & 0o777
    publish(client, team, [{"path": "newer.txt", "content": "A later checkpoint."}])
    assert client.get(path, headers=team["alice"]["headers"]).content == response.content


def test_deletion_only_checkpoint_still_has_a_useful_archive(client, team):
    checkpoint = publish(client, team, [], ["removed.txt"])
    response = client.get(
        f"/v1/checkpoints/{checkpoint['id']}/download.zip", headers=team["bob"]["headers"]
    )
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {"manifest.json", "checkpoint.json"}
        assert json.loads(archive.read("manifest.json"))["deleted_paths"] == ["removed.txt"]


def test_archive_access_obeys_current_workspace_and_project_membership(client, team):
    path = f"/v1/checkpoints/{team['checkpoint']['id']}/download.zip"
    outsider = register(client, "archive-outsider")
    assert client.get(path, headers=outsider["headers"]).status_code == 404
    assert client.get(path, headers=team["bob"]["headers"]).status_code == 200
    state = client.get(
        f"/v1/workspaces/{team['workspace']['id']}", headers=team["alice"]["headers"]
    ).json()["workspace"]
    client.patch(
        f"/v1/workspaces/{state['id']}",
        headers={**team["alice"]["headers"], "If-Match": str(state["version"])},
        json={"visibility": "restricted", "member_ids": []},
    ).raise_for_status()
    assert client.get(path, headers=team["bob"]["headers"]).status_code == 404
    assert client.get(path, headers=team["alice"]["headers"]).status_code == 200
    client.delete(
        f"/v1/projects/{team['project']['id']}/members/{team['bob']['user']['id']}",
        headers=team["alice"]["headers"],
    ).raise_for_status()
    assert client.get(path, headers=team["bob"]["headers"]).status_code == 404


@pytest.mark.parametrize(
    "path", ["../escape.txt", "/absolute.txt", "C:/escape.txt", "nested\\..\\escape.txt"]
)
def test_unsafe_stored_paths_are_rejected_not_renamed(client, team, database, path):
    with database.session(write=True) as db:
        db.get(ArtifactVersion, team["checkpoint"]["artifacts"][0]["id"]).path = path
    response = client.get(
        f"/v1/checkpoints/{team['checkpoint']['id']}/download.zip", headers=team["alice"]["headers"]
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_ARCHIVE_PATH"


def test_corrupt_contents_do_not_export_with_a_valid_looking_manifest(client, team, database):
    with database.session(write=True) as db:
        db.get(
            ArtifactVersion, team["checkpoint"]["artifacts"][0]["id"]
        ).content = "Unexpected changed bytes"
    response = client.get(
        f"/v1/checkpoints/{team['checkpoint']['id']}/download.zip", headers=team["alice"]["headers"]
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INPUT_INTEGRITY_ERROR"


def test_archive_does_not_create_file_directory_collisions(client, team):
    checkpoint = publish(
        client,
        team,
        [{"path": "nested", "content": "file"}, {"path": "nested/child.txt", "content": "child"}],
    )
    response = client.get(
        f"/v1/checkpoints/{checkpoint['id']}/download.zip", headers=team["alice"]["headers"]
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "INVALID_ARCHIVE_PATH"
