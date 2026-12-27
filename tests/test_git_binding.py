import asyncio
import json
import subprocess
import uuid
from pathlib import Path

import pytest
from alembic import command
from conftest import register
from sqlalchemy import inspect, text
from typer.testing import CliRunner

from markov.capture import capture_snapshot
from markov.cli import app as cli
from markov.db import Database
from markov.errors import Problem
from markov.git_refs import (
    build_git_binding,
    git_ref_label,
    inspect_local_git,
    parse_git_url,
    strip_git_url_credentials,
    validate_git_branch,
    validate_git_commit,
    validate_git_subdir,
    web_blob_url,
    web_branch_url,
    web_commit_url,
)
from markov.migration import migration_config, upgrade_database
from markov.promotions import PromotionBundle, bundle_payload_sha256
from markov.security import canonical_hash, sha256
from markov.worker import HostedWorker


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _init_git_repo(
    repo_dir: Path,
    *,
    remote_url: str | None = None,
    object_format: str | None = None,
) -> str:
    repo_dir.mkdir(parents=True, exist_ok=True)
    init_args = ["init", "-b", "main"]
    if object_format:
        init_args.extend(["--object-format", object_format])
    _git(repo_dir, *init_args)
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.org")
    (repo_dir / "src").mkdir(parents=True, exist_ok=True)
    (repo_dir / "src" / "app.py").write_text("print('hello')\nprint('world')\n", encoding="utf-8")
    _git(repo_dir, "add", "src/app.py")
    _git(repo_dir, "commit", "-m", "Initial commit")
    if remote_url:
        _git(repo_dir, "remote", "add", "origin", remote_url)
    return _git(repo_dir, "rev-parse", "HEAD")


def _ws_version(client, ws_id: str, headers: dict[str, str]) -> int:
    resp = client.get(f"/v1/workspaces/{ws_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    return int(resp.json()["workspace"]["version"])


# ---------------------------------------------------------------------------
# 1. URL parsing, normalization & strict security validation
# ---------------------------------------------------------------------------


def test_parse_git_urls_github_gitlab_and_generic():
    gh_https = parse_git_url("https://github.com/cshjin/markov.git")
    assert gh_https.provider == "github"
    assert gh_https.owner_repo == "cshjin/markov"
    assert gh_https.repo_url == "https://github.com/cshjin/markov"
    assert gh_https.web_base_url == "https://github.com/cshjin/markov"
    assert gh_https.display_name == "cshjin/markov"

    gh_ssh = parse_git_url("git@github.com:cshjin/markov.git")
    assert gh_ssh == gh_https

    gh_ssh_scheme = parse_git_url("ssh://git@github.com/cshjin/markov.git")
    assert gh_ssh_scheme == gh_https

    gl_https = parse_git_url("https://gitlab.com/org/sub-group/scheduler.git")
    assert gl_https.provider == "gitlab"
    assert gl_https.owner_repo == "org/sub-group/scheduler"
    assert gl_https.repo_url == "https://gitlab.com/org/sub-group/scheduler"
    assert gl_https.web_base_url == "https://gitlab.com/org/sub-group/scheduler"
    assert gl_https.display_name == "org/sub-group/scheduler"

    gl_ssh = parse_git_url("git@gitlab.com:org/sub-group/scheduler.git")
    assert gl_ssh == gl_https

    generic_scp = parse_git_url("git@git.internal.example:team/scheduler.git")
    assert generic_scp.provider == "generic"
    assert generic_scp.owner_repo == "team/scheduler"
    assert generic_scp.repo_url == "git@git.internal.example:team/scheduler.git"
    assert generic_scp.web_base_url is None
    assert generic_scp.display_name == "team/scheduler"

    generic_ssh = parse_git_url("ssh://git@git.internal.example:2222/team/scheduler.git")
    assert generic_ssh.provider == "generic"
    assert generic_ssh.owner_repo == "team/scheduler"
    assert generic_ssh.repo_url == "ssh://git@git.internal.example:2222/team/scheduler.git"
    assert generic_ssh.web_base_url is None

    generic_https = parse_git_url("https://git.internal.example/team/scheduler.git")
    assert generic_https.provider == "generic"
    assert generic_https.owner_repo == "team/scheduler"
    assert generic_https.repo_url == "https://git.internal.example/team/scheduler"
    assert generic_https.web_base_url == "https://git.internal.example/team/scheduler"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "https://user:ghp_1234567890abcdef1234567890abcdef1234@github.com/owner/repo",
        "https://alice:secret@github.com/owner/repo.git",
        "https://tokenonly@github.com/owner/repo",
        "ssh://alice:secret@git.internal.example/team/repo.git",
        "alice:secret@git.internal.example:team/repo.git",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "http://github.com/owner/repo",
        "git://github.com/owner/repo.git",
        "data:text/html,<script>alert(1)</script>",
        "https://github.com/owner/repo?foo=bar",
        "https://github.com/owner/repo#readme",
        "https://github.com/owner/repo ",
        " https://github.com/owner/repo",
        "https://github.com/owner/re po",
        "https://github.com/owner/repo\n",
        "https://github.com/owner/repo\x00",
        "https://github.com/only-owner",
        "https://github.com/owner/repo/extra",
        "https://github.com/owner/../other",
        "https://[bad-ipv6/owner/repo",
        "https://github.com:99999/owner/repo",
        "ssh://[invalid/team/repo.git",
        "git@github.com:owner/repo?bad=1",
        "git@git.internal.example:/abs/path.git",
    ],
)
def test_parse_git_url_rejects_credentials_unsafe_schemes_and_malformed_inputs(bad_url: str):
    with pytest.raises(Problem) as exc_info:
        parse_git_url(bad_url)
    assert exc_info.value.status == 422
    assert exc_info.value.code == "INVALID_GIT_URL"


