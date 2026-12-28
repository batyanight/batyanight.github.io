"""Tests for scripts/build_cv.py's markdown to HTML step. Chrome is not run.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_cv as bc

HEADER = """# Jo Doe

**Role**
*Tagline*
Job, Place

jo@example.org · [ORCID](https://orcid.org/x)

---
"""


class InlineTests(unittest.TestCase):
    def test_bold_italic_link(self):
        self.assertEqual(
            bc.inline("**A** *b* [c](https://x.org/?a=1&b=2)"),
            '<strong>A</strong> <em>b</em> <a href="https://x.org/?a=1&amp;b=2">c</a>',
        )

    def test_italic_next_to_punctuation(self):
        self.assertEqual(bc.inline("*Helicobacter*-associated"), "<em>Helicobacter</em>-associated")
        self.assertEqual(bc.inline("(*Iguana iguana*),"), "(<em>Iguana iguana</em>),")

    def test_emphasis_never_touches_a_url(self):
        self.assertEqual(
            bc.inline("[*a*](https://x.org/*b*/)"),
            '<a href="https://x.org/*b*/"><em>a</em></a>',
        )

    def test_unwrap_only_whole_line_emphasis(self):
        self.assertEqual(bc.unwrap("**Role**"), "Role")
        self.assertEqual(bc.unwrap("**a** and **b**"), "**a** and **b**")

    def test_escapes_html(self):
        self.assertEqual(bc.inline("ESS > 500 & <b>"), "ESS &gt; 500 &amp; &lt;b&gt;")

    def test_unmatched_star_is_an_error(self):
        with self.assertRaises(ValueError):
            bc.inline("a * b")


class BodyTests(unittest.TestCase):
    def render(self, rest):
        return bc.render_body(bc.parse_blocks(HEADER + rest))

    def test_header_lines_get_classes_and_lose_wrapping_emphasis(self):
        out = self.render("## S\n\ntext\n")
        self.assertIn('<p class="role">Role</p>', out)
        self.assertIn('<p class="tagline">Tagline</p>', out)
        self.assertIn('<p class="affiliation">Job, Place</p>', out)
        self.assertIn('<p class="contact">jo@example.org · <a href="https://orcid.org/x">ORCID</a></p>', out)

    def test_h3_starts_an_entry_inside_its_section(self):
        out = self.render("## S\n\n### One\nmeta\n\n- a\n- b\n\n### Two\n\n---\n\n## T\n\nend\n")
        self.assertIn('<section>\n<h2>S</h2>\n<div class="entry">\n<h3>One</h3>\n<p>meta</p>\n'
                      "<ul><li>a</li><li>b</li></ul>\n</div>\n"
                      '<div class="entry">\n<h3>Two</h3>\n</div>\n</section>', out)
        self.assertTrue(out.endswith("<section>\n<h2>T</h2>\n<p>end</p>\n</section>"))

    def test_line_breaks_kept_and_bold_paragraph_is_label(self):
        out = self.render("## S\n\n**2021**\n- x\n\nline one\nline two\n")
        self.assertIn('<p class="label">2021</p>\n<ul><li>x</li></ul>', out)
        self.assertIn("<p>line one<br>line two</p>", out)

    def test_unsupported_markdown_is_an_error(self):
        for bad in ("1. item\n", "> quote\n", "| a | b |\n", "#### deep\n", "* star list\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.render("## S\n\n" + bad)

    def test_header_shape_is_checked(self):
        with self.assertRaises(ValueError):
            bc.render_body(bc.parse_blocks("# Jo\n\nonly one paragraph\n\n---\n"))


class RealCvTests(unittest.TestCase):
    def test_cv_markdown_renders(self):
        page = bc.build_html(bc.SOURCE.read_text(encoding="utf-8"), bc.TEMPLATE.read_text(encoding="utf-8"))
        self.assertNotIn("{{", page)
        self.assertNotIn("ggbrn", page)


if __name__ == "__main__":
    unittest.main()
