"""File helpers: hashing and storing compressed originals (D-021: every original is kept)."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from compression import zstd
from pathlib import Path

CHUNK = 4 << 20


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def store_compressed(src: Path, dest: Path, level: int, workers: int) -> int:
    """Write `src` zstd-compressed to `dest` atomically. Returns the stored size. Existing copies are kept."""
    if dest.exists():
        return dest.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.part")
    opts = {zstd.CompressionParameter.compression_level: level}
    if workers:
        opts[zstd.CompressionParameter.nb_workers] = workers
    try:
        try:
            out = zstd.open(tmp, "wb", options=opts)
        except zstd.ZstdError:  # library built without threads: compress single-threaded
            out = zstd.open(tmp, "wb", options={zstd.CompressionParameter.compression_level: level})
        with src.open("rb") as fi, out:
            shutil.copyfileobj(fi, out, CHUNK)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest.stat().st_size


def restore_compressed(src: Path, dest: Path) -> None:
    with zstd.open(src, "rb") as fi, dest.open("xb") as fo:
        shutil.copyfileobj(fi, fo, CHUNK)
