"""Device Care Agent — customer-facing tray application (spec section 8.1).

Runs in the logged-in user's session, no administrator rights required for
normal use. Everything it shows or does goes through ipc_client.call() —
this process never touches the network, the device credential, or the
offline queue directly. That boundary is what keeps a compromised tray
process from being able to do more than the fixed IPC menu allows.
"""
import tkinter as tk
from tkinter import messagebox, simpledialog

import pystray
from PIL import Image, ImageDraw

from tray.ipc_client import call, IPCClientError

from common.branding import APP_NAME   # white-label: common/branding.py

TICKET_CATEGORIES = [
    ("hardware", "Hardware issue"), ("battery", "Battery"), ("storage", "Storage / disk"),
    ("performance", "Slow performance"), ("boot", "Won't start / boot issue"),
    ("screen", "Screen issue"), ("keyboard_touchpad", "Keyboard / touchpad"),
    ("software", "Software issue"), ("warranty_query", "Warranty question"),
    ("accessory", "Accessory issue"), ("other", "Something else"),
]

# What the customer is shown after a check (the serial number and raw warning text are not shown).
_FIELD_LABELS = {
    "manufacturer": "Make", "model": "Model", "cpu": "Processor", "ram_gb": "Memory (GB)",
    "os_version": "Windows", "storage_summary": "Storage", "smart_status": "Disk health",
    "battery_health_pct": "Battery health (%)", "battery_cycle_count": "Battery charge cycles",
}

DIAGNOSTIC_DISCLOSURE = (
    f"To help support diagnose your issue, {APP_NAME} will check:\n\n"
    "  - Battery health and charge cycles\n"
    "  - Storage (disk) health\n"
    "  - CPU, RAM and basic system information\n"
    "  - Recent hardware-related system warnings\n\n"
    "This does NOT include your files, browsing history, passwords, "
    "screenshots, or anything you type. You can review exactly what was "
    "collected before it's sent, and you can decline this step and submit "
    "your ticket without it."
)


def _asset(name: str) -> str:
    """Path of a bundled file, both when run from source and from the packaged .exe."""
    import os
    import sys
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "assets", name)


def _make_icon_image() -> Image.Image:
    """The application's own icon (assets/app_icon.png, 2026-12-13). A plain
    blue dot only if that file is missing."""
    try:
        return Image.open(_asset("app_icon.png")).convert("RGBA").resize((64, 64))
    except Exception:   # noqa: BLE001
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        ImageDraw.Draw(img).ellipse((4, 4, 60, 60), fill=(14, 58, 122, 255))
        return img


class CareAgentTray:
    def __init__(self):
        self.icon = pystray.Icon(APP_NAME, _make_icon_image(), APP_NAME, self._build_menu())

    def _build_menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem("View warranty status", self._show_warranty),
            pystray.MenuItem("Get support", self._get_support_flow),
            pystray.MenuItem("My tickets", self._show_tickets),
            pystray.MenuItem("Offers", self._show_offers),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self._exit),
        )

    def run(self):
        self.icon.run()

    def _exit(self, icon, item):
        icon.stop()

    # ── Menu actions ─────────────────────────────────────────────────────

    def _show_warranty(self, icon, item):
        try:
            data = call("get_warranty")
        except IPCClientError as e:
            self._error(str(e))
            return
        # The server sends a customer-friendly sentence (2026-12-13); older
        # servers don't, so fall back to the plain status.
        msg = data.get("message")
        if not msg:
            status = (data.get("status") or "unknown").replace("_", " ").title()
            days_left = data.get("days_left")
            msg = f"Warranty status: {status}"
            if days_left is not None:
                msg += f"\n{days_left} days remaining"
        self._info("Warranty", msg)

    def _show_offers(self, icon, item):
        try:
            data = call("get_offers")
        except IPCClientError as e:
            self._error(str(e))
            return
        offers = data.get("offers", []) if isinstance(data, dict) else []
        if not offers:
            self._info("Offers", "No current offers for your device.")
            return
        lines = [f"- {o.get('title', 'Offer')}" for o in offers[:10]]
        self._info("Offers", "\n".join(lines))

    def _show_tickets(self, icon, item):
        try:
            data = call("get_tickets")
        except IPCClientError as e:
            self._error(str(e))
            return
        tickets = data.get("tickets", []) if isinstance(data, dict) else []
        if not tickets:
            self._info("My Tickets", "You have no support tickets yet.")
            return
        lines = [f"{t.get('ticket_number')} — {t.get('status', '').replace('_', ' ').title()}"
                for t in tickets[:15]]
        self._info("My Tickets", "\n".join(lines))

    def _get_support_flow(self, icon, item):
        root = self._hidden_root()
        try:
            category_labels = [label for _, label in TICKET_CATEGORIES]
            choice = simpledialog.askstring(
                APP_NAME, "What best describes the issue?\n\n" + "\n".join(
                    f"{i+1}. {label}" for i, label in enumerate(category_labels)
                ) + "\n\nEnter a number:",
                parent=root,
            )
            if not choice:
                return
            try:
                idx = int(choice.strip()) - 1
                category = TICKET_CATEGORIES[idx][0]
            except (ValueError, IndexError):
                self._error("Please enter a valid option number.")
                return

            description = simpledialog.askstring(
                APP_NAME, "Briefly describe the issue:", parent=root,
            )
            if not description or not description.strip():
                self._error("A description is required to submit a ticket.")
                return

            run_diagnostics = messagebox.askyesno(
                APP_NAME, DIAGNOSTIC_DISCLOSURE + "\n\nRun this check now?", parent=root,
            )

            diagnostics = None
            if run_diagnostics:
                try:
                    diagnostics = call("run_diagnostic_profile", {"profile": "support_basic_v1"})
                except IPCClientError as e:
                    self._error(f"Diagnostics failed, continuing without them: {e}")
                    diagnostics = None
                # Show what was collected and ask before sending it (2026-12-13): the
                # message above promises this review.
                if diagnostics:
                    seen = "\n".join(f"  {_FIELD_LABELS.get(k, k)}: {v}" for k, v in diagnostics.items()
                                     if k in _FIELD_LABELS and v not in (None, "", -1))
                    if not messagebox.askyesno(
                            APP_NAME, "This is what the check found:\n\n" + (seen or "  (nothing to show)")
                            + "\n\nSend it with your ticket?", parent=root):
                        diagnostics = None

            try:
                result = call("submit_ticket", {
                    "category": category, "description": description.strip(),
                    "customer_contact_preference": "whatsapp",
                    "diagnostics": diagnostics,
                })
            except IPCClientError as e:
                self._error(f"Could not submit ticket: {e}")
                return

            if result.get("queued"):
                self._info("Ticket Queued", "You're offline — your ticket will be sent "
                                           "automatically once you're back online.")
            else:
                self._info("Ticket Submitted", f"Reference: {result.get('ticket_number', '—')}\n"
                                              "Our support team will follow up shortly.")
        finally:
            root.destroy()

    # ── Small tk helpers (pystray has no native dialogs) ───────────────

    def _hidden_root(self) -> tk.Tk:
        root = tk.Tk()
        root.withdraw()
        return root

    def _info(self, title, message):
        root = self._hidden_root()
        messagebox.showinfo(title, message, parent=root)
        root.destroy()

    def _error(self, message):
        root = self._hidden_root()
        messagebox.showerror(APP_NAME, message, parent=root)
        root.destroy()


if __name__ == "__main__":
    CareAgentTray().run()
