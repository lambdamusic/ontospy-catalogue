#!/usr/bin/env python
"""
Build the catalogue: fetch every entry's sources, index them with `ontospy index`, check
the licence and the size, and write the site that the ontospy-ios app downloads from:

    site/catalogue.json                       one record per ontology (its manifest, plus
                                              url, sha256, content_sha256 and sizes)
    site/indexes/<id>.ontospy-sqlite.gz       the indexes, gzip-compressed
    site/publications/<id>.json               papers about the ontology: copies of the
                                              committed publications/<id>.json, refreshed
                                              on demand by publications.py
    site/index.html                           a plain list, for people

Usage:

    python build.py                  # every entry in catalogue.yml
    python build.py fibo-fnd foaf    # only these
    python build.py --check          # validate catalogue.yml, fetch and build nothing

Sources are cached in build/sources/<id>/, so a rebuild doesn't fetch them again; delete
that folder to force it. Needs ontospy (with `ontospy index`) and PyYAML.
"""

import argparse
import datetime
import gzip
import hashlib
import html
import json
import os
import shutil
import sqlite3
import sys
import urllib.parse
import urllib.request

import rdflib
import yaml

from ontospy.index import build_index, read_manifest, dump_index

import publications

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOGUE = os.path.join(HERE, "catalogue.yml")
CACHE = os.path.join(HERE, "build", "sources")
SITE = os.path.join(HERE, "site")

# the limit the app relies on (ontospy-ios plan, Catalogue), on the compressed file
MAX_GZ_BYTES = 25 * 1024 * 1024

# licences that allow redistributing a derived file, by SPDX id
LICENCES = {
    "CC0-1.0", "CC-BY-1.0", "CC-BY-3.0", "CC-BY-4.0", "CC-BY-SA-3.0", "CC-BY-SA-4.0",
    "MIT", "Apache-2.0", "BSD-3-Clause", "W3C-20150513", "PDDL-1.0", "ODC-By-1.0",
}

REQUIRED = ("id", "title", "licence", "licence_url", "homepage")
OPTIONAL = ("description", "version", "namespaces", "include_base_schemas", "bundled",
            "accept", "sources", "fibo", "only_own_subjects", "publications")

FIBO_TREE = "https://api.github.com/repos/edmcouncil/fibo/git/trees/master_%s?recursive=1"
FIBO_SPEC = "https://spec.edmcouncil.org/fibo/ontology/master/%s/%s"


def fail(msg):
    sys.exit("build.py: " + msg)


def load_catalogue():
    with open(CATALOGUE, encoding="utf-8") as f:
        entries = yaml.safe_load(f) or []
    seen = set()
    for e in entries:
        missing = [k for k in REQUIRED if not e.get(k)]
        if missing:
            fail("%s: missing %s" % (e.get("id", "?"), ", ".join(missing)))
        unknown = set(e) - set(REQUIRED) - set(OPTIONAL)
        if unknown:
            fail("%s: unknown keys %s" % (e["id"], ", ".join(sorted(unknown))))
        if e["id"] in seen:
            fail("%s: duplicate id" % e["id"])
        seen.add(e["id"])
        if e["licence"] not in LICENCES:
            fail("%s: licence %s is not on the list of licences that allow redistribution"
                 % (e["id"], e["licence"]))
        if bool(e.get("sources")) == bool(e.get("fibo")):
            fail("%s: give either `sources` or `fibo`, not both or neither" % e["id"])
        if e.get("only_own_subjects") and not e.get("namespaces"):
            fail("%s: only_own_subjects needs `namespaces`" % e["id"])
        for error in publications.check(e):
            fail("%s: %s" % (e["id"], error))
    return entries


def fetch(url, accept=None):
    headers = {"User-Agent": "ontospy-catalogue"}
    if accept:
        headers["Accept"] = accept
    if url.startswith("https://api.github.com/") and os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def fibo_sources(spec):
    """The module URLs of a FIBO release, from the edmcouncil/fibo repository at its tag:
    every .rdf file under the include prefixes, except the exclude prefixes"""
    tree = json.loads(fetch(FIBO_TREE % spec["release"], "application/vnd.github+json"))
    if tree.get("truncated"):
        fail("the FIBO repository listing came back truncated")
    paths = sorted(x["path"] for x in tree["tree"]
                   if x["path"].endswith(".rdf")
                   and any(x["path"].startswith(p) for p in spec["include"])
                   and not any(x["path"].startswith(p) for p in spec.get("exclude", [])))
    if not paths:
        fail("no FIBO modules matched %s" % spec)
    return [FIBO_SPEC % (spec["release"], p) for p in paths]


def cached(entry_id, url, accept):
    """Download url into build/sources/<id>/, keeping its path so that names stay unique"""
    parts = urllib.parse.urlparse(url)
    rel = (parts.netloc + parts.path).rstrip("/") or parts.netloc
    if not os.path.splitext(rel)[1]:
        rel += ".rdf" if (accept or "").startswith("application/rdf+xml") else ".ttl"
    path = os.path.join(CACHE, entry_id, rel)
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = fetch(url, accept)
        with open(path + ".part", "wb") as f:
            f.write(data)
        os.replace(path + ".part", path)
    return path


def own_subjects(entry_id, paths, namespaces):
    """The sources as one Turtle file without the triples whose subject is an IRI outside
    the ontology's namespaces. Schema.org declares the terms it maps to (`snomed:…`,
    `cmns-loc:Address`) as bare `rdfs:Class` stubs; without them those terms are external,
    as they should be, rather than listed among schema.org's own classes."""
    g = rdflib.Graph()
    for path in paths:
        g.parse(path)
    for s, p, o in list(g):
        if isinstance(s, rdflib.URIRef) and not any(str(s).startswith(ns) for ns in namespaces):
            g.remove((s, p, o))
    out = os.path.join(HERE, "build", "filtered", entry_id + ".ttl")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    g.serialize(out, format="turtle")
    return [out]


