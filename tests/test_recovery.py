"""Recovery desk classification tests across all four drill scenarios."""

import tempfile
import unittest

from relief.recovery import (
    DEDUCT_PENDING_RECEIPT,
    NEEDS_REVIEW,
    RECEIPT_PENDING_DEDUCT,
    TICKET_OPEN,
    VERIFIED_COLLECTED,
    build_packet,
    can_reissue_lost_ticket,
    continuation_eligible,
    inquiry,
)
from tests.helpers import DRILLS, write_stage


class NormalDrillTest(unittest.TestCase):
    def setUp(self):
        self.packet = build_packet(DRILLS / "normal-wh-a", warehouse="WH-A")

    def test_jia_is_verified_collected_and_counted(self):
        jia = next(o for o in self.packet["orders"] if o["order"] == "JIA")
        self.assertEqual(jia["classification"], VERIFIED_COLLECTED)
        self.assertTrue(jia["deducted_in_stock_table"])
        self.assertTrue(jia["trusted_collection_receipt"])
        self.assertEqual(self.packet["counts"][VERIFIED_COLLECTED], 1)

    def test_yi_is_ticket_open_with_complete_vouchers(self):
        yi = next(o for o in self.packet["orders"] if o["order"] == "YI")
        self.assertEqual(yi["classification"], TICKET_OPEN)
        self.assertTrue(yi["ticket_open"])
        self.assertTrue(yi["vouchers_complete"])
        self.assertFalse(yi["deducted_in_stock_table"])

    def test_common_close_found_from_two_party_receipts(self):
        self.assertTrue(self.packet["cutover_available"])
        self.assertEqual(self.packet["common_close"]["close_code"], "CC-2")

    def test_lighting_inquiry_cannot_prove_pickup(self):
        # The opening question: were the lamps ever collected?  The staged data
        # contains no lighting collection receipt at all.
        answer = inquiry(self.packet, "lighting")
        self.assertEqual(answer["trusted_collected_orders"], [])
        self.assertEqual(answer["open_ticket_orders"], ["YI"])
        self.assertEqual(answer["ready_in_stock_table"], 6)
        self.assertIn("cannot prove a pickup happened", answer["conclusion"])

    def test_receipt_pending_deduction_is_distinguished(self):
        payload = {
            "stock.json": {"water": {"ready": 10, "unit": "crate"}},
            "pickups.json": [
                {
                    "entry_id": "P1",
                    "order": "R9",
                    "warehouse": "W",
                    "item": "water",
                    "units": 1,
                    "status": "issued",
                    "time": "2026-11-30T08:00:00",
                }
            ],
            "receipts.json": [
                {
                    "receipt_id": "K1",
                    "order": "R9",
                    "warehouse": "W",
                    "item": "water",
                    "units": 1,
                    "type": "issue",
                    "party": "counter",
                    "trusted": True,
                    "time": "2026-11-30T08:00:00",
                },
                {
                    "receipt_id": "K2",
                    "order": "R9",
                    "warehouse": "W",
                    "item": "water",
                    "units": 1,
                    "type": "collect",
                    "party": "holder",
                    "trusted": True,
                    "time": "2026-11-30T08:30:00",
                },
            ],
            "manifests.json": [
                {"order": "R9", "warehouse": "W", "item": "water", "units": 1}
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            stage = write_stage(tmp, "stage", payload)
            packet = build_packet(stage)
        view = next(o for o in packet["orders"] if o["order"] == "R9")
        self.assertEqual(view["classification"], RECEIPT_PENDING_DEDUCT)

    def test_deducted_pending_receipt_is_distinguished(self):
        payload = {
            "stock.json": {"water": {"ready": 9, "unit": "crate"}},
            "pickups.json": [
                {
                    "entry_id": "P1",
                    "order": "R8",
                    "warehouse": "W",
                    "item": "water",
                    "units": 1,
                    "status": "deducted",
                    "time": "2026-11-30T08:00:00",
                }
            ],
            "receipts.json": [],
            "manifests.json": [
                {"order": "R8", "warehouse": "W", "item": "water", "units": 1}
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            stage = write_stage(tmp, "stage", payload)
            packet = build_packet(stage)
        view = next(o for o in packet["orders"] if o["order"] == "R8")
        self.assertEqual(view["classification"], DEDUCT_PENDING_RECEIPT)
        self.assertTrue(view["deducted_in_stock_table"])
        self.assertFalse(view["trusted_collection_receipt"])


class ForeignReceiptDrillTest(unittest.TestCase):
    def setUp(self):
        self.packet = build_packet(DRILLS / "foreign-receipt-wh-a", warehouse="WH-A")

    def test_jia_becomes_needs_review_not_verified(self):
        jia = next(o for o in self.packet["orders"] if o["order"] == "JIA")
        self.assertEqual(jia["classification"], NEEDS_REVIEW)
        self.assertEqual(jia["flags"]["foreign_receipts"], ["RC-X-02"])
        # Ledger says collected, but the packet must not certify it.
        self.assertTrue(jia["deducted_in_stock_table"])
        self.assertFalse(jia["trusted_collection_receipt"])

    def test_yi_still_open_and_continuation_review_split(self):
        yi = next(o for o in self.packet["orders"] if o["order"] == "YI")
        jia = next(o for o in self.packet["orders"] if o["order"] == "JIA")
        self.assertEqual(yi["classification"], TICKET_OPEN)
        self.assertTrue(continuation_eligible(yi))
        self.assertFalse(continuation_eligible(jia))


class CutoverDrillTest(unittest.TestCase):
    def setUp(self):
        self.packet = build_packet(DRILLS / "cutover-wh-c", warehouse="WH-C")

    def test_bing_trails_common_close(self):
        bing = next(o for o in self.packet["orders"] if o["order"] == "BING")
        self.assertEqual(self.packet["common_close"]["time"], "2026-11-30T10:00:00")
        self.assertTrue(bing["after_common_close"])
        jia = next(o for o in self.packet["orders"] if o["order"] == "JIA")
        self.assertFalse(jia["after_common_close"])

    def test_as_of_filters_later_events(self):
        early = build_packet(
            DRILLS / "cutover-wh-c", warehouse="WH-C", as_of="2026-11-30T09:30:00"
        )
        ids = {o["order"] for o in early["orders"]}
        self.assertNotIn("BING", ids)
        self.assertIn("RC-C-05", early["trailing_evidence"]["receipts"])


class ContinuationDrillTest(unittest.TestCase):
    def setUp(self):
        self.packet = build_packet(DRILLS / "continuation-wh-d", warehouse="WH-D")

    def test_last_two_pre_outage_orders_keep_early_window_claim(self):
        for order_id in ("DING", "WU"):
            view = next(o for o in self.packet["orders"] if o["order"] == order_id)
            self.assertEqual(view["classification"], TICKET_OPEN)
            self.assertTrue(view["vouchers_complete"])
            self.assertTrue(continuation_eligible(view))

    def test_undistinguished_order_denied_guarantee(self):
        ji = next(o for o in self.packet["orders"] if o["order"] == "JI")
        self.assertEqual(ji["classification"], NEEDS_REVIEW)
        self.assertFalse(continuation_eligible(ji))
        self.assertFalse(can_reissue_lost_ticket(ji))

    def test_ticket_open_order_can_reissue_lost_ticket(self):
        ding = next(o for o in self.packet["orders"] if o["order"] == "DING")
        self.assertTrue(can_reissue_lost_ticket(ding))


if __name__ == "__main__":
    unittest.main()
