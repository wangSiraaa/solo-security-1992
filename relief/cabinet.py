"""Cabinet post: run a real local pickup once the cabinet is opened.

The recovery desk's packet is evidence.  This module owns the operational
side: physical arrivals, returns to stock, pickup applications, on-site
holder confirmation and the tickets/history that a real hand-over produces.

Hard rules enforced here
------------------------
* An order whose collection is not verified can never reduce stock twice:
  ``verified_collected`` and ``needs_review`` orders are refused at pickup.
* One manifest cannot be promised to two tickets; a second application for an
  order that already holds an active ticket is refused.
* Physical stock that is not present cannot be handed out against a paper
  balance: a short warehouse refuses even when the packet says the order is
  open and entitled.
* Every state change is appended to the history and persisted.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .recovery import (
    NEEDS_REVIEW,
    SERVICE_CONTINUATION,
    SERVICE_CUTOVER,
    VERIFIED_COLLECTED,
    can_reissue_lost_ticket,
    continuation_eligible,
)


class CabinetError(Exception):
    """Operational refusal; the machine-readable ``code`` is stable for tests."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Cabinet:
    """A single cabinet post backed by a JSON state directory."""

    def __init__(self, state_dir, packet, service, *, now=None, packet_file=None):
        self.state_dir = Path(state_dir)
        self.packet = packet
        self.packet_file = str(packet_file) if packet_file else None
        self.service = service
        if service not in {SERVICE_CUTOVER, SERVICE_CONTINUATION}:
            raise CabinetError("unknown_service", f"unknown service mode: {service}")
        self._now = now or (lambda: datetime.now().isoformat(timespec="seconds"))
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state = self._load()

    # ------------------------------------------------------------------ state
    def _state_path(self):
        return self.state_dir / "cabinet.json"

    def _history_path(self):
        return self.state_dir / "history.jsonl"

    def _load(self):
        path = self._state_path()
        if path.exists():
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        common_close = self.packet.get("common_close")
        state = {
            "warehouse": self.packet.get("warehouse"),
            "service": self.service,
            "packet_id": self.packet.get("packet_id"),
            "opened_at": self._now(),
            # Physical stock starts from the staged table; arrivals and
            # returns adjust it, pickups consume it.
            "physical": {
                item: payload["ready"] for item, payload in self.packet["stock"].items()
            },
            "units": {
                item: payload.get("unit") for item, payload in self.packet["stock"].items()
            },
            "tickets": [],
            "held_applications": [],
            "common_close": common_close,
            "sequence_cursor": common_close["time"] if common_close else None,
            "packet_file": self.packet_file,
            "note_filed": False,
        }
        self._persist(state)
        self._append(
            {
                "event": "cabinet_opened",
                "service": self.service,
                "common_close": common_close,
            }
        )
        return state

    def _persist(self, state=None):
        state = state or self.state
        tmp = self._state_path().with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2, sort_keys=True)
        tmp.replace(self._state_path())

    def _append(self, event):
        record = {"time": self._now(), **event}
        with self._history_path().open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    def history(self):
        if not self._history_path().exists():
            return []
        with self._history_path().open("r", encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def _view(self, order_id):
        for view in self.packet["orders"]:
            if view["order"] == order_id:
                return view
        raise CabinetError("unknown_order", f"order not present in opening packet: {order_id}")

    def _active_ticket(self, order_id):
        for ticket in self.state["tickets"]:
            if ticket["order"] == order_id and ticket["status"] == "active":
                return ticket
        return None

    def _collected_ticket(self, order_id):
        for ticket in self.state["tickets"]:
            if ticket["order"] == order_id and ticket["status"] == "collected":
                return ticket
        return None

    # ------------------------------------------------------------ goods flow
    def record_arrival(self, item, units, *, reference=None):
        """Register physical goods that actually reached the cabinet."""
        if units <= 0:
            raise CabinetError("bad_units", "arrival units must be positive")
        self.state["physical"][item] = self.state["physical"].get(item, 0) + units
        self._persist()
        return self._append(
            {"event": "arrival", "item": item, "units": units, "reference": reference}
        )

    def return_to_stock(self, item, units, *, order_id=None, reference=None):
        """Take goods recovered on site back into physical stock."""
        if units <= 0:
            raise CabinetError("bad_units", "return units must be positive")
        available = self.state["physical"].get(item, 0)
        self.state["physical"][item] = available + units
        self._persist()
        return self._append(
            {
                "event": "return_to_stock",
                "item": item,
                "units": units,
                "order": order_id,
                "reference": reference,
            }
        )

    def physical_ready(self, item):
        return self.state["physical"].get(item, 0)

    def _hold_application(self, order_id, view, holder_confirmed):
        held = {
            "order": order_id,
            "item": view["item"],
            "units": view["units"],
            "holder_confirmed": bool(holder_confirmed),
            "reason": "recovery desk evidence under review",
            "received_at": self._now(),
        }
        self.state["held_applications"].append(held)
        self._persist()
        self._append({"event": "application_held", "order": order_id})
        return {"held": True, "application": held}

    # -------------------------------------------------------- applications
    def apply_for_pickup(
        self, order_id, *, holder_confirmed=False, window=None, _rebooked=False
    ):
        """Process a holder's application and issue a ticket when permitted."""
        view = self._view(order_id)
        classification = view["classification"]

        if classification == VERIFIED_COLLECTED:
            # Already really collected: a second hand-over would double-deduct.
            raise CabinetError(
                "already_collected",
                f"order {order_id} is verified as collected; no second stock deduction",
            )

        if self.service == SERVICE_CONTINUATION and not continuation_eligible(view):
            # Without records that separate an issued number from a real
            # collection the continuation guarantee is never sold and no
            # ticket may be created; the desk keeps the claim for review.
            raise CabinetError(
                "continuation_guarantee_refused",
                f"order {order_id} lacks records distinguishing issue from collection",
            )

        if classification == NEEDS_REVIEW:
            return self._hold_application(order_id, view, holder_confirmed)

        if self._active_ticket(order_id):
            # One manifest must never back two tickets at once.
            raise CabinetError(
                "duplicate_ticket", f"order {order_id} already holds an active ticket"
            )
        if self._collected_ticket(order_id):
            # The manifest has already produced a completed hand-over.
            raise CabinetError(
                "already_ticketed_collected",
                f"order {order_id} already has a collected ticket; no second ticket",
            )

        if self.service == SERVICE_CUTOVER and not _rebooked:
            common_close = self.state.get("common_close")
            if common_close is None:
                raise CabinetError(
                    "no_common_close",
                    "cutover service requires a mutually receipted closure point",
                )
            # Trailing vouchers after the common close are not honored on the
            # old window: the order must be re-booked into a later window.
            if view.get("after_common_close"):
                raise CabinetError(
                    "deferred_to_new_window",
                    f"order {order_id} trails the common close; re-book an actual pickup window",
                )

        ticket = {
            "ticket_id": self._next_ticket_id(),
            "order": order_id,
            "warehouse": view.get("warehouse"),
            "item": view["item"],
            "units": view["units"],
            "status": "active",
            "holder_confirmed": bool(holder_confirmed),
            "window": window or self._default_window(view),
            "service": self.service,
            "issued_at": self._now(),
        }
        self.state["tickets"].append(ticket)
        self._persist()
        self._append({"event": "ticket_issued", "ticket": ticket})
        return {"held": False, "ticket": ticket}

    def _default_window(self, view):
        if self.service == SERVICE_CONTINUATION:
            # The last pre-outage numbers keep their early pickup window when
            # their vouchers are complete.
            return "early" if view["vouchers_complete"] else "standard"
        return "cutover"

    def _next_ticket_id(self):
        return f"T{len(self.state['tickets']) + 1:04d}"

    # ------------------------------------------------------------- pickup
    def pickup(self, ticket_id, *, holder_confirmed=True):
        """Perform the real hand-over: check physical stock, then deduct once."""
        ticket = self._find_ticket(ticket_id)
        if ticket["status"] != "active":
            raise CabinetError("ticket_not_active", f"ticket {ticket_id} is {ticket['status']}")
        if not holder_confirmed:
            raise CabinetError("holder_not_confirmed", "on-site holder must be confirmed")

        view = self._view(ticket["order"])
        if view["classification"] in {VERIFIED_COLLECTED, NEEDS_REVIEW}:
            # Defence in depth: never deduct again for a verified or unclear
            # real collection.
            raise CabinetError(
                "pickup_blocked",
                f"order {ticket['order']} classification {view['classification']} forbids deduction",
            )

        item, units = ticket["item"], ticket["units"]
        if self.state["physical"].get(item, 0) < units:
            raise CabinetError(
                "insufficient_physical_stock",
                f"only {self.state['physical'].get(item, 0)} {item} on site, need {units}",
            )

        self.state["physical"][item] -= units
        ticket["status"] = "collected"
        ticket["collected_at"] = self._now()
        self._persist()
        self._append(
            {
                "event": "pickup",
                "ticket_id": ticket_id,
                "order": ticket["order"],
                "item": item,
                "units": units,
                "remaining": self.state["physical"][item],
            }
        )
        return ticket

    def _find_ticket(self, ticket_id):
        for ticket in self.state["tickets"]:
            if ticket["ticket_id"] == ticket_id:
                return ticket
        raise CabinetError("unknown_ticket", f"no ticket {ticket_id}")

    # -------------------------------------------------------- re-booking
    def rebook(self, order_id, window, *, holder_confirmed=False):
        """Move an order that trails the cutover into a new actual window."""
        view = self._view(order_id)
        if view["classification"] == VERIFIED_COLLECTED:
            raise CabinetError("already_collected", f"order {order_id} already collected")
        if self._active_ticket(order_id):
            raise CabinetError("duplicate_ticket", f"order {order_id} already ticketed")
        if self._collected_ticket(order_id):
            raise CabinetError(
                "already_ticketed_collected",
                f"order {order_id} already has a collected ticket",
            )
        return self.apply_for_pickup(
            order_id,
            holder_confirmed=holder_confirmed,
            window=window,
            _rebooked=True,
        )

    def report_lost_ticket(self, ticket_id):
        """Mark an active ticket lost so its manifest can be reissued once."""
        ticket = self._find_ticket(ticket_id)
        if ticket["status"] != "active":
            raise CabinetError(
                "ticket_not_active", f"ticket {ticket_id} is {ticket['status']}"
            )
        ticket["status"] = "lost"
        ticket["lost_at"] = self._now()
        self._persist()
        self._append({"event": "ticket_lost", "ticket_id": ticket_id})
        return ticket

    def reissue_lost_ticket(self, order_id, *, holder_confirmed=False):
        """Reissue a lost ticket only where issue and collection are separable."""
        view = self._view(order_id)
        if not can_reissue_lost_ticket(view):
            raise CabinetError(
                "reissue_refused",
                f"order {order_id} cannot be reissued without issue/collect distinction",
            )
        if self._active_ticket(order_id):
            raise CabinetError("duplicate_ticket", f"order {order_id} already holds a ticket")
        if self._collected_ticket(order_id):
            raise CabinetError(
                "already_ticketed_collected",
                f"order {order_id} already has a collected ticket",
            )
        ticket = {
            "ticket_id": self._next_ticket_id(),
            "order": order_id,
            "warehouse": view.get("warehouse"),
            "item": view["item"],
            "units": view["units"],
            "status": "active",
            "holder_confirmed": bool(holder_confirmed),
            "window": "reissued",
            "service": self.service,
            "issued_at": self._now(),
            "reissue": True,
        }
        self.state["tickets"].append(ticket)
        self._persist()
        self._append({"event": "ticket_reissued", "ticket": ticket})
        return ticket

    # ------------------------------------------------------------- notes
    def file_responsibility_note(self, text):
        """Leave the re-openable responsibility statement for the next shift."""
        note = {
            "filed_at": self._now(),
            "service": self.service,
            "common_close": self.state.get("common_close"),
            "text": text,
        }
        note_path = self.state_dir / "responsibility.json"
        with note_path.open("w", encoding="utf-8") as handle:
            json.dump(note, handle, ensure_ascii=False, indent=2, sort_keys=True)
        self.state["note_filed"] = True
        self._persist()
        self._append({"event": "responsibility_note_filed"})
        return note
