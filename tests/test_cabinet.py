"""Cabinet post tests: real stock, real tickets, no double deduction."""

import tempfile
import unittest
from pathlib import Path

from relief.cabinet import Cabinet, CabinetError
from relief.recovery import SERVICE_CONTINUATION, SERVICE_CUTOVER, build_packet
from tests.helpers import DRILLS


class NormalServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packet = build_packet(DRILLS / "normal-wh-a", warehouse="WH-A")

    def tearDown(self):
        self.tmp.cleanup()

    def test_yi_pickup_succeeds_and_jia_is_not_deducted_again(self):
        cabinet = Cabinet(self.base / "cab", self.packet, SERVICE_CUTOVER)
        jia_before = cabinet.physical_ready("water")

        # Holder of YI arrives with a confirmed identity.
        result = cabinet.apply_for_pickup("YI", holder_confirmed=True)
        self.assertFalse(result["held"])
        ticket_id = result["ticket"]["ticket_id"]
        ticket = cabinet.pickup(ticket_id)
        self.assertEqual(ticket["status"], "collected")

        # Two lighting sets really left the cabinet.
        self.assertEqual(cabinet.physical_ready("lighting"), 6 - 2)
        # Water balance is untouched: JIA was never deducted twice.
        self.assertEqual(cabinet.physical_ready("water"), jia_before)

        # JIA's application is refused outright, no ticket is created.
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("JIA")
        self.assertEqual(ctx.exception.code, "already_collected")
        self.assertEqual(cabinet.physical_ready("water"), jia_before)

        events = [h["event"] for h in cabinet.history()]
        self.assertEqual(events.count("pickup"), 1)

    def test_one_manifest_cannot_back_two_tickets(self):
        cabinet = Cabinet(self.base / "cab2", self.packet, SERVICE_CUTOVER)
        first = cabinet.apply_for_pickup("YI", holder_confirmed=True)
        self.assertFalse(first["held"])
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("YI", holder_confirmed=True)
        self.assertEqual(ctx.exception.code, "duplicate_ticket")
        active = [t for t in cabinet.state["tickets"] if t["status"] == "active"]
        self.assertEqual(len(active), 1)

    def test_completed_manifest_cannot_open_a_second_ticket(self):
        cabinet = Cabinet(self.base / "cab4", self.packet, SERVICE_CONTINUATION)
        ticket = cabinet.apply_for_pickup("YI", holder_confirmed=True)["ticket"]
        cabinet.pickup(ticket["ticket_id"])
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("YI", holder_confirmed=True)
        self.assertEqual(ctx.exception.code, "already_ticketed_collected")
        self.assertEqual(cabinet.physical_ready("lighting"), 6 - 2)

    def test_holder_must_be_confirmed_on_pickup(self):
        cabinet = Cabinet(self.base / "cab3", self.packet, SERVICE_CUTOVER)
        ticket = cabinet.apply_for_pickup("YI")["ticket"]
        with self.assertRaises(CabinetError) as ctx:
            cabinet.pickup(ticket["ticket_id"], holder_confirmed=False)
        self.assertEqual(ctx.exception.code, "holder_not_confirmed")
        self.assertEqual(cabinet.physical_ready("lighting"), 6)


class ForeignReceiptCabinetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packet = build_packet(DRILLS / "foreign-receipt-wh-a", warehouse="WH-A")

    def tearDown(self):
        self.tmp.cleanup()

    def test_unverified_real_pickup_is_held_and_never_deducts(self):
        cabinet = Cabinet(self.base / "cab", self.packet, SERVICE_CUTOVER)
        water_before = cabinet.physical_ready("water")
        result = cabinet.apply_for_pickup("JIA", holder_confirmed=True)
        self.assertTrue(result["held"])
        self.assertEqual(len(cabinet.state["held_applications"]), 1)
        self.assertEqual(cabinet.physical_ready("water"), water_before)

        # Even if someone forged a ticket id later, pickup stays blocked.
        with self.assertRaises(CabinetError):
            cabinet.pickup("T9999")


class ShortStockCabinetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packet = build_packet(DRILLS / "short-stock-wh-a", warehouse="WH-A")

    def tearDown(self):
        self.tmp.cleanup()

    def test_paper_balance_cannot_become_physical_goods(self):
        cabinet = Cabinet(self.base / "cab", self.packet, SERVICE_CUTOVER)
        # The table claims six sets; the supervisor physically confirms one.
        # Align the machine state with reality before opening the window.
        cabinet.state["physical"]["lighting"] = 1
        cabinet._persist()

        ticket = cabinet.apply_for_pickup("YI", holder_confirmed=True)["ticket"]
        with self.assertRaises(CabinetError) as ctx:
            cabinet.pickup(ticket["ticket_id"])
        self.assertEqual(ctx.exception.code, "insufficient_physical_stock")
        # The single physical set stays on the shelf.
        self.assertEqual(cabinet.physical_ready("lighting"), 1)
        self.assertEqual(ticket["status"], "active")

    def test_arrival_then_pickup_works_once_goods_exist(self):
        cabinet = Cabinet(self.base / "cab2", self.packet, SERVICE_CUTOVER)
        cabinet.state["physical"]["lighting"] = 1
        cabinet._persist()
        cabinet.record_arrival("lighting", 1, reference="truck-7")
        ticket = cabinet.apply_for_pickup("YI", holder_confirmed=True)["ticket"]
        cabinet.pickup(ticket["ticket_id"])
        self.assertEqual(cabinet.physical_ready("lighting"), 0)


class CutoverServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packet = build_packet(DRILLS / "cutover-wh-c", warehouse="WH-C")

    def tearDown(self):
        self.tmp.cleanup()

    def test_trailing_order_refused_then_rebooked_into_new_window(self):
        cabinet = Cabinet(self.base / "cab", self.packet, SERVICE_CUTOVER)
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("BING", holder_confirmed=True)
        self.assertEqual(ctx.exception.code, "deferred_to_new_window")

        rebooked = cabinet.rebook("BING", "2026-12-03-morning", holder_confirmed=True)
        self.assertEqual(rebooked["ticket"]["window"], "2026-12-03-morning")
        cabinet.pickup(rebooked["ticket"]["ticket_id"])
        self.assertEqual(cabinet.physical_ready("lighting"), 6 - 2)

    def test_cutover_without_common_close_is_refused(self):
        packet = dict(self.packet)
        packet["common_close"] = None
        packet["cutover_available"] = False
        # Construction itself is fine; the refusal must come on application.
        cabinet = Cabinet(self.base / "cab2b", packet, SERVICE_CUTOVER)
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("BING")
        self.assertEqual(ctx.exception.code, "no_common_close")

    def test_responsibility_note_is_filed_for_next_shift(self):
        cabinet = Cabinet(self.base / "cab3", self.packet, SERVICE_CUTOVER)
        note = cabinet.file_responsibility_note(
            "Cutover at CC-C-9; BING re-booked to 2026-12-03 morning window."
        )
        self.assertEqual(note["common_close"]["close_code"], "CC-C-9")
        self.assertTrue((self.base / "cab3" / "responsibility.json").exists())
        self.assertTrue(cabinet.state["note_filed"])


class ContinuationServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packet = build_packet(DRILLS / "continuation-wh-d", warehouse="WH-D")

    def tearDown(self):
        self.tmp.cleanup()

    def test_last_two_orders_consume_vouchers_in_sequence_with_early_window(self):
        cabinet = Cabinet(self.base / "cab", self.packet, SERVICE_CONTINUATION)
        tickets = []
        for order_id in ("DING", "WU"):
            result = cabinet.apply_for_pickup(order_id, holder_confirmed=True)
            self.assertEqual(result["ticket"]["window"], "early")
            tickets.append(result["ticket"])
        for ticket in tickets:
            cabinet.pickup(ticket["ticket_id"])
        self.assertEqual(cabinet.physical_ready("lighting"), 8 - 2 - 1)

    def test_undistinguished_order_denied_continuation(self):
        cabinet = Cabinet(self.base / "cab2", self.packet, SERVICE_CONTINUATION)
        with self.assertRaises(CabinetError) as ctx:
            cabinet.apply_for_pickup("JI", holder_confirmed=True)
        self.assertEqual(ctx.exception.code, "continuation_guarantee_refused")

    def test_lost_ticket_reissue_consumes_same_manifest_once(self):
        cabinet = Cabinet(self.base / "cab3", self.packet, SERVICE_CONTINUATION)
        original = cabinet.apply_for_pickup("DING", holder_confirmed=True)["ticket"]
        # Original holder reports it lost: the cabinet cancels the old ticket.
        cabinet.report_lost_ticket(original["ticket_id"])
        reissued = cabinet.reissue_lost_ticket("DING", holder_confirmed=True)
        self.assertTrue(reissued["reissue"])
        cabinet.pickup(reissued["ticket_id"])
        self.assertEqual(cabinet.physical_ready("lighting"), 8 - 2)
        # The stale ticket cannot be used for a second hand-over.
        with self.assertRaises(CabinetError):
            cabinet.pickup(original["ticket_id"])

    def test_returned_goods_are_reconciled_before_pickup(self):
        cabinet = Cabinet(self.base / "cab4", self.packet, SERVICE_CONTINUATION)
        cabinet.return_to_stock("lighting", 1, order_id="DING", reference="recover-1")
        self.assertEqual(cabinet.physical_ready("lighting"), 9)
        ticket = cabinet.apply_for_pickup("DING", holder_confirmed=True)["ticket"]
        cabinet.pickup(ticket["ticket_id"])
        self.assertEqual(cabinet.physical_ready("lighting"), 7)


if __name__ == "__main__":
    unittest.main()
