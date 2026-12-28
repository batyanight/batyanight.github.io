"""Tests for scripts/reading_now.py. No network, no Zotero: API answers are fixtures.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import io
import json
import struct
import sys
import tempfile
import unittest
import urllib.error
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT / "scripts"))

import reading_now as rn


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def paper(**kw):
    base = {
        "key": "KEY00001",
        "title": "Title",
        "authors": ["Lovelace A"],
        "journal": "Journal of Examples",
        "year": "2024",
        "doi": "10.1000/x",
        "added": "2026-12-01T00:00:00Z",
    }
    base.update(kw)
    return rn.Paper(**base)


class RenderSection(unittest.TestCase):
    """The seam: a list of papers in, the section's HTML out."""

    def test_three_papers(self):
        papers = [
            paper(
                key="PICT0001",
                title="With a picture",
                authors=["Lovelace A", "Sartre JP"],
                doi="10.1000/a",
                picture="reading/PICT0001.png",
            ),
            paper(key="TEXT0002", title="No picture & no PDF", doi="10.1000/b"),
            paper(
                key="FREE0003",
                title="A free one",
                journal="",
                doi="10.1000/c",
                free_pdf="https://example.org/c.pdf",
            ),
        ]
        expected = (
            '  <article class="pub reading-entry">\n'
            '    <a class="shot" href="https://doi.org/10.1000/a"><img src="reading/PICT0001.png" '
            'alt="With a picture. Lovelace A, Sartre JP. Journal of Examples, 2024." loading="lazy"></a>\n'
            '    <p class="venue">Journal of Examples &middot; 2024 &middot; '
            '<a href="https://doi.org/10.1000/a">10.1000/a</a></p>\n'
            "  </article>\n"
            '  <article class="pub reading-entry">\n'
            '    <p class="authors">Lovelace A</p>\n'
            '    <h3><a href="https://doi.org/10.1000/b">No picture &amp; no PDF</a></h3>\n'
            '    <p class="venue">Journal of Examples &middot; 2024 &middot; '
            '<a href="https://doi.org/10.1000/b">10.1000/b</a></p>\n'
            "  </article>\n"
            '  <article class="pub reading-entry">\n'
            '    <p class="authors">Lovelace A</p>\n'
            '    <h3><a href="https://doi.org/10.1000/c">A free one</a></h3>\n'
            '    <p class="venue">2024 &middot; <a href="https://doi.org/10.1000/c">10.1000/c</a>'
            ' &middot; <a href="https://example.org/c.pdf">Free PDF</a></p>\n'
            "  </article>\n"
        )
        self.assertEqual(rn.render_section(papers), expected)

    def test_empty_list_still_renders(self):
        self.assertEqual(
            rn.render_section([]),
            '  <p class="reading-empty">Nothing listed yet.</p>\n',
        )

    def test_long_author_list_is_cut(self):
        p = paper(authors=[f"Author{i} A" for i in range(8)])
        self.assertIn("Author5 A et al.", rn.alt_text(p))
        self.assertNotIn("Author6", rn.alt_text(p))


class ReplaceBlock(unittest.TestCase):
    PAGE = (
        "<main>\n<!-- reading-now:start -->\nold\n<!-- reading-now:end -->\n</main>\n"
    )

    def test_replaces_only_between_markers(self):
        out = rn.replace_block(self.PAGE, "  <p>new</p>\n")
        self.assertEqual(
            out,
            "<main>\n<!-- reading-now:start -->\n  <p>new</p>\n<!-- reading-now:end -->\n</main>\n",
        )

    def test_is_idempotent(self):
        once = rn.replace_block(self.PAGE, "x\n")
        self.assertEqual(rn.replace_block(once, "x\n"), once)

    def test_refuses_missing_marker(self):
        with self.assertRaises(ValueError):
            rn.replace_block("<main><!-- reading-now:start --></main>", "x")
        with self.assertRaises(ValueError):
            rn.replace_block("<main><!-- reading-now:end --></main>", "x")

    def test_refuses_doubled_marker(self):
        with self.assertRaises(ValueError):
            rn.replace_block(self.PAGE + "<!-- reading-now:start -->", "x")
        with self.assertRaises(ValueError):
            rn.replace_block(self.PAGE + "<!-- reading-now:end -->", "x")

    def test_real_page_has_one_block(self):
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertEqual(page.count(rn.START), 1)
        self.assertEqual(page.count(rn.END), 1)


