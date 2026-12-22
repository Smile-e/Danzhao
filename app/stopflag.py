from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional


_STOP_EVENT = threading.Event()
_STOP_FILE: Optional[Path] = None


def bind_stop_file(path: Optional[Path]) -> None:
    global _STOP_FILE
    _STOP_FILE = Path(path) if path is not None else None


def request_stop() -> None:
    _STOP_EVENT.set()


def reset() -> None:
    global _STOP_FILE
    _STOP_EVENT.clear()
    _STOP_FILE = None


def is_stop_requested() -> bool:
    if _STOP_EVENT.is_set():
        return True
    if _STOP_FILE is not None:
        try:
            if _STOP_FILE.exists():
                _STOP_EVENT.set()
                return True
        except OSError:
            pass
    return False
