"""Device identity and the offline queue on a Mac.

Both are plain files that only root can read (folder 0700, files 0600): the
background service runs as root, the menu bar app does not, so it can never
read them. Same limits as the Windows agent: tickets wait up to 7 days, at
most 10 tickets and 10 checks, retried with growing gaps, dropped after 8 tries.
"""
import json
import os
import random
import time

from agent import paths

MAX_PENDING = {"ticket": 10, "diagnostic": 10}
RETENTION_SECONDS = 7 * 24 * 3600
MAX_ATTEMPTS = 8


class QueueFullError(Exception):
    pass


def _write(path: str, obj) -> None:
    paths.ensure_data_dir()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_credential(pairing_id: str, device_token: str, issued_at: str) -> None:
    _write(paths.CREDENTIAL_PATH, {"pairing_id": pairing_id, "device_token": device_token, "issued_at": issued_at})


def load_credential():
    c = _read(paths.CREDENTIAL_PATH, None)
    return c if isinstance(c, dict) and c.get("device_token") else None


def clear_credential() -> None:
    try:
        os.remove(paths.CREDENTIAL_PATH)
    except OSError:
        pass


class OfflineQueue:
    def _items(self) -> list:
        now = time.time()
        items = [i for i in _read(paths.QUEUE_PATH, []) if isinstance(i, dict)]
        return [i for i in items if now - i.get("created", now) < RETENTION_SECONDS and not i.get("dead")]

    def enqueue(self, kind: str, payload: dict, idempotency_key: str) -> None:
        items = self._items()
        if sum(1 for i in items if i["kind"] == kind) >= MAX_PENDING.get(kind, 10):
            raise QueueFullError(f"Too many waiting {kind}s on this Mac")
        items.append({"id": f"{int(time.time() * 1000)}-{random.randint(1000, 9999)}", "kind": kind, "payload": payload,
                      "idempotency_key": idempotency_key, "created": time.time(), "attempts": 0, "next_try": 0})
        _write(paths.QUEUE_PATH, items)

    def due_items(self) -> list:
        now = time.time()
        return [i for i in self._items() if i.get("next_try", 0) <= now]

    def mark_success(self, item_id: str) -> None:
        _write(paths.QUEUE_PATH, [i for i in self._items() if i["id"] != item_id])

    def mark_failure(self, item_id: str, retryable: bool = True) -> None:
        items = self._items()
        for i in items:
            if i["id"] == item_id:
                i["attempts"] = i.get("attempts", 0) + 1
                if not retryable or i["attempts"] >= MAX_ATTEMPTS:
                    i["dead"] = True
                else:   # 1, 2, 4 … minutes (capped at 6 hours) plus a little randomness
                    i["next_try"] = time.time() + min(60 * 2 ** (i["attempts"] - 1), 6 * 3600) + random.randint(0, 30)
        _write(paths.QUEUE_PATH, [i for i in items if not i.get("dead")])

    def pending_count(self) -> int:
        return len(self._items())