def test_strip_git_url_credentials_handles_malformed_urls_safely():
    assert strip_git_url_credentials("https://[invalid-ipv6/owner/repo") == ""
    assert strip_git_url_credentials("ssh://[invalid/team/repo.git") == ""
    assert strip_git_url_credentials("https://github.com:notaport/o/r") == ""
    assert (
        strip_git_url_credentials("ssh://alice:pass@git.corp.local:2222/team/repo.git?x=1")
        == "ssh://git.corp.local:2222/team/repo.git"
    )


@pytest.mark.parametrize(
    "bad_branch",
    [
        "../bad",
        "-flag",
        "--upload-pack=sh",
        "feat..main",
        "feat//main",
        "/main",
        "main/",
        "main.",
        ".hidden",
        "feat/.hidden",
        "feat/branch.lock",
        "bad branch",
        "bad\nbranch",
        "bad\x00branch",
        "branch@{1}",
        "branch~1",
        "branch^2",
        "branch:ref",
        "a" * 201,
    ],
)
def test_validate_git_branch_rejects_unsafe_refs(bad_branch: str):
    with pytest.raises(Problem) as exc_info:
        validate_git_branch(bad_branch)
    assert exc_info.value.status == 422
    assert exc_info.value.code == "INVALID_GIT_BRANCH"


def test_validate_git_branch_commit_and_subdir_valid_and_invalid():
    assert validate_git_branch("main") == "main"
    assert validate_git_branch("feat/102-git_binding+v1.0") == "feat/102-git_binding+v1.0"
    assert validate_git_branch("") is None
    assert validate_git_branch(None) is None

    # Supports both 40-char SHA-1 and 64-char SHA-256 Git object IDs (B4)
    sha1 = "0123456789abcdef" * 2 + "01234567"
    sha256_oid = "ABCDEF0123456789" * 4
    assert validate_git_commit("A1B2C3D") == "a1b2c3d"
    assert validate_git_commit(sha1) == sha1
    assert validate_git_commit(sha256_oid) == sha256_oid.lower()
    assert validate_git_commit("") is None
    for bad_sha in ("123456", "zzzzzzz", "a" * 65, "abc1234 "):
        with pytest.raises(Problem) as exc_info:
            validate_git_commit(bad_sha)
        assert exc_info.value.status == 422
        assert exc_info.value.code == "INVALID_GIT_COMMIT"

    assert validate_git_subdir("packages/api/") == "packages/api"
    assert validate_git_subdir("") is None
    for bad_sub in ("/abs/path", "../escape", "a/../b", ".git/config", "a//b", "a\\b", "a?b"):
        with pytest.raises(Problem) as exc_info:
            validate_git_subdir(bad_sub)
        assert exc_info.value.status == 422
        assert exc_info.value.code == "INVALID_GIT_SUBDIR"


# ---------------------------------------------------------------------------
# 2. Deterministic Git ref labels and GitHub / GitLab / generic deep links
# ---------------------------------------------------------------------------


