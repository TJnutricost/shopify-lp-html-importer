"""The import itself: section, then template, then page. Each step is verified by reading it back before the next one starts.

Every write is sent once. Nothing is retried, overwritten or deleted; the report says what is really in the store.
"""
import hashlib
import json
import re
import time

from .convert import MAX_SECTION_BYTES
from .shopify import AccessDenied, ApiError, AuthError, ShopifyError

MAX_TEMPLATE_BYTES = 512_000
ELIGIBLE_ROLES = ("MAIN", "UNPUBLISHED", "DEVELOPMENT")  # Shopify restricts DEMO, LOCKED and ARCHIVED themes
KINDS = ("section", "template", "page")
VERIFIED, MISMATCH, FAILED, UNKNOWN, SKIPPED = "created and verified", "created, but different", "not created", "unknown", "not attempted"

PREFLIGHT_QUERY = """query Preflight($theme: ID!, $files: [String!]!, $handle: String!) {
  shop { myshopifyDomain }
  theme(id: $theme) { name role processing files(first: 10, filenames: $files) { nodes { filename } userErrors { code filename } } }
  pages(first: 10, query: $handle) { nodes { title handle } }
}"""

FILE_QUERY = """query File($theme: ID!, $files: [String!]!) {
  theme(id: $theme) { files(first: 1, filenames: $files) {
    nodes { filename checksumMd5 body { ... on OnlineStoreThemeFileBodyText { content } } }
    userErrors { code filename }
  } }
}"""

PAGE_FIELDS = "id title handle templateSuffix isPublished"
PAGE_QUERY = "query Page($id: ID!) { page(id: $id) { %s } }" % PAGE_FIELDS
PAGE_BY_HANDLE_QUERY = "query PageByHandle($handle: String!) { pages(first: 10, query: $handle) { nodes { %s } } }" % PAGE_FIELDS

FILE_CREATE = """mutation CreateThemeFile($theme: ID!, $files: [OnlineStoreThemeFilesUpsertFileInput!]!) {
  themeFilesUpsert(themeId: $theme, files: $files) { upsertedThemeFiles { filename } userErrors { code filename message } }
}"""

PAGE_CREATE = """mutation CreatePage($page: PageCreateInput!) {
  pageCreate(page: $page) { page { id } userErrors { code field message } }
}"""


class Refused(ShopifyError):
    """Stopped by a check before anything was written."""


def fingerprint(target, plan):
    """Identifies one exact import: destination and all three resources."""
    return hashlib.sha256(json.dumps([target, plan], sort_keys=True).encode()).hexdigest()[:12]


def _files(data):
    if not data["theme"]:
        raise ApiError("The selected theme no longer exists.")
    files = data["theme"]["files"]
    errors = [e["code"] for e in files["userErrors"] if e["code"] != "NOT_FOUND"]
    if errors:  # an unreadable file must not look like a missing one
        raise ApiError("Shopify could not read the theme files: " + ", ".join(errors))
    return {n["filename"]: n for n in files["nodes"]}


def preflight(client, target, plan):
    """Read-only. Raises unless all three resources can be created new on the reviewed destination."""
    for kind, limit in (("section", MAX_SECTION_BYTES), ("template", MAX_TEMPLATE_BYTES)):
        if len(plan[kind]["content"].encode()) > limit:
            raise Refused(f"The {kind} is over Shopify's size limit.")
    if plan["page"]["isPublished"] is not False:
        raise Refused("The page must be created as a draft.")
    stem, suffix = plan["section"]["filename"].removesuffix(".liquid"), plan["template"]["filename"].removesuffix(".json")
    layout, handle = f"layout/{target['layout']}.liquid", plan["page"]["handle"]
    data = client.graphql(PREFLIGHT_QUERY, {
        "theme": target["theme"], "handle": f'handle:"{handle}"',
        "files": [stem + ".liquid", stem + ".json", suffix + ".json", suffix + ".liquid", layout]})
    domain = data["shop"]["myshopifyDomain"]
    if not target["domain"] == client.domain == domain:
        raise Refused(f"The store changed since the review: reviewed {target['domain']}, now {domain}.")
    found = _files(data)
    theme = data["theme"]
    if theme["role"] not in ELIGIBLE_ROLES:
        raise Refused(f"Shopify does not allow changes to this theme (role {theme['role']}).")
    if theme["role"] != target["role"]:  # for example, someone published it in the meantime
        raise Refused(f"The theme's role changed since the review: it was {target['role']}, now it is {theme['role']}.")
    if theme["processing"]:
        raise Refused("Shopify is still processing the theme.")
    if layout not in found:
        raise Refused(f"The layout no longer exists on this theme: {layout}")
    taken = [n for n in found if n != layout] + [f"/pages/{handle}" for p in data["pages"]["nodes"] if p["handle"] == handle]
    if taken:
        raise Refused("Already exists, nothing will be overwritten: " + ", ".join(taken))
    return theme


