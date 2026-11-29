# GalleryVault Backend

FastAPI + PostgreSQL JSON API for GalleryVault.

[![CI](https://github.com/ResidualBlood/galleryvault/actions/workflows/ci-backend.yml/badge.svg)](https://github.com/ResidualBlood/galleryvault/actions/workflows/ci-backend.yml)
[![Docker](https://img.shields.io/badge/docker-images-blue?logo=docker)](https://hub.docker.com/u/residualblood)

- API: `http://<host>:8001/api/*`
- Health: `http://<host>:8001/healthz`
- Login/Logout: `POST /login`, `POST /logout` (form/cookie based)

Run the full stack (frontend :8000, backend :8001, PostgreSQL) with `docker-compose.yml` in the repository root, or run development hot-reload with `docker-compose.dev.yml`.

Cross-gallery duplicate detection uses the [`gallery-dedup`](https://pypi.org/project/gallery-dedup/) library (`>=0.2.0`).

## Default password

On a fresh install (no `AUTH_PASSWORD_HASH` configured) the built-in default
password is **`p1a2s3s4`**. The SPA flags it on the login and settings pages;
once changed in Settings it is persisted to PostgreSQL (changing it revokes
existing sessions).

## Configuration

All settings live in the *Settings* page (persisted to PostgreSQL); the full
key/default list is `docs/dev/config.md` at the repository root. Secrets can be
encrypted at rest with `ENCRYPTION_KEY`.

## Documentation

- Endpoint index (method/path/router): `docs/api/README.md` (repo root)
- Endpoint semantics, error codes, curl examples: `backend/docs/API.md`
- Backend development guide: `backend/docs/DEVELOPMENT.md`
- Architecture and module map: `docs/dev/architecture.md` (repo root)
- Machine-readable schema: `backend/docs/openapi.json`
- Full user docs: [GalleryVault Wiki](https://github.com/ResidualBlood/galleryvault/wiki)
