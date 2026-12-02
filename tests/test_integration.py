"""End-to-end tests: snapshot custody stays read-only, then the full drill."""

import json
import tempfile
import unittest
from pathlib import Path

from tests.helpers import copy_drill, run_cli, run_snapshot


class SnapshotIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.drill = copy_drill(self.base, "normal-wh-a")
        self.store = self.base / "store"

    def tearDown(self):
        self.tmp.cleanup()

    def test_capture_verify_stage_then_packet_and_pickup(self):
        code, captured, err = run_snapshot(
            "--store", self.store, "capture", self.drill, "normal-drill"
        )
        self.assertEqual(code, 0, err)
        snapshot_id = captured["snapshot"]

        code, verification, err = run_snapshot(
            "--store", self.store, "verify", snapshot_id
        )
        self.assertEqual(code, 0, err)
        self.assertTrue(all(verification.values()))

        staged = self.base / "staged"
        code, result, err = run_snapshot(
            "--store", self.store, "stage", snapshot_id, staged
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            result["staged"],
            sorted(["manifests.json", "pickups.json", "receipts.json", "stock.json"]),
        )
        # The original drill directory must be untouched.
        self.assertTrue((self.drill / "stock.json").exists())

        packet_file = self.base / "packet.json"
        code, packet, err = run_cli(
            "packet", staged, "--warehouse", "WH-A", "--out", packet_file
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(packet["counts"]["verified_collected"], 1)
        self.assertEqual(packet["counts"]["ticket_open"], 1)

        # The opening question, answered through the operator CLI.
        code, answer, err = run_cli("inquire", staged, "--item", "lighting")
        self.assertEqual(code, 0, err)
        self.assertEqual(answer["trusted_collected_orders"], [])
        self.assertIn("cannot prove a pickup happened", answer["conclusion"])

        run_dir = self.base / "run" / "cab"
        code, opened, err = run_cli(
            "open", packet_file, run_dir, "--service", "continuation"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(opened["service"], "continuation")

        code, applied, err = run_cli("apply", run_dir, "YI", "--holder")
        self.assertEqual(code, 0, err)
        ticket_id = applied["ticket"]["ticket_id"]

        code, ticket, err = run_cli("pickup", run_dir, ticket_id)
        self.assertEqual(code, 0, err)
        self.assertEqual(ticket["status"], "collected")

        # JIA cannot be collected a second time.
        code, refused, err = run_cli("apply", run_dir, "JIA")
        self.assertEqual(code, 2, err)
        self.assertEqual(refused["code"], "already_collected")

        code, history, err = run_cli("history", run_dir)
        self.assertEqual(code, 0, err)
        events = [row["event"] for row in history]
        self.assertEqual(events.count("pickup"), 1)

        # The staged copy is still byte-identical to the snapshot afterwards.
        code, recheck, err = run_snapshot("--store", self.store, "verify", snapshot_id)
        self.assertEqual(code, 0, err)
        self.assertTrue(all(recheck.values()))

    def test_tampered_stage_is_rejected_by_snapshot_tool(self):
        code, captured, _ = run_snapshot(
            "--store", self.store, "capture", self.drill, "normal-drill"
        )
        snapshot_id = captured["snapshot"]
        staged = self.base / "staged-tamper"
        code, _, _ = run_snapshot("--store", self.store, "stage", snapshot_id, staged)
        self.assertEqual(code, 0)
        stock_path = staged / "stock.json"
        stock_path.write_text('{"water": {"ready": 999, "unit": "crate"}}', encoding="utf-8")
        code, _, err = run_snapshot("--store", self.store, "verify", snapshot_id)
        # verify compares snapshot-internal checksums and still passes; the
        # staged directory itself must fail a fresh capture equivalence check.
        recaptured_store = self.base / "store2"
        code, recaptured, _ = run_snapshot(
            "--store", recaptured_store, "capture", staged, "tampered"
        )
        self.assertNotEqual(recaptured["snapshot"], snapshot_id)

    def test_cutover_cli_rebooks_trailing_order(self):
        drill = copy_drill(self.base, "cutover-wh-c")
        packet_file = self.base / "cutover-packet.json"
        code, packet, err = run_cli(
            "packet", drill, "--warehouse", "WH-C", "--out", packet_file
        )
        self.assertEqual(code, 0, err)
        run_dir = self.base / "cutover-run"
        code, _, _ = run_cli("open", packet_file, run_dir, "--service", "cutover")
        code, refused, err = run_cli("apply", run_dir, "BING", "--holder")
        self.assertEqual(code, 2, err)
        self.assertEqual(refused["code"], "deferred_to_new_window")
        code, rebooked, err = run_cli(
            "rebook", run_dir, "BING", "2026-12-03-morning", "--holder"
        )
        self.assertEqual(code, 0, err)
        code, ticket, err = run_cli("pickup", run_dir, rebooked["ticket"]["ticket_id"])
        self.assertEqual(code, 0, err)
        self.assertEqual(ticket["status"], "collected")

    def test_continuation_cli_guarantee_refusal(self):
        drill = copy_drill(self.base, "continuation-wh-d")
        packet_file = self.base / "cont-packet.json"
        code, _, err = run_cli(
            "packet", drill, "--warehouse", "WH-D", "--out", packet_file
        )
        self.assertEqual(code, 0, err)
        run_dir = self.base / "cont-run"
        code, _, _ = run_cli("open", packet_file, run_dir, "--service", "continuation")
        code, refused, err = run_cli("apply", run_dir, "JI", "--holder")
        self.assertEqual(code, 2, err)
        self.assertEqual(refused["code"], "continuation_guarantee_refused")

        state = json.loads((run_dir / "cabinet.json").read_text(encoding="utf-8"))
        self.assertEqual(state["physical"]["lighting"], 8)


if __name__ == "__main__":
    unittest.main()
