"""Device Care Agent for macOS — the menu bar icon (2026-12-13).

Runs as the signed-in user. Everything goes through the background service over
the socket; this app never talks to the network or reads the device identity.
Dialogs are macOS' own (AppleScript), so nothing extra has to be installed.
"""
import json
import os
import socket
import subprocess
import sys

import rumps

from agent import paths
from agent.ipc_protocol import decode_response, encode_request

APP_NAME = paths.APP_NAME

TICKET_CATEGORIES = [
    ("hardware", "Hardware issue"), ("battery", "Battery"), ("storage", "Storage / disk"),
    ("performance", "Slow performance"), ("boot", "Won't start / boot issue"),
    ("screen", "Screen issue"), ("keyboard_touchpad", "Keyboard / trackpad"),
    ("software", "Software issue"), ("warranty_query", "Warranty question"),
    ("accessory", "Accessory issue"), ("other", "Something else"),
]
FIELD_LABELS = {"manufacturer": "Make", "model": "Model", "cpu": "Processor", "ram_gb": "Memory (GB)",
                "os_version": "macOS", "storage_summary": "Storage", "smart_status": "Disk health",
                "battery_health_pct": "Battery health (%)", "battery_cycle_count": "Battery charge cycles"}
DISCLOSURE = (
    f"To help support diagnose your issue, {APP_NAME} will check:\n\n"
    "  - Battery health and charge cycles\n  - Storage (disk) health\n"
    "  - Processor, memory and basic system information\n\n"
    "This does NOT include your files, browsing history, passwords, screenshots, or anything you type. "
    "You will see exactly what was collected before it is sent, and you can decline this step and "
    "submit your ticket without it.")


class AgentError(Exception):
    pass


def call(command: str, params: dict | None = None, timeout: int = 60) -> dict:
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect(paths.SOCKET_PATH)
        s.sendall(encode_request(command, params))
        raw = b""
        while not raw.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            raw += chunk
        s.close()
    except OSError:
        raise AgentError(f"{APP_NAME} is not running. Restart this Mac, or reinstall the agent.")
    resp = decode_response(raw or b"{}")
    if not resp.get("success"):
        raise AgentError((resp.get("error") or {}).get("message") or "Something went wrong.")
    return resp.get("data") or {}


# ── macOS dialogs ────────────────────────────────────────────────────────────
def _osa(script: str, *args) -> str | None:
    """Run AppleScript; text is passed as arguments, never pasted into the script."""
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", script, *args], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip("\n") if r.returncode == 0 else None     # None = cancelled


def info(title: str, message: str) -> None:
    _osa('on run argv\ndisplay dialog (item 2 of argv) with title (item 1 of argv) buttons {"OK"} default button "OK"\nend run',
         title, message)


def ask_yes_no(title: str, message: str) -> bool:
    out = _osa('on run argv\nreturn button returned of (display dialog (item 2 of argv) with title (item 1 of argv) '
               'buttons {"No", "Yes"} default button "Yes")\nend run', title, message)
    return out == "Yes"


def ask_text(title: str, message: str) -> str | None:
    out = _osa('on run argv\nreturn text returned of (display dialog (item 2 of argv) with title (item 1 of argv) '
               'default answer "" buttons {"Cancel", "OK"} default button "OK")\nend run', title, message)
    return out.strip() if out is not None else None


def choose(title: str, message: str, options: list) -> str | None:
    out = _osa('on run argv\nset opts to items 3 thru -1 of argv\nset pick to choose from list opts with title (item 1 of argv) '
               'with prompt (item 2 of argv)\nif pick is false then error number -128\nreturn item 1 of pick\nend run',
               title, message, *options)
    return out or None


def _asset(name: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "assets", name)


