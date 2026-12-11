"""Read YAML files once per change (D-147).

Config and map files are read many times per answer (economy rules 66 times in one report); parsing YAML in Python is
slow. The parsed contents are kept per file and used again while the file's modification time and size are unchanged,
so an edit is picked up at the next read. Every caller gets its own deep copy, so no caller can change the kept copy.
"""

from __future__ import annotations

import copy
import threading
from pathlib import Path
from typing import Any

import yaml

_LOCK = threading.Lock()
_KEPT: dict[str, tuple[int, int, Any]] = {}  # path -> (mtime_ns, size, parsed contents)


def load_yaml(path: Path) -> Any:
    """`yaml.safe_load` of the file's text (UTF-8), from the kept copy when the file has not changed.

    Raises OSError like `read_text` and yaml.YAMLError like `safe_load`; failures are not kept."""
    st = path.stat()
    key = str(path)
    with _LOCK:
        kept = _KEPT.get(key)
    if kept is not None and kept[0] == st.st_mtime_ns and kept[1] == st.st_size:
        return copy.deepcopy(kept[2])
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    with _LOCK:
        _KEPT[key] = (st.st_mtime_ns, st.st_size, data)
    return copy.deepcopy(data)


def clear() -> None:
    with _LOCK:
        _KEPT.clear()
