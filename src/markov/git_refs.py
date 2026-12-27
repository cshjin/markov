"""Pure Git URL normalization, ref validation, deterministic deep links, and local repo inspection.

Never performs remote network calls and never accepts or stores Git credentials or tokens.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote, urlsplit, urlunsplit

from markov.errors import Problem

GitProvider = Literal["github", "gitlab", "generic"]

MAX_GIT_URL_CHARS = 500
MAX_GIT_BRANCH_CHARS = 200
MAX_GIT_SUBDIR_CHARS = 300

_HOST_LABEL_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_SSH_USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
_SCP_GIT_RE = re.compile(r"^([A-Za-z][A-Za-z0-9._-]{0,31})@([A-Za-z0-9.-]+):([^:@\s?#]+)$")
_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._+-]+$")
_GITHUB_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# Accepts both SHA-1 (7..40 hex) and SHA-256 (up to 64 hex) Git object IDs.
_COMMIT_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_BRANCH_CHAR_RE = re.compile(r"^[A-Za-z0-9._/+-]+$")
_SECRET_LIKE_RE = re.compile(
    r"(?:mk_[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{16})"
)


@dataclass(frozen=True)
class ParsedGitUrl:
    repo_url: str
    provider: GitProvider
    owner_repo: str | None
    web_base_url: str | None
    display_name: str


def _has_control_or_whitespace(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_hostname(host: str | None) -> str:
    if not host or len(host) > 253 or host.startswith(".") or host.endswith(".") or ".." in host:
        raise Problem(422, "INVALID_GIT_URL", "Supply a valid Git repository hostname.")
    labels = host.split(".")
    if not all(_HOST_LABEL_RE.fullmatch(label) for label in labels):
        raise Problem(422, "INVALID_GIT_URL", "Supply a valid Git repository hostname.")
    return host.lower()


def _parse_repo_segments(raw_path: str) -> tuple[list[str], bool]:
    """Validate and split a Git repository path, stripping an optional trailing `.git`."""
    if not raw_path or "\\" in raw_path or "%" in raw_path:
        raise Problem(422, "INVALID_GIT_URL", "Supply a clean Git repository path.")
    trimmed = raw_path.strip("/")
    if not trimmed:
        raise Problem(422, "INVALID_GIT_URL", "Git repository URL must include a repository path.")
    parts = trimmed.split("/")
    for part in parts:
        if not part or part in {".", ".."} or not _PATH_SEGMENT_RE.fullmatch(part):
            raise Problem(422, "INVALID_GIT_URL", "Git repository path contains invalid segments.")
    had_git_suffix = parts[-1].endswith(".git")
    if had_git_suffix:
        repo_name = parts[-1][:-4]
        if not repo_name or repo_name in {".", ".."}:
            raise Problem(
                422, "INVALID_GIT_URL", "Git repository name cannot be empty before .git."
            )
        parts[-1] = repo_name
    return parts, had_git_suffix


def _classify_provider(
    host: str,
    segments: list[str],
    *,
    scheme: Literal["https", "ssh", "scp"],
    port: int | None = None,
    ssh_user: str | None = None,
    had_git_suffix: bool = False,
) -> ParsedGitUrl:
    if host == "github.com":
        default_port = 443 if scheme == "https" else 22
        if port not in (None, default_port):
            raise Problem(
                422, "INVALID_GIT_URL", "GitHub URLs must not specify a non-standard port."
            )
        if (
            len(segments) != 2
            or not _GITHUB_OWNER_RE.fullmatch(segments[0])
            or not _GITHUB_REPO_RE.fullmatch(segments[1])
            or segments[1] in {".", ".."}
        ):
            raise Problem(
                422,
                "INVALID_GIT_URL",
                "GitHub repository URLs must point to https://github.com/<owner>/<repo>.",
            )
        owner_repo = f"{segments[0]}/{segments[1]}"
        web_base = f"https://github.com/{owner_repo}"
        return ParsedGitUrl(
            repo_url=web_base,
            provider="github",
            owner_repo=owner_repo,
            web_base_url=web_base,
            display_name=owner_repo,
        )

    if host == "gitlab.com":
        default_port = 443 if scheme == "https" else 22
        if port not in (None, default_port):
            raise Problem(
                422, "INVALID_GIT_URL", "GitLab URLs must not specify a non-standard port."
            )
        if len(segments) < 2:
            raise Problem(
                422,
                "INVALID_GIT_URL",
                "GitLab repository URLs must include group and repository name.",
            )
        owner_repo = "/".join(segments)
        web_base = f"https://gitlab.com/{owner_repo}"
        return ParsedGitUrl(
            repo_url=web_base,
            provider="gitlab",
            owner_repo=owner_repo,
            web_base_url=web_base,
            display_name=owner_repo,
        )

    clean_path = "/".join(segments)
    if scheme == "https":
        port_part = f":{port}" if port and port != 443 else ""
        canonical = f"https://{host}{port_part}/{clean_path}"
        return ParsedGitUrl(
            repo_url=canonical,
            provider="generic",
            owner_repo=clean_path,
            web_base_url=canonical,
            display_name=clean_path,
        )

    suffix = ".git" if had_git_suffix else ""
    if scheme == "scp":
        user_prefix = ssh_user or "git"
        canonical = f"{user_prefix}@{host}:{clean_path}{suffix}"
    else:
        user_prefix = f"{ssh_user}@" if ssh_user else ""
        port_part = f":{port}" if port and port != 22 else ""
        canonical = f"ssh://{user_prefix}{host}{port_part}/{clean_path}{suffix}"
    return ParsedGitUrl(
        repo_url=canonical,
        provider="generic",
        owner_repo=clean_path,
        web_base_url=None,
        display_name=clean_path,
    )


def parse_git_url(raw: str) -> ParsedGitUrl:
    """Strictly parse and normalize a Git repository URL without embedded credentials."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_GIT_URL_CHARS:
        raise Problem(
            422,
            "INVALID_GIT_URL",
            f"Supply a Git repository URL up to {MAX_GIT_URL_CHARS} characters.",
        )
    if _has_control_or_whitespace(raw):
        raise Problem(
            422,
            "INVALID_GIT_URL",
            "Git repository URLs cannot contain whitespace or control characters.",
        )
    if "?" in raw or "#" in raw:
        raise Problem(
            422,
            "INVALID_GIT_URL",
            "Git repository URLs cannot include query strings or fragments.",
        )
    if _SECRET_LIKE_RE.search(raw):
        raise Problem(
            422,
            "INVALID_GIT_URL",
            "Git repository URLs cannot contain tokens or embedded credentials.",
        )

    lower = raw.lower()
    if "://" in raw:
        scheme = lower.split("://", 1)[0]
        if scheme not in {"https", "ssh"}:
            raise Problem(
                422,
                "INVALID_GIT_URL",
                "Use an https://, ssh://, or git@host:path Git repository URL.",
            )
        try:
            parsed = urlsplit(raw)
            hostname = parsed.hostname
            port = parsed.port
            username = parsed.username
            password = parsed.password
        except ValueError as error:
            raise Problem(422, "INVALID_GIT_URL", "Malformed Git repository URL.") from error
        if parsed.query or parsed.fragment:
            raise Problem(
                422,
                "INVALID_GIT_URL",
                "Git repository URLs cannot include query strings or fragments.",
            )
        if port is not None and not (1 <= port <= 65535):
            raise Problem(422, "INVALID_GIT_URL", "Invalid port in Git repository URL.")

        if scheme == "https":
            if username is not None or password is not None or "@" in parsed.netloc:
                raise Problem(
                    422,
                    "INVALID_GIT_URL",
                    "Remove embedded credentials from the Git repository URL before binding.",
                )
            host = _validate_hostname(hostname)
            segments, had_git_suffix = _parse_repo_segments(parsed.path)
            return _classify_provider(
                host, segments, scheme="https", port=port, had_git_suffix=had_git_suffix
            )

        # ssh://
        if parsed.netloc.count("@") > 1:
            raise Problem(422, "INVALID_GIT_URL", "Invalid userinfo in SSH Git URL.")
        userinfo = parsed.netloc.split("@", 1)[0] if "@" in parsed.netloc else ""
        if password is not None or ":" in userinfo:
            raise Problem(
                422,
                "INVALID_GIT_URL",
                "Remove embedded passwords or tokens from the SSH Git URL before binding.",
            )
        ssh_user: str | None = None
        if userinfo:
            if not _SSH_USER_RE.fullmatch(userinfo):
                raise Problem(422, "INVALID_GIT_URL", "Invalid SSH username in Git repository URL.")
            ssh_user = userinfo
        host = _validate_hostname(hostname)
        segments, had_git_suffix = _parse_repo_segments(parsed.path)
        return _classify_provider(
            host,
            segments,
            scheme="ssh",
            port=port,
            ssh_user=ssh_user,
            had_git_suffix=had_git_suffix,
        )

    # SCP-like SSH syntax: git@host:owner/repo.git
    scp = _SCP_GIT_RE.fullmatch(raw)
    if not scp:
        raise Problem(
            422,
            "INVALID_GIT_URL",
            "Use an https://, ssh://, or git@host:path Git repository URL without embedded credentials.",
        )
    ssh_user, raw_host, raw_path = scp.groups()
    if raw_path.startswith("/"):
        raise Problem(
            422,
            "INVALID_GIT_URL",
            "SCP-style Git URLs must use a relative path after ':', or use ssh://.",
        )
    host = _validate_hostname(raw_host)
    segments, had_git_suffix = _parse_repo_segments(raw_path)
    return _classify_provider(
        host,
        segments,
        scheme="scp",
        ssh_user=ssh_user,
        had_git_suffix=had_git_suffix,
    )