class CareAgentApp(rumps.App):
    def __init__(self):
        icon = _asset("app_icon.png")
        super().__init__(APP_NAME, icon=icon if os.path.exists(icon) else None, quit_button=None)
        if os.path.exists(icon):
            self.title = None
        self.menu = ["View warranty status", "Get support", "My tickets", "Offers", None, "Connect this Mac…", None, "Quit"]

    def _guard(self, fn):
        try:
            fn()
        except AgentError as e:
            info(APP_NAME, str(e))
        except Exception as e:   # noqa: BLE001 — a menu click must never crash the icon
            info(APP_NAME, f"Something went wrong: {e}")

    def _paired(self) -> bool:
        if call("get_agent_status").get("paired"):
            return True
        info(APP_NAME, 'This Mac is not connected yet. Choose "Connect this Mac…" from the menu.')
        return False

    @rumps.clicked("View warranty status")
    def warranty(self, _):
        def go():
            if not self._paired():
                return
            d = call("get_warranty")
            msg = d.get("message")            # friendly sentence from the server (2026-12-13)
            if not msg:
                status = (d.get("status") or "unknown").replace("_", " ").title()
                msg = f"Warranty status: {status}"
                if d.get("days_left") is not None:
                    msg += f"\n{d['days_left']} days remaining"
            info("Warranty", msg)
        self._guard(go)

    @rumps.clicked("Offers")
    def offers(self, _):
        def go():
            if not self._paired():
                return
            offers = call("get_offers").get("offers") or []
            info("Offers", "\n".join(f"- {o.get('title', 'Offer')}" for o in offers[:10]) or "No current offers for your device.")
        self._guard(go)

    @rumps.clicked("My tickets")
    def tickets(self, _):
        def go():
            if not self._paired():
                return
            tickets = call("get_tickets").get("tickets") or []
            info("My Tickets", "\n".join(f"{t.get('ticket_number')} — {(t.get('status') or '').replace('_', ' ').title()}"
                                         for t in tickets[:15]) or "You have no support tickets yet.")
        self._guard(go)

    @rumps.clicked("Get support")
    def support(self, _):
        def go():
            if not self._paired():
                return
            label = choose(APP_NAME, "What best describes the issue?", [l for _, l in TICKET_CATEGORIES])
            if not label:
                return
            category = next(k for k, l in TICKET_CATEGORIES if l == label)
            description = ask_text(APP_NAME, "Briefly describe the issue:")
            if description is None:
                return
            if not description:
                info(APP_NAME, "A description is required to submit a ticket.")
                return
            diagnostics = None
            if ask_yes_no(APP_NAME, DISCLOSURE + "\n\nRun this check now?"):
                try:
                    diagnostics = call("run_diagnostic_profile", {"profile": "support_basic_v1"}, timeout=90)
                except AgentError as e:
                    info(APP_NAME, f"The check failed, continuing without it: {e}")
                if diagnostics:
                    seen = "\n".join(f"  {FIELD_LABELS[k]}: {v}" for k, v in diagnostics.items() if k in FIELD_LABELS)
                    if not ask_yes_no(APP_NAME, "This is what the check found:\n\n" + (seen or "  (nothing to show)")
                                      + "\n\nSend it with your ticket?"):
                        diagnostics = None
            result = call("submit_ticket", {"category": category, "description": description,
                                            "customer_contact_preference": "whatsapp", "diagnostics": diagnostics})
            if result.get("queued"):
                info("Ticket Queued", "You're offline — your ticket will be sent automatically once you're back online.")
            else:
                info("Ticket Submitted", f"Reference: {result.get('ticket_number', '—')}\nOur support team will follow up shortly.")
        self._guard(go)

    @rumps.clicked("Connect this Mac…")
    def connect(self, _):
        def go():
            st = call("get_agent_status")
            if st.get("paired"):
                info(APP_NAME, "This Mac is already connected.")
                return
            server = ask_text(APP_NAME, "Server address (starts with https://):")
            if not server:
                return
            code = ask_text(APP_NAME, "One-time pairing code:")
            if not code:
                return
            call("pair", {"server": server, "code": code}, timeout=60)
            info(APP_NAME, "Connected. This Mac is now paired.")
        self._guard(go)

    @rumps.clicked("Quit")
    def quit_app(self, _):
        rumps.quit_application()


def main():
    CareAgentApp().run()


if __name__ == "__main__":
    main()