class ReadCollection(unittest.TestCase):
    def fake_fetch(self, url):
        self.urls.append(url)
        if "/collections?" in url:
            return fixture("collections.json")
        if "/collections/COLL0002/items/top" in url:
            return fixture("items.json")
        raise AssertionError(f"unexpected URL {url}")

    def setUp(self):
        self.urls = []

    def test_reads_named_collection_from_local_api(self):
        papers, no_doi = rn.read_collection("Reading now", fetch=self.fake_fetch)
        self.assertTrue(
            all(u.startswith("http://localhost:23119/api/users/0/") for u in self.urls)
        )
        self.assertEqual(
            [p.key for p in papers], ["BBBB2222", "AAAA1111"]
        )  # newest added first
        self.assertEqual(no_doi, ["A book with no DOI"])

    def test_paper_fields(self):
        papers, _ = rn.read_collection("Reading now", fetch=self.fake_fetch)
        preprint, article = papers
        self.assertEqual(article.doi, "10.1000/EXAMPLE.1")  # doi.org prefix removed
        self.assertEqual(
            article.authors, ["Lovelace A", "Sartre JP"]
        )  # editors left out
        self.assertEqual(
            (article.journal, article.year), ("Journal of Examples", "2024")
        )
        self.assertEqual(preprint.doi, "10.1101/2025.01.01.000001")  # from Extra
        self.assertEqual(preprint.authors, ["The Example Consortium"])
        self.assertEqual(preprint.journal, "bioRxiv")

    def test_unknown_collection(self):
        with self.assertRaises(LookupError):
            rn.read_collection("Nope", fetch=self.fake_fetch)

    def test_duplicate_collection_name(self):
        twice = fixture("collections.json") + [
            {"key": "COLL0003", "data": {"name": "Reading now"}}
        ]
        with self.assertRaises(LookupError):
            rn.find_collection(twice, "Reading now")

    def test_name_ignores_case(self):
        papers, _ = rn.read_collection("READING NOW", fetch=self.fake_fetch)
        self.assertTrue(papers)

    def test_names_differing_only_in_case_clash(self):
        twice = fixture("collections.json") + [
            {"key": "COLL0003", "data": {"name": "Reading Now"}}
        ]
        with self.assertRaises(LookupError):
            rn.find_collection(twice, "reading now")


class FreePdf(unittest.TestCase):
    def test_open_access(self):
        self.assertEqual(
            rn.lookup_free_pdf(
                "10.1000/example.1", fetch=lambda u: fixture("openalex_oa.json")
            ),
            "https://example.org/paper.pdf",
        )

    def test_closed(self):
        self.assertIsNone(
            rn.lookup_free_pdf(
                "10.1000/example.2", fetch=lambda u: fixture("openalex_closed.json")
            )
        )

    def test_url_asks_openalex_by_doi(self):
        seen = []
        rn.lookup_free_pdf("10.1000/a b", fetch=lambda u: seen.append(u) or {})
        self.assertEqual(seen, ["https://api.openalex.org/works/doi:10.1000/a%20b"])

    def test_null_open_access_and_non_web_link(self):
        self.assertIsNone(rn.free_pdf_from_openalex({"open_access": None}))
        bad = {
            "open_access": {"is_oa": True},
            "best_oa_location": {"pdf_url": "javascript:alert(1)"},
        }
        self.assertIsNone(rn.free_pdf_from_openalex(bad))


