"""Local browser interface (Streamlit). Convert an HTML file, review what will be created, import it.

The only write is the confirmed import at the end of the page (importer.py); every other Shopify call is read-only.

Run from the project root:  .venv/bin/streamlit run lp_importer/app.py
Uploaded HTML is only ever shown as source text; it is never rendered or executed here.
"""
import json
from pathlib import Path

import streamlit as st

from lp_importer import shopify
from lp_importer.connection import find_conflicts, list_layouts, verify
from lp_importer.convert import ConvertError, build, convert, extract_images, name_errors, size_error, slug
from lp_importer.importer import ELIGIBLE_ROLES, SKIPPED, VERIFIED, admin_page_url, editor_url, fingerprint, run_import

S = st.session_state
NAMES = {"title": "Page title", "section": "Section name", "template": "Template name", "handle": "URL handle"}
PREVIEW_CHARS = 50_000


def theme_label(t):
    return ("🔴 LIVE THEME | " if t["role"] == "MAIN" else "") + f"{t['name']} | ID {t['id'].rsplit('/', 1)[-1]} | {t['role']}"


def shopify_error(e):
    st.error("Could not read from Shopify.")
    st.text(str(e))  # st.text: Shopify's wording is never rendered as markdown


def suggest(name, value):
    """Fill a name, unless it was edited by hand. The field gets a new key: a click made before the browser shows the new value
    still sends the old one, and under the old key it is ignored instead of replacing the suggestion."""
    if name not in S.edited and value != S.names[name]:
        S.names[name] = S.suggested[name] = value
        S.version[name] += 1


def suggest_from_title():
    for k in ("section", "template", "handle"):
        suggest(k, slug(S.names["title"]))


def on_edit(name, key):
    S.edited.add(name)
    S.names[name] = S[key]
    if name == "title":
        suggest_from_title()


def name_field(place, name):
    key = f"{name}:{S.version[name]}"
    # The suggestion is the default value, not session state: defaults reach the browser even when a click cancels an update.
    place.text_input(NAMES[name], value=S.suggested[name], key=key, on_change=on_edit, args=(name, key))


def on_upload():
    S.pop("converted", None)
    if S.upload:
        try:
            S.converted = convert(S.upload.getvalue())
        except ConvertError as e:
            S.converted = {"error": str(e)}
            return
        suggest("title", S.converted["title"] or Path(S.upload.name).stem)
        suggest_from_title()


S.setdefault("edited", set())
S.setdefault("names", dict.fromkeys(NAMES, ""))
S.setdefault("suggested", dict.fromkeys(NAMES, ""))
S.setdefault("version", dict.fromkeys(NAMES, 0))

st.set_page_config(page_title="Nutricost Landing Page Importer", layout="wide")
st.title("Nutricost Landing Page Importer")
st.caption("Nothing is written to Shopify until you confirm the import in step 5.")

st.header("Shopify connection")
missing = shopify.missing_settings(shopify.read_env())
if missing:
    st.warning("Not configured yet. Copy .env.example to .env in the importer folder and fill in: " + ", ".join(missing))

if st.button("Verify connection (read-only)", type="primary", disabled=bool(missing)):
    for k in ("connection", "layouts", "conflicts"):
        S.pop(k, None)
    try:
        with st.spinner("Checking Shopify..."):
            S.connection = verify(shopify.ShopifyClient.from_env())
    except shopify.ShopifyError as e:
        shopify_error(e)

r = S.get("connection")
if r:
    failed = [c for c in r["checks"] if not c[0]]
    if failed:
        st.warning(f"Connected, but {len(failed)} check(s) need attention.")
    else:
        st.success("Connected. All read-only checks passed.")
    with st.expander("Connection details", expanded=bool(failed)):
        st.text(f"Store: {r['store']} ({r['domain']})\nApp: {r['app']}\nGranted scopes: {', '.join(r['scopes']) or 'none'}")
        for ok, label, detail in r["checks"]:
            st.text(f"{'✅' if ok else '❌'} {label}: {detail}")
        st.info("Writing theme files also needs a Shopify exemption for the app. A read-only check cannot confirm it.")

st.header("1. HTML file")
st.file_uploader("Drag and drop one .html file, or browse for it", type="html", key="upload", on_change=on_upload)
page = S.get("converted")
if page and "error" in page:
    st.error("This file cannot be imported.")
    st.text(page["error"])
    page = None
# Images only move out of a section that is over the limit; build() does that once the names are known.
oversized = page and size_error(page["markup"])
too_big = oversized and size_error(extract_images(page["markup"], "x")[0])
if too_big:
    st.error("Import blocked. " + too_big)
    page = None
if page and page["warnings"]:
    st.warning(f"{len(page['warnings'])} thing(s) to check in this file:")
    for w in page["warnings"]:
        st.text("• " + w)

st.header("2. Destination")
theme = layout = None
if not r:
    st.info("Verify the connection to choose a theme and layout.")
elif not (eligible := [t for t in r["themes"] if t["role"] in ELIGIBLE_ROLES]):
    st.warning("No themes that can be changed were found in this store.")
else:
    theme = st.selectbox("Theme", eligible, index=None, placeholder="Choose a theme", key="theme",
                         format_func=theme_label)
if theme:
    if theme["role"] == "MAIN":
        st.warning("This is the live theme your customers see. The import only adds new files to it, and the page stays hidden until you publish it.")
    layouts = S.setdefault("layouts", {})
    if theme["id"] not in layouts:
        try:
            with st.spinner("Reading layouts..."):
                layouts[theme["id"]] = list_layouts(shopify.ShopifyClient.from_env(), theme["id"])
        except shopify.ShopifyError as e:
            shopify_error(e)
    choices = layouts.get(theme["id"])
    if choices:
        layout = st.selectbox("Layout", choices, index=choices.index("theme") if "theme" in choices else None,
                              placeholder="Choose a layout", key=f"layout:{theme['id']}")
    elif choices == []:
        st.warning("This theme has no layouts.")

