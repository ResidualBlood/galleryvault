# GalleryVault frontend

Vue 3 + Vite + TypeScript SPA, served by nginx from the `galleryvault-frontend`
image. It occupies `frontend/` directly: there is no `/next/` or `/legacy/`
prefix.

- Router: hash mode, so legacy bookmarks such as `#/gallery/12` keep working.
- Runtime: Vue 3 `<script setup>`, Pinia, vue-router, vue-i18n.
- i18n: vue-i18n with **build-time precompiled** messages (no runtime compiler,
  no `eval` / `new Function`).
- No UI component library: thin primitives under `src/components/ui/` follow
  `docs/design/DESIGN.md` (its C numbers are referenced from source comments and
  must not be renumbered).
- Service Worker: `vite-plugin-pwa` in `injectManifest` mode with the
  hand-written `src/pwa/sw.ts`; the legacy `gv-shell-*` caches are dropped on
  activation.

## Commands

```bash
npm ci
npm run dev            # proxy /api, /login, /logout to $GV_BACKEND (default http://127.0.0.1:8201)
npm run build          # -> dist/ (base '/')
npm run preview
npm run typecheck      # vue-tsc --noEmit
npm run lint           # ESLint (flat config) incl. the bare-/api/ guard
npm run test:unit      # Vitest
npm run e2e:mock       # Playwright, mocked backend, local vite preview
npm run e2e:real       # Playwright against GV_E2E_BASE (tester only)
node scripts/check-design.mjs
node scripts/check-dist.mjs
node scripts/check-parity.mjs --report | --views | --strict
```

`npm run e2e:mock -- --grep @shell` is the batch gate. Ports are derived from
the worktree path (4200–4999) so parallel worktrees do not collide; override
with `GV_E2E_PORT`. Screenshots go to `$GV_SHOTS` when set.

## Design guard and E2E helpers

- **Control ladder**: `--gv-size-control-xl/lg/md/sm` = 48 / 40 / 36 / 32 (touch
  pointers 48 / 44 / 40 / 36). One toolbar row uses one step with
  `align-items: center`; 48 is reserved for the login / welcome forms. Details:
  `docs/design/DESIGN.md` C12 and C16.
- **Tag namespace colours**: themed `--gv-tagns-<namespace>` for the 15 EH
  namespaces, each checked at ≥4.5:1 against `--gv-color-surface-container`.
- **Specimen page**: `#/_kit` (lazy route, not in the navigation) auto-collects
  `src/views/kit/sections/*.vue`; `00-tokens.vue` renders the control ladder,
  icon sizes and the namespace palette.
- **Pending markers**: no file carries `<!-- gv-polish:pending -->`.
  `check-design` still recognises the marker as an opt-out for the glyph /
  native-control rules (keeping page-by-page work possible), but the guard fails
  while any marker remains; `--strict` is a compatibility alias.
- **E2E helpers**: `e2e/support/polish.ts` (`expectNoGlyphIcons`,
  `expectControlHeights`, `expectRowsAligned`, `expectNoHorizontalOverflow`,
  `expectHitTargets`, `expectTouchTargets`, `shotMatrix`); `e2e/kit.spec.ts` is
  the `@kit` gate.
- **Audit capture**: `e2e/real/audit.spec.ts` (`@audit`) runs against
  `$GV_E2E_BASE`, blocks every non-GET `/api` request except
  `POST /api/tags/search`, and writes screenshots + metrics to `$GV_SHOTS`.
  Writers do not run it; the tester does after integration.

```bash
cd frontend
node scripts/check-design.mjs --tokens-only   # tokens + contrast
node scripts/check-design.mjs                 # + glyph/native-control scan
node scripts/check-design.mjs --strict        # alias; default is already strict
```

## Base components and page skeleton

All primitives live in `src/components/ui/`; pages compose them and never render
a native `<button>`, `<select>` or `<textarea>` (enforced by `check-design`).
They take a `size` from the shared control ladder (`xl` 48 / `lg` 40 / `md` 36 /
`sm` 32; 44 / 40 / 36 on touch pointers) instead of local font-size or height
values.

| Group | Components |
| --- | --- |
| Actions | `Button` (filled / tonal / outlined / text, destructive), `IconButton`, `Checkbox`, `Switch`, `Slider`, `SelectionBar` |
| Forms | `Field`, `Input`, `Select`, `TextArea`, plus `SegmentedControl` / `Tabs` for mode and section switches |
| Structure | `PageHeader`, `Toolbar` + `ToolbarGroup`, `Pager`, `Chip`, `FilterButton` |
| Feedback | `EmptyState`, `ErrorState`, `Skeleton`, `Dialog`, `Sheet`, `Menu`, `Popover`, `Toast` |
| Data views | `GalleryCollection` (`grid` / `list` / `table`), `TagList` / `TagChip`, `BadgeStrip` |

