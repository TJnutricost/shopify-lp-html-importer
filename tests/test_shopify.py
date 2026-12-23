import http.client
import io
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from lp_importer import shopify as sh

ARGS = ("demo.myshopify.com", "id", "s3cret", "2026-10")


def client(*replies):
    replies, calls = list(replies), []

    def post(url, body, headers):
        calls.append((url, body, headers))
        return replies.pop(0)
    c = sh.ShopifyClient(*ARGS, _post=post)
    c.calls = calls
    return c


TOKEN = (200, {"access_token": "tok"})


class Env(unittest.TestCase):
    def test_reads_file_and_ignores_shell_variables(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict("os.environ", {"SHOPIFY_CLIENT_ID": "other-store"}):
            p = Path(d) / ".env"
            self.assertEqual(sh.missing_settings(sh.read_env(p)), list(sh.ENV_NAMES))
            p.write_text("# note\nSHOPIFY_STORE_DOMAIN='demo.myshopify.com'\nSHOPIFY_CLIENT_ID=\nSHOPIFY_CLIENT_SECRET=a=b\n")
            self.assertEqual(sh.read_env(p)["SHOPIFY_CLIENT_SECRET"], "a=b")
            with self.assertRaisesRegex(sh.AuthError, "SHOPIFY_CLIENT_ID, SHOPIFY_API_VERSION"):
                sh.ShopifyClient.from_env(p)

    def test_secret_only_goes_to_a_shopify_store_host(self):
        for bad in ("nutricost.com", "demo.myshopify.com.evil.com", "evil.com/demo.myshopify.com", "x@demo.myshopify.com"):
            with self.subTest(bad), self.assertRaises(sh.AuthError):
                sh.ShopifyClient(bad, *ARGS[1:])
        self.assertEqual(sh.ShopifyClient("https://Demo.myshopify.com/", *ARGS[1:]).domain, "demo.myshopify.com")


class Client(unittest.TestCase):
    def test_authenticates_then_queries(self):
        c = client(TOKEN, (200, {"data": {"ok": 1}}))
        self.assertEqual(c.graphql("{ ok }"), {"ok": 1})
        self.assertEqual(c.calls[0][0], "https://demo.myshopify.com/admin/oauth/access_token")
        self.assertIn(b"grant_type=client_credentials", c.calls[0][1])
        self.assertEqual(c.calls[1][0], "https://demo.myshopify.com/admin/api/2026-10/graphql.json")
        self.assertEqual(c.calls[1][2]["X-Shopify-Access-Token"], "tok")

    def test_mutations_refused_before_any_request(self):
        for q in ("mutation { x }", "query A { a }\nmutation B { b }", "subscription { x }"):
            c = client()
            with self.subTest(q), self.assertRaises(sh.AccessDenied):
                c.graphql(q)
            self.assertEqual(c.calls, [])

    def test_writing_must_be_asked_for(self):
        c = client(TOKEN, (200, {"data": {"x": 1}}))
        self.assertTrue(c.read_only)
        c.read_only = False
        self.assertEqual(c.graphql("mutation { x }"), {"x": 1})

    def test_auth_failure_does_not_leak_secret(self):
        with self.assertRaises(sh.AuthError) as e:
            client((400, {"error": "app_not_installed", "echo": "s3cret"})).authenticate()
        self.assertIn("app_not_installed", str(e.exception))
        self.assertNotIn("s3cret", str(e.exception))

    def test_error_mapping(self):
        denied = {"errors": [{"message": "no", "extensions": {"code": "ACCESS_DENIED"}}]}
        for reply, exc in (((401, {}), sh.AuthError), ((403, {}), sh.AccessDenied), ((429, {}), sh.ApiError),
                           ((500, {}), sh.ApiError), ((200, {}), sh.ApiError), ((200, denied), sh.AccessDenied),
                           ((404, {"errors": "Not Found"}), sh.ApiError)):
            with self.subTest(reply), self.assertRaises(exc):
                client(TOKEN, reply).graphql("{ ok }")

    def test_transport_failures(self):
        bad_gateway = urllib.error.HTTPError("u", 502, "bad", {}, io.BytesIO(b"<html>"))
        with mock.patch("urllib.request.urlopen", side_effect=bad_gateway):
            self.assertEqual(sh._post("https://x", b"", {}), (502, {}))
        for err in (TimeoutError("timed out"), urllib.error.URLError("dns"), http.client.IncompleteRead(b"")):
            with mock.patch("urllib.request.urlopen", side_effect=err), self.assertRaises(sh.ApiError):
                sh._post("https://x", b"", {})
