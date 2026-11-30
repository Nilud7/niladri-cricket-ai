# Generated prompt fragments

`value_catalog.md` is written here by:

```bash
python -m scripts.build_value_catalog
```

It lists the exact values that exist in your database (team names, years,
wicket kinds, bowling styles) so the model never has to guess a spelling. It
is generated from `prompts/stats/catalog_template.md`, so edit the template,
not the output.

The file records the database version it was built from. If you rebuild the
database and forget to regenerate the catalog, the app notices, renders the
catalog from the live database instead, and reports `catalog_stale: true` on
`/healthz`. Regenerate and commit the file so the prompt the model sees is
reviewable in the repository.

No catalog is committed until a real database has been built.