Icons come from the registry only: `<Icon name="settings" />` in
`src/components/icons/Icon.vue`. Unicode glyphs and per-page `~icons/` imports
fail the design guard. The usual page skeleton is:

```vue
<PageHeader title="…" :count="total" :crumbs="crumbs">
  <template #actions><Button … /></template>
</PageHeader>

<Toolbar size="md">
  <ToolbarGroup>…</ToolbarGroup>
  <ToolbarGroup end collapsible label="…">…</ToolbarGroup>
</Toolbar>

<GalleryCollection :items="items" :mode="mode" :columns="columns">
  <template #card="{ item }">…</template>
</GalleryCollection>

<EmptyState v-if="!loading && !items.length" … />
```

`Toolbar` provides one control size to every descendant and moves
`collapsible` groups into its “More” menu below 600px. `PageHeader` owns the
`h1`, count, crumbs, back button and action slot. Test hooks are stable
`data-testid` attributes (`gv-page-header`, `gv-toolbar`, `view-mode-toggle`,
`gallery-card`, `tag-list`, …) so mock and real E2E share the same selectors.

## View switching and tags

**Views.** `useViewMode(pageKey)` stores the preference per page in
`localStorage.gv_view_mode` (`{"browse":"table","library":"grid"}`), not as one
global setting. Below 600px the table view is unavailable: the rendered mode
falls back to `list` while the stored value is preserved, so widening the window
restores the table. `ViewModeToggle` switches grid / list / table inside the page
toolbar; history, integrity, recycle, series and the favorite list also use it.

**Tags.** List and table rows show the first 3–4 inline tags plus `+N`; grid
cards hide tags by default and reveal the same `TagList` in an overlay on hover
or keyboard focus (touch long-press opens a sheet). The chip body is the tag body
only — the namespace is carried by the 6px colour dot
(`--gv-tagns-<namespace>`) and the tooltip / `aria-label`. Local library,
favorites and series filter through `libraryTagQuery` (`tags=ns:name`,
`tag_mode=and`); online search uses `formatEhTagQuery` (`ns:"name$"`). Both
helpers are idempotent and tag navigation never issues an extra EH request.
Full interaction and component rules: `docs/design/DESIGN.md` C07 / C18.

## Directory ownership

| Path | Contents / owner |
| --- | --- |
| `src/api/` | HTTP client plus **all** endpoint declarations, grouped by domain. |
| `src/components/AppShell.vue`, `src/components/shell/` | Responsive shell (bottom bar / rail / drawer) and the single `navigation.ts` table. |
| `src/components/ui/` | Design-system primitives (listed above). |
| `src/components/actions/` | Card / detail / reader action rows (`GalleryActions`, `FavButton`, `FavPicker`, `DownloadButton`). |
| `src/components/gallery/` | Grid / list / table collections, cards, rows, badges, detail layout. |
| `src/components/tags/` | Tag chips / lists / menus plus the tag query helpers. |
| `src/composables/` | `useViewRequest` (token + AbortController + stale check), `usePolling`, `useViewMode`, `useModalHost`, `useMenuKeyboard`, `useAppSettings`. |
| `src/locales/{zh,en}/` | Root namespaces (`app`, `login`, `common`, `legacy`); other features register next to their view. |
| `src/reader/` | `PageSource` interface and the local / online-direct / online-proxy sources. |
| `src/router/` | Hash route table (`routes.ts`) and navigation guard. |
| `src/stores/` | `auth`, `settings` (theme/lang/page size), `ui` (toasts), `library`, `online`, `downloads`, `favorites`. |
| `src/views/` | One directory per surface; the page → file map is `docs/ui/README.md`. |
| `parity/` | Legacy endpoint / route / settings snapshots and waivers. |
| `scripts/` | `check-design`, `check-dist`, `check-parity` guards. |
| `e2e/` | Mocked specs plus `e2e/real` smoke and audit tests. |
| `docs/design/` | Design spec, references, specimen and required-token list (fe-design). |
| `userscript/` | Companion userscript source and build (see `userscript/README.md`). |

Every route in `src/router/routes.ts` resolves to a real view; there is no
placeholder route. Shared page structure is described in the two sections above,
and `#/_kit` remains the specimen page for components.

