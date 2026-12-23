import base64
import json
import re
import unittest

from lp_importer.convert import MAX_SECTION_BYTES, ConvertError, build, convert, extract_images, name_errors, size_error, slug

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


def uri(data, kind="png"):
    return f"data:image/{kind};base64,{base64.b64encode(data).decode()}"


BIG = b"\x89PNG" + bytes(range(256)) * 900  # about 307 KB once encoded


def restored(markup, assets):
    """Put the images back: the result must be the original text."""
    for a in assets:
        kind = {"svg": "svg+xml", "jpg": "jpeg"}.get(a["filename"].rsplit(".", 1)[1], a["filename"].rsplit(".", 1)[1])
        markup = markup.replace("https:{{ '%s' | asset_url }}" % a["filename"].removeprefix("assets/"), f"data:image/{kind};base64,{a['base64']}")
    return markup


class ExtractImages(unittest.TestCase):
    def test_every_kind_of_reference_moves_and_nothing_else_changes(self):
        html = (f"<style>.a{{background:url({uri(b'css')})}} .b{{color:red}}</style>"
                f'<source srcset="{uri(b"one", "webp")} 1x, https://x/2.png 2x"><img src=\'{uri(b"two", "jpeg")}\' alt="a  b">'
                f'<i style="background:url(&quot;{uri(b"inline", "gif")}&quot;)"></i>'
                f'<img src="{uri(b"<svg/>", "svg+xml")}#part"><script>var i = "{uri(b"js")}"; if (a < b) {{ x() }}</script>\r\n')
        out, assets = extract_images(html, "sale")
        self.assertEqual(len(assets), 6)
        self.assertNotIn("base64", out)
        self.assertEqual(restored(out, assets), html)
        self.assertEqual([a["filename"] for a in assets if a["in_script"]], [assets[-1]["filename"]])

    def test_bytes_type_and_name(self):
        _, (a,) = extract_images(f'<img src="{uri(BIG)}">', "sale")
        self.assertEqual(base64.b64decode(a["base64"]), BIG)
        self.assertEqual(a["size"], len(BIG))
        self.assertRegex(a["filename"], r"^assets/sale-[0-9a-f]{12}\.png$")

    def test_repeated_image_is_stored_once(self):
        out, assets = extract_images(f'<img src="{uri(b"x")}"><img src="{uri(b"x")}"><img src="{uri(b"y")}">', "s")
        self.assertEqual((len(assets), out.count("asset_url")), (2, 3))

    def test_other_data_is_left_alone(self):
        for html in ("data:font/woff2;base64,AAAA", "data:image/svg+xml,%3Csvg%3E", "data:image/png;base64,AAA", "data:image/png;base64,AB==",
                     "data:image/tiff;base64,AAAA", "metadata:image/png;base64,AAAA"):
            with self.subTest(html):
                self.assertEqual(extract_images(html, "s"), (html, []))

    def test_references_still_run_inside_literal_text(self):
        literal = markup('{{ name }}<img src="' + uri(b"x") + '">')
        out, (a,) = extract_images(literal, "s")
        name = a["filename"].removeprefix("assets/")
        self.assertIn("src=\"{% endraw %}https:{{ '" + name + "' | asset_url }}{% raw %}\">", out)
        self.assertTrue(out.startswith("{% raw %}{{ name }}") and out.endswith("{% endraw %}"))

    def test_only_oversized_sections_are_changed(self):
        small = f'<img src="{uri(b"tiny")}">'
        p = build(small, **PLAN)
        self.assertEqual(p["assets"], [])
        self.assertTrue(p["section"]["content"].startswith(small))
        p = build(f'<p>a</p><img src="{uri(BIG)}">', **PLAN)
        self.assertEqual(len(p["assets"]), 1)
        self.assertLess(len(p["section"]["content"]), 1000)
        self.assertTrue(p["assets"][0]["filename"].startswith("assets/big-game-"))

    def test_limit_applies_after_the_move(self):
        with self.assertRaisesRegex(ConvertError, "256 KB limit"):
            build(f'<img src="{uri(BIG)}">' + "a" * (MAX_SECTION_BYTES + 1), **PLAN)
