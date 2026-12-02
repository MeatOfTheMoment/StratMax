"""Safe unpacking of compressed demos and archives.

Downloaded files are untrusted. Rules (ARCHITECTURE.md section 4, D-018):
- the file type is decided from its first bytes, never from its name;
- every archive entry name is checked before anything is extracted; an archive with an absolute path, a drive
  letter, a UNC path, a `..` part, a reserved Windows name, a symlink, a device entry or an encrypted entry is
  refused as a whole;
- archive paths are never used for output: each kept `.dem` is written as `<index>_<safe name>` into a fresh
  temporary folder;
- the bytes actually written are counted while streaming, so lying size headers cannot exceed the limit;
- only `.dem` files are kept; compressed files and archives inside an archive are unpacked up to `max_nesting`.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from compression import zstd
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

CHUNK = 4 << 20
DEM_MAGIC = b"PBDEMS2\x00"

MAGICS: list[tuple[bytes, str]] = [
    (DEM_MAGIC, "dem"),
    (b"\x1f\x8b", "gz"),
    (b"BZh", "bz2"),
    (b"\xfd7zXZ\x00", "xz"),
    (b"\x28\xb5\x2f\xfd", "zst"),
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),  # empty zip
    (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
]
STREAM_KINDS = {"gz", "bz2", "xz", "zst"}
ARCHIVE_KINDS = {"zip", "rar", "7z"}
INGESTIBLE_SUFFIXES = {".dem", ".gz", ".bz2", ".xz", ".zst", ".zip", ".rar", ".7z"}

_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]|conin\$|conout\$)(\..*)?$", re.IGNORECASE)
_DRIVE = re.compile(r"^[A-Za-z]:")
_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_GLOB_CHARS = set("*?[]\\")


class UnsafeArchive(Exception):
    """The archive breaks a safety rule and was refused as a whole."""


class LimitExceeded(UnsafeArchive):
    """The archive would unpack to more data or more files than the configured limits."""


class UnsupportedFile(Exception):
    """Not a CS2 demo, compressed demo or supported archive."""


@dataclass(frozen=True)
class Limits:
    max_total_bytes: int = 8 * 1024**3
    max_entries: int = 64
    max_nesting: int = 1


@dataclass
class ExtractedDemo:
    path: Path
    original_name: str
    entry_mtime: datetime | None = None


@dataclass
class UnpackResult:
    kind: str
    demos: list[ExtractedDemo] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def sniff(path: Path) -> str:
    with path.open("rb") as fh:
        head = fh.read(16)
    for magic, kind in MAGICS:
        if head.startswith(magic):
            return kind
    raise UnsupportedFile(f"{path.name}: not a CS2 demo or a supported archive/compressed file")


def check_member_name(name: str) -> str:
    """Return the normalized entry name, or raise UnsafeArchive."""
    if not name or "\x00" in name:
        raise UnsafeArchive("entry with an empty name or a NUL character")
    norm = name.replace("\\", "/")
    if norm.startswith("/") or _DRIVE.match(norm) or norm.startswith("//"):
        raise UnsafeArchive(f"entry with an absolute path: {name!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts:
        raise UnsafeArchive(f"entry without a file name: {name!r}")
    for part in parts:
        if part == "..":
            raise UnsafeArchive(f"entry that climbs out of the folder: {name!r}")
        if _RESERVED.match(part):
            raise UnsafeArchive(f"entry with a reserved Windows name: {name!r}")
        if part != part.rstrip(" ."):
            raise UnsafeArchive(f"entry ending in a dot or space: {name!r}")
        if ":" in part:
            raise UnsafeArchive(f"entry with a colon (alternate data stream): {name!r}")
    return "/".join(parts)


def safe_output_name(index: int, member_name: str) -> str:
    base = PurePosixPath(member_name).name
    stem = _SAFE_CHARS.sub("_", base).strip("._") or "demo"
    return f"{index:02d}_{stem[:120]}"


class _Budget:
    def __init__(self, limits: Limits):
        self.limits = limits
        self.bytes = 0
        self.entries = 0

    def add_entry(self) -> None:
        self.entries += 1
        if self.entries > self.limits.max_entries:
            raise LimitExceeded(f"more than {self.limits.max_entries} files in the archive")

    def add_bytes(self, n: int) -> None:
        self.bytes += n
        if self.bytes > self.limits.max_total_bytes:
            raise LimitExceeded(f"unpacks to more than {self.limits.max_total_bytes / 1024**3:.1f} GB")


def _copy_capped(src: BinaryIO, dst: Path, budget: _Budget) -> int:
    n = 0
    try:
        with dst.open("xb") as out:
            while chunk := src.read(CHUNK):
                budget.add_bytes(len(chunk))
                out.write(chunk)
                n += len(chunk)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return n


# Openers for single compressed streams; the caller uses each one in a `with` block.
_STREAM_OPENERS: dict[str, Callable[[Path], BinaryIO]] = {
    "gz": lambda p: gzip.open(p, "rb"),  # noqa: SIM115
    "bz2": lambda p: bz2.open(p, "rb"),  # noqa: SIM115
    "xz": lambda p: lzma.open(p, "rb"),  # noqa: SIM115
    "zst": lambda p: zstd.open(p, "rb"),
}


def default_rar_tool() -> str | None:
    if os.name == "nt":
        cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
        return str(cand) if cand.is_file() else None
    return shutil.which("bsdtar") or shutil.which("unrar")


class Unpacker:
    def __init__(self, limits: Limits, workdir: Path, rar_tool: str | None = None):
        self.limits = limits
        self.workdir = workdir
        self.rar_tool = rar_tool if rar_tool not in (None, "auto") else default_rar_tool()
        self.budget = _Budget(limits)
        self._index = 0

    def unpack(self, path: Path) -> UnpackResult:
        kind = sniff(path)
        result = UnpackResult(kind=kind)
        self._unpack_into(path, path.name, kind, depth=0, result=result, entry_mtime=None)
        return result

    # --- dispatch -------------------------------------------------------------------------------------------
    def _next_name(self, member: str) -> Path:
        self._index += 1
        return self.workdir / safe_output_name(self._index, member)

    def _unpack_into(
        self, path: Path, name: str, kind: str, depth: int, result: UnpackResult, entry_mtime: datetime | None
    ) -> None:
        if kind == "dem":
            result.demos.append(ExtractedDemo(path, name, entry_mtime))
        elif kind in STREAM_KINDS:
            self._unpack_stream(path, name, kind, depth, result, entry_mtime)
        elif kind == "zip":
            self._unpack_zip(path, depth, result)
        elif kind == "rar":
            self._unpack_rar(path, depth, result)
        elif kind == "7z":
            self._unpack_7z(path, depth, result)
        else:  # pragma: no cover - sniff only returns known kinds
            raise UnsupportedFile(name)

    def _handle_extracted(
        self, out: Path, member: str, depth: int, result: UnpackResult, entry_mtime: datetime | None
    ) -> None:
        kind = sniff(out)
        if kind == "dem":
            result.demos.append(ExtractedDemo(out, PurePosixPath(member).name, entry_mtime))
            return
        if depth + 1 > self.limits.max_nesting:
            out.unlink(missing_ok=True)
            result.skipped.append(f"{member} (nested {kind} deeper than max_nesting)")
            return
        self._unpack_into(out, PurePosixPath(member).name, kind, depth + 1, result, entry_mtime)
        out.unlink(missing_ok=True)

    # --- single compressed stream ----------------------------------------------------------------------------
    def _unpack_stream(
        self, path: Path, name: str, kind: str, depth: int, result: UnpackResult, entry_mtime: datetime | None
    ) -> None:
        inner_name = name[: -len(Path(name).suffix)] if Path(name).suffix else name
        out = self._next_name(inner_name or "demo")
        self.budget.add_entry()
        try:
            with _STREAM_OPENERS[kind](path) as src:
                _copy_capped(src, out, self.budget)
        except (OSError, EOFError, lzma.LZMAError, zstd.ZstdError) as exc:
            out.unlink(missing_ok=True)
            raise UnsafeArchive(f"{name}: damaged {kind} file ({exc})") from exc
        try:
            kind_inner = sniff(out)
        except UnsupportedFile:
            out.unlink(missing_ok=True)
            result.skipped.append(f"{inner_name} (not a demo)")
            return
        if kind_inner == "dem":
            result.demos.append(ExtractedDemo(out, inner_name, entry_mtime))
        elif depth + 1 > self.limits.max_nesting:
            out.unlink(missing_ok=True)
            result.skipped.append(f"{inner_name} (nested {kind_inner} deeper than max_nesting)")
        else:
            self._unpack_into(out, inner_name, kind_inner, depth + 1, result, entry_mtime)
            out.unlink(missing_ok=True)

    # --- zip ------------------------------------------------------------------------------------------------
    def _unpack_zip(self, path: Path, depth: int, result: UnpackResult) -> None:
        try:
            zf = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise UnsafeArchive(f"{path.name}: damaged zip ({exc})") from exc
        with zf:
            infos = zf.infolist()
            wanted = []
            for info in infos:
                name = check_member_name(info.filename)
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and (stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode)):
                    raise UnsafeArchive(f"{path.name}: entry {info.filename!r} is a link or device")
                if info.flag_bits & 0x1:
                    raise UnsafeArchive(f"{path.name}: entry {info.filename!r} is encrypted")
                if info.is_dir():
                    continue
                if not _wanted_member(name):
                    result.skipped.append(name)
                    continue
                wanted.append((info, name))
            self._precheck(wanted, lambda i: i.file_size)
            for info, name in wanted:
                self.budget.add_entry()
                out = self._next_name(name)
                mtime = _dt(*info.date_time)
                try:
                    with zf.open(info) as src:
                        _copy_capped(src, out, self.budget)
                except NotImplementedError as exc:  # e.g. Deflate64 or LZMA zips from some tools
                    out.unlink(missing_ok=True)
                    raise UnsupportedFile(
                        f"{path.name}: {info.filename!r} uses a zip compression method StratMax cannot read "
                        f"(method {info.compress_type}). Give the demo itself, or zip it with Windows' "
                        "'Compress to ZIP file' or 7-Zip's Deflate setting."
                    ) from exc
                self._handle_extracted(out, name, depth, result, mtime)

    # --- rar (listed with rarfile, streamed through tar.exe/bsdtar) ------------------------------------------------
    def _unpack_rar(self, path: Path, depth: int, result: UnpackResult) -> None:
        import rarfile

        if not self.rar_tool:
            raise UnsupportedFile("No program to read .rar files was found (Windows tar.exe or bsdtar).")
        try:
            rf = rarfile.RarFile(str(path))
        except rarfile.Error as exc:
            raise UnsafeArchive(f"{path.name}: damaged rar ({exc})") from exc
        with rf:
            wanted = []
            for info in rf.infolist():
                name = check_member_name(info.filename)
                if info.is_symlink():
                    raise UnsafeArchive(f"{path.name}: entry {info.filename!r} is a link")
                if info.needs_password():
                    raise UnsafeArchive(f"{path.name}: entry {info.filename!r} is encrypted")
                if info.is_dir():
                    continue
                if not _wanted_member(name):
                    result.skipped.append(name)
                    continue
                if name.startswith("-") or any(c in _GLOB_CHARS for c in info.filename):
                    raise UnsafeArchive(f"{path.name}: entry name {info.filename!r} cannot be extracted safely")
                wanted.append((info, name))
            self._precheck(wanted, lambda i: i.file_size)
            for info, name in wanted:
                self.budget.add_entry()
                out = self._next_name(name)
                mtime = info.mtime.astimezone(UTC).replace(tzinfo=None) if info.mtime else _dt(*info.date_time)
                with _stream_rar_member(self.rar_tool, path, info.filename) as src:
                    _copy_capped(src, out, self.budget)
                if out.stat().st_size != info.file_size:
                    out.unlink(missing_ok=True)
                    raise UnsafeArchive(f"{path.name}: {info.filename!r} did not unpack to its stated size")
                self._handle_extracted(out, name, depth, result, mtime)

    # --- 7z -------------------------------------------------------------------------------------------------
    def _unpack_7z(self, path: Path, depth: int, result: UnpackResult) -> None:
        import py7zr

        try:
            archive = py7zr.SevenZipFile(path, mode="r")
        except (py7zr.Bad7zFile, OSError) as exc:
            raise UnsafeArchive(f"{path.name}: damaged 7z ({exc})") from exc
        with archive:
            if archive.needs_password():
                raise UnsafeArchive(f"{path.name}: encrypted 7z")
            wanted = []
            for info in archive.list():
                name = check_member_name(info.filename)
                if getattr(info, "is_symlink", False) or getattr(info, "is_junction", False):
                    raise UnsafeArchive(f"{path.name}: entry {info.filename!r} is a link")
                if info.is_directory:
                    continue
                if not _wanted_member(name):
                    result.skipped.append(name)
                    continue
                wanted.append((info, name))
            self._precheck(wanted, lambda i: i.uncompressed or 0)
            if not wanted:
                return
            stage = Path(tempfile.mkdtemp(prefix="7z-", dir=self.workdir))
            try:
                archive.extract(path=stage, targets=[i.filename for i, _ in wanted])
                stage_real = stage.resolve()
                for info, name in wanted:
                    src = (stage / name).resolve()
                    if not src.is_relative_to(stage_real) or not src.is_file() or src.is_symlink():
                        raise UnsafeArchive(f"{path.name}: {info.filename!r} did not extract as a plain file")
                    self.budget.add_entry()
                    self.budget.add_bytes(src.stat().st_size)
                    out = self._next_name(name)
                    os.replace(src, out)
                    mtime = info.creationtime.replace(tzinfo=None) if getattr(info, "creationtime", None) else None
                    self._handle_extracted(out, name, depth, result, mtime)
            finally:
                shutil.rmtree(stage, ignore_errors=True)

    def _precheck(self, wanted: list, size_of: Callable) -> None:
        if len(wanted) + self.budget.entries > self.limits.max_entries:
            raise LimitExceeded(f"more than {self.limits.max_entries} files in the archive")
        declared = sum(int(size_of(i)) for i, _ in wanted)
        if declared + self.budget.bytes > self.limits.max_total_bytes:
            raise LimitExceeded(f"unpacks to more than {self.limits.max_total_bytes / 1024**3:.1f} GB")


def _wanted_member(name: str) -> bool:
    lower = name.lower()
    return any(lower.endswith(s) for s in INGESTIBLE_SUFFIXES) and not lower.endswith("/")


def _dt(y: int, mo: int, d: int, h: int, mi: int, s: int) -> datetime | None:
    try:
        return datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


@contextmanager
def _stream_rar_member(tool: str, archive: Path, member: str) -> Iterator[BinaryIO]:
    """Stream one member's bytes from the rar via `tar -x -O` (fixed argument list, no shell)."""
    proc = subprocess.Popen(
        [tool, "-x", "-O", "-f", str(archive), member],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
    )
    assert proc.stdout is not None and proc.stderr is not None
    failed = False
    try:
        yield proc.stdout
    except BaseException:
        failed = True
        raise
    finally:
        if failed and proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        err = proc.stderr.read()
        proc.stderr.close()
        rc = proc.wait()
        if not failed and rc != 0:
            msg = err.decode("utf-8", "replace").strip()[:300]
            raise UnsafeArchive(f"{archive.name}: could not unpack {member!r} ({msg or rc})")
