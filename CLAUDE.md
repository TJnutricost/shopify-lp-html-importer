# Nutricost Landing Page HTML Importer

## Goal

An internal Shopify importer that turns an uploaded HTML file into exactly three connected resources: a Liquid section in a selected theme, a page template in that theme, and a Shopify page assigned to that template. The importer is not a page builder or a page-functionality generator.

## V1 requirements (owner-approved)

- Drag and drop or select a single `.html` file.
- Select the target Shopify theme, preferably by name with its ID resolved automatically.
- Select an existing layout from the target theme (standard, reusable landing-page layout, or another existing layout).
- Independently edit the section filename stem, template suffix, page title, and page URL handle. Suggest names from the page title without overriding manual edits.
- The page is always created as Draft/Hidden; the importer offers no visibility choice. Publishing is handled separately in Shopify.
- Generate `sections/<section-name>.liquid`, `templates/page.<template-suffix>.json` referencing that section and selected layout, and a Shopify page whose `templateSuffix` matches the template.
- When a section exceeds Shopify's 256 KB limit, also create its embedded images as theme assets (original bytes, unique conflict-checked names, included in review and verification) and replace only their references. Pages under the limit get exactly the three resources.
- Preserve imported HTML, styles, scripts and existing functionality. Only make transformations necessary for valid Shopify section markup; establish the conversion rules using real sample input before implementing them. Do not invent product-specific functionality. Warn about missing or unresolved dependencies rather than guessing.
- Reuse existing layouts; do not create or modify layouts automatically during an import. A reusable landing-page layout is a separate one-time theme task, with Blueline/UpCart compatibility required.
- Review the exact destinations and all validated generated outputs before writing. Check for conflicts; never silently overwrite files or pages. Verify completion of theme-file writes before creating the page, and report all partial failures with the actual resource status. Never automatically remove or modify unrelated resources.

## Out of scope

Product cards, pricing, product/variant IDs, purchase-button engineering, cart logic, visual editing, AI-generated design/code, deployment of the application itself, and modification of existing live pages. Blueline handles commerce functionality separately, before or after import.

## Safety and project workflow

- Verify the existing custom app's authentication and effective permissions through read-only requests before attempting mutations. Confirm current Shopify API documentation, including theme-file write access/exemption requirements, page creation, and template assignment behavior. Never request, print, commit, or log secrets; use ignored local environment configuration.
- Begin with a minimal implementation and offline/mocked tests. No live Shopify mutations, production theme changes, destructive operations, commits, pushes, merges, or deployment until the owner explicitly approves that specific action.
- Do not log out, switch accounts, or bypass authentication. If the store or authorization is ambiguous, stop and report it.
- Keep work confined to this project folder and preserve unrelated files. Report concise progress, tests, limitations, and decisions needing owner approval. ChatGPT handles project management/QC; Claude Code handles development.