def set_manifest(index_path, manifest_path, values):
    """Overwrite manifest values in the index and its manifest copy: the source URLs rather
    than the cache paths, and a description from catalogue.yml over the ontology's own"""
    db = sqlite3.connect(index_path)
    for key, value in values.items():
        stored = value if isinstance(value, str) else json.dumps(value)
        db.execute("DELETE FROM manifest WHERE key = ?", (key,))
        db.execute("INSERT INTO manifest (key, value) VALUES (?, ?)", (key, stored))
    db.commit()
    db.close()
    with open(manifest_path, encoding="utf-8") as f:
        m = json.load(f)
    m.update(values)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(m, f, indent=2, ensure_ascii=False)
        f.write("\n")


def build_entry(e, out_dir):
    urls = fibo_sources(e["fibo"]) if e.get("fibo") else list(e["sources"])
    accept = e.get("accept")
    paths = [cached(e["id"], u, accept) for u in urls]
    if e.get("only_own_subjects"):
        paths = own_subjects(e["id"], paths, e["namespaces"])
    path = build_index(paths, out_dir, id=e["id"], title=e["title"], version=e.get("version"),
                       licence=e["licence"], source_url=e["homepage"],
                       namespaces=e.get("namespaces"),
                       include_base_schemas=bool(e.get("include_base_schemas")),
                       producer="catalogue")
    values = {"source_files": urls}
    if e.get("description"):
        values["description"] = e["description"]
    set_manifest(path, os.path.join(out_dir, "%s.manifest.json" % e["id"]), values)
    gz = os.path.join(SITE, "indexes", e["id"] + ".ontospy-sqlite.gz")
    with open(path, "rb") as src, gzip.GzipFile(gz, "wb", mtime=0) as dst:
        shutil.copyfileobj(src, dst)
    size = os.path.getsize(gz)
    if size > MAX_GZ_BYTES:
        fail("%s: %d bytes compressed, over the limit of %d" % (e["id"], size, MAX_GZ_BYTES))
    with open(gz, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    record = read_manifest(path)
    # what changed, as opposed to when it was built: the dump leaves out build_date and
    # producer, so a weekly rebuild of unchanged sources keeps the same content_sha256
    dump = json.dumps(dump_index(path), sort_keys=True, ensure_ascii=False).encode("utf-8")
    record.update({
        "content_sha256": hashlib.sha256(dump).hexdigest(),
        "bundled": bool(e.get("bundled")),
        "homepage": e["homepage"],
        "licence_url": e["licence_url"],
        "url": "indexes/%s.ontospy-sqlite.gz" % e["id"],
        "sha256": sha,
        "size_bytes": size,
        "size_bytes_raw": os.path.getsize(path),
    })
    print("%-24s %4d sources  %9d bytes  %8d gz" % (e["id"], len(urls), record["size_bytes_raw"], size))
    return record


def write_site(records):
    records = sorted(records, key=lambda r: r["id"])
    catalogue = {
        "format_version": "0.1",
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ontologies": records,
    }
    with open(os.path.join(SITE, "catalogue.json"), "w", encoding="utf-8") as f:
        json.dump(catalogue, f, indent=2, ensure_ascii=False)
        f.write("\n")
    rows = "\n".join(
        "<tr><td><a href=\"%s\">%s</a></td><td>%s</td><td>%s</td><td><a href=\"%s\">%s</a></td>"
        "<td><a href=\"%s\">%.1f MB</a></td></tr>" % (
            html.escape(r["homepage"]), html.escape(r["title"]), html.escape(r.get("version") or ""),
            sum(r["counts"].values()), html.escape(r["licence_url"]), html.escape(r["licence"]),
            html.escape(r["url"]), r["size_bytes"] / 1e6)
        for r in records)
    page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ontospy catalogue</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}
table{border-collapse:collapse;width:100%%}td,th{text-align:left;padding:.3rem .6rem;border-bottom:1px solid #ddd}</style>
</head><body>
<h1>Ontospy catalogue</h1>
<p>Prebuilt indexes of public ontologies, in the <a href="https://lambdamusic.github.io/Ontospy/index-spec">Ontospy index format</a> v0.1.
Machine-readable list: <a href="catalogue.json">catalogue.json</a>.</p>
<table><tr><th>Ontology</th><th>Version</th><th>Entities</th><th>Licence</th><th>Index</th></tr>
%s
</table></body></html>
""" % rows
    with open(os.path.join(SITE, "index.html"), "w", encoding="utf-8") as f:
        f.write(page)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("ids", nargs="*", help="build only these entries")
    ap.add_argument("--check", action="store_true", help="validate catalogue.yml and stop")
    args = ap.parse_args()
    entries = load_catalogue()
    if args.check:
        print("catalogue.yml: %d entries, OK" % len(entries))
        return
    unknown = set(args.ids) - {e["id"] for e in entries}
    if unknown:
        fail("not in catalogue.yml: %s" % ", ".join(sorted(unknown)))
    chosen = [e for e in entries if not args.ids or e["id"] in args.ids]
    os.makedirs(os.path.join(SITE, "indexes"), exist_ok=True)
    out_dir = os.path.join(HERE, "build", "indexes")
    records = [build_entry(e, out_dir) for e in chosen]
    listed = publications.copy_to_site(chosen, SITE)
    for r in records:
        if r["id"] in listed:
            r["publications"] = "publications/%s.json" % r["id"]
    write_site(records)


if __name__ == "__main__":
    main()
