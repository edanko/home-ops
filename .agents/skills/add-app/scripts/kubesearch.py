#!/usr/bin/env python3
"""Find real HelmRelease examples for an app on kubesearch.dev.

kubesearch.dev is a static site: the whole index is gzipped+base64 inside
`window.__APP_DATA__`, and each app has a page at /hr/<slug> that links to the
actual HelmRelease YAML in several public repos.

    ./kubesearch.py sonarr          # example YAML URLs
    ./kubesearch.py sonarr --list   # matching slugs only

Honours HTTP_PROXY/HTTPS_PROXY from the environment.
"""

import argparse
import base64
import gzip
import json
import re
import sys
import urllib.request

BASE = "https://kubesearch.dev"
UA = {"User-Agent": "home-ops-agent/1.0"}


def get(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def index() -> dict:
    m = re.search(r'__APP_DATA__\s*=\s*"([A-Za-z0-9+/=]+)"', get(BASE + "/"))
    if not m:
        raise SystemExit("kubesearch: __APP_DATA__ not found (site layout changed)")
    return json.loads(gzip.decompress(base64.b64decode(m.group(1))))


def match(data: dict, needle: str) -> list[str]:
    """Return slugs whose release name matches, most-used first."""
    n = needle.lower()
    hits: dict[str, int] = {}
    for rec in data.get("releases", []):
        name, slug = str(rec[0]).lower(), rec[3]
        # index 5 is how many repos publish this release; use it as a ranking key
        weight = rec[5] if len(rec) > 5 and isinstance(rec[5], int) else 1
        if n == name:
            hits[slug] = max(hits.get(slug, 0), weight + 1000)
        elif n in name or n in str(slug).lower():
            hits[slug] = max(hits.get(slug, 0), weight)
    return [s for s, _ in sorted(hits.items(), key=lambda kv: -kv[1])]


def examples(slug: str) -> list[str]:
    page = get(f"{BASE}/hr/{slug}")
    urls = re.findall(r"https://github\.com/[^\"'<>\\ ]+", page)
    seen, out = set(), []
    for u in urls:
        u = u.split("?")[0].rstrip("\\,.")
        if "/blob/" not in u or u in seen:
            continue
        seen.add(u)
        out.append(u)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("app")
    ap.add_argument("--list", action="store_true", help="only list matching slugs")
    ap.add_argument("--limit", type=int, default=8)
    a = ap.parse_args()

    slugs = match(index(), a.app)
    if not slugs:
        print(f"no kubesearch entry for {a.app!r}", file=sys.stderr)
        return 1
    if a.list:
        print("\n".join(f"{BASE}/hr/{s}" for s in slugs[: a.limit]))
        return 0

    for slug in slugs[:1]:
        print(f"# {BASE}/hr/{slug}")
        urls = examples(slug)[: a.limit]
        if not urls:
            print("  (no HelmRelease links found on the page)", file=sys.stderr)
        print("\n".join(urls))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