def strip_git_url_credentials(raw: str) -> str:
    """Strip embedded credentials, query strings, and fragments from a local Git remote URL."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    if "://" in cleaned:
        try:
            parsed = urlsplit(cleaned)
            host = parsed.hostname or ""
            port = parsed.port
            password = parsed.password
        except ValueError:
            return ""
        scheme = parsed.scheme.lower()
        if scheme in {"http", "https"}:
            netloc = f"{host}:{port}" if host and port else host
            return urlunsplit((scheme, netloc, parsed.path, "", ""))
        if scheme == "ssh":
            userinfo = parsed.netloc.split("@", 1)[0] if "@" in parsed.netloc else ""
            safe_user = (
                userinfo
                if userinfo
                and password is None
                and ":" not in userinfo
                and _SSH_USER_RE.fullmatch(userinfo)
                and not _SECRET_LIKE_RE.search(userinfo)
                else ""
            )
            host_part = f"{host}:{port}" if host and port else host
            netloc = f"{safe_user}@{host_part}" if safe_user and host_part else host_part
            return urlunsplit(("ssh", netloc, parsed.path, "", ""))
        return ""

    # SCP-like remote: strip any :password before @ and any ?query/#fragment in path.
    if "@" in cleaned and ":" in cleaned:
        user_and_maybe_pass, rest = cleaned.split("@", 1)
        if ":" in rest:
            host, path = rest.split(":", 1)
            path = path.split("?", 1)[0].split("#", 1)[0]
            user = user_and_maybe_pass.split(":", 1)[0]
            if not _SSH_USER_RE.fullmatch(user) or _SECRET_LIKE_RE.search(user):
                user = "git"
            return f"{user}@{host}:{path}"
    return ""


def validate_git_branch(branch: str | None) -> str | None:
    """Validate a safe Git branch/ref name (no traversal, control chars, or leading '-')."""
    if branch is None or branch == "":
        return None
    if len(branch) > MAX_GIT_BRANCH_CHARS:
        raise Problem(
            422,
            "INVALID_GIT_BRANCH",
            f"Git branch name must be at most {MAX_GIT_BRANCH_CHARS} characters.",
        )
    if _has_control_or_whitespace(branch):
        raise Problem(
            422,
            "INVALID_GIT_BRANCH",
            "Git branch name cannot contain whitespace or control characters.",
        )
    if (
        branch.startswith("-")
        or branch.startswith("/")
        or branch.endswith("/")
        or branch.startswith(".")
        or branch.endswith(".")
        or ".." in branch
        or "//" in branch
        or "@{" in branch
        or not _BRANCH_CHAR_RE.fullmatch(branch)
    ):
        raise Problem(422, "INVALID_GIT_BRANCH", "Supply a valid Git branch name.")
    for segment in branch.split("/"):
        if not segment or segment.startswith(".") or segment.endswith(".lock"):
            raise Problem(422, "INVALID_GIT_BRANCH", "Supply a valid Git branch name.")
    return branch


def validate_git_commit(commit: str | None) -> str | None:
    """Validate an optional 7–64 hexadecimal Git commit SHA (SHA-1 or SHA-256)."""
    if commit is None or commit == "":
        return None
    if not _COMMIT_SHA_RE.fullmatch(commit):
        raise Problem(
            422,
            "INVALID_GIT_COMMIT",
            "Git commit SHA must be 7 to 64 hexadecimal characters.",
        )
    return commit.lower()


def validate_git_subdir(subdir: str | None) -> str | None:
    """Validate an optional safe relative POSIX subdirectory inside a Git repository."""
    if subdir is None or subdir == "":
        return None
    if len(subdir) > MAX_GIT_SUBDIR_CHARS:
        raise Problem(
            422,
            "INVALID_GIT_SUBDIR",
            f"Git subdirectory must be at most {MAX_GIT_SUBDIR_CHARS} characters.",
        )
    if (
        _has_control_or_whitespace(subdir)
        or "\\" in subdir
        or ":" in subdir
        or "?" in subdir
        or "#" in subdir
    ):
        raise Problem(
            422,
            "INVALID_GIT_SUBDIR",
            "Git subdirectory must be a safe relative POSIX path.",
        )
    if subdir.startswith("/"):
        raise Problem(
            422,
            "INVALID_GIT_SUBDIR",
            "Git subdirectory must be a relative path without a leading slash.",
        )
    cleaned = subdir[:-1] if subdir.endswith("/") else subdir
    if not cleaned:
        raise Problem(
            422,
            "INVALID_GIT_SUBDIR",
            "Git subdirectory must be a safe relative POSIX path.",
        )
    parts = cleaned.split("/")
    if any(part in {"", ".", "..", ".git"} for part in parts):
        raise Problem(
            422,
            "INVALID_GIT_SUBDIR",
            "Git subdirectory cannot contain empty, '.', '..', or '.git' segments.",
        )
    parsed = PurePosixPath(cleaned)
    if parsed.is_absolute():
        raise Problem(422, "INVALID_GIT_SUBDIR", "Git subdirectory must be a relative path.")
    return parsed.as_posix()


def _join_repo_path(path: str, subdir: str | None = None) -> str:
    cleaned = path.replace("\\", "/").lstrip("/")
    if subdir:
        safe_sub = validate_git_subdir(subdir)
        if safe_sub:
            return f"{safe_sub}/{cleaned}" if cleaned else safe_sub
    return cleaned


def _encode_path_segments(value: str) -> str:
    return "/".join(quote(part, safe="") for part in value.split("/"))


def _resolve_binding_info(
    binding: Mapping[str, Any] | ParsedGitUrl | None,
) -> tuple[GitProvider, str | None, str | None, str | None, str | None] | None:
    if binding is None:
        return None
    if isinstance(binding, ParsedGitUrl):
        return (binding.provider, binding.web_base_url, None, None, None)
    repo_url = binding.get("repo_url")
    provider = binding.get("provider")
    web_base_url = binding.get("web_base_url")
    if (not web_base_url or not provider) and isinstance(repo_url, str) and repo_url:
        try:
            parsed = parse_git_url(repo_url)
        except Problem:
            return None
        provider = parsed.provider
        web_base_url = parsed.web_base_url
    if provider not in {"github", "gitlab", "generic"}:
        return None
    return (
        provider,
        web_base_url if isinstance(web_base_url, str) and web_base_url else None,
        binding.get("commit") if isinstance(binding.get("commit"), str) else None,
        binding.get("branch") if isinstance(binding.get("branch"), str) else None,
        binding.get("subdir") if isinstance(binding.get("subdir"), str) else None,
    )


def git_ref_label(
    path: str,
    commit: str | None = None,
    branch: str | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    subdir: str | None = None,
) -> str:
    """Return a deterministic Git reference label such as `src/markov/tasks.py@a1b2c3d#L10-L18`."""
    full_path = _join_repo_path(path, subdir)
    clean_commit = validate_git_commit(commit) if commit else None
    clean_branch = validate_git_branch(branch) if branch else None
    ref = clean_commit[:7] if clean_commit else clean_branch
    label = f"{full_path}@{ref}" if ref else full_path
    if line_start is not None and line_start >= 1:
        if line_end is not None and line_end > line_start:
            label += f"#L{line_start}-L{line_end}"
        else:
            label += f"#L{line_start}"
    return label


def web_blob_url(
    binding: Mapping[str, Any] | ParsedGitUrl | None,
    path: str,
    *,
    commit: str | None = None,
    branch: str | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
) -> str | None:
    """Return an exact GitHub or GitLab blob/line URL, or None for generic/non-web remotes."""
    resolved = _resolve_binding_info(binding)
    if resolved is None:
        return None
    provider, web_base_url, default_commit, default_branch, subdir = resolved
    if provider not in {"github", "gitlab"} or not web_base_url:
        return None
    effective_commit = (
        validate_git_commit(commit)
        if commit
        else validate_git_commit(default_commit)
        if default_commit
        else None
    )
    effective_branch = (
        validate_git_branch(branch)
        if branch
        else validate_git_branch(default_branch)
        if default_branch
        else None
    )
    ref = effective_commit or effective_branch or "HEAD"
    full_path = _join_repo_path(path, subdir)
    if not full_path:
        return None
    encoded_ref = _encode_path_segments(ref)
    encoded_path = _encode_path_segments(full_path)
    if provider == "github":
        url = f"{web_base_url}/blob/{encoded_ref}/{encoded_path}"
        if line_start is not None and line_start >= 1:
            if line_end is not None and line_end > line_start:
                url += f"#L{line_start}-L{line_end}"
            else:
                url += f"#L{line_start}"
        return url
    # GitLab uses /-/blob/<ref>/<path>#L10-18
    url = f"{web_base_url}/-/blob/{encoded_ref}/{encoded_path}"
    if line_start is not None and line_start >= 1:
        if line_end is not None and line_end > line_start:
            url += f"#L{line_start}-{line_end}"
        else:
            url += f"#L{line_start}"
    return url


def web_commit_url(
    binding: Mapping[str, Any] | ParsedGitUrl | None,
    commit: str | None = None,
) -> str | None:
    """Return an exact GitHub or GitLab commit URL, or None for generic remotes."""
    resolved = _resolve_binding_info(binding)
    if resolved is None:
        return None
    provider, web_base_url, default_commit, _, _ = resolved
    if provider not in {"github", "gitlab"} or not web_base_url:
        return None
    raw_commit = commit if commit is not None else default_commit
    sha = validate_git_commit(raw_commit) if raw_commit else None
    if not sha:
        return None
    if provider == "github":
        return f"{web_base_url}/commit/{sha}"
    return f"{web_base_url}/-/commit/{sha}"


def web_branch_url(
    binding: Mapping[str, Any] | ParsedGitUrl | None,
    branch: str | None = None,
) -> str | None:
    """Return an exact GitHub or GitLab branch tree URL, or None for generic remotes."""
    resolved = _resolve_binding_info(binding)
    if resolved is None:
        return None
    provider, web_base_url, _, default_branch, _ = resolved
    if provider not in {"github", "gitlab"} or not web_base_url:
        return None
    raw_branch = branch if branch is not None else default_branch
    clean_branch = validate_git_branch(raw_branch) if raw_branch else None
    if not clean_branch:
        return None
    encoded = _encode_path_segments(clean_branch)
    if provider == "github":
        return f"{web_base_url}/tree/{encoded}"
    return f"{web_base_url}/-/tree/{encoded}"


def build_git_binding(
    *,
    repo_url: str,
    branch: str | None = None,
    commit: str | None = None,
    subdir: str | None = None,
    updated_by: str,
    updated_at: float | None = None,
) -> dict[str, Any]:
    """Validate and construct the canonical stored JSON payload for `workspaces.git_binding`."""
    parsed = parse_git_url(repo_url)
    clean_branch = validate_git_branch(branch)
    clean_commit = validate_git_commit(commit)
    clean_subdir = validate_git_subdir(subdir)
    return {
        "repo_url": parsed.repo_url,
        "provider": parsed.provider,
        "owner_repo": parsed.owner_repo,
        "branch": clean_branch,
        "commit": clean_commit,
        "subdir": clean_subdir,
        "updated_by": updated_by,
        "updated_at": time.time() if updated_at is None else updated_at,
    }


def format_git_binding_view(binding: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Attach derived non-secret web links and display name to a stored `git_binding` dict."""
    if not binding or not isinstance(binding, Mapping):
        return None
    repo_url = binding.get("repo_url")
    if not isinstance(repo_url, str) or not repo_url:
        return None
    try:
        parsed = parse_git_url(repo_url)
    except Problem:
        return None
    branch = binding.get("branch") if isinstance(binding.get("branch"), str) else None
    commit = binding.get("commit") if isinstance(binding.get("commit"), str) else None
    subdir = binding.get("subdir") if isinstance(binding.get("subdir"), str) else None
    view: dict[str, Any] = {
        "repo_url": parsed.repo_url,
        "provider": parsed.provider,
        "owner_repo": parsed.owner_repo,
        "branch": branch,
        "commit": commit,
        "subdir": subdir,
        "updated_by": binding.get("updated_by"),
        "updated_at": binding.get("updated_at"),
        "web_base_url": parsed.web_base_url,
        "display_name": parsed.display_name,
        "branch_url": web_branch_url(parsed, branch) if branch else None,
        "commit_url": web_commit_url(parsed, commit) if commit else None,
    }
    return view


