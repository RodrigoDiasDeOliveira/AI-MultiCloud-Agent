"""Local, one-time approval records for mutation-sensitive cloud tools."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterator


class ApprovalError(ValueError):
    """Raised when a mutation does not have a valid operator approval."""


def default_database_path() -> Path:
    return Path(os.getenv("AI_MULTICLOUD_APPROVAL_DB", ".data/mutation_approvals.sqlite3"))


def is_read_only_tool(tool_name: str) -> bool:
    """Conservative allowlist: only clearly read-only action verbs bypass approval."""
    parts = tool_name.lower().replace("-", "_").split("_")
    if parts and parts[0] in {"aws", "azure", "gcp", "oci", "oracle"}:
        parts = parts[1:]
    if not parts:
        return False
    action = parts[0]
    if action == "get" and len(parts) > 1 and parts[1] in {"or", "and"}:
        return False
    return action in {
        "list", "get", "describe", "show", "read", "search",
        "discover", "inspect", "query", "fetch", "health", "version",
    }


def tool_requires_approval(tool_name: str) -> bool:
    return not is_read_only_tool(tool_name)


def _canonical_arguments(tool_name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    payload = {"tool": tool_name, "arguments": arguments}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest()


@contextmanager
def _connect(database_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    path = Path(database_path) if database_path is not None else default_database_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=10000")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS mutation_approvals (
            approval_id TEXT PRIMARY KEY,
            tool_name TEXT NOT NULL,
            arguments_json TEXT NOT NULL,
            arguments_sha256 TEXT NOT NULL,
            reason TEXT NOT NULL,
            status TEXT NOT NULL,
            requested_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            approved_by TEXT,
            approved_at REAL,
            consumed_at REAL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS mutation_approval_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            approval_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            event_at REAL NOT NULL,
            details_json TEXT NOT NULL
        )
        """
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    try:
        yield connection
    finally:
        connection.close()


def create_pending_approval(
    tool_name: str,
    arguments: dict[str, Any],
    reason: str,
    ttl_minutes: int = 15,
    database_path: str | Path | None = None,
) -> dict[str, Any]:
    if not tool_requires_approval(tool_name):
        raise ApprovalError(f"Tool {tool_name!r} is classified as read-only; approval request is unnecessary.")
    if not isinstance(arguments, dict):
        raise ApprovalError("Tool arguments must be a JSON object.")
    if not reason.strip():
        raise ApprovalError("A non-empty reason is required.")
    if ttl_minutes < 1 or ttl_minutes > 60:
        raise ApprovalError("Approval lifetime must be between 1 and 60 minutes.")

    arguments_json, digest = _canonical_arguments(tool_name, arguments)
    now = time.time()
    approval_id = uuid.uuid4().hex
    record = {
        "approval_id": approval_id,
        "tool_name": tool_name,
        "arguments_json": arguments_json,
        "arguments_sha256": digest,
        "reason": reason.strip(),
        "status": "pending",
        "requested_at": now,
        "expires_at": now + ttl_minutes * 60,
        "approved_by": None,
        "approved_at": None,
        "consumed_at": None,
    }
    with _connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO mutation_approvals (
                approval_id, tool_name, arguments_json, arguments_sha256, reason,
                status, requested_at, expires_at
            ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (
                approval_id, tool_name, arguments_json, digest, reason.strip(),
                now, now + ttl_minutes * 60,
            ),
        )
        connection.execute(
            """
            INSERT INTO mutation_approval_events
                (approval_id, event_type, actor, event_at, details_json)
            VALUES (?, 'requested', 'operator-cli', ?, ?)
            """,
            (approval_id, now, json.dumps({"tool_name": tool_name, "reason": reason.strip()})),
        )
    return record


