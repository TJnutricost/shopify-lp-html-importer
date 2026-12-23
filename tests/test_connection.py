import unittest

from lp_importer.connection import (CONFLICTS_QUERY, IDENTITY_QUERY, LAYOUTS_QUERY, PAGES_QUERY, THEMES_QUERY, find_conflicts,
                                    list_layouts, verify)
from lp_importer.shopify import AccessDenied, ApiError, AuthError

FULL = ("read_themes", "write_themes", "read_content", "write_content")


def files(*names, errors=()):
    return {"theme": {"files": {"nodes": [{"filename": n} for n in names], "userErrors": [{"code": c, "filename": "x"} for c in errors]}}}


class FakeClient:
    domain = "demo.myshopify.com"

    def __init__(self, scopes=FULL, denied=(), shop="demo.myshopify.com", file_errors=()):
        self.denied = denied
        self.replies = {
            IDENTITY_QUERY: {"shop": {"name": "Demo", "myshopifyDomain": shop},
                             "currentAppInstallation": {"app": {"title": "Importer"}, "accessScopes": [{"handle": s} for s in scopes]}},
            THEMES_QUERY: {"themes": {"nodes": [{"id": "gid://shopify/OnlineStoreTheme/7", "name": "Dawn", "role": "MAIN"}]},
                           "live": {"nodes": [{"files": {"nodes": [{"filename": "layout/theme.liquid"}],
                                                         "userErrors": [{"code": c, "filename": "x"} for c in file_errors]}}]}},
            PAGES_QUERY: {"pages": {"nodes": []}},
            LAYOUTS_QUERY: files("layout/theme.liquid", "layout/landing.liquid", "layout/notes.txt"),
            CONFLICTS_QUERY: {**files(), "pages": {"nodes": []}}}
        self.variables = None

    def authenticate(self):
        pass

    def graphql(self, query, variables=None):
        if query in self.denied:
            raise AccessDenied("denied")
        self.variables = variables
        return self.replies[query]


def failed(client):
    return [label for ok, label, _ in verify(client)["checks"] if not ok]


class Verify(unittest.TestCase):
    def test_all_good(self):
        r = verify(FakeClient())
        self.assertTrue(all(ok for ok, _, _ in r["checks"]), r["checks"])
        self.assertEqual(r["themes"][0]["name"], "Dawn")

    def test_problems_are_reported_individually(self):
        self.assertEqual(failed(FakeClient(shop="other.myshopify.com")), ["Store matches .env"])
        self.assertEqual(failed(FakeClient(file_errors=["ERROR"])), ["Read theme files"])
        self.assertEqual(failed(FakeClient(denied=[THEMES_QUERY])), ["Read themes and theme files"])
        self.assertEqual(failed(FakeClient(denied=[PAGES_QUERY])), ["Read pages"])
        self.assertEqual(failed(FakeClient(scopes=["read_themes", "write_online_store_pages"])), ["Scope for later: write theme files"])

    def test_auth_failure_propagates(self):
        c = FakeClient()
        c.authenticate = lambda: (_ for _ in ()).throw(AuthError("no"))
        with self.assertRaises(AuthError):
            verify(c)


class Destination(unittest.TestCase):
    def test_layout_names(self):
        self.assertEqual(list_layouts(FakeClient(), "t"), ["landing", "theme"])

    def test_conflicts(self):
        c = FakeClient()
        self.assertEqual(find_conflicts(c, "t", "s", "p", "h"), [])
        self.assertIn("templates/page.p.liquid", c.variables["files"])
        c.replies[CONFLICTS_QUERY] = {**files("sections/s.liquid", errors=["NOT_FOUND"]), "pages": {"nodes": [
            {"id": "1", "title": "Mine", "handle": "h"}, {"id": "2", "title": "Similar", "handle": "h-2"}]}}
        found = find_conflicts(c, "t", "s", "p", "h")
        self.assertEqual(len(found), 2)
        self.assertIn("Mine", found[1])

    def test_unreadable_is_never_reported_as_free(self):
        c = FakeClient()
        for reply in (files(errors=["TIMEOUT"]), {"theme": None}):
            c.replies[CONFLICTS_QUERY] = {**reply, "pages": {"nodes": []}}
            with self.assertRaises(ApiError):
                find_conflicts(c, "t", "s", "p", "h")

    def test_images_are_checked_too_in_lookups_shopify_accepts(self):
        c, asked = FakeClient(), []

        def graphql(query, v):
            asked.append(len(v["files"]))
            return {**files(*[n for n in v["files"] if n == "assets/a-99.png"]), "pages": {"nodes": []}}
        c.graphql = graphql
        found = find_conflicts(c, "t", "s", "p", "h", [f"assets/a-{i}.png" for i in range(100)])
        self.assertEqual(found, ["Theme file already exists: assets/a-99.png"])
        self.assertEqual((sum(asked), max(asked)), (104, 50))
