"""Shared helpers for the drill test-suite."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRILLS = ROOT / "drills"


def write_stage(base, name, payload):
    stage = Path(base) / name
    stage.mkdir(parents=True, exist_ok=True)
    for filename, value in payload.items():
        (stage / filename).write_text(
            json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    return stage


def copy_drill(base, drill):
    source = DRILLS / drill
    target = Path(base) / drill
    shutil.copytree(source, target)
    return target


def run_cli(*args):
    """Run the relief CLI as a subprocess, mirroring real operator usage."""
    proc = subprocess.run(
        [sys.executable, "-m", "relief.cli", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, payload, proc.stderr


def run_snapshot(*args):
    proc = subprocess.run(
        [sys.executable, "snapshot.py", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    return proc.returncode, payload, proc.stderr
