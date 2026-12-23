# Contributing to GalleryVault

Thanks for your interest! This project is organized as a monorepo containing:

| Directory | Purpose |
|-----------|---------|
| `backend/` | FastAPI + PostgreSQL API, scanners, services |
| `frontend/` | Vue 3 + Vite + TypeScript SPA (`frontend/package.json`) |
| `docs/wiki/` | Canonical wiki documentation (bilingual) |
| `docs-site/` | VitePress documentation website |
| `/` | Deployment (`docker-compose.yml`), CI workflows, scripts |

Report bugs, request features, or submit pull requests directly in this repository ([`galleryvault`](https://github.com/ResidualBlood/galleryvault)).

## Code of Conduct

Please note that this project has a [Code of Conduct](CODE_OF_CONDUCT.md).
By participating you agree to abide by its terms.

## Getting started

1. Fork this repository and clone it.
2. Create a feature branch from `dev`: `git switch -c feature/my-change origin/dev`.
3. Make your change following the conventions below.
4. Run the checks and make sure CI passes.
5. Open a Pull Request against `dev` using the PR template.

Optional: install [pre-commit](https://pre-commit.com) (`pip install pre-commit && pre-commit install`) to run the formatting/secret hooks locally before committing.

## Conventions

- **Python (backend)**: format/line length follows `backend/pyproject.toml` (`ruff`, line length 100). Run `ruff check .` inside `backend/` before committing.
- **TypeScript/Vue (frontend)**: keep the existing Vue 3 + Vite + TypeScript setup — no UI component library, no CDN, no runtime compiler. Before committing run `npm --prefix frontend ci && npm --prefix frontend run typecheck && npm --prefix frontend run lint && npm --prefix frontend run test:unit`; scripts are defined in `frontend/package.json`.
- **Migration**: schema changes go through Alembic (`alembic revision --autogenerate`), then `alembic upgrade head`. Never hand-edit committed migrations.
- **Backward compatibility**: existing settings and stored data must keep working; prefer additive changes and auto-migration over breaking ones.
- **Security**: never log cookies, tokens or secrets; sensitive values are stored via `galleryvault.secrets` (encrypted when `ENCRYPTION_KEY` is set).
- **Tests**: add/extend tests under `backend/tests/`. The CI enforces a coverage gate (`--cov-fail-under=45`).
- **Docs**: user-facing changes go to `docs/wiki/` (canonical, kept in Chinese/English pairs); `backend/docs/` mirrors the API and backend development pages.

## Commit messages

Concise summary line, optionally followed by a blank line and a short body.
Reference the issue when applicable, e.g.:

```
downloads: resume only the missing pages on retry

Fixes #42
```

## Testing

Backend tests require PostgreSQL (the CI runs one via a service container):

```bash
cd backend
pip install -e ".[dev]"
DATABASE_URL=postgresql+asyncpg://galleryvault:galleryvault@localhost:5432/galleryvault alembic upgrade head
pytest -q --cov=galleryvault --cov-report=term-missing --cov-fail-under=45
```

The frontend has a Node build step; the full check sequence lives in `frontend/README.md` and `docs/dev/release.md` (`npm ci`, `typecheck`, `lint`, `test:unit`, `build`).

## Releasing

Maintainers tag `vX.Y.Z` on this repository; CI builds both Docker Hub images (`galleryvault-backend` and `galleryvault-frontend`). The GitHub Release notes are copied **by hand** from the matching [`CHANGELOG.md`](CHANGELOG.md) section ([Keep a Changelog](https://keepachangelog.com/)); no workflow generates them.
