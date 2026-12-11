"""Documents the AI makes (D-138): Markdown in, a PDF in `data/exports/ai/` out.

The owner allowed the chat to create files, limited to new files in that one folder: `make_document` never
overwrites, deletes or changes anything else. Markdown is turned into HTML with raw HTML switched off (so a document
can't carry scripts or remote content), then Microsoft Edge, which every Windows PC has, prints it to PDF in the
background with a throwaway profile. Without Edge the HTML page is kept instead and the result says so.
"""

from __future__ import annotations

import base64
import html
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from stratmax.services.analysis import AnalysisError
from stratmax.services.core import App

MAX_CHARS = 100_000
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,120}\.(pdf|html)")
EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
CSS = """
body{font:11pt/1.45 "Segoe UI",system-ui,sans-serif;color:#111;margin:0}
h1{font-size:20pt;margin:0 0 2pt} h2{font-size:14pt;margin:16pt 0 4pt;border-bottom:1px solid #ccc}
h3{font-size:12pt;margin:12pt 0 3pt} p{margin:5pt 0} ul,ol{margin:4pt 0;padding-left:18pt} li{margin:2pt 0}
table{border-collapse:collapse;margin:6pt 0;font-size:10pt} th{background:#eef2f7;text-align:left}
th,td{border:1px solid #c9d1db;padding:3pt 7pt} code{font-family:Consolas,monospace;font-size:10pt}
blockquote{border-left:3pt solid #c9d1db;margin:6pt 0;padding:0 8pt;color:#444} a{color:#1a4c8a}
.byline{color:#666;font-size:9pt;margin-bottom:12pt} tr,li,h2,h3{break-inside:avoid} h2,h3{break-after:avoid}
@page{size:A4;margin:16mm 15mm}
figure{margin:8pt 0;break-inside:avoid} figure img{max-width:100%;max-height:120mm;border:1px solid #c9d1db}
figcaption{font-size:9pt;color:#555}
"""
CLIP = re.compile(r"clip:([A-Za-z0-9_-]+\.gif)")
MAX_CLIP_BYTES = 12_000_000


def folder(app: App) -> Path:
    return Path(app.layout.root) / "exports" / "ai"


def to_html(title: str, markdown: str, when: str | None = None, clip: Callable[[str], str | None] | None = None) -> str:
    """The document as a self-contained HTML page (pure). Raw HTML in the Markdown is shown as text.

    Images: only `![caption](clip:NAME.gif)` (D-145); `clip(NAME)` gives the clip as a data: URL (or None when there
    is no such clip). Any other image becomes its caption text: no remote images, no paths."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")
    # links: web pages only (no file:, javascript:, data:); images: clip: names, resolved below
    md.validateLink = lambda url: url.lower().startswith(("https://", "http://", "clip:"))

    def image(_self, tokens, idx, options, env):
        t = tokens[idx]
        src = t.attrGet("src") or ""
        cap = html.escape(t.content or "")
        m = CLIP.fullmatch(src)
        data = clip(m.group(1)) if (m and clip) else None
        if not data:
            return f"<em>[{cap or 'image'}: {'no such clip' if m else 'only StratMax clips can be shown'}]</em>"
        note = "first frame of the clip; the animated GIF is " + html.escape(m.group(1)) + " in exports/clips"
        return (
            f'<figure><img src="{data}" alt="{cap}"><figcaption>{cap}{" · " if cap else ""}{note}</figcaption></figure>'
        )

    md.add_render_rule("image", image)

    def link_open(self, tokens, idx, options, env):
        href = tokens[idx].attrGet("href") or ""
        if href.lower().startswith("clip:"):  # a clip: link is not a web page
            tokens[idx].attrs.pop("href", None)
        return self.renderToken(tokens, idx, options, env)

    md.add_render_rule("link_open", link_open)
    body = md.render(markdown)
    t = html.escape(title)
    by = html.escape(f"Made with StratMax{', ' + when if when else ''}")
    return (
        f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{t}</title>'
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
        f'img-src data:">'
        f'<style>{CSS}</style></head><body><h1>{t}</h1><div class="byline">{by}</div>{body}</body></html>'
    )


def file_stem(title: str) -> str:
    """A safe file name from the title (pure)."""
    s = re.sub(r"[^A-Za-z0-9 ._()-]+", " ", title).strip(" .")
    s = re.sub(r"\s+", " ", s)[:80].strip(" .")
    return s or "StratMax document"


def edge() -> str | None:
    for p in EDGE_PATHS:
        if Path(p).is_file():
            return p
    return shutil.which("msedge")


def _print_pdf(exe: str, page: Path, out: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="stratmax-edge-") as prof:
        args = [
            exe,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--disable-extensions",
            "--no-pdf-header-footer",
            f"--user-data-dir={prof}",
            f"--print-to-pdf={out}",
            page.as_uri(),
        ]
        subprocess.run(args, capture_output=True, timeout=90, check=False)


def make_document(app: App, title: str, content: str) -> dict[str, Any]:
    title = " ".join(str(title or "").split())[:120]
    content = str(content or "")
    if not title:
        raise AnalysisError("give the document a title")
    if not content.strip():
        raise AnalysisError("the document has no content")
    if len(content) > MAX_CHARS:
        raise AnalysisError(f"keep a document under {MAX_CHARS:,} characters")
    out_dir = folder(app)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{file_stem(title)} {time.strftime('%Y-%m-%d %H%M')}"
    n, base = 1, stem
    while (out_dir / f"{stem}.pdf").exists() or (out_dir / f"{stem}.html").exists():  # never overwrite
        n += 1
        stem = f"{base} ({n})"
    page = to_html(title, content, time.strftime("%d %b %Y %H:%M"), lambda n: clip_data(app, n))
    exe = edge()
    if exe:
        with tempfile.TemporaryDirectory(prefix="stratmax-doc-") as tmp:
            src = Path(tmp) / "doc.html"
            src.write_text(page, encoding="utf-8")
            pdf = out_dir / f"{stem}.pdf"
            try:
                _print_pdf(exe, src, pdf)
            except OSError, subprocess.TimeoutExpired:
                pdf.unlink(missing_ok=True)
            if pdf.is_file() and pdf.stat().st_size > 0:
                return {
                    "file": pdf.name,
                    "kind": "pdf",
                    "folder": str(out_dir),
                    "notes": ["saved as a new file; the Ask page shows it with Open and Show in folder"],
                }
    keep = out_dir / f"{stem}.html"
    keep.write_text(page, encoding="utf-8")
    return {
        "file": keep.name,
        "kind": "html",
        "folder": str(out_dir),
        "notes": ["Microsoft Edge could not make the PDF, so the page was saved instead: open it and print to PDF"],
    }


def clip_data(app: App, name: str) -> str | None:
    """A clip from data/exports/clips (by name only) as a data: URL, or None."""
    if not CLIP.fullmatch(f"clip:{name}"):
        return None
    from stratmax.services.clips import folder as clips_folder

    p = clips_folder(app) / name
    if not p.is_file() or p.stat().st_size > MAX_CLIP_BYTES:
        return None
    return "data:image/gif;base64," + base64.b64encode(p.read_bytes()).decode("ascii")


def path_of(app: App, name: str) -> Path | None:
    """A file `make_document` made, by its name only (no paths), or None."""
    if not NAME.fullmatch(name or ""):
        return None
    p = folder(app) / name
    return p if p.is_file() and p.parent == folder(app) else None


__all__ = ["clip_data", "edge", "file_stem", "folder", "make_document", "path_of", "to_html"]
