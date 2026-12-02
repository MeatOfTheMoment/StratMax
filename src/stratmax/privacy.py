"""One redaction pass for everything leaving StratMax through MCP (CLAUDE.md privacy rules, D-012).

Phase 2 has no team notes yet; this pass already runs on every MCP response so Phase 3 only has to mark private
data, never to remember to filter it: any dict with `"private": true` or `"share_with_ai": false` is removed, and
keys starting with `_private` are dropped.
"""

from __future__ import annotations

from typing import Any


def redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        if obj.get("private") is True or obj.get("share_with_ai") is False:
            return None
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.startswith("_private"):
                continue
            r = redact(v)
            if r is None and isinstance(v, dict):
                continue
            out[k] = r
        return out
    if isinstance(obj, list):
        out_list = []
        for v in obj:
            r = redact(v)
            if r is None and isinstance(v, dict):
                continue
            out_list.append(r)
        return out_list
    return obj
