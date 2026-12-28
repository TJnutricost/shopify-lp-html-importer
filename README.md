# Nutricost Landing Page HTML Importer

A local tool that turns one HTML file into three connected Shopify resources:

1. a Liquid section in the theme you choose,
2. a page template in that theme that loads the section,
3. a Shopify page that uses the template, always created as a **draft**.

If the page is over Shopify's 256 KB section limit, its embedded images are also added to the theme as files.

It runs on your Mac in the browser. Nothing is written to Shopify until you review the result and confirm. It never overwrites, changes or deletes anything that already exists.

## Requirements
- macOS (for the double-click launcher)
- Python 3.11 or newer (tested on 3.14)
- A Shopify app installed on the store, in the same Dev Dashboard organization as the store

## Install
In Terminal, in the project folder:
```sh
python3 -m venv .venv
.venv/bin/pip install -e .
```

## Configure
```sh
cp .env.example .env
```
Fill in `.env`:

| Setting | Value |
|---|---|
| `SHOPIFY_STORE_DOMAIN` | The store's permanent address, `<store>.myshopify.com` |
| `SHOPIFY_CLIENT_ID` | Shopify Dev Dashboard → the app → Settings |
| `SHOPIFY_CLIENT_SECRET` | Same place. Keep it private |
| `SHOPIFY_API_VERSION` | `2026-10` |

`.env` is ignored by Git. **Never commit it or share it.** Settings are read only from this file, not from shell variables. The access token is kept in memory and never saved.

The app needs these access scopes:

| Scope | Used for |
|---|---|
| `read_themes` | Listing themes and layouts, checking for conflicts, verifying files |
| `write_themes` | Creating the section and template |
| `read_content` (or `read_online_store_pages`) | Checking for conflicts, verifying the page |
| `write_content` (or `write_online_store_pages`) | Creating the page |

Shopify also requires an [exemption](https://shopify.dev/docs/api/admin-graphql/latest/mutations/themeFilesUpsert) for apps that write theme files. The connection check cannot see whether an app has it.

## Use
1. Double-click **`Start Nutricost Landing Page Importer.command`**. Leave its window open while you work; close it to stop the importer.
2. Press **Verify connection (read-only)**.
3. Add one `.html` file and read any warnings.
4. Choose a theme and layout. The live theme is marked **🔴 LIVE THEME**.
5. Check the page title, section name, template name and URL handle. They are suggested from the page title; your own edits are kept.
6. Review the resources and check for conflicts.
7. Tick the confirmation and press **Import to Shopify**.
8. After a fully verified import, press **Open in theme editor** or **Open page in Shopify** (both need a Shopify admin sign-in). Publish the page in Shopify when it is ready.

There is no storefront preview link: the page is hidden, and Shopify's Admin API gives no preview URL for a page or a theme. The admin's own **Preview** button on the page shows the live theme.

A page belongs to the whole store, not to one theme. Until its template is also on the live theme, a published page uses the live theme's default page template.

After updating the importer, close it and start it again.

## What happens to the HTML
- **Removed**, because the theme supplies them: the doctype, the `<html>`, `<head>` and `<body>` tags, and the head's `<title>`, `<meta>` and `<base>` tags.
- **Moved:** attributes on `<body>`, such as a background color, go to a `<div>` around the content.
- **Kept unchanged and in order:** all other markup, styles and scripts. `{{` and `{%` stay literal text.
- **Over 256 KB:** Shopify rejects larger sections, so embedded (base64) images move to theme files named `assets/<section name>-<fingerprint>`. The stored files are exact copies of the originals. When Shopify serves them, it applies its usual image optimization (same resolution, lighter compression formats such as AVIF or WebP). Smaller pages are not changed this way.
- **Blocked:** a section that is still over 256 KB after that.
- **Warned about:** relative file paths, `http://` files, and CSS that also affects the theme's header and footer. Files loaded by JavaScript are not checked.

The importer shows uploaded HTML as source text only. It never renders or runs it.

## How an import runs
1. The store, theme, layout, names and sizes are checked again. If anything is off, nothing is written.
2. Any images are created first, one at a time, then the section, the template and the page. Each is read back before the next.
3. It stops at the first resource it cannot verify and reports the real status of every resource.

Nothing is retried. If the connection drops, it looks for the resource instead of sending it again, and says "unknown" if it cannot tell. After a partial import, check Shopify and remove leftovers yourself, or import again under new names.

Demo, locked and archived themes are not offered, because Shopify restricts them.

## Troubleshooting
- **"Not installed yet":** run the two install commands above.
- **"Port 8510 is in use":** start it on another port from Terminal: `NUTRICOST_IMPORTER_PORT=8511 "./Start Nutricost Landing Page Importer.command"`.
- **"Authentication failed":** check the client ID and secret, and that the app is installed on the store.
- **`CERTIFICATE_VERIFY_FAILED`** (Python from python.org): run `Install Certificates.command` in the `/Applications/Python 3.x` folder.

## Development
```sh
.venv/bin/python -m unittest discover -s tests
```
The tests are offline: they use a fake store and never read your `.env`.

| File | Purpose |
|---|---|
| `lp_importer/app.py` | Browser interface |
| `lp_importer/convert.py` | HTML conversion, image extraction, names, and the resources to create |
| `lp_importer/importer.py` | Checks, creation and verification |
| `lp_importer/connection.py` | Connection check, layouts, conflicts |
| `lp_importer/shopify.py` | Sign-in and API client, read-only unless asked otherwise |

## Changes
- **1.1.0:** pages over Shopify's 256 KB section limit can be imported. Their embedded images become theme files that are reviewed, conflict-checked and verified like everything else.
- **1.0.0:** first release: import one HTML file as a section, a page template and a draft page.