st.header("3. Names")
name_field(st, "title")
for k, col in zip(("section", "template", "handle"), st.columns(3)):
    name_field(col, k)
st.caption("The page is always created as a draft. Publish it in Shopify when it is ready.")
names = S.names
names_wrong = name_errors(names["section"], names["template"], names["title"], names["handle"]) if page else []
for e in names_wrong:
    st.error(e)

st.header("4. Review")
todo = [text for ok, text in ((page, "add an HTML file that can be imported"), (theme, "choose a theme"), (layout, "choose a layout"),
                              (not names_wrong, "fix the names above")) if not ok]
if todo:
    st.info("Before the review: " + ", ".join(todo) + ".")
    st.stop()

try:
    plan = build(page["markup"], layout=layout, **names)
except ConvertError as e:  # the schema can push a borderline file over the limit
    st.error(f"Import blocked. {e}")
    st.stop()
st.text(f"Store: {r['store']} ({r['domain']})\nTheme: {theme_label(theme)}")

if plan["assets"]:
    st.subheader("Theme images")
    st.info(f"The section is over Shopify's 256 KB limit, so its {len(plan['assets'])} embedded image(s) become theme files. "
            "Each keeps its exact original data; only the references in the HTML change.")
    if any(a["in_script"] for a in plan["assets"]):
        st.warning("Some of these images are used inside scripts. Check those features after the import.")
    st.dataframe([{"File": a["filename"], "Size (bytes)": a["size"]} for a in plan["assets"]], hide_index=True)

for n, (kind, lang, label) in enumerate((("section", "html", "Liquid section"), ("template", "json", "Page template")), 1):
    content, filename = plan[kind]["content"], plan[kind]["filename"]
    st.subheader(f"{n}. {label}")
    st.text(f"{filename} ({len(content.encode()):,} bytes)")
    with st.expander("Show source", expanded=kind == "template"):
        st.code(content[:PREVIEW_CHARS], language=lang, height=400 if kind == "section" else "content")
        if len(content) > PREVIEW_CHARS:
            st.caption(f"Showing the first {PREVIEW_CHARS:,} characters. Download the file to see all of it.")
    st.download_button(f"Download {label.lower()}", content.encode(), file_name=filename.rsplit("/", 1)[-1], mime="text/plain", key=f"dl:{kind}")

st.subheader("3. Shopify page")
st.text(f"/pages/{plan['page']['handle']} | Draft (hidden)")
st.code(json.dumps(plan["page"], indent=2, ensure_ascii=False), language="json")

st.subheader("Conflicts")
target = (theme["id"], names["section"], names["template"], names["handle"], tuple(a["filename"] for a in plan["assets"]))
if st.button("Check for conflicts (read-only)"):
    S.pop("conflicts", None)
    try:
        with st.spinner("Checking Shopify..."):
            S.conflicts = (target, find_conflicts(shopify.ShopifyClient.from_env(), *target))
    except shopify.ShopifyError as e:
        shopify_error(e)
checked = S.get("conflicts")
if not checked or checked[0] != target:  # a result for other names or another theme says nothing about these
    st.info("Not checked yet for these names and this theme.")
elif checked[1]:
    st.error("These already exist. Choose other names; nothing will be overwritten.")
    for c in checked[1]:
        st.text("• " + c)
else:
    st.success("No conflicts: none of these resources exists yet.")

st.header("5. Import")
destination = {"domain": r["domain"], "theme": theme["id"], "role": theme["role"], "layout": layout}
code = fingerprint(destination, plan)
done = S.get("result")
if done and done[0] == code:  # also stops a double click from importing twice
    report = done[1]
    if all(row["status"] == VERIFIED for row in report):
        st.success("Import complete. Everything was created and verified.")
        # A handle Shopify changed is reported as a mismatch, so here the planned one is the final one.
        st.link_button("Open in theme editor", editor_url(r["domain"], theme["id"], plan["page"]["handle"]))
        st.link_button("Open page in Shopify", admin_page_url(r["domain"], report[-1]["detail"]))  # a verified page's detail is its id
        st.caption("Both need a Shopify admin sign-in. The page is still hidden, so there is no storefront preview link, "
                   "and the admin's own Preview button shows the live theme.")
    else:
        st.error("The import stopped early. Nothing was retried or removed. This is what is in the store:")
    for row in report:
        icon = {VERIFIED: "✅", SKIPPED: "➖"}.get(row["status"], "❌")
        st.text(f"{icon} {row['name']}: {row['status']}" + (f" ({row['detail']})" if row["detail"] else ""))
else:
    images = f"{len(plan['assets'])} image(s), " if plan["assets"] else ""
    st.text(f"Creates {images}the section and the template on: {theme_label(theme)}\nCreates the page as a draft.")
    # The key holds the fingerprint, so any change to the import clears the confirmation.
    sure = st.checkbox("I reviewed the resources above and want to create them "
                       + ("on the LIVE theme" if theme["role"] == "MAIN" else "in Shopify"), key=f"sure:{code}")
    if st.button("Import to Shopify", type="primary", disabled=not sure):
        try:
            with st.spinner("Importing. Keep this page open..."):
                S.result = (code, run_import(shopify.ShopifyClient.from_env(read_only=False), destination, plan))
        except shopify.ShopifyError as e:
            st.error("Nothing was written to Shopify.")
            st.text(str(e))
        else:
            S.pop("conflicts", None)  # "none exists yet" is no longer true
            st.rerun()
