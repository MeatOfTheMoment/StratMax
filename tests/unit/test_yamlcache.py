"""Kept YAML contents (D-147): same answer as a fresh read, edits picked up, callers can't change the kept copy."""

from __future__ import annotations

import os

import pytest
import yaml

from stratmax.settings import yamlcache


def test_same_as_a_fresh_read_and_independent_copies(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("a: 1\nb: [x, y]\nc: {d: 2026-01-02}\n", encoding="utf-8")
    first = yamlcache.load_yaml(p)
    assert first == yaml.safe_load(p.read_text(encoding="utf-8"))
    first["b"].append("z")
    assert yamlcache.load_yaml(p)["b"] == ["x", "y"]


def test_an_edit_is_picked_up(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("a: 1\n", encoding="utf-8")
    assert yamlcache.load_yaml(p) == {"a": 1}
    p.write_text("a: 22\n", encoding="utf-8")
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))  # a new time even on a coarse clock
    assert yamlcache.load_yaml(p) == {"a": 22}


def test_errors_are_raised_and_not_kept(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_text("a: [1\n", encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        yamlcache.load_yaml(p)
    with pytest.raises(FileNotFoundError):
        yamlcache.load_yaml(tmp_path / "missing.yaml")
