# Ontospy catalogue

Prebuilt indexes of public ontologies, for apps that browse ontologies without parsing RDF. The first such app is [ontospy-ios](https://github.com/lambdamusic/ontospy-ios), an iPhone and iPad reader. Each index is one SQLite file in the [Ontospy index format](https://lambdamusic.github.io/Ontospy/index-spec) v0.1, built by `ontospy index` from the ontology's published files.

The site lists them all in `catalogue.json`, with the indexes under `indexes/<id>.ontospy-sqlite.gz`.

## What's in it

The entries are in [`catalogue.yml`](catalogue.yml). The small core (RDF, RDFS, OWL, SKOS, DC Terms, FOAF, PROV-O, DCAT, ORG) is marked `bundled`: the app ships with these, and the catalogue builds them too. The others (schema.org, FIBO FND and BE, and so on) are downloaded from inside the app.

## Rules for an entry

- **A licence that allows redistribution.** The entry gives its SPDX id and where it is stated; `build.py` refuses any licence not on its list.
- **Under 25 MB compressed**, which `build.py` checks.
- **One ontology per entry.** Several files are merged into one index (all the modules of FIBO FND, for example). `owl:imports` is not followed: list every file, and anything imported but not listed becomes an external entity, which the app looks up among the user's other ontologies.

To suggest an ontology, open a pull request that adds an entry to `catalogue.yml`. The build runs on the pull request, so you'll see whether it indexes and fits.

## Building

```
pip install -r requirements.txt
python build.py --check     # validate catalogue.yml
python build.py             # everything (sources are cached in build/sources/)
python build.py foaf skos   # only some; catalogue.json then lists only those
```

GitHub Actions builds it on every push to `main`, weekly, and on demand, and publishes `site/` to GitHub Pages.