## API client contract

`src/api/client.ts` is the single request entry point:

- `credentials: "include"` on every request;
- `POST/PUT/PATCH/DELETE` copy the `galleryvault_csrf` cookie into
  `X-CSRF-Token` (double-submit, cookie is not httpOnly);
- default 30 s timeout plus caller `AbortSignal` support (`code: "timeout"`);
- any 401 calls the handler registered in `main.ts` (clears the auth store and
  routes to `#/login`); the session probe and login opt out;
- non-2xx throws `ApiError` with `status` and structured `detail`.

Endpoints are declared only in `src/api/<domain>.ts`:

```ts
export const settingsEp = ep("GET", "/api/settings");
```

ESLint rejects a bare `/api/` literal or template outside `src/api/`. When a
new endpoint is needed, add it to the matching domain file first, then call it.
`parity/legacy-endpoints.json` and `scripts/check-parity.mjs` use these
declarations to measure coverage. The legacy `frontend/assets` tree is gone, so
the snapshot is the only source and the self-check reports 0 unrecorded hits.

## i18n

- Root namespaces: `app`, `login`, `common`, `legacy`. Feature copy lives next to
  its view as `src/views/<feature>/messages.ts` (or `i18n.ts`) and is merged at
  import time with `mergeLocaleMessage` (for example `settings`, `library`,
  `gallery`).
- `legacy.json` is a frozen static snapshot of the pre-cutover bundles. New copy
  goes into the feature namespace; edit `legacy.*` only to fix an old string.
- vue-i18n treats `.` as a path separator. Historical dotted keys are already
  stored flat with `_`, so no runtime conversion happens.
- Literal `@` and `|` use vue-i18n literal syntax (`{'@'}`, `{'|'}`).
- `ns` and `groups` stay nested objects (they were never read through `t()`).

## Themes and local settings

Keys intentionally match the legacy frontend so upgrades and rollbacks keep
user choices:

| Key | Values | Notes |
| --- | --- | --- |
| `gv_theme` | `dark` / `light` / `system` | `system` removes `data-theme` and follows `prefers-color-scheme`. |
| `gv_lang` | `zh` / `en` | Also sets `<html lang>`. |
| `gv_page_size` | number | List page size. |

`tokens.css` is the only place with colour / type / radius values. UI code
must use `--gv-*` tokens; `scripts/check-design.mjs` fails on raw colour,
`font-size` or non-token `border-radius` literals.

## Routes

Hash mode. The authoritative route → view → data map is `docs/ui/README.md`;
`src/router/routes.ts` is the source of truth.

- Aliases: `/discover` → `/online`, `/duplicates/favorites` →
  `/favorites/manage`.
- `#/series/{id}` is a dead legacy route that redirects to `/series`
  (`parity/waivers.json`); every other entry in `parity/legacy-routes.json` is
  resolved by the new router in a unit test.
- `/_kit` is the lazy design specimen, not in the navigation.

## Tests and E2E fixtures

- Unit: `npm run test:unit` covers locale key equality, API client
  CSRF/401/timeout/abort, and route parity.
- Mock E2E: `e2e/fixtures/mock.ts` intercepts `/api/**`, `/login`, `/logout`.
  It never talks to a real backend. Tests cover login, theme, language, 401 →
  login, the three navigation breakpoints, screenshots and CSP console
  cleanliness.
- Real E2E: `e2e/real/smoke.spec.ts` (`@smoke`) reads `GV_E2E_BASE` and
  `GV_E2E_PASSWORD`. **Writers do not run it**; the tester runs it against the
  shared environment after integration. Password/cookies never go into source,
  plans, commits, screenshots or logs.
- `playwright install --dry-run` must report the browser revision already on
  the host; `@playwright/test` is pinned to the matching version.

## Design and CSP guards

- `docs/design/DESIGN.md` + `tokens.css` are the design contract. Every UI
  batch must pass `check-design.mjs` and attach light/dark × 1280/390
  screenshots (tree-external) for review.
- `scripts/check-dist.mjs` fails on inline `<script>`, `eval(` /
  `new Function(`, external script/link URLs, and external
  fetch/WebSocket/EventSource/XHR/import targets. The production nginx CSP is
  `script-src 'self'`.

## Image and CI

`Dockerfile` builds `dist/` with node 22 and copies it into `nginx:1.27-alpine`
with `nginx.conf`. CI (`ci-frontend.yml`) runs `npm ci`, typecheck, lint, unit
tests, build, `check-dist`, `check-design`, `check-parity --strict` and
`nginx -t`.
