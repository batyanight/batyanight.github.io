#!/usr/bin/env python3
"""Build the "What I'm reading now" section of index.html from Zotero.

    python3 scripts/reading_now.py build [--collection "Reading now"] [--limit 6] [--dry-run]
    python3 scripts/reading_now.py attach <ZOTERO_KEY> <screenshot.png>

`build` reads the collection from the Zotero desktop app's local API
(http://localhost:23119/api/users/0/..., no key). Zotero must be running, with
Settings > Advanced > "Allow other applications on this computer to communicate
with Zotero" ticked. It asks OpenAlex whether each paper has a legal free PDF,
then replaces everything between the reading-now markers in index.html.

`attach` copies a screenshot to reading/<ZOTERO_KEY>.png, scales it to 1200 px
wide at most with the Mac's `sips`, and strips its metadata.

Standard library only. The spec is issue #1 of this repository.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "index.html"
PICTURES = ROOT / "reading"

ZOTERO = "http://localhost:23119/api/users/0"
OPENALEX = "https://api.openalex.org/works/doi:"
USER_AGENT = "reading-now/1.0 (personal website builder)"

START = "<!-- reading-now:start -->"
END = "<!-- reading-now:end -->"
EMPTY = '  <p class="reading-empty">Nothing listed yet.</p>\n'

MAX_WIDTH = 1200
KEY_RE = re.compile(r"^[A-Z0-9]{8}$")
# PNG chunks kept by `attach`: the image itself and how to colour it.
# Text, EXIF and timestamp chunks are dropped.
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_KEEP = {
    b"IHDR",
    b"PLTE",
    b"IDAT",
    b"IEND",
    b"tRNS",
    b"gAMA",
    b"cHRM",
    b"sRGB",
    b"iCCP",
}


@dataclass
class Paper:
    key: str
    title: str
    authors: list[str]
    journal: str
    year: str
    doi: str
    added: str
    picture: str | None = None  # path relative to the page, e.g. reading/ABCD1234.png
    free_pdf: str | None = None


# ---------------------------------------------------------------- Zotero


def _get_json(url: str) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def _paged(fetch, url: str) -> list:
    """All results of a Zotero list endpoint, 100 at a time."""
    out: list = []
    start = 0
    sep = "&" if "?" in url else "?"
    while True:
        page = fetch(f"{url}{sep}limit=100&start={start}")
        out.extend(page)
        if len(page) < 100:
            return out
        start += 100


def find_collection(collections: list, name: str) -> str:
    """The key of the collection called `name`, ignoring case. Refuses none or several."""
    want = name.casefold()
    keys = [
        c["key"]
        for c in collections
        if c.get("data", {}).get("name", "").casefold() == want
    ]
    if not keys:
        raise LookupError(f'No Zotero collection named "{name}".')
    if len(keys) > 1:
        raise LookupError(
            f'{len(keys)} Zotero collections are named "{name}"; rename all but one.'
        )
    return keys[0]


def _doi(data: dict) -> str:
    doi = (data.get("DOI") or "").strip()
    if not doi:
        # Item types without a DOI field keep it as a "DOI: ..." line in Extra.
        m = re.search(
            r"^DOI:\s*(\S+)", data.get("extra") or "", re.MULTILINE | re.IGNORECASE
        )
        doi = m.group(1) if m else ""
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:)", "", doi, flags=re.IGNORECASE)
    return doi


def _author(creator: dict) -> str:
    if "name" in creator:
        return creator["name"]
    last = creator.get("lastName", "")
    initials = "".join(
        part[0] for part in re.split(r"[\s.-]+", creator.get("firstName", "")) if part
    )
    return f"{last} {initials}".strip()


def papers_from_items(items: list) -> tuple[list[Paper], list[str]]:
    """Papers with a DOI, newest added first, and titles of those without one."""
    papers: list[Paper] = []
    no_doi: list[str] = []
    for item in items:
        data = item.get("data", {})
        if data.get("itemType") in ("attachment", "note", "annotation"):
            continue
        title = data.get("title", "").strip() or "(untitled)"
        doi = _doi(data)
        if not doi:
            no_doi.append(title)
            continue
        year = re.search(r"\d{4}", data.get("date", ""))
        papers.append(
            Paper(
                key=data.get("key", item.get("key", "")),
                title=title,
                authors=[
                    _author(c)
                    for c in data.get("creators", [])
                    if c.get("creatorType", "author") == "author"
                ],
                journal=(
                    data.get("publicationTitle") or data.get("repository") or ""
                ).strip(),
                year=year.group(0) if year else "",
                doi=doi,
                added=data.get("dateAdded", ""),
            )
        )
    papers.sort(key=lambda p: p.added, reverse=True)
    return papers, no_doi


def read_collection(name: str, fetch=_get_json) -> tuple[list[Paper], list[str]]:
    collections = _paged(fetch, f"{ZOTERO}/collections")
    key = find_collection(collections, name)
    items = _paged(fetch, f"{ZOTERO}/collections/{key}/items/top?format=json")
    return papers_from_items(items)


# ---------------------------------------------------------------- OpenAlex


def free_pdf_from_openalex(work: dict) -> str | None:
    """The PDF link of a legal open-access copy, if OpenAlex reports one."""
    if not (work.get("open_access") or {}).get("is_oa"):
        return None
    url = (work.get("best_oa_location") or {}).get("pdf_url") or ""
    # Only web links: anything else (javascript:, data:) is dropped.
    return url if url.startswith(("https://", "http://")) else None


def lookup_free_pdf(doi: str, fetch=_get_json) -> str | None:
    try:
        work = fetch(OPENALEX + urllib.parse.quote(doi, safe="/"))
    except (urllib.error.URLError, TimeoutError, ValueError) as err:
        print(f"OpenAlex lookup failed for {doi}: {err}", file=sys.stderr)
        return None
    return free_pdf_from_openalex(work)


# ---------------------------------------------------------------- HTML


def _authors_text(authors: list[str]) -> str:
    if len(authors) > 6:
        return ", ".join(authors[:6]) + " et al."
    return ", ".join(authors)


def alt_text(p: Paper) -> str:
    parts = [
        p.title,
        _authors_text(p.authors),
        ", ".join(x for x in (p.journal, p.year) if x),
    ]
    return ". ".join(x.rstrip(".") for x in parts if x) + "."


def render_entry(p: Paper) -> str:
    e = html.escape
    doi_url = "https://doi.org/" + e(urllib.parse.quote(p.doi, safe="/:;()<>-._"))
    venue = " &middot; ".join(e(x) for x in (p.journal, p.year) if x)
    links = f'<a href="{doi_url}">{e(p.doi)}</a>'
    if p.free_pdf:
        links += f' &middot; <a href="{e(p.free_pdf)}">Free PDF</a>'
    venue = f"{venue} &middot; {links}" if venue else links
    if p.picture:
        return (
            '  <article class="pub reading-entry">\n'
            f'    <a class="shot" href="{doi_url}"><img src="{e(p.picture)}" alt="{e(alt_text(p))}" loading="lazy"></a>\n'
            f'    <p class="venue">{venue}</p>\n'
            "  </article>\n"
        )
    return (
        '  <article class="pub reading-entry">\n'
        f'    <p class="authors">{e(_authors_text(p.authors))}</p>\n'
        f'    <h3><a href="{doi_url}">{e(p.title)}</a></h3>\n'
        f'    <p class="venue">{venue}</p>\n'
        "  </article>\n"
    )


def render_section(papers: list[Paper]) -> str:
    """The HTML that goes between the markers. Never empty."""
    if not papers:
        return EMPTY
    return "".join(render_entry(p) for p in papers)


def replace_block(page: str, section: str) -> str:
    """`page` with everything between the markers replaced by `section`."""
    for marker in (START, END):
        n = page.count(marker)
        if n != 1:
            raise ValueError(f"{marker} appears {n} times in the page; expected once.")
    head, rest = page.split(START)
    _, tail = rest.split(END)
    if not section.endswith("\n"):
        section += "\n"
    return f"{head}{START}\n{section}{END}{tail}"


# ---------------------------------------------------------------- attach


def strip_png_metadata(data: bytes) -> bytes:
    """A PNG with only the image and colour chunks kept."""
    if not data.startswith(PNG_SIGNATURE):
        raise ValueError("not a PNG file")
    out = [PNG_SIGNATURE]
    i = len(PNG_SIGNATURE)
    while i < len(data):
        if i + 12 > len(data):
            raise ValueError("truncated PNG file")
        (length,) = struct.unpack(">I", data[i : i + 4])
        kind = data[i + 4 : i + 8]
        end = i + 12 + length
        if end > len(data):
            raise ValueError("truncated PNG file")
        if kind in PNG_KEEP:
            out.append(data[i:end])
        i = end
        if kind == b"IEND":
            return b"".join(out)
    raise ValueError("PNG file has no end chunk")


def _sips_width(path: Path) -> int:
    out = subprocess.run(
        ["sips", "-g", "pixelWidth", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    m = re.search(r"pixelWidth:\s*(\d+)", out)
    if not m:
        raise RuntimeError(f"sips could not read the width of {path.name}")
    return int(m.group(1))


def attach(key: str, screenshot: Path, pictures: Path = PICTURES) -> Path:
    if not KEY_RE.match(key):
        raise ValueError(f"{key!r} is not a Zotero item key (8 capitals and digits).")
    if not screenshot.is_file():
        raise FileNotFoundError(screenshot)
    if shutil.which("sips") is None:
        raise RuntimeError("sips not found: attach runs on the Mac.")
    pictures.mkdir(exist_ok=True)
    dest = pictures / f"{key}.png"
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "shot.png"
        subprocess.run(
            ["sips", "-s", "format", "png", str(screenshot), "--out", str(work)],
            check=True,
            capture_output=True,
        )
        if _sips_width(work) > MAX_WIDTH:
            subprocess.run(
                ["sips", "--resampleWidth", str(MAX_WIDTH), str(work)],
                check=True,
                capture_output=True,
            )
        dest.write_bytes(strip_png_metadata(work.read_bytes()))
    return dest


# ---------------------------------------------------------------- commands


def build(collection: str, limit: int, dry_run: bool, page_path: Path = PAGE) -> int:
    try:
        papers, no_doi = read_collection(collection)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            print(
                "Zotero's local API is off. In Zotero: Settings > Advanced > tick "
                '"Allow other applications on this computer to communicate with Zotero".',
                file=sys.stderr,
            )
        else:
            print(f"Zotero answered {err.code} {err.reason}.", file=sys.stderr)
        return 1
    except urllib.error.URLError:
        print("Zotero is not running (nothing on localhost:23119).", file=sys.stderr)
        return 1
    except LookupError as err:
        print(err, file=sys.stderr)
        return 1

    papers = papers[:limit]
    missing = []
    for p in papers:
        picture = page_path.parent / PICTURES.name / f"{p.key}.png"
        if picture.is_file():
            p.picture = f"reading/{p.key}.png"
        else:
            missing.append(p.key)
        p.free_pdf = lookup_free_pdf(p.doi)
        print(
            f"{p.key}  {p.title[:70]}  doi:{p.doi}  "
            f"picture {'yes' if p.picture else 'no'}  free PDF {'yes' if p.free_pdf else 'no'}"
        )
    if not papers:
        print(f'No papers with a DOI in "{collection}".')
    for title in no_doi:
        print(f"Left out, no DOI: {title}")
    if missing:
        print("Missing pictures: " + " ".join(missing))

    section = render_section(papers)
    if dry_run:
        print("\n" + section, end="")
        return 0
    page = page_path.read_text(encoding="utf-8")
    page_path.write_text(replace_block(page, section), encoding="utf-8")
    print(f"Wrote {len(papers)} entries to {page_path.name}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="update the section from Zotero")
    b.add_argument("--collection", default="Reading now")
    b.add_argument("--limit", type=int, default=6)
    b.add_argument(
        "--dry-run", action="store_true", help="print the section, write nothing"
    )
    a = sub.add_parser("attach", help="add a screenshot for one paper")
    a.add_argument("key")
    a.add_argument("screenshot", type=Path)
    args = ap.parse_args(argv)

    if args.command == "build":
        return build(args.collection, args.limit, args.dry_run)
    try:
        dest = attach(args.key, args.screenshot)
    except (
        ValueError,
        FileNotFoundError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as err:
        print(err, file=sys.stderr)
        return 1
    print(f"Saved {dest.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
