"""Builds recommended_sources.json from benchmark CSVs.
Run:  python build_catalog.py benchmark_results.csv benchmark_security.csv
Re-running keeps descriptions you have already written."""
import csv
import json
import sys
from datetime import date
from pathlib import Path

OUT = Path(__file__).parent / "recommended_sources.json"

CATEGORY_MAP = {
    "security": "cybersecurity",
    "tech": "tech", "gaming": "tech", "automotive": "tech",
    "science": "science", "health": "science", "environment": "science",
    "general-news": "world", "international": "world", "business": "world",
}
# Sites whose benchmark category doesn't fit the four; decided by hand.
OVERRIDES = {
    "www.troyhunt.com": "cybersecurity", "www.nasa.gov": "science", "www.usgs.gov": "science",
    "www.propublica.org": "world", "www.motherjones.com": "world",
    "simonwillison.net": "tech", "github.blog": "tech", "engineering.fb.com": "tech",
    "netflixtechblog.com": "tech", "daringfireball.net": "tech", "www.smashingmagazine.com": "tech",
}


def passes(r) -> bool:
    n, placeholders = int(r["articles"]), int(r["placeholder_headlines"])
    return (r["status"] == "ok" and n >= 3 and placeholders / n < 0.2
            and ("rss" in r["method"] or r["method"] == "wordpress"))


def main(paths):
    old = {e["url"]: e for e in json.loads(OUT.read_text("utf-8"))} if OUT.exists() else {}
    entries, dropped = {}, []
    for path in paths:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if not passes(r):
                    continue
                category = OVERRIDES.get(r["domain"]) or CATEGORY_MAP.get(r["category"])
                if category is None:
                    dropped.append(r["domain"])
                    continue
                url = f"https://{r['domain']}/"
                entries[url] = {
                    "name": r["domain"].removeprefix("www."),
                    "url": url,
                    "category": category,
                    "description": old.get(url, {}).get("description", ""),
                    "last_verified": date.today().isoformat(),
                }
    result = sorted(entries.values(), key=lambda e: (e["category"], e["name"]))
    OUT.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    by_cat = {c: sum(1 for e in result if e["category"] == c) for c in {e["category"] for e in result}}
    print(f"Wrote {len(result)} sources: {by_cat}")
    print(f"Left out (no matching category): {dropped}")
    print(f"Descriptions still empty: {sum(1 for e in result if not e['description'])}")


if __name__ == "__main__":
    main(sys.argv[1:] or ["benchmark_results.csv"])