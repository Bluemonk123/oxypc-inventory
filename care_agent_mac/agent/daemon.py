"""Device Care Agent for macOS — the background service (2026-12-13).

Started by launchd as root (packaging/com.devicecare.agent.plist). It owns the
device identity, the offline queue, the health check and all talking to the
server, and answers the menu bar app over a Unix socket. It can only do what
ipc_protocol.ALLOWED_COMMANDS lists; there is no way to run commands through it.

    DeviceCareAgentService                               run (launchd does this)
    DeviceCareAgentService pair <code> --server https://…   connect this Mac (run with sudo)
    DeviceCareAgentService status
"""
import logging
import os
import socket
import sys
import threading
import time
from datetime import datetime, timezone

from agent import paths
from agent.api_client import ApiError, CareApiClient
from agent.diagnostics import collect_profile, hardware
from agent.ipc_protocol import (ALLOWED_DIAGNOSTIC_PROFILES, IPCError, MAX_MESSAGE_BYTES,
                                decode_request, encode_response)
from agent.store import OfflineQueue, QueueFullError, load_credential, save_credential

HEARTBEAT_SECONDS = 300
log = logging.getLogger("care_agent")


class AgentState:
    def __init__(self):
        self.offline_queue = OfflineQueue()
        self.credential = load_credential()
        self._cache, self._lock = {}, threading.Lock()
        self.client = self._build_client()

    def _build_client(self) -> CareApiClient:
        return CareApiClient(paths.api_base_url(), device_token=(self.credential or {}).get("device_token"))

    def pair(self, code: str, server: str = "") -> None:
        if self.credential:
            raise IPCError("This Mac is already connected.", "ALREADY_PAIRED")
        if server:
            if not paths.valid_server(server):
                raise IPCError("The server address must start with https://", "BAD_SERVER")
            paths.save_server(server)
        if not paths.api_base_url():
            raise IPCError("Enter the server address.", "NO_SERVER")
        if not code:
            raise IPCError("Enter the one-time code.", "NO_CODE")
        self.client = self._build_client()
        hw = hardware()
        try:
            data = self.client.pair(code, bios_serial=hw.get("bios_serial", ""),
                                    manufacturer=hw.get("manufacturer", ""), model=hw.get("model", ""))
        except ApiError as e:
            raise IPCError(e.message, e.code)
        issued = datetime.now(timezone.utc).isoformat()
        save_credential(data["pairing_id"], data["device_token"], issued)
        self.credential = {"pairing_id": data["pairing_id"], "device_token": data["device_token"], "issued_at": issued}
        self.client = self._build_client()
        threading.Thread(target=self.refresh_all, daemon=True).start()

    def get_cached(self, key: str) -> dict:
        with self._lock:
            return self._cache.get(key, {})

    def refresh(self, key: str) -> dict:
        fn = {"device": self.client.get_device, "warranty": self.client.get_warranty,
              "offers": self.client.get_offers, "tickets": self.client.get_tickets}.get(key)
        if not fn or not self.credential:
            return self.get_cached(key)
        try:
            data = fn()
        except ApiError as e:
            log.warning("refresh(%s) failed: %s", key, e)
            return self.get_cached(key)
        with self._lock:
            self._cache[key] = data
        return data

    def refresh_all(self) -> None:
        for key in ("device", "warranty", "offers", "tickets"):
            self.refresh(key)

    def submit_ticket(self, category, description, contact_preference, diagnostics) -> dict:
        if not self.credential:
            raise IPCError("This Mac is not connected yet.", "NOT_PAIRED")
        key = f"ticket-{int(time.time() * 1000)}"
        try:
            out = self.client.submit_ticket(category, description, contact_preference, diagnostics, idempotency_key=key)
            threading.Thread(target=self.refresh, args=("tickets",), daemon=True).start()
            return out
        except ApiError as e:
            if not e.retryable:
                raise IPCError(e.message, e.code)
            try:
                self.offline_queue.enqueue("ticket", {"category": category, "description": description,
                                                      "contact_preference": contact_preference,
                                                      "diagnostics": diagnostics}, key)
            except QueueFullError as q:
                raise IPCError(str(q), "QUEUE_FULL")
            return {"queued": True, "reason": e.message}

    def retry_pending_operations(self) -> dict:
        retried = ok = 0
        for item in self.offline_queue.due_items():
            retried += 1
            try:
                p = item["payload"]
                if item["kind"] == "ticket":
                    self.client.submit_ticket(p["category"], p["description"], p.get("contact_preference", ""),
                                              p.get("diagnostics"), idempotency_key=item["idempotency_key"])
                else:
                    self.client.submit_diagnostics(p, idempotency_key=item["idempotency_key"])
                self.offline_queue.mark_success(item["id"])
                ok += 1
            except ApiError as e:
                self.offline_queue.mark_failure(item["id"], retryable=e.retryable)
        return {"retried": retried, "succeeded": ok, "still_pending": self.offline_queue.pending_count()}


