"""Turn an uploaded HTML file into a Liquid section, a JSON page template and a page plan. Pure text work: nothing is executed or sent.

Conversion rules (from real Nutricost landing pages): a section renders inside the theme's own <body>, so the document shell
(doctype, <html>, <head>, <body> tags) and head-only tags (<title>, <meta>, <base>) are removed. Everything else is kept byte for byte.
"""
import base64
import binascii
import hashlib
import json
import re
import unicodedata
from html.parser import HTMLParser

MAX_SECTION_BYTES = 256_000  # Shopify's limit is "256 KB" without saying KB or KiB: use the smaller
SECTION_ID = "main"  # letters and digits only
HEAD_TAGS = {"title", "meta", "link", "style", "script", "base", "noscript", "template"}
URL_ATTRS = ("src", "href", "srcset", "poster", "action", "data", "xlink:href")
IMAGE_TYPES = {"png": "png", "jpeg": "jpg", "jpg": "jpg", "gif": "gif", "webp": "webp", "avif": "avif", "svg+xml": "svg"}
EMBEDDED_IMAGE = re.compile(r"(?<![\w{])data:image/([a-z+]+)(?:;[\w.=-]+)*;base64,([A-Za-z0-9+/]+={0,2})", re.I)
RAW, ENDRAW = "{% raw %}", "{% endraw %}"
LINK_TAGS = {"a", "area", "form"}  # root-relative URLs are fine here: they point at store pages


class ConvertError(Exception):
    pass


class _Scan(HTMLParser):
    """Records which character ranges to replace, plus what the warnings need. Script and style contents are never parsed as tags."""

    def __init__(self, source):
        super().__init__()
        self.source = source
        self.lines = [0] + [m.end() for m in re.finditer("\n", source)]
        self.edits, self.urls, self.css, self.removed = [], [], [], []
        self.title, self.title_at = "", None
        self.in_head, self.in_style = True, False
        self.body_attrs, self.html_attrs, self.wrapped = None, [], False
        self.feed(source)
        self.close()
        if self.wrapped:  # </body> is optional in HTML
            self.edits.append((len(source), len(source), "\n</div>"))

    def here(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def cut(self, start, end, new=""):
        self.edits.append((start, end, new))

    def tag_end(self, start):
        i = self.source.find(">", start)
        return len(self.source) if i < 0 else i + 1

    def handle_decl(self, decl):
        if decl.lower().startswith("doctype"):
            self.cut(self.here(), self.tag_end(self.here()))

    def handle_starttag(self, tag, attrs):
        start, text = self.here(), self.get_starttag_text()
        end = start + len(text)
        if tag in ("html", "head", "body"):
            self.in_head = tag != "body"
            if tag == "html":
                self.html_attrs = attrs
            if tag == "body" and self.body_attrs is None:
                self.body_attrs = attrs
                self.wrapped = bool(attrs)
                self.cut(start, end, "<div" + text[5:] if attrs else "")
            else:
                self.cut(start, end)
            return
        if self.in_head and tag not in HEAD_TAGS:
            self.in_head = False
        if self.in_head and tag in ("meta", "base"):
            self.cut(start, end)
            d = dict(attrs)
            if "charset" not in d and (d.get("name") or "").lower() != "viewport":
                self.removed.append(text)
            return
        if self.in_head and tag == "title":
            self.title_at = start
        self.in_style = tag == "style"
        for name, value in attrs:
            if name in URL_ATTRS and value:
                self.urls += [(tag, u) for u in (srcset_urls(value) if name == "srcset" else [value.strip()])]
            elif name == "style" and value:
                self.css.append(value)

    def handle_endtag(self, tag):
        start = self.here()
        end = self.tag_end(start)
        if tag in ("html", "head", "body"):
            self.in_head = self.in_head and tag != "head"
            closes = tag == "body" and self.wrapped
            self.cut(start, end, "</div>" if closes else "")
            if closes:
                self.wrapped = False
        elif tag == "title" and self.title_at is not None:
            self.cut(self.title_at, end)
            self.title_at = None
        elif tag == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.title_at is not None:
            self.title += data
        elif self.in_style:
            self.css.append(data)


def srcset_urls(value):
    if value.strip().startswith("data:"):  # data URIs contain commas
        return []
    return [part.split()[0] for part in re.split(r",\s+", value) if part.split()]


def is_unresolved(tag, url):
    if re.match(r"(?i)[a-z][a-z0-9+.-]*:|//|#|\?", url):
        return False
    return not (url.startswith("/") and tag in LINK_TAGS)


def short(items, n=20):
    items = list(dict.fromkeys(i if len(i) <= 100 else i[:97] + "..." for i in items))
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def convert(data):
    """Uploaded bytes -> {markup, title, warnings}. Raises ConvertError when the file cannot be converted faithfully."""
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConvertError("The file is not UTF-8 text. Save it again as UTF-8.") from None
    if not source.strip():
        raise ConvertError("The file is empty.")
    if re.search(r"\{%-?\s*endraw\s*-?%\}", source):
        raise ConvertError("The file contains a Liquid endraw tag, which cannot be shown safely inside a section.")

    scan = _Scan(source)
    out, at = [], 0
    for start, end, new in scan.edits:
        out += [source[at:start], new]
        at = end
    markup = "".join(out + [source[at:]]).strip()
    if not markup:
        raise ConvertError("The file has no page content.")

    css = "\n".join(scan.css)
    urls = scan.urls + [("style", u) for u in re.findall(r"""url\(\s*["']?([^"')\s]+)""", css)]
    urls += [("style", u) for u in re.findall(r"""@import\s+["']([^"']+)""", css)]
    warnings = []
    if unresolved := [u for t, u in urls if is_unresolved(t, u)]:
        warnings.append("These files or links are relative and will not resolve on Shopify: " + short(unresolved))
    if insecure := [u for t, u in urls if t not in LINK_TAGS and u.lower().startswith("http://")]:
        warnings.append("These use http:// and browsers may block them: " + short(insecure))
    if shared := re.findall(r"(?:^|[{},;]|\*/)\s*(html|body|:root|\*)(?=[\s,{:.>\[#])", css):
        warnings.append(f"CSS rules for {short(shared)} apply to the whole page, including the theme's header and footer.")
    if scan.body_attrs:
        warnings.append("The <body> tag's attributes were moved to a <div> around the content.")
        if any(k.startswith("on") for k, _ in scan.body_attrs):
            warnings.append("The <body> tag has event handlers (such as onload) that may not fire on a <div>.")
        if any(k in ("class", "id") for k, _ in scan.body_attrs):
            warnings.append("CSS or scripts that target the <body> tag's class or id together with 'body' may no longer match.")
    if extra := [k for k, _ in scan.html_attrs if k not in ("lang", "dir")]:
        warnings.append("Attributes on the <html> tag were dropped: " + short(extra))
    if scan.removed:
        warnings.append("Head tags the theme layout controls were removed: " + short(scan.removed))
    if re.search(r"\{\{|\{%", markup):
        markup = f"{RAW}{markup}\n{ENDRAW}"
        warnings.append("The file contains {{ or {%. It is kept as literal text and will not run as Liquid.")
    return {"markup": markup, "title": " ".join(scan.title.split()), "warnings": warnings}


def slug(text):
    ascii_ = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"['’]", "", ascii_)).strip("-")[:80].strip("-")


