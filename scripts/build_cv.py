#!/usr/bin/env python3
"""Build batya-nightingale-cv.pdf from batya-nightingale-cv.md.

    python3 scripts/build_cv.py [--out PDF] [--html HTML]

Chrome is read from /Applications; set CHROME to use another path.

Converts the markdown to HTML, fills cv/template.html, and prints it to PDF
with headless Google Chrome. The markdown is the only source of CV text: edit
it, then run this script and commit both files.

The converter handles only what the CV uses: `#`, `##` and `###` headings,
`---` rules, `- ` bullet lists, paragraphs (each line break in the markdown is
kept), `**bold**`, `*italic*` and `[text](url)`. Anything else (numbered lists,
quotes, tables, code blocks) stops the build with an error rather than print
wrongly.

Layout rules:
- Before the first `---` is the header: the `#` name, then a paragraph whose
  lines are the role, the tagline and the affiliation, then the contact line.
- Each `##` starts a section. A `###` heading and everything up to the next
  heading form one entry, which is never split across pages.
- A paragraph that is all bold (a year in the screenings list) is a label.

Standard library only.
"""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "batya-nightingale-cv.md"
TEMPLATE = ROOT / "cv" / "template.html"
PDF = ROOT / "batya-nightingale-cv.pdf"
CHROME = Path(os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))

HEADER_LINE_CLASSES = ("role", "tagline", "affiliation")
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
UNSUPPORTED = re.compile(r"^\s*(\d+[.)]\s|>|\||```|~~~|\* |\+ |<)")


@dataclass
class Block:
    kind: str  # h1, h2, h3, rule, p, ul
    lines: list[str] = field(default_factory=list)


def parse_blocks(text: str) -> list[Block]:
    """Split markdown into blocks. Raise ValueError on unsupported syntax."""
    blocks: list[Block] = []
    current: Block | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        if UNSUPPORTED.match(line):
            raise ValueError(f"line {number}: unsupported markdown: {line!r}")
        heading = re.match(r"^(#{1,3}) (.+)$", line)
        if not line:
            current = None
        elif heading:
            blocks.append(Block(f"h{len(heading.group(1))}", [heading.group(2)]))
            current = None
        elif line.startswith("#"):
            raise ValueError(f"line {number}: unsupported heading: {line!r}")
        elif line == "---":
            blocks.append(Block("rule"))
            current = None
        elif line.startswith("- "):
            if current is None or current.kind != "ul":
                current = Block("ul")
                blocks.append(current)
            current.lines.append(line[2:])
        else:
            if current is None or current.kind != "p":
                current = Block("p")
                blocks.append(current)
            current.lines.append(line.strip())
    return blocks


def emphasis(text: str) -> str:
    """Escape text and render its bold and italic. Raise on a stray `*`."""
    out = html.escape(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])", r"<em>\1</em>", out)
    if "*" in re.sub(r"<[^>]*>", "", out):
        raise ValueError(f"unmatched * in: {text!r}")
    return out


def inline(text: str) -> str:
    """Render links, bold and italic; escape everything else.

    Emphasis is applied to the text around and inside links, never to a URL.
    Emphasis that spans a link boundary is reported as an unmatched `*`.
    """
    parts, pos = [], 0
    for link in LINK.finditer(text):
        parts.append(emphasis(text[pos : link.start()]))
        parts.append(f'<a href="{html.escape(link.group(2))}">{emphasis(link.group(1))}</a>')
        pos = link.end()
    parts.append(emphasis(text[pos:]))
    return "".join(parts)


def unwrap(line: str) -> str:
    """Drop emphasis that wraps a whole header line: its look comes from CSS."""
    match = re.fullmatch(r"(\*\*|\*)([^*]+)\1", line)
    return match.group(2) if match else line