def _run_git_raw(root: Path, *args: str) -> tuple[int | None, str]:
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.returncode, result.stdout
    except (OSError, subprocess.TimeoutExpired):
        return None, ""


def _run_git(root: Path, *args: str) -> tuple[bool, str]:
    code, out = _run_git_raw(root, *args)
    return code == 0, out


def inspect_local_git(
    root: Path,
    *,
    include_status: bool = True,
    selected_paths: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Safely inspect a local Git working tree without failing on non-Git directories.

    Reads `remote get-url origin` (stripping any embedded credentials), current branch,
    HEAD commit SHA (40-char SHA-1 or 64-char SHA-256), relative subdir prefix, and
    dirty status (`bool | None`, where `None` means status was skipped or failed/timed out).
    """
    empty: dict[str, Any] = {
        "is_git_repo": False,
        "repo_url": None,
        "provider": None,
        "owner_repo": None,
        "web_base_url": None,
        "display_name": None,
        "branch": None,
        "commit": None,
        "subdir": None,
        "dirty": None,
    }
    target = Path(root)
    if not target.exists() or not target.is_dir():
        return empty

    ok_tree, out_tree = _run_git(target, "rev-parse", "--is-inside-work-tree")
    if not ok_tree or out_tree.strip().lower() != "true":
        return empty

    parsed_remote: ParsedGitUrl | None = None
    ok_remote, out_remote = _run_git(target, "remote", "get-url", "origin")
    if ok_remote and out_remote.strip():
        sanitized = strip_git_url_credentials(out_remote.strip())
        if sanitized:
            try:
                parsed_remote = parse_git_url(sanitized)
            except Problem:
                parsed_remote = None

    branch: str | None = None
    ok_branch, out_branch = _run_git(target, "rev-parse", "--abbrev-ref", "HEAD")
    if ok_branch:
        raw_branch = out_branch.strip()
        if raw_branch and raw_branch != "HEAD":
            try:
                branch = validate_git_branch(raw_branch)
            except Problem:
                branch = None

    commit: str | None = None
    ok_commit, out_commit = _run_git(target, "rev-parse", "HEAD")
    if ok_commit and out_commit.strip():
        try:
            commit = validate_git_commit(out_commit.strip())
        except Problem:
            commit = None

    subdir: str | None = None
    ok_prefix, out_prefix = _run_git(target, "rev-parse", "--show-prefix")
    if ok_prefix and out_prefix.strip():
        try:
            subdir = validate_git_subdir(out_prefix.strip())
        except Problem:
            subdir = None

    dirty: bool | None = None
    if include_status:
        # --untracked-files=all overrides user/repo status.showUntrackedFiles=no
        status_code, out_status = _run_git_raw(
            target, "status", "--porcelain", "--untracked-files=all"
        )
        if status_code != 0:
            dirty = None
        elif out_status.strip():
            dirty = True
        elif selected_paths:
            # Explicitly selected files may still be untracked & .gitignore'd; verify index tracking.
            ls_code, _ = _run_git_raw(target, "ls-files", "--error-unmatch", "--", *selected_paths)
            if ls_code == 0:
                dirty = False
            elif ls_code == 1:
                dirty = True
            else:
                dirty = None
        else:
            dirty = False

    return {
        "is_git_repo": True,
        "repo_url": parsed_remote.repo_url if parsed_remote else None,
        "provider": parsed_remote.provider if parsed_remote else None,
        "owner_repo": parsed_remote.owner_repo if parsed_remote else None,
        "web_base_url": parsed_remote.web_base_url if parsed_remote else None,
        "display_name": parsed_remote.display_name if parsed_remote else None,
        "branch": branch,
        "commit": commit,
        "subdir": subdir,
        "dirty": dirty,
    }