def test_git_ref_label_and_web_urls_including_sha256_and_special_chars():
    commit = "a1b2c3d4e5f6789012345678901234567890abcd"
    sha256_oid = "f0e1d2c3b4a59687" * 4
    assert (
        git_ref_label("src/markov/tasks.py", commit=commit, line_start=10, line_end=18)
        == "src/markov/tasks.py@a1b2c3d#L10-L18"
    )
    assert (
        git_ref_label("src/markov/tasks.py", commit=sha256_oid, line_start=1)
        == "src/markov/tasks.py@f0e1d2c#L1"
    )
    assert (
        git_ref_label("tasks.py", commit=commit, line_start=10, line_end=10, subdir="packages/core")
        == "packages/core/tasks.py@a1b2c3d#L10"
    )
    assert (
        git_ref_label("src/markov/tasks.py", branch="feat/scheduler", line_start=5)
        == "src/markov/tasks.py@feat/scheduler#L5"
    )

    gh_binding = build_git_binding(
        repo_url="git@github.com:cshjin/markov.git",
        branch="main",
        commit=commit,
        subdir="packages/api",
        updated_by="u1",
    )
    assert (
        web_blob_url(gh_binding, "src/tasks.py", line_start=10, line_end=18)
        == f"https://github.com/cshjin/markov/blob/{commit}/packages/api/src/tasks.py#L10-L18"
    )
    # Strict RFC 3986 percent-encoding matches web/src/gitRefs.ts
    assert (
        web_blob_url(gh_binding, "docs/plan (v1)!.md", line_start=2)
        == f"https://github.com/cshjin/markov/blob/{commit}/packages/api/docs/plan%20%28v1%29%21.md#L2"
    )
    # 64-char SHA-256 commit URL works end-to-end
    assert (
        web_commit_url(gh_binding, sha256_oid)
        == f"https://github.com/cshjin/markov/commit/{sha256_oid}"
    )
    # Explicit checkpoint base_commit overrides exploration binding commit
    override_sha = "deadbeef12345678"
    assert (
        web_blob_url(gh_binding, "src/tasks.py", commit=override_sha, line_start=3)
        == f"https://github.com/cshjin/markov/blob/{override_sha}/packages/api/src/tasks.py#L3"
    )
    assert web_commit_url(gh_binding, commit) == f"https://github.com/cshjin/markov/commit/{commit}"
    assert web_branch_url(gh_binding) == "https://github.com/cshjin/markov/tree/main"

    gl_binding = build_git_binding(
        repo_url="https://gitlab.com/org/sub/repo.git",
        branch="feat/sched",
        commit=None,
        subdir=None,
        updated_by="u1",
    )
    assert (
        web_blob_url(gl_binding, "src/tasks.py", line_start=10, line_end=18)
        == "https://gitlab.com/org/sub/repo/-/blob/feat/sched/src/tasks.py#L10-18"
    )
    assert (
        web_commit_url(gl_binding, override_sha)
        == f"https://gitlab.com/org/sub/repo/-/commit/{override_sha}"
    )
    assert web_branch_url(gl_binding) == "https://gitlab.com/org/sub/repo/-/tree/feat/sched"

    generic_ssh = build_git_binding(
        repo_url="git@git.internal.example:team/repo.git",
        branch="main",
        commit=commit,
        updated_by="u1",
    )
    assert web_blob_url(generic_ssh, "src/tasks.py", line_start=10, line_end=18) is None
    assert web_commit_url(generic_ssh, commit) is None
    assert web_branch_url(generic_ssh) is None

    generic_https = build_git_binding(
        repo_url="https://git.internal.example/team/repo.git",
        branch="main",
        commit=commit,
        updated_by="u1",
    )
    assert web_blob_url(generic_https, "src/tasks.py", line_start=10, line_end=18) is None
    assert web_commit_url(generic_https, commit) is None


# ---------------------------------------------------------------------------
# 3. API authorization, optimistic concurrency (If-Match), lifecycle & export
# ---------------------------------------------------------------------------


