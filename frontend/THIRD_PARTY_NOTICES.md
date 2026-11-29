# Third-party notices

The frontend bundles the code and assets below. Runtime packages ship inside
`dist/`; build-time packages and data are only used while building.

## Runtime dependencies (shipped in `dist/`)

All runtime dependencies are MIT-licensed and imported directly by the SPA.

| Package | License | Usage |
| --- | --- | --- |
| `vue` | MIT | Application framework (all `.vue` components). |
| `vue-router` | MIT | Hash-mode routing (`src/router/`). |
| `pinia` | MIT | Application stores (`src/stores/`). |
| `vue-i18n` | MIT | Localisation; includes the bundled `@intlify/*` runtime. Messages are precompiled at build time, so the runtime compiler is not shipped. |

No runtime request is made to any of these projects; they are bundled locally.

## Build-time dependencies and assets (not shipped as packages)

### Material Symbols

- Upstream: Google Fonts — Material Symbols
  (<https://fonts.google.com/icons>, <https://github.com/google/material-design-icons>)
- License: Apache License 2.0 (Apache-2.0)
- Usage: icon glyph paths compiled at build time into inline SVG Vue
  components by `unplugin-icons`. No icon font is shipped and no runtime request
  is made to Google.
- Only the icons referenced by `src/components/icons/registry.ts` end up in the
  production bundle.

### Iconify icon data (`@iconify-json/material-symbols`)

- Upstream: Iconify (<https://iconify.design>, <https://github.com/iconify/icon-sets>)
- License: Apache License 2.0 (Apache-2.0) — the icon data is a conversion of
  Material Symbols.
- Usage: build-time data source for `unplugin-icons`; development dependency
  only, never imported at runtime.

### `unplugin-icons`

- Upstream: <https://github.com/unplugin/unplugin-icons>
- License: MIT
- Usage: Vite/Vitest plugin that compiles `~icons/<set>/<name>` imports into
  inline SVG Vue components at build time.

## PWA

The service worker is hand-written (`src/pwa/sw.ts`) and built with
`vite-plugin-pwa` in `injectManifest` mode; registration is done manually in
`src/pwa/register.ts`. No Workbox runtime is bundled — `workbox-build` only runs
at build time to inject the precache manifest.
