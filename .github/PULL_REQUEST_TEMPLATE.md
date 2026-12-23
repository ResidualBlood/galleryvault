## What does this PR do?

<!-- A short summary of the change and why it is needed. -->

## Checklist

- [ ] Ran the checks — backend: `ruff check .`, `lint-imports`, `pytest`; frontend: see `frontend/README.md` (`npm ci`, `typecheck`, `lint`, `test:unit`, `build`)
- [ ] Schema changes go through an Alembic migration (`alembic revision --autogenerate`)
- [ ] Backward compatible; existing settings/data keep working
- [ ] No secrets/cookies/tokens logged or added to the repo
- [ ] User-facing changes reflected in the [wiki](https://github.com/ResidualBlood/galleryvault/wiki) — source is `docs/wiki/`, kept in Chinese/English pairs
- [ ] Added/extended tests where applicable
- [ ] Relative Markdown links still resolve (`python3 scripts/check_doc_links.py --root docs/api --anchors`)

## Related issues

<!-- Fixes #123 -->