def name_errors(section, template, title, handle):
    errors = []
    for label, value in (("Section name", section), ("Template name", template)):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", value):
            errors.append(f"{label}: use 1 to 100 lowercase letters, digits, hyphens or underscores, without a file extension.")
    if not title.strip() or len(title) > 255:
        errors.append("Page title: enter 1 to 255 characters.")
    if len(handle) > 255 or not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", handle):
        errors.append("URL handle: use lowercase letters and digits separated by single hyphens.")
    return errors


def extract_images(markup, section):
    """Move embedded base64 images to theme assets: (markup, [{filename, base64, size, in_script}]). Only the data URIs change, and
    every image keeps its exact bytes. Anything that is not cleanly encoded stays where it is."""
    scripts = [m.span() for m in re.finditer(r"<script\b.*?</script>", markup, re.S | re.I)]
    literal = markup.startswith(RAW)  # convert() only adds this around text that must not run as Liquid
    assets = {}

    def move(m):
        kind, data = IMAGE_TYPES.get(m[1].lower()), m[2]
        try:
            image = base64.b64decode(data, validate=True)
        except binascii.Error:
            return m[0]
        if not kind or base64.b64encode(image).decode() != data:
            return m[0]
        name = f"{section}-{hashlib.sha256(image).hexdigest()[:12]}.{kind}"
        asset = assets.setdefault(name, {"filename": f"assets/{name}", "base64": data, "size": len(image), "in_script": False})
        asset["in_script"] |= any(a <= m.start() < b for a, b in scripts)
        # asset_url starts with "//"; the scheme makes it a complete URL like the one it replaces, which scripts may rely on
        url = f"https:{{{{ '{name}' | asset_url }}}}"
        return f"{ENDRAW}{url}{RAW}" if literal else url

    return EMBEDDED_IMAGE.sub(move, markup), list(assets.values())


def build(markup, section, template, title, handle, layout):
    """Everything exactly as it would be submitted. Embedded images move to theme assets only when the section is over Shopify's limit.
    Raises ConvertError when it is still over the limit after that."""
    schema = json.dumps({"name": title.strip()[:25].strip()}, ensure_ascii=False)
    # "%}" or "{%" in a title must not end the schema tag early
    schema = schema.replace("%", "\\u0025")
    tail = f"\n\n{{% schema %}}\n{schema}\n{{% endschema %}}\n"
    assets = []
    if size_error(markup + tail):
        markup, assets = extract_images(markup, section)
    if too_big := size_error(markup + tail):
        raise ConvertError(too_big)
    return {
        "assets": assets,
        "section": {"filename": f"sections/{section}.liquid", "content": markup + tail},
        "template": {"filename": f"templates/page.{template}.json",
                     "content": json.dumps({"layout": layout, "sections": {SECTION_ID: {"type": section, "settings": {}}},
                                            "order": [SECTION_ID]}, indent=2) + "\n"},
        # Always a draft, and always explicit: Shopify publishes the page when isPublished is left out
        "page": {"title": title.strip(), "handle": handle, "templateSuffix": template, "isPublished": False},
    }


def size_error(content):
    size = len(content.encode())
    if size > MAX_SECTION_BYTES:
        return (f"Even with any embedded images moved to theme files, the section is {size / 1000:,.0f} KB, "
                "over Shopify's 256 KB limit.")
    return None
