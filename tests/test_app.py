"""Drives the real Streamlit script with a temporary .env and a fake client: no network, and the real .env is never read."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

from lp_importer import shopify
from lp_importer.connection import THEMES_QUERY
from test_connection import FakeClient

APP = Path(__file__).resolve().parent.parent / "lp_importer" / "app.py"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.env = Path(tmp.name) / ".env"
        p = mock.patch.object(shopify, "ENV_PATH", self.env)
        p.start()
        self.addCleanup(p.stop)

    def configure(self):
        self.env.write_text("".join(f"{n}=x\n" for n in shopify.ENV_NAMES))


class App(Base):
    def click(self, **patch):
        self.configure()
        with mock.patch.object(shopify.ShopifyClient, "from_env", **patch):
            at = AppTest.from_file(str(APP), default_timeout=30).run()
            at.button[0].click().run()
        self.assertFalse(at.exception)
        return at

    def test_unconfigured(self):
        at = AppTest.from_file(str(APP), default_timeout=30).run()
        self.assertFalse(at.exception)
        self.assertTrue(at.button[0].disabled)
        self.assertIn("SHOPIFY_CLIENT_SECRET", at.warning[0].value)

    def test_verified(self):
        at = self.click(return_value=FakeClient())
        self.assertIn("All read-only checks passed", at.success[0].value)
        self.assertEqual(at.selectbox(key="theme").options, ["🔴 LIVE THEME | Dawn | ID 7 | MAIN"])

    def test_missing_scope_needs_attention(self):
        at = self.click(return_value=FakeClient(scopes=["read_themes"]))
        self.assertIn("2 check(s)", at.warning[0].value)

    def test_connection_error(self):
        at = self.click(side_effect=shopify.AuthError("Authentication failed (HTTP 400)"))
        self.assertEqual(len(at.error), 1)
        self.assertIn("HTTP 400", at.text[0].value)


class Import(Base):
    """Upload to review, with a page whose names and content are known."""
    HTML = b"<html><head><title>Big Sale</title></head><body><script>alert(1)</script><p>Hi</p></body></html>"

    def setUp(self):
        super().setUp()
        self.configure()
        self.client = FakeClient()
        p = mock.patch.object(shopify.ShopifyClient, "from_env", return_value=self.client)
        p.start()
        self.addCleanup(p.stop)
        self.at = AppTest.from_file(str(APP), default_timeout=30).run()

    def upload(self, html=HTML, name="page.html"):
        self.at.file_uploader(key="upload").upload(name, html).run()
        self.assertFalse(self.at.exception)

    def field(self, name):
        return next(t for t in self.at.text_input if t.key.startswith(name + ":"))

    def names(self):
        return [self.field(k).value for k in ("title", "section", "template", "handle")]

    def plan(self):
        self.assertFalse(self.at.exception)
        section, template, page = (c.value for c in self.at.code)
        return section, json.loads(template), json.loads(page)

    def review(self):
        self.upload()
        self.at.button[0].click().run()
        self.at.selectbox(key="theme").select_index(0).run()

    def test_suggestions_never_override_manual_edits(self):
        self.upload()
        self.assertEqual(self.names(), ["Big Sale", "big-sale", "big-sale", "big-sale"])
        self.field("handle").set_value("mine").run()
        self.field("title").set_value("New Title").run()
        self.assertEqual(self.names(), ["New Title", "new-title", "new-title", "mine"])
        self.upload(b"<title>Other</title><p>x</p>", "b.html")
        self.assertEqual(self.names(), ["New Title", "new-title", "new-title", "mine"])

    def test_review_shows_three_linked_resources_as_a_draft(self):
        self.review()
        self.assertEqual(self.at.selectbox[1].options, ["landing", "theme"])
        section, template, page = self.plan()
        self.assertIn("<script>alert(1)</script><p>Hi</p>", section)
        self.assertEqual((template["layout"], template["sections"]["main"]["type"]), ("theme", "big-sale"))
        self.assertEqual((page["templateSuffix"], page["isPublished"]), ("big-sale", False))

    def test_visibility_cannot_be_chosen(self):
        self.review()
        self.assertEqual(len(self.at.radio), 0)
        self.assertIs(self.plan()[2]["isPublished"], False)

    def test_conflict_result_expires_when_names_change(self):
        self.review()
        check = lambda: next(b for b in self.at.button if b.label.startswith("Check for conflicts"))
        check().click().run()
        self.assertTrue(any("No conflicts" in s.value for s in self.at.success))
        self.field("section").set_value("other").run()
        self.assertFalse(any("No conflicts" in s.value for s in self.at.success))

    def test_bad_file_and_bad_names_block_the_review(self):
        self.review()
        self.field("section").set_value("../x").run()
        self.assertEqual(len(self.at.code), 0)
        self.upload(b"\xff", "bad.html")
        self.assertEqual(len(self.at.code), 0)
        self.assertIn("cannot be imported", self.at.error[0].value)

    def test_uploaded_html_is_never_rendered(self):
        self.review()
        shown = [m for m in self.at.markdown if "alert(1)" in m.value] + list(self.at.get("html")) + list(self.at.get("iframe"))
        self.assertEqual(shown, [])

    def test_oversized_file_is_blocked(self):
        self.review()
        for size in (300_000, 256_000):  # far over, and over only once the schema is added
            self.upload(b"a" * size, f"{size}.html")
            self.assertTrue(any("Import blocked" in e.value for e in self.at.error), size)
            self.assertEqual(len(self.at.code), 0)
        self.upload(b"<p>small</p>", "small.html")
        self.assertEqual(len(self.at.code), 3)

    def button(self, label):
        return next((b for b in self.at.button if b.label == label), None)

    def test_live_theme_is_marked_and_can_be_imported_to(self):
        self.review()  # the fake theme is MAIN
        self.assertTrue(any("live theme" in w.value for w in self.at.warning))
        self.assertIn("LIVE theme", self.at.checkbox[0].label)
        self.assertTrue(self.button("Import to Shopify").disabled)
        self.at.checkbox[0].check().run()
        with mock.patch("lp_importer.importer.run_import", return_value=[]) as run:
            self.button("Import to Shopify").click().run()
        self.assertEqual(run.call_args.args[1]["role"], "MAIN")

    def test_restricted_themes_are_not_offered(self):
        nodes = self.client.replies[THEMES_QUERY]["themes"]["nodes"]
        nodes += [{"id": f"gid://shopify/OnlineStoreTheme/{i}", "name": role, "role": role} for i, role in
                  enumerate(("DEMO", "LOCKED", "ARCHIVED", "DEVELOPMENT", "UNPUBLISHED"), 10)]
        self.at.button[0].click().run()
        self.assertEqual(self.at.selectbox(key="theme").options,
                         ["🔴 LIVE THEME | Dawn | ID 7 | MAIN", "DEVELOPMENT | ID 13 | DEVELOPMENT", "UNPUBLISHED | ID 14 | UNPUBLISHED"])

    def ready(self):
        self.client.replies[THEMES_QUERY]["themes"]["nodes"][0]["role"] = "UNPUBLISHED"
        self.review()
        self.at.checkbox[0].check().run()

    def test_import_needs_confirmation_which_any_change_clears(self):
        self.ready()
        self.assertFalse(self.button("Import to Shopify").disabled)
        self.field("handle").set_value("other").run()
        self.assertTrue(self.button("Import to Shopify").disabled)

    def test_import_runs_once_and_reports_each_resource(self):
        self.ready()
        self.button("Check for conflicts (read-only)").click().run()
        rows = [{"kind": "section", "name": "sections/big-sale.liquid", "status": "created and verified", "detail": ""},
                {"kind": "template", "name": "templates/page.big-sale.json", "status": "not created", "detail": "why"},
                {"kind": "page", "name": "/pages/big-sale", "status": "not attempted", "detail": ""}]
        with mock.patch("lp_importer.importer.run_import", return_value=rows) as run:
            self.button("Import to Shopify").click().run()
            self.at.run()
        self.assertFalse(self.at.exception)
        run.assert_called_once()
        _, target, plan = run.call_args.args
        self.assertEqual(target, {"domain": "demo.myshopify.com", "theme": "gid://shopify/OnlineStoreTheme/7", "role": "UNPUBLISHED", "layout": "theme"})
        self.assertIs(plan["page"]["isPublished"], False)
        self.assertIsNone(self.button("Import to Shopify"))
        self.assertFalse(any("No conflicts" in s.value for s in self.at.success))
        self.assertTrue(any("stopped early" in e.value for e in self.at.error))
        self.assertTrue(any("templates/page.big-sale.json: not created (why)" in t.value for t in self.at.text))

    def test_failed_check_says_nothing_was_written(self):
        self.ready()
        with mock.patch("lp_importer.importer.run_import", side_effect=shopify.ApiError("Already exists")):
            self.button("Import to Shopify").click().run()
        self.assertTrue(any("Nothing was written" in e.value for e in self.at.error))

    def run_with_stale_fields(self, before):
        """What a browser sends when the user clicks before the page has caught up: the current file, but the old field values."""
        states = self.at._tree.get_widget_states()
        new_files = [w for w in states.widgets if "upload" in w.id]
        old = [w for w in before.widgets if "upload" not in w.id]
        del states.widgets[:]
        states.widgets.extend(new_files + old)
        self.at._run(states)
        self.assertFalse(self.at.exception)

    def assert_browser_gets(self, expected, skip=0):
        """The quick click can cancel the update that carried the new values, so every later update must carry them as well."""
        sent = [self.field(k).proto.default for k in ("title", "section", "template", "handle")]
        self.assertEqual(sent[skip:], expected[skip:])

    def test_a_quick_click_after_an_upload_keeps_the_suggestions(self):
        for html, expected in ((self.HTML, ["Big Sale"] + ["big-sale"] * 3), (b"<title>Next One</title><p>x</p>", ["Next One"] + ["next-one"] * 3)):
            before = self.at._tree.get_widget_states()
            self.upload(html, expected[1] + ".html")
            self.run_with_stale_fields(before)
            self.assertEqual(self.names(), expected)
            self.assert_browser_gets(expected)

    def test_a_quick_click_after_a_title_edit_keeps_the_suggestions(self):
        self.upload()
        field = self.at.text_input[0]
        before = field.set_value("New Title") and self.at._tree.get_widget_states()
        self.at.run()
        self.run_with_stale_fields(before)
        self.assertEqual(self.names(), ["New Title"] + ["new-title"] * 3)
        self.assert_browser_gets(["New Title"] + ["new-title"] * 3, skip=1)  # the title was typed in the browser

    def test_oversized_images_are_listed_in_the_review(self):
        image = base64.b64encode(b"\x89PNG" + b"x" * 250_000)
        self.review()
        self.assertEqual(len(self.at.dataframe), 0)
        self.upload(b"<title>Big Sale</title><script>var i='data:image/png;base64," + image + b"'</script>", "big.html")
        self.assertFalse(any("blocked" in e.value for e in self.at.error))
        table = self.at.dataframe[0].value
        self.assertRegex(table["File"][0], r"^assets/big-sale-[0-9a-f]{12}\.png$")
        self.assertEqual(table["Size (bytes)"][0], 250_004)
        self.assertTrue(any("inside scripts" in w.value for w in self.at.warning))
        self.assertIn("asset_url", self.plan()[0])
        self.button("Check for conflicts (read-only)").click().run()
        self.assertIn(table["File"][0], self.client.variables["files"])

    def import_with(self, statuses=("created and verified",) * 3, **patch):
        rows = [{"kind": k, "name": k, "status": s, "detail": ""} for k, s in zip(("section", "template", "page"), statuses)]
        if rows[-1]["status"] == "created and verified":
            rows[-1]["detail"] = "gid://shopify/Page/42"  # what the importer reports for a verified page
        with mock.patch("lp_importer.importer.run_import", **(patch or {"return_value": rows})):
            self.button("Import to Shopify").click().run()
        self.assertFalse(self.at.exception)

    def links(self):
        return [(e.proto.label, e.proto.url) for e in self.at.get("link_button")]

    def success_links(self, handle):
        return [("Open in theme editor", f"https://demo.myshopify.com/admin/themes/7/editor?previewPath=%2Fpages%2F{handle}"),
                ("Open page in Shopify", "https://demo.myshopify.com/admin/pages/42")]

    def test_verified_import_links_to_the_imported_theme_and_handle(self):
        self.ready()  # unpublished theme
        self.field("handle").set_value("summer-offer").run()
        self.at.checkbox[0].check().run()
        self.assertEqual(self.links(), [])
        self.import_with()
        self.assertEqual(self.links(), self.success_links("summer-offer"))  # and no storefront link
        self.assertIs(self.plan()[2]["isPublished"], False)
        self.field("handle").set_value("other").run()  # no longer what was imported
        self.assertEqual(self.links(), [])

    def test_live_theme_gets_the_same_two_links(self):
        self.review()
        self.at.checkbox[0].check().run()
        self.import_with()
        self.assertEqual(self.links(), self.success_links("big-sale"))

    def test_no_links_unless_everything_is_verified(self):
        for status in ("created, but different", "not created", "unknown", "not attempted"):
            with self.subTest(status):
                self.setUp()
                self.ready()
                self.import_with(("created and verified", "created and verified", status))
                self.assertEqual(self.links(), [])
        self.setUp()
        self.ready()
        self.import_with(side_effect=shopify.ApiError("Already exists"))
        self.assertEqual(self.links(), [])
