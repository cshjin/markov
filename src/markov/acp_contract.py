"""Shared ACP validation, hashing, policy matching, and redaction rules.

Used by both the server and the outbound ACP runner so profile hashes, unsafe
input checks, write-pattern matching, and redaction stay identical on both sides.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

from markov.security import canonical_hash

ACP_OPERATIONS = ("acp_read", "acp_execute")
ACP_PROFILE_STATUSES = ("ready", "auth_required", "changed")
ACP_MAX_FILES = 50
ACP_MAX_FILE_BYTES = 256 * 1024
ACP_MAX_TOTAL_FILE_BYTES = 4 * 1024 * 1024
ACP_MAX_FILE_PATH_CHARS = 450
ACP_MAX_EVIDENCE_BYTES = 256 * 1024
ACP_MAX_EVIDENCE_DEPTH = 12
ACP_MAX_JSONRPC_LINE_BYTES = 1024 * 1024

# Best-effort refusal of known permission-bypass flags in enrolled argv.
_FORBIDDEN_SWITCH_SUBSTRINGS = (
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "bypasspermissions",
    "danger-full-access",
    "=yolo",
)
_FORBIDDEN_SWITCH_EXACT = {
    "--yolo",
    "--dangerously-skip-permissions",
    "--allow-dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "bypasspermissions",
    "danger-full-access",
}
_MODE_FLAGS = {"--approval-mode", "--permission-mode", "--sandbox", "--sandbox-mode"}

# Paths that coding agents treat as executable configuration, hooks, or MCP definitions.
# Compared case-insensitively wherever they appear in an input path.
UNSAFE_ACP_INPUT_DIRS = frozenset(
    {
        ".claude",
        ".gemini",
        ".codex",
        ".opencode",
        ".copilot",
        ".vscode",
        ".cursor",
    }
)
UNSAFE_ACP_INPUT_FILES = frozenset(
    {
        "opencode.json",
        "opencode.jsonc",
        ".mcp.json",
    }
)
UNSAFE_ACP_INPUT_DIR_PAIRS = frozenset({(".github", "hooks")})

# POSIX plain command string allowlist for agent-run execute permission requests.
# Refuses $, ~, globs (*, ?, [, ]), parens, braces, ;, &, |, backticks, redirections,
# backslashes, CR, LF, NUL, and other shell metacharacters.
_SAFE_POSIX_CMD = re.compile(r"^[A-Za-z0-9 '\"\-_./=:,@+%]+$")


def is_markov_env_name(name: str) -> bool:
    return name.upper().startswith("MARKOV_")


def is_result_summary_input(ref: dict[str, Any]) -> bool:
    """True for an earlier task's generated summary artifact (prompt-only for ACP).

    Checkpoint files (source_task_id is None) and acp_execute changed files
    (results/<task_id>/files/<path>) are materialized under inputs/. Earlier result
    summaries stay prompt-only and do not consume input_limit_bytes.
    """
    if not ref.get("source_task_id"):
        return False
    path = str(ref.get("path") or "")
    return not (path.startswith("results/") and "/files/" in path)


def has_forbidden_acp_switch(argv: list[str]) -> str | None:
    """Return the first disallowed permission-bypass switch in argv, or None."""
    previous = ""
    for arg in argv:
        lower = arg.strip().lower()
        if lower in _FORBIDDEN_SWITCH_EXACT:
            return arg
        for needle in _FORBIDDEN_SWITCH_SUBSTRINGS:
            if needle in lower:
                return arg
        if previous in _MODE_FLAGS and lower in {"yolo", "bypasspermissions", "danger-full-access"}:
            return f"{previous} {arg}"
        previous = lower
    return None


def is_unsafe_acp_input(path: str) -> bool:
    """True when an input path hits a known agent/MCP/editor config location (any case)."""
    normalized = path.replace("\\", "/")
    parts = [part.casefold() for part in PurePosixPath(normalized).parts if part not in {"", "."}]
    if not parts:
        return False
    for part in parts:
        if part in UNSAFE_ACP_INPUT_DIRS:
            return True
    if parts[-1] in UNSAFE_ACP_INPUT_FILES:
        return True
    for index in range(len(parts) - 1):
        if (parts[index], parts[index + 1]) in UNSAFE_ACP_INPUT_DIR_PAIRS:
            return True
    return False


def find_unsafe_acp_inputs(paths: Iterable[str]) -> list[str]:
    return [path for path in paths if is_unsafe_acp_input(path)]


def validate_write_pattern(pattern: str) -> str:
    """Validate a relative POSIX write glob pattern confined to the session root."""
    if not pattern or len(pattern) > 200:
        raise ValueError("Write patterns must be 1–200 characters.")
    if "\\" in pattern or any(char in pattern for char in ("\x00", ":", "\n", "\r")):
        raise ValueError(f"Write pattern must use clean relative POSIX paths: {pattern[:80]}")
    if pattern.startswith("/") or pattern.endswith("/"):
        raise ValueError(
            f"Write pattern must be relative without leading/trailing '/': {pattern[:80]}"
        )
    segments = pattern.split("/")
    if any(seg in {"", ".", "..", ".markov"} for seg in segments):
        raise ValueError(
            f"Write pattern cannot contain '.', '..', empty segments, or '.markov': {pattern[:80]}"
        )
    return pattern


def _glob_segment_to_regex(segment: str) -> str:
    out: list[str] = []
    index = 0
    length = len(segment)
    while index < length:
        char = segment[index]
        if char == "*":
            out.append("[^/]*")
            index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            end = segment.find("]", index + 1)
            if end == -1:
                out.append(re.escape(char))
                index += 1
            else:
                body = segment[index + 1 : end].replace("/", "")
                if not body:
                    out.append(re.escape(segment[index : end + 1]))
                else:
                    if body[0] == "!":
                        body = "^" + body[1:]
                    out.append(f"(?!/)([{body}])")
                index = end + 1
        else:
            out.append(re.escape(char))
            index += 1
    return "".join(out)


def compile_write_pattern(pattern: str) -> re.Pattern[str]:
    validated = validate_write_pattern(pattern)
    raw_segments = validated.split("/")
    segments: list[str] = []
    for seg in raw_segments:
        if seg == "**" and segments and segments[-1] == "**":
            continue
        segments.append(seg)
    parts = ["^"]
    for index, seg in enumerate(segments):
        is_last = index == len(segments) - 1
        if seg == "**":
            parts.append(".*" if is_last else "(?:.+/)?")
        else:
            parts.append(_glob_segment_to_regex(seg))
            if not is_last:
                parts.append("/")
    parts.append("$")
    return re.compile("".join(parts))


def matches_write_pattern(rel_path: str, patterns: Iterable[str]) -> bool:
    """Match a normalized relative POSIX path against allowed write_patterns."""
    normalized = rel_path.replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or any(char in normalized for char in ("\x00", ":", "\n", "\r"))
    ):
        return False
    segments = normalized.split("/")
    if any(seg in {"", ".", "..", ".markov"} for seg in segments):
        return False
    for pattern in patterns:
        try:
            compiled = compile_write_pattern(pattern)
        except ValueError:
            continue
        if compiled.match(normalized):
            return True
    return False


def matches_command_prefix(argv: list[str], prefixes: Iterable[list[str]]) -> bool:
    if not argv:
        return False
    return any(
        bool(prefix) and len(argv) >= len(prefix) and argv[: len(prefix)] == prefix
        for prefix in prefixes
    )


def _valid_argv(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not value:
        return None
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item or any(c in item for c in ("\x00", "\r", "\n")):
            return None
        result.append(item)
    return result


def parse_execute_raw_input(raw_input: Any, *, is_posix: bool | None = None) -> list[str] | None:
    """Extract a safe argv from an ACP execute permission request's rawInput.

    Accepts structured argv on all platforms. On POSIX only, also accepts a plain
    single command string containing no shell metacharacters, split with POSIX
    quoting rules. Returns None if the input is unsafe or cannot be parsed.
    """
    if is_posix is None:
        is_posix = os.name == "posix"
    if isinstance(raw_input, list):
        return _valid_argv(raw_input)
    command_str: str | None = None
    if isinstance(raw_input, str):
        command_str = raw_input
    elif isinstance(raw_input, dict):
        if "argv" in raw_input:
            return _valid_argv(raw_input["argv"])
        cmd = raw_input.get("command") if "command" in raw_input else raw_input.get("cmd")
        args = raw_input.get("args")
        if isinstance(cmd, list):
            return _valid_argv(cmd)
        if isinstance(cmd, str) and isinstance(args, list):
            return _valid_argv([cmd, *args])
        if isinstance(cmd, str) and args is None:
            command_str = cmd
    if command_str is None or not is_posix:
        return None
    stripped = command_str.strip()
    if not stripped or not _SAFE_POSIX_CMD.fullmatch(stripped):
        return None
    try:
        tokens = shlex.split(stripped, posix=True)
    except ValueError:
        return None
    return _valid_argv(tokens)


def acp_profile_canonical(profile: dict[str, Any]) -> dict[str, Any]:
    """Canonical ACP profile definition hashed by both server enrollment and runner probes."""
    operation = profile["operation"]
    canonical: dict[str, Any] = {
        "name": profile["name"],
        "operation": operation,
        "argv": list(profile["argv"]),
        "version_probe": list(profile["version_probe"]),
        "version_output": str(profile["version_output"]).strip(),
        "auth_probe": list(profile["auth_probe"]) if profile.get("auth_probe") else None,
        "timeout_seconds": int(profile["timeout_seconds"]),
        "env_allowlist": list(profile.get("env_allowlist") or []),
        "config_env": dict(profile.get("config_env") or {}),
        "default_read": bool(profile.get("default_read", False)),
        "description": str(profile.get("description") or ""),
    }
    if operation == "acp_execute":
        policy = profile.get("policy") or {}
        canonical["policy"] = {
            "command_prefixes": [list(p) for p in (policy.get("command_prefixes") or [])],
            "write_patterns": list(policy.get("write_patterns") or []),
            "network": bool(policy.get("network", False)),
        }
    else:
        canonical["policy"] = None
    return canonical


def acp_profile_hash(profile: dict[str, Any]) -> str:
    return canonical_hash(acp_profile_canonical(profile))


def acp_secret_forms(values: Iterable[str]) -> list[str]:
    """Raw, URL-encoded, and JSON-escaped forms of allowlisted env values >= 8 chars."""
    forms: set[str] = set()
    for value in values:
        if isinstance(value, str) and len(value) >= 8:
            forms.add(value)
            forms.add(quote(value, safe=""))
            forms.add(json.dumps(value, ensure_ascii=False)[1:-1])
            forms.add(json.dumps(value, ensure_ascii=True)[1:-1])
    return sorted((form for form in forms if form), key=len, reverse=True)


def redact_acp_text(text: str, secret_forms: Iterable[str] = ()) -> str:
    from markov.snapshots import redact_secrets

    for form in secret_forms:
        if form and form in text:
            text = text.replace(form, "[REDACTED]")
    return redact_secrets(text)


def validate_json_depth(
    value: Any, max_depth: int = ACP_MAX_EVIDENCE_DEPTH, _depth: int = 0
) -> None:
    if _depth > max_depth:
        raise ValueError(f"Nested evidence exceeds the maximum depth of {max_depth}.")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or "\x00" in key:
                raise ValueError("Evidence keys must be text without NUL characters.")
            validate_json_depth(item, max_depth, _depth + 1)
    elif isinstance(value, list):
        for item in value:
            validate_json_depth(item, max_depth, _depth + 1)
    elif isinstance(value, str) and "\x00" in value:
        raise ValueError("Evidence strings cannot contain NUL characters.")


def redact_recursive(
    value: Any,
    secret_forms: Iterable[str] = (),
    *,
    max_depth: int = ACP_MAX_EVIDENCE_DEPTH,
    max_string: int = 100000,
    _depth: int = 0,
) -> Any:
    """Recursively redact every string in an evidence structure."""
    if _depth > max_depth:
        return "[TRUNCATED]"
    forms = list(secret_forms)
    if isinstance(value, str):
        return redact_acp_text(value, forms)[:max_string]
    if isinstance(value, list):
        return [
            redact_recursive(
                item, forms, max_depth=max_depth, max_string=max_string, _depth=_depth + 1
            )
            for item in value
        ]
    if isinstance(value, dict):
        return {
            str(k): redact_recursive(
                v, forms, max_depth=max_depth, max_string=max_string, _depth=_depth + 1
            )
            for k, v in value.items()
        }
    return value
