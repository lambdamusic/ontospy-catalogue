#!/usr/bin/env python
"""
Papers about each ontology, from OpenAlex (ontospy-ios #15): for every entry with a
`publications` block in catalogue.yml, the pinned works first, then the top search hits.

Papers about an ontology change slowly, so the lists are refreshed on demand, by hand, and
committed: build.py only copies publications/<id>.json into the site, and never calls
OpenAlex.

    python publications.py foaf schema-org           # print the lists, to tune the terms
    python publications.py --write                   # refresh publications/<id>.json, all
    python publications.py --write foaf              # refresh only these

The `publications` block of an entry:

    publications:
      search: "\"Friend of a Friend\" FOAF"   # OpenAlex search terms
      pin: [10.1145/2844544]                  # works always listed first, in this order
      exclude: []                             # works never listed
      title_only: true                        # match the terms in titles only (optional)

Works in `pin` and `exclude` are DOIs (10.1145/2844544) or, for works without one,
OpenAlex ids (W3042009500).

Set OPENALEX_API_KEY to use a key's own budget; without one, requests share a small free
budget per IP address (a full refresh needs a few hundred credits of the 1,000 a day).
"""

import datetime
import html
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request

API = "https://api.openalex.org"
HERE = os.path.dirname(os.path.abspath(__file__))
STORE = os.path.join(HERE, "publications")
COUNT = 10        # search hits listed after the pinned works
CANDIDATES = 30   # search hits fetched, to have enough left after the filters
# work types that aren't papers about anything
SKIP_TYPES = {"dataset", "paratext", "erratum", "retraction", "editorial", "letter", "peer-review",
              "supplementary-materials", "grant", "other", "libguides"}
FIELDS = ("id,doi,title,display_name,publication_year,authorships,primary_location,"
          "open_access,best_oa_location,cited_by_count,type")


def check(entry):
    """Errors in an entry's `publications` block, for build.py --check"""
    p = entry.get("publications")
    if p is None:
        return []
    if not isinstance(p, dict) or not p.get("search"):
        return ["publications needs `search`"]
    errors = []
    unknown = set(p) - {"search", "pin", "exclude", "title_only"}
    if unknown:
        errors.append("publications: unknown keys %s" % ", ".join(sorted(unknown)))
    for key in ("pin", "exclude"):
        if not all(isinstance(d, str) and (d.startswith("10.") or re.fullmatch(r"W\d+", d))
                   for d in p.get(key, [])):
            errors.append("publications.%s: DOIs like 10.1145/2844544, or OpenAlex ids like W3042009500" % key)
    return errors


def get(path, params):
    params = dict(params)
    if os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    url = API + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "ontospy-catalogue"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def doi_key(doi):
    return (doi or "").lower().replace("https://doi.org/", "")


def work_key(ref):
    """A pin or exclude entry as it compares with keys(): a DOI or an OpenAlex id"""
    return ref if re.fullmatch(r"W\d+", ref) else doi_key(ref)


def keys(w):
    return {doi_key(w.get("doi")), w["id"].replace("https://openalex.org/", "")} - {""}


def lookup(ref):
    path = "/works/" + ref if re.fullmatch(r"W\d+", ref) else "/works/doi:" + ref
    return get(path, {"select": FIELDS})


def plain(text):
    """OpenAlex titles carry some markup (<i>, <sup>) and entities"""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def work(w, pinned=False):
    authors = [a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")]
    source = ((w.get("primary_location") or {}).get("source") or {})
    best = w.get("best_oa_location") or {}
    return {
        "openalex": w["id"],
        "title": plain(w.get("display_name") or w.get("title")),
        "authors": authors[:3],
        "more_authors": len(authors) > 3,
        "year": w.get("publication_year"),
        "venue": source.get("display_name"),
        "cited_by": w.get("cited_by_count") or 0,
        "url": w.get("doi") or w["id"],
        "oa_url": (w.get("open_access") or {}).get("oa_url"),
        "pdf_url": best.get("pdf_url"),
        "pinned": pinned,
    }


def fetch_entry(entry):
    p = entry["publications"]
    pins = [lookup(r) for r in p.get("pin", [])]
    query = ({"filter": "title.search:" + p["search"]} if p.get("title_only")
             else {"search": p["search"]})
    hits = get("/works", dict(query, **{"per-page": CANDIDATES, "select": FIELDS}))["results"]
    skip = {work_key(r) for r in p.get("pin", []) + p.get("exclude", [])}
    found, seen_titles = [], {plain(w.get("display_name")).lower() for w in pins}
    for w in hits:
        title = plain(w.get("display_name")).lower()
        if (w.get("type") in SKIP_TYPES or keys(w) & skip
                or not title or title in seen_titles):
            continue
        seen_titles.add(title)   # the same paper, deposited twice
        found.append(w)
        if len(found) == COUNT:
            break
    return {
        "format_version": "0.1",
        "id": entry["id"],
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "OpenAlex",
        "search": p["search"],
        "works": [work(w, pinned=True) for w in pins] + [work(w) for w in found],
    }


def write(entry):
    """Fetch an entry's list and save it to publications/<id>.json, to commit"""
    data = fetch_entry(entry)
    os.makedirs(STORE, exist_ok=True)
    with open(os.path.join(STORE, entry["id"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return data


def copy_to_site(entries, site):
    """For build.py: copy the committed lists of these entries into site/publications/;
    return the ids copied, so the catalogue can point at them. An entry with a block but
    no list yet is reported, not an error."""
    out = os.path.join(site, "publications")
    os.makedirs(out, exist_ok=True)
    copied = set()
    for e in entries:
        if not e.get("publications"):
            continue
        path = os.path.join(STORE, e["id"] + ".json")
        if not os.path.exists(path):
            print("%-24s no publications list yet: run publications.py --write %s" % (e["id"], e["id"]))
            continue
        shutil.copyfile(path, os.path.join(out, e["id"] + ".json"))
        copied.add(e["id"])
    return copied


def main():
    import yaml
    args = sys.argv[1:]
    save = "--write" in args
    ids = [a for a in args if a != "--write"]
    with open(os.path.join(HERE, "catalogue.yml"), encoding="utf-8") as f:
        entries = yaml.safe_load(f)
    unknown = set(ids) - {e["id"] for e in entries}
    if unknown:
        sys.exit("publications.py: not in catalogue.yml: %s" % ", ".join(sorted(unknown)))
    for e in entries:
        if ids and e["id"] not in ids or not e.get("publications"):
            continue
        data = write(e) if save else fetch_entry(e)
        print("\n== %s  (%s)%s" % (e["id"], data["search"], "  -> publications/%s.json" % e["id"] if save else ""))
        for w in data["works"]:
            print("%s %4s %5d %s %s — %s" % ("*" if w["pinned"] else " ", w["year"], w["cited_by"],
                                           "PDF" if w["pdf_url"] else ("OA " if w["oa_url"] else "   "),
                                           w["title"][:80], (w["venue"] or "")[:30]))


if __name__ == "__main__":
    main()