def render_header(blocks: list[Block]) -> str:
    kinds = [b.kind for b in blocks]
    if kinds != ["h1", "p", "p"]:
        raise ValueError(f"header must be '# name', a paragraph, a contact line; got {kinds}")
    name, details, contact = blocks
    if len(details.lines) != len(HEADER_LINE_CLASSES):
        raise ValueError(f"header paragraph needs {len(HEADER_LINE_CLASSES)} lines")
    parts = [f"<h1>{inline(name.lines[0])}</h1>"]
    for cls, line in zip(HEADER_LINE_CLASSES, details.lines):
        parts.append(f'<p class="{cls}">{inline(unwrap(line))}</p>')
    parts.append(f'<p class="contact">{"<br>".join(inline(x) for x in contact.lines)}</p>')
    return "<header>\n" + "\n".join(parts) + "\n</header>"


def render_block(block: Block) -> str:
    if block.kind == "ul":
        items = "".join(f"<li>{inline(x)}</li>" for x in block.lines)
        return f"<ul>{items}</ul>"
    if block.kind == "p":
        if len(block.lines) == 1 and re.fullmatch(r"\*\*[^*]+\*\*", block.lines[0]):
            return f'<p class="label">{inline(block.lines[0][2:-2])}</p>'
        return "<p>" + "<br>".join(inline(x) for x in block.lines) + "</p>"
    if block.kind == "h3":
        return f"<h3>{inline(block.lines[0])}</h3>"
    raise ValueError(f"unexpected {block.kind} block")


def render_body(blocks: list[Block]) -> str:
    """Render the whole CV: header, then one <section> per ## heading."""
    first_rule = next((i for i, b in enumerate(blocks) if b.kind == "rule"), None)
    if first_rule is None:
        raise ValueError("no '---' after the header")
    out = [render_header(blocks[:first_rule])]
    in_section = in_entry = False

    def close_entry() -> None:
        nonlocal in_entry
        if in_entry:
            out.append("</div>")
            in_entry = False

    def close_section() -> None:
        nonlocal in_section
        close_entry()
        if in_section:
            out.append("</section>")
            in_section = False

    for block in blocks[first_rule:]:
        if block.kind == "rule":
            continue
        if block.kind == "h1":
            raise ValueError("only one '#' heading is allowed")
        if block.kind == "h2":
            close_section()
            out.append(f"<section>\n<h2>{inline(block.lines[0])}</h2>")
            in_section = True
            continue
        if not in_section:
            raise ValueError(f"{block.kind} block outside a '##' section")
        if block.kind == "h3":
            close_entry()
            out.append('<div class="entry">')
            in_entry = True
        out.append(render_block(block))
    close_section()
    return "\n".join(out)


def build_html(markdown: str, template: str) -> str:
    blocks = parse_blocks(markdown)
    name = re.sub(r"<[^>]*>", "", inline(blocks[0].lines[0])) if blocks else ""
    page = template.replace("{{title}}", f"{name} CV")
    return page.replace("{{body}}", render_body(blocks))


def print_pdf(html_path: Path, pdf_path: Path) -> None:
    """Print to a fresh file first, so a failed run never leaves an old PDF looking new."""
    if not CHROME.exists():
        sys.exit(f"Google Chrome not found at {CHROME} (set CHROME to its path)")
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / "cv.pdf"
        result = subprocess.run(
            [
                str(CHROME),
                "--headless",
                "--disable-gpu",
                "--no-first-run",
                f"--user-data-dir={Path(tmp) / 'profile'}",
                "--no-pdf-header-footer",
                f"--print-to-pdf={fresh}",
                html_path.as_uri(),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not fresh.exists() or fresh.stat().st_size == 0:
            sys.exit(f"Chrome did not print the CV (exit {result.returncode}):\n{result.stderr}")
        shutil.move(fresh, pdf_path)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=PDF, help="PDF to write")
    parser.add_argument("--html", type=Path, help="also keep the filled HTML here")
    args = parser.parse_args(argv)

    page = build_html(SOURCE.read_text(encoding="utf-8"), TEMPLATE.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        html_path = args.html.resolve() if args.html else Path(tmp) / "cv.html"
        html_path.write_text(page, encoding="utf-8")
        print_pdf(html_path, args.out.resolve())
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