PAGE = "<main>\n<!-- reading-now:start -->\n  <p>old</p>\n<!-- reading-now:end -->\n</main>\n"


class Build(unittest.TestCase):
    """build() with Zotero and OpenAlex replaced by fixtures."""

    def run_build(self, read, dry_run, limit=6):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "index.html"
            page.write_text(PAGE, encoding="utf-8")
            (Path(tmp) / "reading").mkdir()
            (Path(tmp) / "reading" / "AAAA1111.png").write_bytes(b"x")
            out = io.StringIO()
            with (
                mock.patch.object(rn, "read_collection", read),
                mock.patch.object(rn, "lookup_free_pdf", lambda doi: None),
                redirect_stdout(out),
                redirect_stderr(io.StringIO()),
            ):
                code = rn.build("Reading now", limit, dry_run, page_path=page)
            return code, out.getvalue(), page.read_text(encoding="utf-8")

    @staticmethod
    def fixture_read(name):
        return rn.papers_from_items(fixture("items.json"))

    def test_dry_run_prints_and_writes_nothing(self):
        code, out, page = self.run_build(self.fixture_read, dry_run=True)
        self.assertEqual(code, 0)
        self.assertEqual(page, PAGE)
        self.assertIn("AAAA1111", out)
        self.assertIn("picture yes", out)
        self.assertIn("picture no", out)
        self.assertIn("Left out, no DOI: A book with no DOI", out)
        self.assertIn("Missing pictures: BBBB2222", out)
        self.assertIn('<img src="reading/AAAA1111.png"', out)

    def test_build_writes_block_and_respects_limit(self):
        code, _, page = self.run_build(self.fixture_read, dry_run=False, limit=1)
        self.assertEqual(code, 0)
        self.assertIn("doi.org/10.1101/2025.01.01.000001", page)  # newest only
        self.assertNotIn("AAAA1111", page)
        self.assertNotIn("<p>old</p>", page)

    def test_local_api_off_is_reported_and_page_untouched(self):
        def refused(name):
            raise urllib.error.HTTPError(rn.ZOTERO, 403, "Forbidden", {}, None)

        code, _, page = self.run_build(refused, dry_run=False)
        self.assertEqual(code, 1)
        self.assertEqual(page, PAGE)


def png_chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body))
    )


class Attach(unittest.TestCase):
    def test_strip_png_metadata_keeps_image_drops_text(self):
        ihdr = png_chunk(b"IHDR", bytes.fromhex("00000001000000010800000000"))
        text = png_chunk(b"tEXt", b"Author\x00someone")
        exif = png_chunk(b"eXIf", b"MM\x00*")
        idat = png_chunk(b"IDAT", zlib.compress(b"\x00\x00"))
        iend = png_chunk(b"IEND", b"")
        png = rn.PNG_SIGNATURE + ihdr + text + exif + idat + iend
        self.assertEqual(
            rn.strip_png_metadata(png), rn.PNG_SIGNATURE + ihdr + idat + iend
        )

    def test_strip_refuses_non_png_and_truncated(self):
        with self.assertRaises(ValueError):
            rn.strip_png_metadata(b"GIF89a")
        ihdr = png_chunk(b"IHDR", bytes.fromhex("00000001000000010800000000"))
        with self.assertRaises(ValueError):
            rn.strip_png_metadata(rn.PNG_SIGNATURE + ihdr[:10])
        with self.assertRaises(ValueError):
            rn.strip_png_metadata(rn.PNG_SIGNATURE + ihdr)  # no IEND

    def test_attach_refuses_bad_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            shot = Path(tmp) / "a.png"
            shot.write_bytes(b"")
            for key in ("../evil", "abcd1234", "SHORT"):
                with self.assertRaises(ValueError):
                    rn.attach(key, shot, pictures=Path(tmp) / "reading")


if __name__ == "__main__":
    unittest.main()