def test_patch_git_binding_authorization_concurrency_lifecycle_and_export(client, team):
    ws_id = team["workspace"]["id"]
    project_id = team["project"]["id"]
    alice = team["alice"]["headers"]
    bob = team["bob"]["headers"]
    outsider = register(client, "charlie")

    # 1. Outsider gets 404 even WITHOUT If-Match (and over MCP header!)
    r_out = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers=outsider["headers"],
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_out.status_code == 404

    r_out_mcp = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**outsider["headers"], "X-Markov-Client": "mcp"},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_out_mcp.status_code == 404

    # 2. Non-owner project member (Bob on Alice's exploration) gets 403
    r_bob = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers=bob,
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_bob.status_code == 403

    # 3. MCP client gets 403 even for exploration owner
    r_mcp = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "X-Markov-Client": "mcp"},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_mcp.status_code == 403

    # 4. Runner credential gets 403
    enroll_tok = client.post(f"/v1/agents/{team['agent']['id']}/enrollments", headers=alice).json()[
        "enrollment_token"
    ]
    runner_tok = client.post(
        "/v1/runners/enroll",
        json={
            "enrollment_token": enroll_tok,
            "name": "Runner",
            "platform": "Linux",
            "adapter": "openai",
        },
    ).json()["token"]
    r_runner = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={"Authorization": f"Bearer {runner_tok}", "X-Markov-Client": "cli"},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_runner.status_code == 403

    # 5. Optimistic concurrency (S1): missing If-Match -> 428, invalid -> 422, stale -> 409 VERSION_CONFLICT
    r_missing = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers=alice,
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_missing.status_code == 428
    assert r_missing.json()["error"]["code"] == "VERSION_REQUIRED"

    r_bad_ver = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": "not-a-number"},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_bad_ver.status_code == 422
    assert r_bad_ver.json()["error"]["code"] == "INVALID_VERSION"

    current_v = _ws_version(client, ws_id, alice)
    r_stale = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(current_v + 99)},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_stale.status_code == 409
    assert r_stale.json()["error"]["code"] == "VERSION_CONFLICT"

    # 6. Embedded credentials rejected with 422 INVALID_GIT_URL
    r_bad = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(current_v)},
        json={"repo_url": "https://alice:ghp_1234567890abcdef1234567890abcdef1234@github.com/o/r"},
    )
    assert r_bad.status_code == 422
    assert r_bad.json()["error"]["code"] == "INVALID_GIT_URL"

    # 7. Exploration owner binds GitHub repo + branch + commit + subdir (including 64-char SHA-256 support!)
    sha = "a1b2c3d4e5f6789012345678901234567890abcd"
    r_bind = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(current_v)},
        json={
            "repo_url": "git@github.com:cshjin/markov.git",
            "branch": "main",
            "commit": sha.upper(),
            "subdir": "src/markov/",
        },
    )
    assert r_bind.status_code == 200, r_bind.text
    bound_ws = r_bind.json()
    assert bound_ws["version"] == current_v + 1
    gb = bound_ws["git_binding"]
    assert gb["repo_url"] == "https://github.com/cshjin/markov"
    assert gb["provider"] == "github"
    assert gb["owner_repo"] == "cshjin/markov"
    assert gb["branch"] == "main"
    assert gb["commit"] == sha
    assert gb["subdir"] == "src/markov"
    assert gb["web_base_url"] == "https://github.com/cshjin/markov"
    assert gb["commit_url"] == f"https://github.com/cshjin/markov/commit/{sha}"
    assert gb["branch_url"] == "https://github.com/cshjin/markov/tree/main"
    assert gb["updated_by"] == team["alice"]["user"]["id"]

    # Reusing the previous version after a successful write fails with 409 VERSION_CONFLICT
    r_replay_stale = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(current_v)},
        json={"repo_url": "https://github.com/cshjin/other"},
    )
    assert r_replay_stale.status_code == 409
    assert r_replay_stale.json()["error"]["code"] == "VERSION_CONFLICT"

    # Visible on GET /v1/workspaces/{id} + audited event + GET /v1/workspaces/{id}/export
    detail = client.get(f"/v1/workspaces/{ws_id}", headers=bob).json()
    assert detail["workspace"]["git_binding"]["owner_repo"] == "cshjin/markov"
    git_events = [e for e in detail["events"] if e["kind"] == "workspace.git_binding_updated"]
    assert len(git_events) == 1
    assert git_events[0]["refs"]["action"] == "bound"
    assert git_events[0]["refs"]["provider"] == "github"
    assert git_events[0]["refs"]["owner_repo"] == "cshjin/markov"

    exported = client.get(f"/v1/workspaces/{ws_id}/export", headers=alice)
    assert exported.status_code == 200
    export_data = json.loads(exported.content)
    assert export_data["workspace"]["git_binding"]["owner_repo"] == "cshjin/markov"
    assert export_data["workspace"]["git_binding"]["commit"] == sha

    # 8. Project owner (Alice) can also bind/update on Bob's project-visible exploration
    bob_ws = client.post(
        f"/v1/projects/{project_id}/workspaces",
        headers=bob,
        json={"title": "Bob's exploration", "goal": "Test project-owner Git binding authority."},
    ).json()
    r_proj_owner = client.patch(
        f"/v1/workspaces/{bob_ws['id']}/git-binding",
        headers={**alice, "If-Match": str(bob_ws["version"])},
        json={"repo_url": "https://gitlab.com/team/scheduler", "branch": "dev"},
    )
    assert r_proj_owner.status_code == 200
    assert r_proj_owner.json()["git_binding"]["provider"] == "gitlab"

    # 9. Archived exploration rejects bind AND clear with 409
    arch = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**alice, "If-Match": str(detail["workspace"]["version"])},
        json={"status": "archived"},
    )
    assert arch.status_code == 200
    r_arch_bind = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(arch.json()["version"])},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_arch_bind.status_code == 409
    r_arch_clear = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(arch.json()["version"])},
        json={"clear": True},
    )
    assert r_arch_clear.status_code == 409

    # Reopen and clear cleanly
    reopen = client.patch(
        f"/v1/workspaces/{ws_id}",
        headers={**alice, "If-Match": str(arch.json()["version"])},
        json={"status": "exploring"},
    )
    assert reopen.status_code == 200
    r_clear = client.patch(
        f"/v1/workspaces/{ws_id}/git-binding",
        headers={**alice, "If-Match": str(reopen.json()["version"])},
        json={"clear": True},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["git_binding"] is None

    # 10. Removed project member gets 404 (not 403)
    bob_id = team["bob"]["user"]["id"]
    rm = client.delete(f"/v1/projects/{project_id}/members/{bob_id}", headers=alice)
    assert rm.status_code == 200
    r_removed = client.patch(
        f"/v1/workspaces/{bob_ws['id']}/git-binding",
        headers={**bob, "If-Match": str(r_proj_owner.json()["version"])},
        json={"repo_url": "https://github.com/cshjin/markov"},
    )
    assert r_removed.status_code == 404


# ---------------------------------------------------------------------------
# 4. B1: Promotion payload hash backward compatibility & receipt replay
# ---------------------------------------------------------------------------


def test_promotion_payload_sha256_preserves_pre_0023_hash_and_replay_uses_workspace_view(
    client, team
):
    project_id = team["project"]["id"]
    alice = team["alice"]["headers"]
    file_content = "# Pre-upgrade doc\nHello promotion.\n"
    file_sha = sha256(file_content.encode("utf-8"))
    manifest = {
        "schema_version": "1.0",
        "title": "Local c1",
        "summary": "Pre-0023 snapshot",
        "deleted_paths": [],
        "repository": "",
        "base_commit": "",
        "coverage": "selected_files",
        "findings": [],
        "risks": [],
        "source_task_id": None,
        "base_checkpoint_id": None,
        "files": [
            {
                "path": "notes.md",
                "mode": "100644",
                "kind": "document",
                "sha256": file_sha,
                "size": len(file_content.encode("utf-8")),
            }
        ],
        "total_bytes": len(b"Pre-0023 snapshot") + len(file_content.encode("utf-8")),
    }
    cp_sha = canonical_hash(manifest)

    raw_bundle_dict = {
        "source_instance_id": "local-pre-0023",
        "source_workspace_id": "local-ws-1",
        "title": "Pre-0023 promotion",
        "goal": "Verify exact receipt hash backward compatibility.",
        "visibility": "project",
        "member_ids": [],
        "tags": [],
        "checkpoints": [
            {
                "source_checkpoint_id": "local-cp-1",
                "source_sequence": 1,
                "title": "Local c1",
                "summary": "Pre-0023 snapshot",
                "files": [
                    {
                        "path": "notes.md",
                        "content": file_content,
                        "mode": "100644",
                        "kind": "document",
                        "sha256": file_sha,
                    }
                ],
                "deleted_paths": [],
                "repository": "",
                "base_commit": "",
                "coverage": "selected_files",
                "findings": [],
                "risks": [],
                "source_base_checkpoint_id": None,
                "source_task_id": None,
                "source_sha256": cp_sha,
            }
        ],
        "decisions": [],
        "evidence": [],
        "agent_mappings": [],
        "excluded_summary": {
            "unselected_checkpoints": 0,
            "private_sessions_excluded": True,
            "credentials_excluded": True,
            "excluded_items": [],
        },
    }
    # Exact pre-0023 canonical hash (no git_branch / git_subdir / git_dirty keys)
    pre_0023_hash = canonical_hash(
        {"schema_version": "1.0", "project_id": project_id, "bundle": raw_bundle_dict}
    )
    parsed_bundle = PromotionBundle.model_validate(raw_bundle_dict)
    assert bundle_payload_sha256(project_id, parsed_bundle) == pre_0023_hash

    # Explicit git_dirty=False IS kept in payload hash (distinct from omitted / None)
    with_false = json.loads(json.dumps(raw_bundle_dict))
    with_false["checkpoints"][0]["git_dirty"] = False
    assert (
        bundle_payload_sha256(project_id, PromotionBundle.model_validate(with_false))
        != pre_0023_hash
    )

    # Execute promotion, bind Git on promoted workspace, and replay completed receipt
    preview_resp = client.post(
        f"/v1/projects/{project_id}/promotions/preview", headers=alice, json=raw_bundle_dict
    )
    assert preview_resp.status_code == 200, preview_resp.text
    preview_sha = preview_resp.json()["preview_sha256"]
    idem_key = f"promo-{uuid.uuid4().hex[:16]}"
    exec_payload = {**raw_bundle_dict, "preview_sha256": preview_sha}
    exec_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice, "Idempotency-Key": idem_key},
        json=exec_payload,
    )
    assert exec_resp.status_code == 201, exec_resp.text
    promoted_ws = exec_resp.json()["workspace"]

    bind_resp = client.patch(
        f"/v1/workspaces/{promoted_ws['id']}/git-binding",
        headers={**alice, "If-Match": str(promoted_ws["version"])},
        json={"repo_url": "https://github.com/cshjin/markov", "branch": "main"},
    )
    assert bind_resp.status_code == 200, bind_resp.text

    replay_resp = client.post(
        f"/v1/projects/{project_id}/promotions",
        headers={**alice, "Idempotency-Key": idem_key},
        json=exec_payload,
    )
    assert replay_resp.status_code == 201, replay_resp.text
    replay_body = replay_resp.json()
    assert replay_body["replayed"] is True
    assert (
        replay_body["workspace"]["git_binding"]["web_base_url"]
        == "https://github.com/cshjin/markov"
    )
    assert (
        replay_body["workspace"]["git_binding"]["branch_url"]
        == "https://github.com/cshjin/markov/tree/main"
    )