class IPCServer:
    def __init__(self, state: AgentState):
        self.state, self._stop = state, threading.Event()
        s = state
        self._handlers = {
            "get_agent_status": lambda p: {"paired": s.credential is not None, "server_set": bool(paths.api_base_url()),
                                           "pending_queue_items": s.offline_queue.pending_count()},
            "get_device_summary": lambda p: s.get_cached("device"),
            "get_warranty": lambda p: s.get_cached("warranty") or s.refresh("warranty"),
            "get_offers": lambda p: s.get_cached("offers") or s.refresh("offers"),
            "get_tickets": lambda p: s.refresh("tickets"),
            "get_ticket": self._ticket, "get_ticket_status": self._ticket,
            "run_diagnostic_profile": self._diagnose, "submit_ticket": self._submit,
            "refresh_warranty": lambda p: s.refresh("warranty"), "refresh_offers": lambda p: s.refresh("offers"),
            "retry_pending_operations": lambda p: s.retry_pending_operations(),
            "pair": self._pair,
        }

    def _ticket(self, p):
        number = str(p.get("ticket_number", ""))[:20]
        if not number:
            raise IPCError("ticket_number is required", "IPC_MISSING_PARAM")
        try:
            return self.state.client.get_ticket(number)
        except ApiError as e:
            raise IPCError(e.message, e.code)

    def _diagnose(self, p):
        profile = p.get("profile", "support_basic_v1")
        if profile not in ALLOWED_DIAGNOSTIC_PROFILES:
            raise IPCError("Unknown diagnostic profile", "IPC_INVALID_PROFILE")
        return collect_profile(profile)

    def _submit(self, p):
        category, description = str(p.get("category", ""))[:50], str(p.get("description", ""))[:2000]
        if not category or not description:
            raise IPCError("category and description are required", "IPC_MISSING_PARAM")
        diag = p.get("diagnostics") if isinstance(p.get("diagnostics"), dict) else None
        return self.state.submit_ticket(category, description, str(p.get("customer_contact_preference", ""))[:20], diag)

    def _pair(self, p):
        self.state.pair(str(p.get("code", "")).strip()[:200], str(p.get("server", "")).strip()[:300])
        return {"paired": True}

    def stop(self):
        self._stop.set()

    def serve_forever(self):
        try:
            os.remove(paths.SOCKET_PATH)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(paths.SOCKET_PATH)
        os.chmod(paths.SOCKET_PATH, 0o666)     # the signed-in user's menu bar app connects here
        srv.listen(8)
        srv.settimeout(1.0)
        while not self._stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()
        srv.close()

    def _handle(self, conn):
        rid = ""
        try:
            conn.settimeout(60)
            raw = b""
            while not raw.endswith(b"\n") and len(raw) <= MAX_MESSAGE_BYTES:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                raw += chunk
            req = decode_request(raw)
            rid = req.get("request_id", "")
            resp = encode_response(True, data=self._handlers[req["command"]](req.get("params") or {}), request_id=rid)
        except IPCError as e:
            resp = encode_response(False, error={"code": e.code, "message": e.message}, request_id=rid)
        except Exception:   # noqa: BLE001 — never leak internals to the menu bar app
            log.exception("IPC handler error")
            resp = encode_response(False, error={"code": "IPC_INTERNAL_ERROR", "message": "Internal error"}, request_id=rid)
        try:
            conn.sendall(resp)
        except OSError:
            pass
        finally:
            conn.close()


def run() -> int:
    paths.ensure_data_dir()
    logging.basicConfig(filename=paths.LOG_PATH, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    state = AgentState()
    server = IPCServer(state)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Device Care Agent service started (paired=%s)", state.credential is not None)
    while True:
        if state.credential:
            try:
                state.client.heartbeat()
                state.refresh_all()
                state.retry_pending_operations()
            except ApiError as e:
                log.warning("heartbeat cycle failed: %s", e)
        time.sleep(HEARTBEAT_SECONDS)


def main(argv: list) -> int:
    if argv and argv[0] == "pair":
        code = argv[1].strip() if len(argv) > 1 and not argv[1].startswith("--") else ""
        server = argv[argv.index("--server") + 1].strip() if "--server" in argv and argv.index("--server") + 1 < len(argv) else ""
        try:
            AgentState().pair(code, server)
        except IPCError as e:
            print(f"Could not connect this Mac: {e.message}")
            return 1
        print("Connected. This Mac is now paired.")
        return 0
    if argv and argv[0] == "status":
        print("server:", paths.api_base_url() or "(not set)", "| paired:", load_credential() is not None)
        return 0
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