def get_approval(approval_id: str, database_path: str | Path | None = None) -> dict[str, Any] | None:
    with _connect(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM mutation_approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
    return dict(row) if row else None


def approve_mutation(
    approval_id: str,
    operator: str,
    database_path: str | Path | None = None,
) -> dict[str, Any]:
    if not operator.strip():
        raise ApprovalError("Operator identity must not be empty.")
    now = time.time()
    with _connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM mutation_approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if row is None:
            connection.rollback()
            raise ApprovalError("Approval request not found.")
        if row["status"] != "pending":
            connection.rollback()
            raise ApprovalError(f"Approval request is {row['status']!r}, not pending.")
        if row["expires_at"] <= now:
            connection.execute(
                "UPDATE mutation_approvals SET status = 'expired' WHERE approval_id = ?",
                (approval_id,),
            )
            connection.execute(
                """
                INSERT INTO mutation_approval_events
                    (approval_id, event_type, actor, event_at, details_json)
                VALUES (?, 'expired', 'system', ?, '{}')
                """,
                (approval_id, now),
            )
            connection.commit()
            raise ApprovalError("Approval request has expired.")
        connection.execute(
            """
            UPDATE mutation_approvals
            SET status = 'approved', approved_by = ?, approved_at = ?
            WHERE approval_id = ? AND status = 'pending'
            """,
            (operator.strip(), now, approval_id),
        )
        connection.execute(
            """
            INSERT INTO mutation_approval_events
                (approval_id, event_type, actor, event_at, details_json)
            VALUES (?, 'approved', ?, ?, '{}')
            """,
            (approval_id, operator.strip(), now),
        )
        connection.commit()
    approved = get_approval(approval_id, database_path)
    assert approved is not None
    return approved


def consume_approval(
    approval_id: str,
    tool_name: str,
    arguments: dict[str, Any],
    database_path: str | Path | None = None,
) -> dict[str, Any]:
    _, digest = _canonical_arguments(tool_name, arguments)
    now = time.time()
    with _connect(database_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM mutation_approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if row is None:
            connection.rollback()
            raise ApprovalError("Approval ID is unknown.")
        if row["status"] != "approved":
            connection.rollback()
            raise ApprovalError(f"Mutation blocked: approval status is {row['status']!r}.")
        if row["expires_at"] <= now:
            connection.execute(
                "UPDATE mutation_approvals SET status = 'expired' WHERE approval_id = ?",
                (approval_id,),
            )
            connection.execute(
                """
                INSERT INTO mutation_approval_events
                    (approval_id, event_type, actor, event_at, details_json)
                VALUES (?, 'expired', 'system', ?, '{}')
                """,
                (approval_id, now),
            )
            connection.commit()
            raise ApprovalError("Mutation blocked: approval has expired.")
        if row["tool_name"] != tool_name or row["arguments_sha256"] != digest:
            connection.rollback()
            raise ApprovalError("Mutation blocked: approved tool or arguments do not match this call.")
        connection.execute(
            """
            UPDATE mutation_approvals
            SET status = 'consumed', consumed_at = ?
            WHERE approval_id = ? AND status = 'approved'
            """,
            (now, approval_id),
        )
        connection.execute(
            """
            INSERT INTO mutation_approval_events
                (approval_id, event_type, actor, event_at, details_json)
            VALUES (?, 'consumed', ?, ?, ?)
            """,
            (
                approval_id,
                row["approved_by"] or "operator",
                now,
                json.dumps({"tool_name": tool_name, "arguments_sha256": digest}),
            ),
        )
        connection.commit()
    return dict(row)


def list_approval_events(approval_id: str, database_path: str | Path | None = None) -> list[dict[str, Any]]:
    with _connect(database_path) as connection:
        rows = connection.execute(
            """
            SELECT event_id, approval_id, event_type, actor, event_at, details_json
            FROM mutation_approval_events
            WHERE approval_id = ?
            ORDER BY event_id
            """,
            (approval_id,),
        ).fetchall()
    return [dict(row) for row in rows]
