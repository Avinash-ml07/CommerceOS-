from __future__ import annotations

import hashlib
import json
import threading
import traceback
from pathlib import Path
from typing import Any

from schemas import AuditEntry, now_utc


class AuditLogger:
    """Append-only, hash-chained JSONL audit log.

    Each entry commits to the previous entry hash. This is tamper-evident,
    not a replacement for a database/WORM storage system in a regulated
    production deployment.
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._sequence, self._previous_hash = self._recover_tail()

    def _recover_tail(self) -> tuple[int, str]:
        if not self.path.exists():
            return 0, "GENESIS"
        last = None
        try:
            with self.path.open("r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        last = json.loads(line)
        except (OSError, json.JSONDecodeError):
            raise RuntimeError("Audit log is unreadable; refusing to continue.")
        if not last:
            return 0, "GENESIS"
        return int(last["sequence"]), str(last["entry_hash"])

    @staticmethod
    def _hash(canonical: dict[str, Any]) -> str:
        body = json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def write(
        self,
        event: str,
        request_id: str,
        state: str,
        actor: str,
        payload: dict[str, Any] | None = None,
    ) -> AuditEntry:
        with self._lock:
            sequence = self._sequence + 1
            previous_hash = self._previous_hash
            body = {
                "sequence": sequence,
                "timestamp": now_utc().isoformat(),
                "event": event,
                "request_id": request_id,
                "state": state,
                "actor": actor,
                "payload": payload or {},
                "previous_hash": previous_hash,
            }
            entry_hash = self._hash(body)
            entry = AuditEntry(**body, entry_hash=entry_hash)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(entry.model_dump_json() + "\n")
                f.flush()
            self._sequence = sequence
            self._previous_hash = entry_hash
            return entry

    def exception(
        self,
        request_id: str,
        state: str,
        actor: str,
        exc: BaseException,
        extra: dict[str, Any] | None = None,
    ) -> AuditEntry:
        payload = {
            "exception_type": type(exc).__name__,
            "exception": str(exc),
            "traceback": traceback.format_exc(),
        }
        if extra:
            payload.update(extra)
        return self.write("exception", request_id, state, actor, payload)
