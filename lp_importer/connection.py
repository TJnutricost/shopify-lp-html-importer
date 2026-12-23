"""Read-only verification of the Shopify connection and the app's effective permissions."""
from .shopify import AccessDenied, ApiError

IDENTITY_QUERY = """query Identity {
  shop { name myshopifyDomain }
  currentAppInstallation { app { title } accessScopes { handle } }
}"""

THEMES_QUERY = """query Themes {
  themes(first: 250) { nodes { id name role } }
  live: themes(first: 1, roles: [MAIN]) {
    nodes { files(first: 50, filenames: ["layout/*"]) { nodes { filename } userErrors { code filename } } }
  }
}"""

PAGES_QUERY = "query Pages { pages(first: 1) { nodes { id templateSuffix } } }"

PAGE_WRITE = ("write_content", "write_online_store_pages")


def verify(client):
    """Report {store, domain, app, scopes, checks, themes}. Each check is (ok, label, detail).
    Authentication and network errors propagate; a denied read is recorded as a failed check."""
    client.authenticate()
    who = client.graphql(IDENTITY_QUERY)
    install = who["currentAppInstallation"]
    scopes = sorted(s["handle"] for s in install["accessScopes"])
    domain = who["shop"]["myshopifyDomain"]
    checks = [(domain == client.domain, "Store matches .env", f"{domain} (configured: {client.domain})")]
    themes = []

    try:
        data = client.graphql(THEMES_QUERY)
        themes = data["themes"]["nodes"]
        checks.append((bool(themes), "Read themes", f"{len(themes)} found"))
        files = [t["files"] for t in data["live"]["nodes"] if t["files"]]
        layouts = [n["filename"] for f in files for n in f["nodes"]]
        errors = [e["code"] for f in files for e in f["userErrors"]]
        checks.append((bool(layouts) and not errors, "Read theme files",
                       "Live theme layouts: " + (", ".join(layouts) or "none") + (f" (errors: {', '.join(errors)})" if errors else "")))
    except AccessDenied as e:
        checks.append((False, "Read themes and theme files", f"Needs read_themes. {e}"))

    try:
        client.graphql(PAGES_QUERY)
        checks.append((True, "Read pages", "OK"))
    except AccessDenied as e:
        checks.append((False, "Read pages", f"Needs read_content or read_online_store_pages. {e}"))

    checks.append(("write_themes" in scopes, "Scope for later: write theme files", "write_themes"))
    checks.append((any(s in scopes for s in PAGE_WRITE), "Scope for later: create pages", " or ".join(PAGE_WRITE)))
    return {"store": who["shop"]["name"], "domain": domain, "app": install["app"]["title"],
            "scopes": scopes, "checks": checks, "themes": themes}


LAYOUTS_QUERY = """query Layouts($theme: ID!) {
  theme(id: $theme) { files(first: 250, filenames: ["layout/*"]) { nodes { filename } userErrors { code filename } } }
}"""

CONFLICTS_QUERY = """query Conflicts($theme: ID!, $files: [String!]!, $handle: String!) {
  theme(id: $theme) { files(first: 50, filenames: $files) { nodes { filename } userErrors { code filename } } }
  pages(first: 10, query: $handle) { nodes { id title handle } }
}"""


def _filenames(data):
    if not data["theme"]:
        raise ApiError("The selected theme no longer exists.")
    files = data["theme"]["files"]
    errors = [e["code"] for e in files["userErrors"] if e["code"] != "NOT_FOUND"]
    if errors:  # an unreadable file must not look like a missing one
        raise ApiError("Shopify could not read the theme files: " + ", ".join(errors))
    return [n["filename"] for n in files["nodes"]]


def list_layouts(client, theme_id):
    """Layout names as a JSON template refers to them (no folder or extension)."""
    names = _filenames(client.graphql(LAYOUTS_QUERY, {"theme": theme_id}))
    return sorted(n.removeprefix("layout/").removesuffix(".liquid") for n in names if n.endswith(".liquid"))


def find_conflicts(client, theme_id, section, template, handle, assets=()):
    """Existing resources the import would collide with, as readable lines. Read-only."""
    files = [f"sections/{section}.liquid", f"sections/{section}.json",
             f"templates/page.{template}.json", f"templates/page.{template}.liquid", *assets]
    taken = []
    for i in range(0, len(files), 50):  # Shopify looks up at most 50 names at once
        data = client.graphql(CONFLICTS_QUERY, {"theme": theme_id, "handle": f'handle:"{handle}"', "files": files[i:i + 50]})
        taken += _filenames(data)
    return [f"Theme file already exists: {n}" for n in taken] + [
        f"Page already exists: {p['title']} (/pages/{p['handle']})" for p in data["pages"]["nodes"] if p["handle"] == handle]
