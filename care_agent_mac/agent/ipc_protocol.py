"""What the menu bar app may ask the background service to do (same contract as
the Windows agent). Transport: a Unix socket, one JSON object per message.
Anything not in ALLOWED_COMMANDS is refused before it is looked at."""
import json

ALLOWED_COMMANDS = frozenset({
    "get_agent_status", "get_device_summary", "get_warranty", "get_offers", "get_tickets",
    "get_ticket", "run_diagnostic_profile", "submit_ticket", "get_ticket_status",
    "refresh_warranty", "refresh_offers", "retry_pending_operations",
    "pair",     # macOS only: first-time connection from the menu bar; refused once the Mac is connected
})
ALLOWED_DIAGNOSTIC_PROFILES = frozenset({"support_basic_v1"})
MAX_MESSAGE_BYTES = 64 * 1024


class IPCError(Exception):
    def __init__(self, message: str, code: str = "IPC_ERROR"):
        self.message, self.code = message, code
        super().__init__(message)


def encode_request(command: str, params: dict | None = None, request_id: str = "") -> bytes:
    if command not in ALLOWED_COMMANDS:
        raise IPCError(f"Unknown IPC command: {command}", "IPC_UNKNOWN_COMMAND")
    data = (json.dumps({"command": command, "params": params or {}, "request_id": request_id}) + "\n").encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise IPCError("IPC request too large", "IPC_MESSAGE_TOO_LARGE")
    return data


def decode_request(raw: bytes) -> dict:
    if len(raw) > MAX_MESSAGE_BYTES:
        raise IPCError("IPC request too large", "IPC_MESSAGE_TOO_LARGE")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise IPCError(f"Malformed IPC request: {e}", "IPC_MALFORMED")
    if not isinstance(payload, dict) or payload.get("command") not in ALLOWED_COMMANDS:
        raise IPCError("Unknown or disallowed IPC command", "IPC_UNKNOWN_COMMAND")
    return payload


def encode_response(success: bool, data: dict | None = None, error: dict | None = None, request_id: str = "") -> bytes:
    return (json.dumps({"success": success, "data": data or {}, "error": error, "request_id": request_id}) + "\n").encode("utf-8")


def decode_response(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))