def _step(send, read, problems, wait):
    """Send one write once, then look at what the store holds. -> (status, detail)"""
    lost = ""
    try:
        refused = send()
        if refused:
            return FAILED, "Shopify refused it: " + "; ".join(f"{e['code']}: {e['message']}" for e in refused)
    except (AccessDenied, AuthError) as e:
        return FAILED, str(e)
    except ShopifyError as e:  # for example a timeout: it may have been created, so look instead of sending it again
        lost = f"{e} "
    for attempt in range(5):  # theme file writes are asynchronous
        if attempt:
            wait(2)
        try:
            found = read()
        except ShopifyError as e:
            why = f"It could not be read back: {e}"
            continue
        if found:
            wrong = problems(found)
            return (MISMATCH, "; ".join(wrong)) if wrong else (VERIFIED, found.get("id") or "")
        why = "It was not found afterwards."
    return UNKNOWN, f"{lost}{why} Check in Shopify before trying again."


def _template_parts(text):
    """What a template means, whatever its formatting. Shopify may add a comment on top or reformat the JSON."""
    t = json.loads(re.sub(r"\A\s*/\*.*?\*/", "", text, flags=re.S))
    return t.get("layout", "theme"), t["order"], {k: v["type"] for k, v in t["sections"].items()}


def _file_problems(kind, content):
    def problems(found):
        if found["checksumMd5"] == hashlib.md5(content.encode()).hexdigest():
            return []
        if kind == "template":
            try:
                if _template_parts(found["body"]["content"]) == _template_parts(content):
                    return []
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        return ["The stored content differs from what was sent."]
    return problems


def run_import(client, target, plan, wait=time.sleep):
    """target: {domain, theme, role, layout}; plan: from convert.build(). Raises when nothing was written; otherwise returns
    [{kind, name, status, detail}] for all three resources, stopping at the first one that is not verified."""
    preflight(client, target, plan)
    page, theme = plan["page"], target["theme"]
    page_id = None

    def payload(data, key):
        if not data.get(key):
            raise ApiError("Shopify returned no result.")
        return data[key]

    def create_file(kind):
        f = plan[kind]
        return payload(client.graphql(FILE_CREATE, {"theme": theme, "files": [
            {"filename": f["filename"], "body": {"type": "TEXT", "value": f["content"]}}]}), "themeFilesUpsert")["userErrors"]

    def read_file(kind):
        name = plan[kind]["filename"]
        return _files(client.graphql(FILE_QUERY, {"theme": theme, "files": [name]})).get(name)

    def create_page():
        nonlocal page_id
        result = payload(client.graphql(PAGE_CREATE, {"page": page}), "pageCreate")
        page_id = (result["page"] or {}).get("id")
        return result["userErrors"]

    def read_page():
        if page_id:
            return client.graphql(PAGE_QUERY, {"id": page_id})["page"]
        nodes = client.graphql(PAGE_BY_HANDLE_QUERY, {"handle": f'handle:"{page["handle"]}"'})["pages"]["nodes"]
        return next((p for p in nodes if p["handle"] == page["handle"]), None)

    def page_problems(found):
        return [f"{k} is {found[k]!r}, expected {v!r}" for k, v in page.items() if found[k] != v]

    steps = {k: (lambda k=k: create_file(k), lambda k=k: read_file(k), _file_problems(k, plan[k]["content"])) for k in KINDS[:2]}
    steps["page"] = (create_page, read_page, page_problems)
    names = {**{k: plan[k]["filename"] for k in KINDS[:2]}, "page": f"/pages/{page['handle']}"}
    report = [{"kind": k, "name": names[k], "status": SKIPPED, "detail": ""} for k in KINDS]
    for row in report:
        row["status"], row["detail"] = _step(*steps[row["kind"]], wait)
        if row["status"] != VERIFIED:
            break
    return report
