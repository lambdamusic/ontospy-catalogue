# ontospy-catalogue

The catalogue of prebuilt ontology indexes for ontospy-ios (see its `docs/plan.md`, § Catalogue). `catalogue.yml` lists the entries; `build.py` fetches, indexes (`ontospy index`), checks licence and size, and writes `site/`, which GitHub Actions publishes to Pages.

- Python env: `~/envs/ontospy-catalogue` (Ontospy installed editable from `~/Dropbox/code/python/ontospy/ontospyProject`, plus PyYAML).
- An entry's `id` is permanent once published: the app keys Bookmarks on it.
- Only licences that allow redistribution (the list in `build.py`); give the URL where the licence is stated. Never add an entry whose licence you haven't checked.
- `build/` and `site/` are build outputs, gitignored.
