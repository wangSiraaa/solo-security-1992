"""Command line entry point for recovery-desk and cabinet-post operations.

Examples
--------
python3 -m relief.cli packet ./staged-drill --as-of 2026-11-30T20:00 \
    --warehouse WH-A --out packet.json
python3 -m relief.cli inquire ./staged-drill --item lighting
python3 -m relief.cli open ./packet.json ./run/cabinet --service cutover
python3 -m relief.cli apply ./run/cabinet R02 --holder
python3 -m relief.cli pickup ./run/cabinet T0001
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .cabinet import Cabinet, CabinetError
from .recovery import build_packet, inquiry


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _read_json(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    packet_p = sub.add_parser("packet", help="build a cabinet-opening packet")
    packet_p.add_argument("staged_dir")
    packet_p.add_argument("--as-of", dest="as_of")
    packet_p.add_argument("--warehouse")
    packet_p.add_argument("--out")

    inquire_p = sub.add_parser("inquire", help="answer an item question from evidence")
    inquire_p.add_argument("staged_dir")
    inquire_p.add_argument("--item", required=True)
    inquire_p.add_argument("--as-of", dest="as_of")
    inquire_p.add_argument("--warehouse")

    open_p = sub.add_parser("open", help="open a cabinet post from a packet")
    open_p.add_argument("packet")
    open_p.add_argument("state_dir")
    open_p.add_argument("--service", required=True, choices=["cutover", "continuation"])

    apply_p = sub.add_parser("apply", help="submit a pickup application")
    apply_p.add_argument("state_dir")
    apply_p.add_argument("order")
    apply_p.add_argument("--holder", action="store_true")
    apply_p.add_argument("--window")

    pickup_p = sub.add_parser("pickup", help="hand over goods against a ticket")
    pickup_p.add_argument("state_dir")
    pickup_p.add_argument("ticket")
    pickup_p.add_argument("--no-holder", action="store_true")

    arrival_p = sub.add_parser("arrival", help="register physical arrival")
    arrival_p.add_argument("state_dir")
    arrival_p.add_argument("item")
    arrival_p.add_argument("units", type=int)
    arrival_p.add_argument("--reference")

    return_p = sub.add_parser("return", help="return recovered goods to stock")
    return_p.add_argument("state_dir")
    return_p.add_argument("item")
    return_p.add_argument("units", type=int)
    return_p.add_argument("--order")

    rebook_p = sub.add_parser("rebook", help="re-book a trailing order into a new window")
    rebook_p.add_argument("state_dir")
    rebook_p.add_argument("order")
    rebook_p.add_argument("window")
    rebook_p.add_argument("--holder", action="store_true")

    reissue_p = sub.add_parser("reissue", help="reissue a lost ticket")
    reissue_p.add_argument("state_dir")
    reissue_p.add_argument("order")
    reissue_p.add_argument("--holder", action="store_true")

    lost_p = sub.add_parser("lost", help="report an active ticket as lost")
    lost_p.add_argument("state_dir")
    lost_p.add_argument("ticket")

    note_p = sub.add_parser("note", help="file the re-openable responsibility note")
    note_p.add_argument("state_dir")
    note_p.add_argument("text")

    history_p = sub.add_parser("history", help="print the append-only history")
    history_p.add_argument("state_dir")

    args = parser.parse_args(argv)

    try:
        if args.command == "packet":
            result = build_packet(args.staged_dir, as_of=args.as_of, warehouse=args.warehouse)
            if args.out:
                Path(args.out).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8",
                )
            _print(result)
            return 0

        if args.command == "inquire":
            packet = build_packet(args.staged_dir, as_of=args.as_of, warehouse=args.warehouse)
            _print(inquiry(packet, args.item))
            return 0

        if args.command == "open":
            packet = _read_json(args.packet)
            cabinet = Cabinet(args.state_dir, packet, args.service, packet_file=args.packet)
            _print({"opened": cabinet.state_dir.name, "service": args.service})
            return 0

        cabinet = _open_existing(args)
        if args.command == "apply":
            _print(
                cabinet.apply_for_pickup(
                    args.order, holder_confirmed=args.holder, window=args.window
                )
            )
        elif args.command == "pickup":
            _print(cabinet.pickup(args.ticket, holder_confirmed=not args.no_holder))
        elif args.command == "arrival":
            _print(cabinet.record_arrival(args.item, args.units, reference=args.reference))
        elif args.command == "return":
            _print(
                cabinet.return_to_stock(
                    args.item, args.units, order_id=args.order, reference=None
                )
            )
        elif args.command == "rebook":
            _print(cabinet.rebook(args.order, args.window, holder_confirmed=args.holder))
        elif args.command == "reissue":
            _print(cabinet.reissue_lost_ticket(args.order, holder_confirmed=args.holder))
        elif args.command == "lost":
            _print(cabinet.report_lost_ticket(args.ticket))
        elif args.command == "note":
            _print(cabinet.file_responsibility_note(args.text))
        elif args.command == "history":
            _print(cabinet.history())
        return 0
    except CabinetError as exc:
        _print({"refused": True, "code": exc.code, "message": str(exc)})
        return 2


def _open_existing(args):
    state_path = Path(args.state_dir) / "cabinet.json"
    state = _read_json(state_path)
    packet_file = state.get("packet_file") or str(Path(args.state_dir).parent / "packet.json")
    packet = _read_json(packet_file)
    return Cabinet(args.state_dir, packet, state["service"], packet_file=packet_file)


if __name__ == "__main__":
    raise SystemExit(main())
