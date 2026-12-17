"""Where run-to-run state lives.

Big, fast-changing state (seen job ids etc.) lives in `state-cache/`, which the
workflows carry between runs with actions/cache instead of committing it to
git (it would bloat the repo by megabytes every 10 minutes). `state/` in git
holds the starting copy and a snapshot of the board list for reading.
If the cache is ever lost, boards are simply re-recorded silently.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "state"
STATE = ROOT / "state-cache"


def _init() -> None:
    STATE.mkdir(exist_ok=True)
    for f in SEED.glob("*.json"):
        if not (STATE / f.name).exists():
            shutil.copy(f, STATE / f.name)


_init()


def load(name: str, default):
    p = STATE / name
    return json.loads(p.read_text()) if p.exists() else default


def save(name: str, obj) -> None:
    (STATE / name).write_text(json.dumps(obj, separators=(",", ":"), sort_keys=True))


def snapshot(name: str) -> None:
    """Copy a state file into git-tracked state/ (readable copy)."""
    obj = load(name, None)
    if obj is not None:
        (SEED / name).write_text(json.dumps(obj, indent=1, sort_keys=True))
