import json
import re
import unittest

from lp_importer.convert import MAX_SECTION_BYTES, ConvertError, build, convert, name_errors, size_error, slug

DOC = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Big Game &amp; Sale</title>
<link rel="stylesheet" href="https://fonts.example/css?a=1&b=2">
<style>.a::before{content:"</p><body>"}</style>
<script>var early = "<title>x</title>";</script>
</head>
<body>
<svg><title>Logo</title></svg>
<a href="#x" onclick="go()">Go</a><br/>
<script>if (a < b && c) { document.write("<body></body>") }</script>
</body>
</html>
"""
PLAN = dict(section="big-game", template="sale", title="Big Game", handle="big-game-page", layout="landing")


def markup(html):
    return convert(html.encode())["markup"]


def warns(html):
    return "\n".join(convert(html.encode())["warnings"])


class Convert(unittest.TestCase):
    def test_document_shell_removed_everything_else_verbatim(self):
        r = convert(DOC.encode())
        self.assertEqual(r["title"], "Big Game & Sale")
        kept = DOC[DOC.index("<link"):DOC.index("\n</head>")], DOC[DOC.index("<svg>"):DOC.index("\n</body>\n</html>")]
        self.assertEqual(re.sub(r"\n+", "\n", r["markup"]), "\n".join(kept))
        self.assertEqual(r["warnings"], [])

    def test_fragment_is_unchanged(self):
        html = '<style>.x{color:red}</style>\r\n<section class="x">é ✓ &nbsp;<meta itemprop="a"></section>\r\n<script>x()</script>'
        self.assertEqual(markup(html), html)

    def test_body_attributes_move_to_a_wrapper(self):
        for end in ("</body></html>", ""):  # the closing tag is optional in HTML
            m = markup('<html><BODY style="background:#071226" class="p"><p>Hi</p>' + end)
            self.assertRegex(m, r'^<div style="background:#071226" class="p"><p>Hi</p>\s*</div>$')

    def test_liquid_syntax_stays_literal(self):
        m = markup("<p>{{ name }}</p><script>a = {")
        self.assertTrue(m.startswith("{% raw %}<p>{{ name }}") and m.endswith("a = {\n{% endraw %}"))
        with self.assertRaises(ConvertError):
            markup("<p>{%- endraw -%}{{ x }}</p>")

    def test_unusable_files(self):
        for data in (b"", b"  \n", b"<p>\xff\xfe</p>", b"<!doctype html><html><head><title>x</title></head><body></body></html>"):
            with self.subTest(data), self.assertRaises(ConvertError):
                convert(data)

    def test_dependency_warnings(self):
        w = warns('<img src="img/a.png"><img srcset="b.png 1x, https://x/c.png 2x"><script src="/js/d.js"></script>'
                  '<style>.a{background:url("e.png")} @import "f.css";</style><i style="background:url(g.png)"></i><img src="http://x/h.png">')
        for name in ("img/a.png", "b.png", "/js/d.js", "e.png", "f.css", "g.png", "http://x/h.png"):
            self.assertIn(name, w)
        self.assertNotIn("https://x/c.png", w)
        self.assertEqual(warns('<a href="/collections/all">a</a><a href="mailto:a@b.c">b</a><a href="#z">c</a>'
                               '<img src="data:image/png;base64,AA=="><img src="//cdn.x/a.png">'), "")

    def test_other_warnings(self):
        self.assertIn("body, *", warns("<style>body{margin:0} *{box-sizing:border-box} .a > *{x:y}</style><p>a</p>"))
        self.assertIn("description", warns('<head><meta name="description" content="d"></head><body><p>a</p></body>'))
        self.assertIn("onload", warns('<body onload="x()"><p>a</p></body>'))
        self.assertIn("class", warns('<html class="no-js"><body><p>a</p></body></html>'))


class Naming(unittest.TestCase):
    def test_slug(self):
        self.assertEqual(slug("  New Year's Sale – 50% Off! "), "new-years-sale-50-off")
        self.assertEqual(slug("Café"), "cafe")
        self.assertEqual(slug("!!!"), "")

    def test_validation(self):
        self.assertEqual(name_errors("a_b-1", "sale", "Title", "a-b"), [])
        for bad in ("", "A", "a b", "../x", "a/b", "a.liquid", "-a", "a" * 101):
            self.assertEqual(len(name_errors(bad, bad, "Title", "ok")), 2, bad)
        self.assertEqual(len(name_errors("a", "a", "  ", "a--b")), 2)


class Build(unittest.TestCase):
    def test_references_line_up(self):
        p = build("<p>x</p>", **PLAN)
        t = json.loads(p["template"]["content"])
        self.assertEqual(p["section"]["filename"], "sections/big-game.liquid")
        self.assertEqual(p["template"]["filename"], "templates/page.sale.json")
        self.assertEqual(t["layout"], "landing")
        self.assertEqual([t["sections"][i]["type"] for i in t["order"]], ["big-game"])
        self.assertEqual(p["page"]["templateSuffix"], "sale")
        self.assertEqual((p["page"]["title"], p["page"]["handle"]), ("Big Game", "big-game-page"))

    def test_page_is_always_a_draft(self):
        self.assertIs(build("x", **PLAN)["page"]["isPublished"], False)

    def test_schema_is_valid_json_with_a_short_name(self):
        title = 'Save 50%} "now" on everything we sell'
        c = build("<p>x</p>", **{**PLAN, "title": title})["section"]["content"]
        body = re.fullmatch(r"<p>x</p>\n\n\{% schema %\}\n([^%]*)\n\{% endschema %\}\n", c)[1]
        self.assertEqual(json.loads(body), {"name": title[:25].strip()})

    def test_size_limit(self):
        self.assertIsNone(size_error("a" * MAX_SECTION_BYTES))
        self.assertIn("300 KB", size_error('<img src="data:image/png;base64,' + "A" * 300_000 + '">'))
        for size in (MAX_SECTION_BYTES, MAX_SECTION_BYTES + 1):  # the schema counts too
            with self.assertRaises(ConvertError):
                build("a" * size, **PLAN)