# ---------------------------------------------------------------------------
# 5. B3, B4, S2: Local Git inspection, status failure, untracked, SHA-256 & subdir
# ---------------------------------------------------------------------------


def test_inspect_local_git_strips_credentials_handles_untracked_ignored_and_failures(
    tmp_path, monkeypatch
):
    # Non-Git directory never fails and reports dirty=None
    plain_dir = tmp_path / "not-a-repo"
    plain_dir.mkdir()
    plain_info = inspect_local_git(plain_dir)
    assert plain_info["is_git_repo"] is False
    assert plain_info["repo_url"] is None
    assert plain_info["dirty"] is None

    # Missing directory never fails
    assert inspect_local_git(tmp_path / "missing")["is_git_repo"] is False

    # Real Git repo with embedded credentials on origin
    repo_dir = tmp_path / "scheduler-repo"
    secret = "ghp_1234567890abcdef1234567890abcdef1234"
    head_sha = _init_git_repo(
        repo_dir,
        remote_url=f"https://alice:{secret}@github.com/acme/scheduler.git?foo=1#frag",
    )

    clean_info = inspect_local_git(repo_dir)
    assert clean_info["is_git_repo"] is True
    assert clean_info["repo_url"] == "https://github.com/acme/scheduler"
    assert secret not in str(clean_info)
    assert clean_info["provider"] == "github"
    assert clean_info["owner_repo"] == "acme/scheduler"
    assert clean_info["branch"] == "main"
    assert clean_info["commit"] == head_sha
    assert clean_info["subdir"] is None
    assert clean_info["dirty"] is False

    # Nested checkout captures git_subdir cleanly (S2)
    sub_snap = capture_snapshot(
        repo_dir / "src",
        ["app.py"],
        title="Nested subdir snapshot",
        summary="Captured inside src/.",
    )
    assert sub_snap.git_subdir == "src"
    assert sub_snap.git_dirty is False

    # B3: status.showUntrackedFiles=no must NOT misreport an untracked file as git_dirty=False!
    _git(repo_dir, "config", "status.showUntrackedFiles", "no")
    (repo_dir / "untracked.txt").write_text("untracked content\n", encoding="utf-8")
    untracked_snap = capture_snapshot(
        repo_dir,
        ["untracked.txt"],
        title="Untracked capture",
        summary="Explicitly captured untracked file.",
    )
    assert untracked_snap.git_dirty is True
    (repo_dir / "untracked.txt").unlink()

    # B3: Explicitly captured .gitignore'd untracked file must also report git_dirty=True!
    (repo_dir / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    _git(repo_dir, "add", ".gitignore")
    _git(repo_dir, "commit", "-m", "Add gitignore")
    (repo_dir / "ignored.txt").write_text("ignored local output\n", encoding="utf-8")
    ignored_snap = capture_snapshot(
        repo_dir,
        ["ignored.txt"],
        title="Ignored file capture",
        summary="Explicitly captured gitignored file.",
    )
    assert ignored_snap.git_dirty is True
    (repo_dir / "ignored.txt").unlink()

    # B3: Failed / timed-out git status reports dirty=None (NEVER False!) and omits git_dirty from manifest
    import markov.git_refs as git_refs_mod

    real_run_raw = git_refs_mod._run_git_raw

    def fail_status(root: Path, *args: str) -> tuple[int | None, str]:
        if args and args[0] == "status":
            return None, ""
        return real_run_raw(root, *args)

    monkeypatch.setattr(git_refs_mod, "_run_git_raw", fail_status)
    failed_info = inspect_local_git(repo_dir)
    assert failed_info["is_git_repo"] is True
    assert failed_info["dirty"] is None
    failed_snap = capture_snapshot(
        repo_dir,
        ["src/app.py"],
        title="Status unknown snapshot",
        summary="git status failed.",
    )
    assert failed_snap.git_dirty is None
    monkeypatch.setattr(git_refs_mod, "_run_git_raw", real_run_raw)

    # Dirty working tree + CLI checkpoint preview disclosure
    (repo_dir / "src" / "app.py").write_text("print('modified locally')\n", encoding="utf-8")
    out_path = tmp_path / "preview.json"
    res = CliRunner().invoke(
        cli,
        [
            "checkpoint",
            "preview",
            "--root",
            str(repo_dir),
            "--file",
            "src/app.py",
            "--title",
            "CLI preview",
            "--summary",
            "Testing CLI git metadata capture.",
            "--out",
            str(out_path),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "git_dirty=true" in res.output
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved["repository"] == "https://github.com/acme/scheduler"
    assert saved["git_branch"] == "main"
    assert saved["git_dirty"] is True
    assert secret not in out_path.read_text(encoding="utf-8")


def test_sha256_git_repository_capture(tmp_path):
    """B4: Real git --object-format=sha256 repo preserves full 64-char HEAD commit."""
    repo_dir = tmp_path / "sha256-repo"
    try:
        head_sha = _init_git_repo(
            repo_dir,
            remote_url="https://github.com/acme/sha256-demo.git",
            object_format="sha256",
        )
    except subprocess.CalledProcessError:
        pytest.skip("Local git binary does not support --object-format=sha256.")

    assert len(head_sha) == 64
    info = inspect_local_git(repo_dir)
    assert info["is_git_repo"] is True
    assert info["commit"] == head_sha
    assert info["dirty"] is False

    snap = capture_snapshot(
        repo_dir,
        ["src/app.py"],
        title="SHA-256 baseline",
        summary="Captured from a SHA-256 git repository.",
    )
    assert snap.base_commit == head_sha
    assert snap.git_dirty is False


# ---------------------------------------------------------------------------
# 6. B5 & S3: Section-edit marks git_dirty=True; task-result comments marked non-checkpoint
# ---------------------------------------------------------------------------


def test_section_edit_marks_git_dirty_and_source_comment_checkpoint_backed_flag(
    client, team, database, config
):
    ws_id = team["workspace"]["id"]
    alice = team["alice"]["headers"]
    project_id = team["project"]["id"]

    hosted = client.post(
        "/v1/agents",
        headers=alice,
        json={
            "project_id": project_id,
            "name": "Git Editor",
            "handle": "git-editor",
            "execution_mode": "hosted",
            "policy": "auto",
        },
    ).json()

    # Publish clean checkpoint with base_commit, git_branch, git_subdir, git_dirty=False
    commit_sha = "abcdef1234567890abcdef1234567890abcdef12"
    draft = client.post(
        f"/v1/workspaces/{ws_id}/checkpoint-drafts",
        headers=alice,
        json={
            "title": "Clean baseline",
            "summary": "Matches remote commit.",
            "repository": "https://github.com/acme/scheduler",
            "base_commit": commit_sha,
            "git_branch": "main",
            "git_subdir": "packages/core",
            "git_dirty": False,
            "files": [
                {
                    "path": "design.md",
                    "content": "# Design\nOld line 2.\nKeep line 3.\n",
                    "kind": "document",
                }
            ],
        },
    ).json()["draft"]
    cp = client.post(
        f"/v1/checkpoint-drafts/{draft['id']}/publish",
        headers=alice,
        json={"manifest_sha256": draft["manifest_sha256"]},
    ).json()
    art_id = cp["artifacts"][0]["id"]

    req = client.post(
        f"/v1/workspaces/{ws_id}/requests",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Revise line 2",
            "body": "Clarify line 2.",
            "checkpoint_id": cp["id"],
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
            "section_target": {"artifact_id": art_id, "line_start": 2, "line_end": 2},
        },
    ).json()
    task_id = req["task"]["id"]
    worker = HostedWorker(database, config)
    claimed = worker.tick()
    assert len(claimed) == 1

    async def _run_claimed() -> None:
        for job in claimed:
            await worker.run_claimed(*job)

    asyncio.run(_run_claimed())

    # B5 + S2: section-edit preview draft preserves git_branch/git_subdir and sets git_dirty=True
    prev = client.post(f"/v1/tasks/{task_id}/proposed-edit/preview-draft", headers=alice, json={})
    assert prev.status_code == 201, prev.text
    snap = prev.json()["draft"]["snapshot"]
    assert snap["repository"] == "https://github.com/acme/scheduler"
    assert snap["base_commit"] == commit_sha
    assert snap["git_branch"] == "main"
    assert snap["git_subdir"] == "packages/core"
    assert snap["git_dirty"] is True

    # S3: Task detail exposes checkpoint_git (with git_subdir) and source_comment_checkpoint_backed
    task_detail = client.get(f"/v1/tasks/{task_id}", headers=alice).json()
    assert task_detail["checkpoint_git"]["git_subdir"] == "packages/core"
    result_artifact_id = task_detail["artifacts"][0]["id"]

    # Comment on generated task result artifact -> promote -> source_comment_checkpoint_backed is False!
    res_comment = client.post(
        f"/v1/artifacts/{result_artifact_id}/comments",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={"body": "Follow up on generated summary.", "line_start": 1, "line_end": 1},
    ).json()
    promo_res = client.post(
        f"/v1/artifact-comments/{res_comment['id']}/promote",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Follow up on summary",
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
        },
    ).json()
    promo_detail = client.get(f"/v1/tasks/{promo_res['task']['id']}", headers=alice).json()
    assert promo_detail["source_comment_checkpoint_backed"] is False

    # Comment on checkpoint artifact -> promote -> source_comment_checkpoint_backed is True!
    cp_comment = client.post(
        f"/v1/artifacts/{art_id}/comments",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={"body": "Check design line 2.", "line_start": 2, "line_end": 2},
    ).json()
    promo_cp = client.post(
        f"/v1/artifact-comments/{cp_comment['id']}/promote",
        headers={**alice, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "title": "Follow up on design",
            "target_kind": "agent",
            "target_id": hosted["id"],
            "kind": "analysis",
        },
    ).json()
    promo_cp_detail = client.get(f"/v1/tasks/{promo_cp['task']['id']}", headers=alice).json()
    assert promo_cp_detail["source_comment_checkpoint_backed"] is True


# ---------------------------------------------------------------------------
# 7. CLI bind-git (--from-local, --version, --clear)
# ---------------------------------------------------------------------------


def test_cli_workspace_bind_git_from_local_version_and_clear(
    http_server, team, tmp_path, monkeypatch
):
    repo_dir = tmp_path / "local-checkout"
    head_sha = _init_git_repo(
        repo_dir,
        remote_url="https://alice:ghp_secret1234567890abcdef1234567890ab@github.com/acme/markov-demo.git",
    )
    ws_id = team["workspace"]["id"]
    monkeypatch.setenv("MARKOV_URL", http_server)
    monkeypatch.setenv("MARKOV_TOKEN", team["alice"]["token"])

    runner = CliRunner()
    res = runner.invoke(
        cli,
        ["workspace", "bind-git", ws_id, "--from-local", str(repo_dir)],
    )
    assert res.exit_code == 0, res.output
    bound = json.loads(res.output)
    assert bound["git_binding"]["repo_url"] == "https://github.com/acme/markov-demo"
    assert bound["git_binding"]["provider"] == "github"
    assert bound["git_binding"]["branch"] == "main"
    assert bound["git_binding"]["commit"] == head_sha
    assert "ghp_secret" not in res.output

    # Stale explicit --version fails with conflict
    res_stale = runner.invoke(
        cli,
        ["workspace", "bind-git", ws_id, "--clear", "--version", "1"],
    )
    assert res_stale.exit_code != 0

    # Explicit clear via CLI (fresh version auto-read)
    res_clear = runner.invoke(cli, ["workspace", "bind-git", ws_id, "--clear"])
    assert res_clear.exit_code == 0, res_clear.output
    cleared = json.loads(res_clear.output)
    assert cleared["git_binding"] is None


# ---------------------------------------------------------------------------
# 8. Migration 0023 upgrade & downgrade round trip
# ---------------------------------------------------------------------------


def test_migration_0023_upgrade_and_downgrade(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'mig23.db'}")
    try:
        cfg = migration_config()
        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0022")
        cols_22 = {c["name"] for c in inspect(db.engine).get_columns("workspaces")}
        assert "git_binding" not in cols_22

        with db.engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, created_at, email, handle, name, password_hash, active) "
                    "VALUES ('u1', 1.0, 'u1@example.org', 'u1', 'User One', 'hash', 1)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO teams (id, created_at, name, owner_id) "
                    "VALUES ('t1', 1.0, 'Team', 'u1')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO projects (id, created_at, tenant_id, name, description, repository, owner_id, color) "
                    "VALUES ('p1', 1.0, 't1', 'Proj', '', '', 'u1', 'sage')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO workspaces (id, created_at, tenant_id, project_id, title, goal, owner_id, "
                    "status, visibility, member_ids, tags, version, checkpoint_seq, updated_at) "
                    "VALUES ('w1', 1.0, 't1', 'p1', 'WS', 'Goal', 'u1', 'exploring', 'project', '[]', '[]', 1, 0, 1.0)"
                )
            )

        upgrade_database(db.engine)
        cols_23 = {c["name"]: c for c in inspect(db.engine).get_columns("workspaces")}
        assert "git_binding" in cols_23
        assert cols_23["git_binding"]["nullable"] is True

        with db.engine.begin() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            conn.execute(
                text("UPDATE workspaces SET git_binding = :gb WHERE id = 'w1'"),
                {"gb": json.dumps({"repo_url": "https://github.com/o/r", "provider": "github"})},
            )
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        with db.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0022")
        cols_after = {c["name"] for c in inspect(db.engine).get_columns("workspaces")}
        assert "git_binding" not in cols_after
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert conn.execute(text("PRAGMA foreign_key_check")).all() == []

        upgrade_database(db.engine)
        assert "git_binding" in {c["name"] for c in inspect(db.engine).get_columns("workspaces")}
        with db.engine.connect() as conn:
            assert conn.scalar(text("PRAGMA foreign_keys")) == 1
    finally:
        db.close()
