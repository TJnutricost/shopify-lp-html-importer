"""Shopify client-credentials auth + minimal GraphQL client, read-only unless asked otherwise (stdlib only).

The access token lives only in memory; it is never printed or written to disk.
"""
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
ENV_NAMES = ("SHOPIFY_STORE_DOMAIN", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET", "SHOPIFY_API_VERSION")


class ShopifyError(Exception):
    pass


class AuthError(ShopifyError):
    pass


class AccessDenied(ShopifyError):
    pass


class ApiError(ShopifyError):
    pass


def read_env(path=None):
    """KEY=VALUE lines from .env. Shell variables are ignored on purpose: they could belong to another store."""
    p = Path(path or ENV_PATH)
    env = {}
    for line in p.read_text(encoding="utf-8").splitlines() if p.exists() else ():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip("'\"")
    return env


def missing_settings(env):
    return [n for n in ENV_NAMES if not env.get(n)]


def _post(url, body, headers, timeout=30):
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (OSError, http.client.HTTPException) as e:  # URLError, timeouts, dropped connections
        raise ApiError(f"Network error reaching Shopify: {getattr(e, 'reason', e)}") from None
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    return status, data if isinstance(data, dict) else {}


class ShopifyClient:
    def __init__(self, domain, client_id, client_secret, api_version, _post=_post, read_only=True):
        self.domain = domain.strip().lower().removeprefix("https://").rstrip("/")
        # The client secret is sent to this host, so accept nothing but a Shopify store domain.
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", self.domain):
            raise AuthError("SHOPIFY_STORE_DOMAIN must look like <store>.myshopify.com")
        if not re.fullmatch(r"\d{4}-\d{2}", api_version):
            raise AuthError("SHOPIFY_API_VERSION must look like 2026-10")
        self.api_version = api_version
        self._id, self._secret = client_id, client_secret
        self._post = _post
        self.read_only = read_only
        self._token = None

    @classmethod
    def from_env(cls, path=None, read_only=True):
        env = read_env(path)
        missing = missing_settings(env)
        if missing:
            raise AuthError("Missing in .env: " + ", ".join(missing))
        return cls(*(env[n] for n in ENV_NAMES), read_only=read_only)

    def authenticate(self):
        body = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": self._id,
            "client_secret": self._secret,
        }).encode()
        status, data = self._post(
            f"https://{self.domain}/admin/oauth/access_token", body,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        if status != 200 or not data.get("access_token"):
            # Never echo the response body beyond Shopify's error fields.
            why = data.get("error_description") or data.get("error") or ""
            raise AuthError(f"Authentication failed (HTTP {status}) {why}".strip())
        self._token = data["access_token"]

    def graphql(self, query, variables=None):
        if self.read_only and re.search(r"\b(mutation|subscription)\b", query):
            raise AccessDenied("This client is read-only; mutations are refused.")
        if not self._token:
            self.authenticate()
        status, data = self._post(
            f"https://{self.domain}/admin/api/{self.api_version}/graphql.json",
            json.dumps({"query": query, "variables": variables or {}}).encode(),
            {"Content-Type": "application/json", "X-Shopify-Access-Token": self._token})
        if status == 401:
            self._token = None
            raise AuthError("Access token rejected (HTTP 401).")
        if status == 403:
            raise AccessDenied("Forbidden (HTTP 403): the app lacks required access scopes.")
        if status == 429:
            raise ApiError("Rate limited by Shopify (HTTP 429); retry shortly.")
        errors = data.get("errors")
        if errors:
            msgs = errors if isinstance(errors, str) else "; ".join(e.get("message", "") for e in errors)
            if "ACCESS_DENIED" in str(errors) or "access denied" in msgs.lower():
                raise AccessDenied(f"Access denied by Shopify: {msgs}")
            raise ApiError(f"Shopify error (HTTP {status}): {msgs}")
        if status != 200 or not isinstance(data.get("data"), dict):
            raise ApiError(f"Unexpected response from Shopify (HTTP {status}).")
        return data["data"]
