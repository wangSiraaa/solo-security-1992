"""Recovery desk: reconcile a verified staged snapshot into an opening packet.

The snapshot custody tool guarantees that staged bytes match captured bytes.
It deliberately makes no operational decision.  This module reads a staged
directory (inventory table, pickup flow ledger, closure receipts and, when
available, the manifest register) and classifies every order at a chosen point
in time so the warehouse can decide which deductions are already counted and
which ticket-holding pickups are still open.

Classifications
---------------
VERIFIED_COLLECTED       stock deducted and a trusted collection receipt exists
RECEIPT_PENDING_DEDUCT   collection receipt received but the stock table has
                         not yet been deducted
DEDUCT_PENDING_RECEIPT   stock already deducted but the offline collection
                         receipt was never written back
TICKET_OPEN              ticket issued, complete trusted events, not collected
NEEDS_REVIEW             evidence conflict, unknown receipt trust, or a
                         collection receipt whose warehouse does not match the
                         order's own warehouse

The recovery desk never writes into the staged directory.  Its output is a
packet (plain dictionaries, JSON-serialisable) handed to the cabinet post.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

# Order classifications (kept as stable English identifiers for tooling).
VERIFIED_COLLECTED = "verified_collected"
RECEIPT_PENDING_DEDUCT = "receipt_pending_deduct"
DEDUCT_PENDING_RECEIPT = "deduct_pending_receipt"
TICKET_OPEN = "ticket_open"
NEEDS_REVIEW = "needs_review"

# Receipt event types.
RECEIPT_ISSUE = "issue"
RECEIPT_COLLECT = "collect"
RECEIPT_CLOSE = "close"

KNOWN_RECEIPT_TYPES = frozenset({RECEIPT_ISSUE, RECEIPT_COLLECT, RECEIPT_CLOSE})

# Service modes offered to a warehouse.
SERVICE_CUTOVER = "cutover"       # 保单式交割
SERVICE_CONTINUATION = "continuation"  # 按停电前发号序列续接


def parse_time(value):
    """Parse an ISO-8601 timestamp; naive strings are treated as local time."""
    if value is None:
        return None
    return datetime.fromisoformat(value)


def _read_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_stage(staged_dir):
    """Load the three canonical files (plus optional manifests) from a stage.

    Missing canonical files are an error: a cabinet-opening packet must be
    built from the actual staged data, never from an assumed empty ledger.
    """
    staged_dir = Path(staged_dir)
    stock = _read_json(staged_dir / "stock.json")
    pickups = _read_json(staged_dir / "pickups.json")
    receipts = _read_json(staged_dir / "receipts.json")
    manifests_path = staged_dir / "manifests.json"
    manifests = _read_json(manifests_path) if manifests_path.exists() else []
    if not isinstance(pickups, list) or not isinstance(receipts, list):
        raise ValueError("pickups.json and receipts.json must be lists")
    if not isinstance(manifests, list):
        raise ValueError("manifests.json must be a list")
    for receipt in receipts:
        if receipt.get("type") not in KNOWN_RECEIPT_TYPES:
            raise ValueError(f"unknown receipt type: {receipt.get('type')}")
        if not isinstance(receipt.get("trusted"), bool):
            raise ValueError("receipt trust flag must be a boolean")
    return {"stock": stock, "pickups": pickups, "receipts": receipts, "manifests": manifests}


def _visible(events, as_of):
    """Events whose timestamp is at or before the selected point in time."""
    if as_of is None:
        return list(events)
    cutoff = parse_time(as_of)
    return [event for event in events if parse_time(event.get("time")) <= cutoff]


def _index_orders(pickups, receipts, manifests):
    """Collect every known order id and its warehouse/item/units declaration."""
    orders = {}

    def remember(order, warehouse=None, item=None, units=None):
        record = orders.setdefault(
            order,
            {"order": order, "warehouse": None, "item": None, "units": None},
        )
        if warehouse and not record["warehouse"]:
            record["warehouse"] = warehouse
        if item and record["item"] is None:
            record["item"] = item
        if units is not None and record["units"] is None:
            record["units"] = units

    for entry in pickups:
        remember(entry["order"], entry.get("warehouse"), entry.get("item"), entry.get("units"))
    for receipt in receipts:
        remember(receipt["order"], receipt.get("warehouse"), receipt.get("item"), receipt.get("units"))
    for manifest in manifests:
        remember(manifest["order"], manifest.get("warehouse"), manifest.get("item"), manifest.get("units"))
    return orders


def find_common_close(receipts):
    """Latest point where both sides left a trusted closure receipt.

    A common close requires two ``close`` receipts sharing one ``close_code``,
    both trusted, one issued by each of the two parties.  Returns the close
    descriptor or ``None`` when no such point exists.
    """
    closes = [r for r in receipts if r.get("type") == RECEIPT_CLOSE and r.get("trusted")]
    by_code = {}
    for receipt in closes:
        by_code.setdefault(receipt.get("close_code"), []).append(receipt)
    common = []
    for code, group in by_code.items():
        parties = {r.get("party") for r in group}
        if code is not None and len(group) >= 2 and len(parties) >= 2:
            common.append(max(group, key=lambda r: parse_time(r.get("time"))))
    if not common:
        return None
    latest = max(common, key=lambda r: parse_time(r.get("time")))
    return {
        "close_code": latest["close_code"],
        "time": latest["time"],
        "parties": sorted(
            {party for receipt in by_code[latest["close_code"]] for party in [receipt.get("party")] if party}
        ),
    }


def _vouchers_complete(order_id, visible_receipts, visible_pickups):
    """Whether the outbound paper chain is complete for the order's state.

    A not-yet-collected order needs a trusted issue receipt and a ledger entry;
    a collected order additionally needs the trusted collection receipt.  The
    chain must never be guessed from silence on either side.
    """
    mine = [r for r in visible_receipts if r["order"] == order_id]
    has_issue = any(r.get("type") == RECEIPT_ISSUE and r.get("trusted") for r in mine)
    has_collect = any(r.get("type") == RECEIPT_COLLECT and r.get("trusted") for r in mine)
    ledger_entries = [e for e in visible_pickups if e["order"] == order_id]
    ledger_deducted = any(e.get("status") in {"deducted", "collected"} for e in ledger_entries)
    if not has_issue or not ledger_entries:
        return False
    if ledger_deducted:
        return has_collect
    return True


def _classify(order_id, order_info, visible_pickups, visible_receipts):
    ledger = [e for e in visible_pickups if e["order"] == order_id]
    receipts = [r for r in visible_receipts if r["order"] == order_id]
    ledger_deducted = any(e.get("status") in {"deducted", "collected"} for e in ledger)
    ledger_collected = any(e.get("status") == "collected" for e in ledger)

    trusted_collect = [r for r in receipts if r.get("type") == RECEIPT_COLLECT and r.get("trusted")]
    untrusted_collect = [r for r in receipts if r.get("type") == RECEIPT_COLLECT and not r.get("trusted")]
    trusted_issue = any(r.get("type") == RECEIPT_ISSUE and r.get("trusted") for r in receipts)

    # Any unknown or untrusted evidence, or a collection receipt aimed at a
    # different warehouse than the order's own one, forces manual review.
    foreign_collect = [
        r
        for r in trusted_collect
        if order_info.get("warehouse") and r.get("warehouse") and r["warehouse"] != order_info["warehouse"]
    ]
    if untrusted_collect or foreign_collect:
        return NEEDS_REVIEW, {
            "untrusted_receipts": [r.get("receipt_id") for r in untrusted_collect],
            "foreign_receipts": [r.get("receipt_id") for r in foreign_collect],
        }

    if trusted_collect:
        if ledger_deducted:
            return VERIFIED_COLLECTED, {}
        # Receipt in hand but the stock table never absorbed the deduction.
        return RECEIPT_PENDING_DEDUCT, {}

    if ledger_deducted:
        # Stock already down, offline receipt never written back.
        return DEDUCT_PENDING_RECEIPT, {"ledger_collected": ledger_collected}

    if trusted_issue:
        # Number issued with complete, trusted paper; holder still to arrive.
        return TICKET_OPEN, {}

    return NEEDS_REVIEW, {"reason": "no trusted evidence at selected point in time"}


def build_packet(staged_dir, *, as_of=None, warehouse=None):
    """Reconcile a staged directory and return the cabinet-opening packet.

    Parameters
    ----------
    staged_dir:
        Directory produced by ``snapshot.py stage`` (or an equivalent verified
        copy).  It is only read.
    as_of:
        Optional ISO-8601 timestamp.  Events later than this point are kept out
        of the classification and listed as trailing evidence.
    warehouse:
        Optional warehouse id used to scope the packet and to answer item
        inquiries.
    """
    data = load_stage(staged_dir)
    receipts = data["receipts"]
    pickups = data["pickups"]
    visible_receipts = _visible(receipts, as_of)
    visible_pickups = _visible(pickups, as_of)
    trailing_receipts = [r for r in receipts if r not in visible_receipts]
    trailing_pickups = [e for e in pickups if e not in visible_pickups]

    common_close = find_common_close(visible_receipts)
    close_time = parse_time(common_close["time"]) if common_close else None
    # Only evidence visible at the selected point defines an order; manifests
    # merely fill in declared item/units for orders already seen in events.
    orders = _index_orders(visible_pickups, visible_receipts, [])
    order_views = []
    counts = {
        VERIFIED_COLLECTED: 0,
        RECEIPT_PENDING_DEDUCT: 0,
        DEDUCT_PENDING_RECEIPT: 0,
        TICKET_OPEN: 0,
        NEEDS_REVIEW: 0,
    }
    for order_id in sorted(orders):
        info = orders[order_id]
        if warehouse and info.get("warehouse") and info["warehouse"] != warehouse:
            continue
        classification, flags = _classify(order_id, info, visible_pickups, visible_receipts)
        counts[classification] += 1
        event_times = [
            parse_time(source.get("time"))
            for source in (
                [e for e in visible_pickups if e["order"] == order_id]
                + [r for r in visible_receipts if r["order"] == order_id]
            )
            if source.get("time")
        ]
        last_event = max(event_times).isoformat() if event_times else None
        order_views.append(
            {
                "order": order_id,
                "warehouse": info["warehouse"],
                "item": info["item"],
                "units": info["units"],
                "classification": classification,
                "deducted_in_stock_table": any(
                    e["order"] == order_id and e.get("status") in {"deducted", "collected"}
                    for e in visible_pickups
                ),
                "trusted_collection_receipt": any(
                    r["order"] == order_id
                    and r.get("type") == RECEIPT_COLLECT
                    and r.get("trusted")
                    and (not info.get("warehouse") or not r.get("warehouse") or r["warehouse"] == info["warehouse"])
                    for r in visible_receipts
                ),
                "ticket_open": classification == TICKET_OPEN,
                "vouchers_complete": _vouchers_complete(order_id, visible_receipts, visible_pickups),
                "last_event_time": last_event,
                # Trailing evidence: the order's latest event is later than the
                # mutually receipted closure point.  Cutover must re-book it.
                "after_common_close": bool(
                    close_time and last_event and parse_time(last_event) > close_time
                ),
                "flags": flags,
                "receipt_ids": [r.get("receipt_id") for r in visible_receipts if r["order"] == order_id],
            }
        )

    packet = {
        "packet_id": "packet-" + (warehouse or "all") + "-" + (as_of or "latest"),
        "warehouse": warehouse,
        "as_of": as_of,
        "stock": data["stock"],
        "orders": order_views,
        "counts": counts,
        "common_close": common_close,
        "cutover_available": common_close is not None,
        "trailing_evidence": {
            "receipts": [r.get("receipt_id") for r in trailing_receipts],
            "pickup_entries": [e.get("entry_id") for e in trailing_pickups],
        },
        "manifests": data["manifests"],
    }
    return packet


def continuation_eligible(order_view):
    """Whether one order may be consumed by the pre-outage numbering sequence.

    Continuation needs the trusted outbound paper chain; without a record that
    distinguishes an issued number from a real collection the desk refuses to
    sell the continuation guarantee (the order stays reviewable on site).
    """
    if order_view["classification"] == NEEDS_REVIEW:
        return False
    if order_view["classification"] == VERIFIED_COLLECTED:
        return False
    return order_view["vouchers_complete"]


def can_reissue_lost_ticket(order_view):
    """Reissuing a lost ticket is safe only when issue vs collect is known."""
    if order_view["classification"] == NEEDS_REVIEW:
        return False
    return order_view["classification"] in {TICKET_OPEN, RECEIPT_PENDING_DEDUCT}


def inquiry(packet, item):
    """Answer a holder's question about one item from the packet evidence.

    Returns a structured answer; callers must not treat a quiet ledger as
    proof that nothing was ever collected.
    """
    ready = packet["stock"].get(item, {}).get("ready", 0)
    unit = packet["stock"].get(item, {}).get("unit")
    related = [view for view in packet["orders"] if view["item"] == item]
    trusted_collect = [v for v in related if v["classification"] == VERIFIED_COLLECTED]
    review = [v for v in related if v["classification"] == NEEDS_REVIEW]
    open_tickets = [v for v in related if v["classification"] == TICKET_OPEN]
    return {
        "item": item,
        "ready_in_stock_table": ready,
        "unit": unit,
        "trusted_collected_orders": [v["order"] for v in trusted_collect],
        "open_ticket_orders": [v["order"] for v in open_tickets],
        "orders_under_review": [v["order"] for v in review],
        "conclusion": (
            "no trusted collection receipt names this item; the staged data "
            "cannot prove a pickup happened, so any claim stays under review"
            if not trusted_collect
            else "at least one trusted collection receipt exists"
        ),
    }
