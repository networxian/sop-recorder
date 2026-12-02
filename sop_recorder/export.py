"""Write a finished SOP to disk as PDF, single-file HTML and/or Markdown."""
import base64
import html
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
FORMATS = {"pdf", "html", "md"}

CSS = """
body { font: 15px/1.55 "Segoe UI", system-ui, -apple-system, sans-serif; color: #1d2330; background: #fff; margin: 0; }
.doc { max-width: 960px; margin: 0 auto; padding: 32px 24px 64px; }
h1 { font-size: 28px; line-height: 1.2; margin: 0 0 6px; }
.meta { color: #677084; font-size: 13px; margin: 0 0 28px; }
.step { margin: 0 0 32px; break-inside: avoid; page-break-inside: avoid; }
.step h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .08em; color: #2563eb; margin: 0 0 4px; }
.step p { font-size: 16px; margin: 0 0 10px; }
.step img { display: block; max-width: 100%; height: auto; border: 1px solid #dde1e7; border-radius: 6px; }
@page { size: A4; margin: 14mm; }
@media print {
  .doc { padding: 0; max-width: none; }
  h1 { font-size: 22px; }
  .meta { margin-bottom: 5mm; }
  .step { margin-bottom: 6mm; }
  .step img { max-height: 190mm; width: auto; }
}
"""


def safe_name(title):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title or "").strip(" .")[:100].strip(" .")
    name = name or "SOP"
    return f"_{name}" if name.split(".")[0].upper() in RESERVED else name


def unique(path):
    path = Path(path)
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    n = 2
    while (candidate := path.with_name(f"{stem} ({n}){suffix}")).exists():
        n += 1
    return candidate


def desc_html(text):
    out = html.escape(text or "")
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    return out.replace("\n", "<br>")


def build_html(title, created, descriptions, image_srcs):
    steps = "\n".join(
        f'<section class="step"><h2>Step {i}</h2><p>{desc_html(d)}</p>'
        f'<img src="{html.escape(src)}" alt="Step {i}"></section>'
        for i, (d, src) in enumerate(zip(descriptions, image_srcs), 1))
    n = len(descriptions)
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>{CSS}</style></head>\n'
            f'<body><main class="doc"><h1>{html.escape(title)}</h1>'
            f'<p class="meta">{n} step{"s" if n != 1 else ""} · Created {html.escape(created)}</p>\n'
            f'{steps}\n</main></body></html>\n')


def build_md(title, created, descriptions, image_links):
    n = len(descriptions)
    parts = [f"# {title}", "", f"_{n} step{'s' if n != 1 else ''} · Created {created}_", ""]
    for i, (d, link) in enumerate(zip(descriptions, image_links), 1):
        parts += [f"## Step {i}", "", d.strip(), "", f"![Step {i}]({link})", ""]
    return "\n".join(parts)


def edge_path():
    candidates = [Path(os.environ.get(v, "")) / "Microsoft/Edge/Application/msedge.exe"
                  for v in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA") if os.environ.get(v)]
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("msedge")


def html_to_pdf(html_file, pdf_file):
    edge = edge_path()
    if not edge:
        raise RuntimeError("PDF export needs Microsoft Edge, which wasn't found. Export HTML and print it to PDF instead.")
    with tempfile.TemporaryDirectory(prefix="sop-edge-", ignore_cleanup_errors=True) as profile:
        subprocess.run(
            [edge, "--headless", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             f"--user-data-dir={profile}", "--no-pdf-header-footer",
             f"--print-to-pdf={pdf_file}", Path(html_file).as_uri()],
            timeout=180, check=False, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not Path(pdf_file).is_file():
        raise RuntimeError("Edge didn't produce the PDF.")


def write_outputs(folder, title, created, descriptions, images, formats):
    """images: list of PNG paths in step order. Returns the files written."""
    folder = Path(folder)
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"Folder not found: {folder}")
    formats = set(formats) & FORMATS
    if not formats:
        raise ValueError("Pick at least one format")
    base = safe_name(title)
    try:
        created = datetime.fromisoformat(created).strftime("%d %b %Y %H:%M")
    except (TypeError, ValueError):
        created = datetime.now().strftime("%d %b %Y %H:%M")
    written = []

    if formats & {"html", "pdf"}:
        srcs = ["data:image/png;base64," + base64.b64encode(Path(p).read_bytes()).decode() for p in images]
        doc = build_html(title, created, descriptions, srcs)
        if "html" in formats:
            out = unique(folder / f"{base}.html")
            out.write_text(doc, encoding="utf-8")
            written.append(str(out))
        if "pdf" in formats:
            out = unique(folder / f"{base}.pdf")
            with tempfile.TemporaryDirectory(prefix="sop-pdf-") as tmp:
                src = Path(tmp) / "sop.html"
                src.write_text(doc, encoding="utf-8")
                html_to_pdf(src, out)
            written.append(str(out))

    if "md" in formats:
        img_dir = unique(folder / f"{base} images")
        img_dir.mkdir()
        links = []
        for i, p in enumerate(images, 1):
            name = f"step-{i:02}.png"
            shutil.copyfile(p, img_dir / name)
            links.append(quote(f"{img_dir.name}/{name}"))
        out = unique(folder / f"{base}.md")
        out.write_text(build_md(title, created, descriptions, links), encoding="utf-8")
        written += [str(out), str(img_dir)]

    return written
