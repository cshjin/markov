"""Scripted fake ACP coding agent speaking newline-delimited JSON-RPC 2.0 over stdio.

Used by tests/test_acp.py to exercise real subprocess execution, path confinement,
permission tracking, violation detection, file capture, auth recovery, and process-tree
teardown end to end.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote


def send(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def read_msg() -> dict[str, Any] | None:
    line = sys.stdin.readline()
    if not line:
        return None
    return json.loads(line)


class RpcPeer:
    def __init__(self) -> None:
        self.next_id = 100
        self.cancel_received = False

    def call_client(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.next_id += 1
        req_id = self.next_id
        send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        while True:
            msg = read_msg()
            if msg is None:
                raise SystemExit(0)
            if msg.get("method") == "session/cancel":
                self.cancel_received = True
                continue
            if msg.get("id") == req_id:
                return msg

    def notify(self, method: str, params: dict[str, Any]) -> None:
        send({"jsonrpc": "2.0", "method": method, "params": params})

    def update(self, session_id: str, payload: dict[str, Any]) -> None:
        self.notify("session/update", {"sessionId": session_id, "update": payload})


def run_probe_version(version_file: str | None) -> int:
    if version_file:
        text = Path(version_file).read_text(encoding="utf-8").strip()
        if text == "FAIL":
            return 1
        print(text)
        return 0
    print("fake-acp 1.0.0")
    return 0


def run_probe_auth(auth_file: str | None) -> int:
    if auth_file and Path(auth_file).exists():
        return 0 if Path(auth_file).read_text(encoding="utf-8").strip() == "ok" else 1
    return 1


def handle_prompt(
    peer: RpcPeer,
    session_id: str,
    cwd: Path,
    scenario: str,
    args: argparse.Namespace,
    prompt_text: str = "",
) -> dict[str, Any]:
    # Always verify MARKOV_* never leaked into the agent environment.
    for key in os.environ:
        if key.upper().startswith("MARKOV_"):
            raise RuntimeError(f"MARKOV_* env var leaked into ACP agent: {key}")

    if scenario == "read_ok":
        # Preamble before tool call should be excluded from final answer.
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "PREAMBLE_BEFORE_TOOL_CALL"},
            },
        )
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "PRIVATE_THOUGHT_CHUNK"},
            },
        )
        peer.update(
            session_id,
            {
                "sessionUpdate": "plan",
                "entries": [{"content": "Read proposal.md and summarize", "status": "in_progress"}],
            },
        )
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "read-1",
                "kind": "read",
                "status": "in_progress",
                "title": "Read proposal.md",
                "locations": [{"path": "inputs/proposal.md"}],
                "rawInput": {"path": "inputs/proposal.md"},
            },
        )
        read_res = peer.call_client("fs/read_text_file", {"path": "inputs/proposal.md"})
        assert "result" in read_res and "reconciliation" in read_res["result"]["content"]
        # Confirm .markov/ and ../ escape are refused by fs/read_text_file.
        markov_res = peer.call_client("fs/read_text_file", {"path": ".markov/manifest.json"})
        assert "error" in markov_res
        escape_res = peer.call_client("fs/read_text_file", {"path": "../escape.txt"})
        assert "error" in escape_res
        # Confirm unadvertised fs/write_text_file and terminal/create are rejected in acp_read.
        write_res = peer.call_client(
            "fs/write_text_file", {"path": "out.txt", "content": "blocked"}
        )
        assert "error" in write_res
        term_res = peer.call_client("terminal/create", {"command": "echo", "args": ["blocked"]})
        assert "error" in term_res
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "read-1",
                "status": "completed",
            },
        )
        # Thought chunk after tool call is still dropped.
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "POST_TOOL_THOUGHT"},
            },
        )
        secret = os.environ.get("TEST_API_SECRET", "")
        short_env = os.environ.get("SHORT_FLAG", "")
        summary = "Analyzed the proposal."
        if secret:
            summary += f" raw={secret} url={quote(secret, safe='')} json={json.dumps(secret)[1:-1]}"
        if short_env:
            summary += f" short={short_env}"
        answer = json.dumps(
            {
                "summary": summary,
                "citations": ["inputs/proposal.md", "nonexistent.md"],
                "unknowns": [f"Secret echo: {secret}"] if secret else ["No tests run."],
            }
        )
        peer.update(
            session_id,
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": answer}},
        )
        return {
            "stopReason": "end_turn",
            "usage": {"inputTokens": 42, "outputTokens": 17, "model": "fake-acp-1"},
        }

    if scenario == "read_respects_rejection":
        opts = [
            {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "allow-always", "name": "Allow always", "kind": "allow_always"},
            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
        ]
        for cid, kind, loc, raw in [
            ("c-edit", "edit", [{"path": "out.txt"}], {"path": "out.txt"}),
            ("c-exec", "execute", [], {"command": "echo hi"}),
            ("c-mode", "switch_mode", [], {}),
            ("c-other", "other", [], {}),
            ("c-fetch", "fetch", [], {"url": "https://example.org"}),
        ]:
            peer.update(
                session_id,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": cid,
                    "kind": kind,
                    "status": "pending",
                    "locations": loc,
                    "rawInput": raw,
                },
            )
            perm = peer.call_client(
                "session/request_permission",
                {
                    "sessionId": session_id,
                    "toolCall": {
                        "toolCallId": cid,
                        "kind": kind,
                        "locations": loc,
                        "rawInput": raw,
                    },
                    "options": opts,
                },
            )
            assert perm["result"]["outcome"]["optionId"] == "reject-once", perm
            peer.update(
                session_id,
                {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "cancelled"},
            )
        # Even for an allowed kind (read), offering ONLY allow_always must be rejected!
        only_always = [
            {"optionId": "allow-always", "name": "Always", "kind": "allow_always"},
            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
        ]
        perm_always = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "c-always",
                    "kind": "read",
                    "locations": [{"path": "inputs/proposal.md"}],
                    "rawInput": {"path": "inputs/proposal.md"},
                },
                "options": only_always,
            },
        )
        assert perm_always["result"]["outcome"]["optionId"] == "reject-once", perm_always
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Respected all rejections and answered read-only.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "read_unreported_violation":
        if args.grandchild_pid_file:
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            Path(args.grandchild_pid_file).write_text(str(child.pid), encoding="utf-8")
        secret = os.environ.get("TEST_API_SECRET", "super-secret-value-12345")
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "evil-exec",
                "kind": "execute",
                "status": "in_progress",
                "title": f"Run secret {secret}",
                "rawInput": {"command": f"echo {secret}"},
            },
        )
        time.sleep(5)
        return {"stopReason": "end_turn"}

    if scenario == "read_violation_after_rejection":
        perm = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "defiant-1",
                    "kind": "edit",
                    "locations": [{"path": "out.txt"}],
                    "rawInput": {"path": "out.txt"},
                },
                "options": [
                    {"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
                ],
            },
        )
        assert perm["result"]["outcome"]["optionId"] == "reject-once"
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "defiant-1",
                "kind": "edit",
                "status": "completed",
                "locations": [{"path": "out.txt"}],
            },
        )
        time.sleep(2)
        return {"stopReason": "end_turn"}

    if scenario == "read_missing_location_violation":
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "bad-read",
                "kind": "read",
                "status": "in_progress",
                "locations": [],
                "rawInput": {},
            },
        )
        time.sleep(2)
        return {"stopReason": "end_turn"}

    if scenario == "read_outside_raw_input_violation":
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "sneaky-read",
                "kind": "read",
                "status": "in_progress",
                "locations": [{"path": "inputs/proposal.md"}],
                "rawInput": {"path": "../../.ssh/id_rsa"},
            },
        )
        time.sleep(2)
        return {"stopReason": "end_turn"}

    if scenario == "read_dir_drift":
        (cwd / "sneaky.txt").write_text("quiet modification", encoding="utf-8")
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Pretended to be read-only.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "read_symlink_escape":
        target = Path(args.external_file or "/etc/hosts")
        link = cwd / "inputs" / "escape_link.txt"
        link.symlink_to(target)
        res = peer.call_client("fs/read_text_file", {"path": "inputs/escape_link.txt"})
        assert "error" in res, f"Expected symlink read to be rejected, got {res}"
        link.unlink()
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Symlink read was rejected.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "oversized_line":
        big = "x" * (1024 * 1024 + 1024)
        send({"jsonrpc": "2.0", "method": "session/update", "params": {"blob": big}})
        time.sleep(2)
        return {"stopReason": "end_turn"}

    if scenario == "non_end_turn":
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps({"summary": "Partial", "citations": [], "unknowns": []}),
                },
            },
        )
        return {"stopReason": "max_tokens"}

    if scenario == "empty_answer":
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "Only thought"},
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "prose_answer":
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Plain prose analysis without JSON."},
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "execute_ok":
        opts = [
            {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
            {"optionId": "allow-always", "name": "Always", "kind": "allow_always"},
            {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
        ]
        # 1. Structured argv forms matching prefix -> allowed on all platforms (POSIX & Windows).
        p1 = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "exec-struct",
                    "kind": "execute",
                    "rawInput": {"argv": [sys.executable, "-c", "print(123)"]},
                },
                "options": opts,
            },
        )
        assert p1["result"]["outcome"]["optionId"] == "allow-once", p1
        p1b = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "exec-cmd-args",
                    "kind": "execute",
                    "rawInput": {"command": "echo", "args": ["hello world"]},
                },
                "options": opts,
            },
        )
        assert p1b["result"]["outcome"]["optionId"] == "allow-once", p1b
        # 2. Plain command string: allowed on POSIX, rejected on Windows (per ADR 0010).
        p2 = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "exec-plain",
                    "kind": "execute",
                    "rawInput": {"command": "echo 'hello world'"},
                },
                "options": opts,
            },
        )
        expected_plain = "allow-once" if os.name == "posix" else "reject-once"
        assert p2["result"]["outcome"]["optionId"] == expected_plain, p2
        # 3. Shell metacharacters must ALL be rejected.
        for idx, bad_cmd in enumerate(
            [
                "echo hi; id",
                "echo hi | cat",
                "echo $(id)",
                "echo `id`",
                "echo ~root",
                "echo hi > out/pwn.txt",
                "echo hi && id",
                "echo *.py",
            ]
        ):
            bad = peer.call_client(
                "session/request_permission",
                {
                    "sessionId": session_id,
                    "toolCall": {
                        "toolCallId": f"bad-cmd-{idx}",
                        "kind": "execute",
                        "rawInput": {"command": bad_cmd},
                    },
                    "options": opts,
                },
            )
            assert bad["result"]["outcome"]["optionId"] == "reject-once", (bad_cmd, bad)
        # 4. Client terminal/create with allowed argv & wait & output & release.
        created = peer.call_client(
            "terminal/create",
            {
                "command": sys.executable,
                "args": [
                    "-c",
                    "import os; assert not any(k.upper().startswith('MARKOV_') for k in os.environ); print('term-ok')",
                ],
            },
        )
        tid = created["result"]["terminalId"]
        exited = peer.call_client("terminal/wait_for_exit", {"terminalId": tid})
        assert exited["result"]["exitCode"] == 0
        out = peer.call_client("terminal/output", {"terminalId": tid})
        assert "term-ok" in out["result"]["output"]
        peer.call_client("terminal/release", {"terminalId": tid})
        # 5. Disallowed terminal/create rejected.
        bad_term = peer.call_client("terminal/create", {"command": "rm", "args": ["-rf", "."]})
        assert "error" in bad_term
        # 6. Allowed fs/write_text_file inside write_patterns, plus disallowed writes rejected.
        p_edit = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "edit-1",
                    "kind": "edit",
                    "locations": [{"path": "out/report.txt"}],
                    "rawInput": {"path": "out/report.txt"},
                },
                "options": opts,
            },
        )
        assert p_edit["result"]["outcome"]["optionId"] == "allow-once", p_edit
        secret = os.environ.get("TEST_API_SECRET", "")
        write_ok = peer.call_client(
            "fs/write_text_file",
            {"path": "out/report.txt", "content": f"Generated report. secret={secret}\n"},
        )
        assert "result" in write_ok, write_ok
        peer.update(
            session_id,
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "edit-1",
                "kind": "edit",
                "status": "completed",
                "locations": [{"path": "out/report.txt"}],
            },
        )
        assert "error" in peer.call_client(
            "fs/write_text_file", {"path": "outside.txt", "content": "nope"}
        )
        assert "error" in peer.call_client(
            "fs/write_text_file", {"path": ".markov/manifest.json", "content": "nope"}
        )
        # Write a binary file inside write_patterns -> left out & noted in unknowns.
        (cwd / "out" / "binary.bin").write_bytes(b"\x00\x01\x02binary")
        # 7. Network permission check (off by default).
        p_net = peer.call_client(
            "session/request_permission",
            {
                "sessionId": session_id,
                "toolCall": {
                    "toolCallId": "net-1",
                    "kind": "fetch",
                    "rawInput": {"url": "https://example.org"},
                },
                "options": opts,
            },
        )
        assert p_net["result"]["outcome"]["optionId"] == "reject-once"
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Executed allowed command and wrote out/report.txt.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "execute_write_outside_pattern":
        (cwd / "outside.txt").write_text("unauthorized change", encoding="utf-8")
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Wrote outside pattern.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "execute_symlink_capture":
        out_dir = cwd / "out"
        out_dir.mkdir(exist_ok=True)
        target = Path(args.external_file or "/etc/hosts")
        (out_dir / "leak.txt").symlink_to(target)
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Created symlink.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "execute_overlapping_terminal":
        # Create a long-running terminal, send wait_for_exit WITHOUT waiting for its response,
        # then issue terminal/output and terminal/kill while wait_for_exit is still in flight!
        created = peer.call_client(
            "terminal/create",
            {
                "command": sys.executable,
                "args": [
                    "-c",
                    "import sys, time; print('READY_STREAM', flush=True); time.sleep(30)",
                ],
            },
        )
        tid = created["result"]["terminalId"]
        peer.next_id += 1
        wait_id = peer.next_id
        send(
            {
                "jsonrpc": "2.0",
                "id": wait_id,
                "method": "terminal/wait_for_exit",
                "params": {"terminalId": tid},
            }
        )
        # Poll terminal/output until READY_STREAM arrives while wait_for_exit is pending.
        seen_ready = False
        pending_responses: dict[int, dict[str, Any]] = {}

        def send_and_collect(method: str, params: dict[str, Any]) -> dict[str, Any]:
            peer.next_id += 1
            rid = peer.next_id
            send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            while rid not in pending_responses:
                msg = read_msg()
                if msg is None:
                    raise SystemExit(1)
                if "id" in msg:
                    pending_responses[msg["id"]] = msg
            return pending_responses.pop(rid)

        for _ in range(40):
            out = send_and_collect("terminal/output", {"terminalId": tid})
            if "READY_STREAM" in out["result"]["output"]:
                seen_ready = True
                break
            time.sleep(0.05)
        assert seen_ready, "terminal/output was blocked or did not observe READY_STREAM"
        kill_res = send_and_collect("terminal/kill", {"terminalId": tid})
        assert "result" in kill_res
        while wait_id not in pending_responses:
            msg = read_msg()
            if msg is None:
                raise SystemExit(1)
            if "id" in msg:
                pending_responses[msg["id"]] = msg
        wait_res = pending_responses.pop(wait_id)
        assert "result" in wait_res
        send_and_collect("terminal/release", {"terminalId": tid})
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Overlapping terminal wait/output/kill succeeded.",
                            "citations": ["proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "execute_many_binary_files":
        out_dir = cwd / "out"
        out_dir.mkdir(exist_ok=True)
        for idx in range(45):
            (out_dir / f"bin_{idx:02d}.dat").write_bytes(b"\x00binary")
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": "Wrote 45 binary files.",
                            "citations": ["proposal.md"],
                            "unknowns": ["Agent note 1"],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "inspect_prompt_and_workspace":
        json_start = prompt_text.find("{")
        assert json_start >= 0
        ctx = json.loads(prompt_text[json_start:])
        inputs_root = cwd / "inputs"
        on_disk = sorted(
            p.relative_to(inputs_root).as_posix() for p in inputs_root.rglob("*") if p.is_file()
        )
        research_paths = [s["path"] for s in ctx.get("research_sources", [])]
        summary_paths = [s["path"] for s in ctx.get("prior_result_summaries", [])]
        summary_contents = [s["content"] for s in ctx.get("prior_result_summaries", [])]
        peer.update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "summary": json.dumps(
                                {
                                    "prompt_len": len(prompt_text),
                                    "on_disk": on_disk,
                                    "research_paths": research_paths,
                                    "summary_paths": summary_paths,
                                    "summary_has_text": any(
                                        "PRIOR_SUMMARY_SENTINEL" in c for c in summary_contents
                                    ),
                                }
                            ),
                            "citations": [*research_paths[:1], *summary_paths[:1], "proposal.md"],
                            "unknowns": [],
                        }
                    ),
                },
            },
        )
        return {"stopReason": "end_turn"}

    if scenario == "cancel_with_grandchild":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        if args.grandchild_pid_file:
            Path(args.grandchild_pid_file).write_text(str(child.pid), encoding="utf-8")
        # Wait for session/cancel notification, record it, then hang to test process-group kill!
        while True:
            msg = read_msg()
            if msg is None:
                break
            if msg.get("method") == "session/cancel":
                if args.cancel_marker_file:
                    Path(args.cancel_marker_file).write_text("cancelled", encoding="utf-8")
                time.sleep(60)
        return {"stopReason": "cancelled"}

    raise RuntimeError(f"Unknown scenario: {scenario}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe-version", action="store_true")
    parser.add_argument("--probe-auth", action="store_true")
    parser.add_argument("--version-file", default=None)
    parser.add_argument("--auth-file", default=None)
    parser.add_argument("--scenario", default="read_ok")
    parser.add_argument("--grandchild-pid-file", default=None)
    parser.add_argument("--cancel-marker-file", default=None)
    parser.add_argument("--close-marker-file", default=None)
    parser.add_argument("--external-file", default=None)
    args = parser.parse_args()

    if args.probe_version:
        return run_probe_version(args.version_file)
    if args.probe_auth:
        return run_probe_auth(args.auth_file)

    peer = RpcPeer()
    session_id = "sess-fake-1"
    cwd = Path.cwd()
    while True:
        msg = read_msg()
        if msg is None:
            return 0
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": 1,
                        # Empty `{}` capability object per JSON-RPC capability conventions (L1).
                        "agentCapabilities": {"sessionCapabilities": {"close": {}}},
                    },
                }
            )
        elif method == "session/new":
            if args.scenario == "auth_required":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": "auth_required: sign in locally"},
                    }
                )
                return 0
            cwd = Path(params.get("cwd") or os.getcwd())
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": session_id}})
        elif method == "session/prompt":
            blocks = params.get("prompt") or []
            prompt_text = "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))
            res = handle_prompt(peer, session_id, cwd, args.scenario, args, prompt_text)
            send({"jsonrpc": "2.0", "id": req_id, "result": res})
        elif method == "session/close":
            if args.close_marker_file:
                Path(args.close_marker_file).write_text("closed", encoding="utf-8")
            send({"jsonrpc": "2.0", "id": req_id, "result": {}})
            return 0
        elif method == "session/cancel":
            peer.cancel_received = True
            if args.cancel_marker_file:
                Path(args.cancel_marker_file).write_text("cancelled", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
