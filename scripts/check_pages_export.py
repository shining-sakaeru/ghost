#!/usr/bin/env python3
"""Read-only preflight of a staged Pages export. Does not contact Ghost or GitHub."""
import argparse
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree import ElementTree as ET

ARCHIVE = "/page/2/"
LEGACY = ("/coming-soon/", "/tag/news/")
ADS = re.compile(r"adsbygoogle|googlesyndication\.com|googleadservices\.com", re.I)


class Page(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.rows = []
        self.meta = {}
        self.canonicals = []
        self.scripts = 0
        self.ads = bool(ADS.search(text))
        self.feed(text)

    def handle_starttag(self, tag, pairs):
        a = dict(pairs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
            if "row" in (a.get("class") or "").split():
                self.rows.append(a["href"])
        elif tag == "meta":
            name = (a.get("http-equiv") or a.get("name") or "").lower()
            if name:
                self.meta.setdefault(name, []).append(a.get("content") or "")
        elif tag == "link" and "canonical" in (a.get("rel") or "").lower().split():
            self.canonicals.append(a.get("href") or "")
        elif tag == "script":
            self.scripts += 1


def check(root, origin):
    root, origin = Path(root).resolve(), origin.rstrip("/")
    expected_origin = urlsplit(origin)
    if (expected_origin.scheme not in {"https", "http"} or not expected_origin.netloc
            or expected_origin.path or expected_origin.query or expected_origin.fragment):
        raise ValueError("origin must be the public Pages origin, with no path")
    issues = []

    def local_route(href, current="/"):
        joined = urlsplit(urljoin(origin + current, href or ""))
        if (joined.scheme, joined.netloc) != (expected_origin.scheme, expected_origin.netloc):
            return None
        path = unquote(joined.path or "/")
        return path if all(p not in {".", ".."} for p in path.split("/")) else None

    def route_file(route):
        rel = route.lstrip("/")
        if route.endswith("/"):
            rel += "index.html"
        p = (root / rel).resolve()
        return p if p.is_relative_to(root) else None

    def exists(route):
        p = route_file(route) if route else None
        return p is not None and p.is_file()

    def read(route):
        p = route_file(route)
        try:
            if p is None:
                raise ValueError("outside export root")
            return Page(p.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            issues.append(f"{route}: missing/unreadable HTML")
            return None

    for route in ("/", "/author/noah/"):
        p = read(route)
        if p is not None:
            links = {local_route(a, route) for a in p.links}
            if ARCHIVE not in links:
                issues.append(f"{route}: no same-origin link to {ARCHIVE}")
            for stale in LEGACY:
                if stale in links:
                    issues.append(f"{route}: stale link to {stale}")

    p = read(ARCHIVE)
    if p is not None:
        articles = [local_route(a, ARCHIVE) for a in p.rows]
        if not articles or len(articles) != len(set(articles)):
            issues.append(f"{ARCHIVE}: empty or duplicate article routes")
        for article in articles:
            if article in (None, "/", ARCHIVE, *LEGACY) or not exists(article):
                issues.append(f"{ARCHIVE}: invalid/missing article route {article!r}")
        if p.canonicals != [origin + ARCHIVE]:
            issues.append(f"{ARCHIVE}: incorrect canonical")
        if p.ads:
            issues.append(f"{ARCHIVE}: advertising marker")

    for route in LEGACY:
        p = read(route)
        if p is None:
            continue
        if p.ads or p.scripts:
            issues.append(f"{route}: script/advertising marker")
        tokens = re.split(r"[\s,]+", ",".join(p.meta.get("robots", [])).lower())
        if "noindex" not in tokens or "index" in tokens:
            issues.append(f"{route}: noindex required")
        redirects = []
        for value in p.meta.get("refresh", []):
            destination = re.fullmatch(r"0\s*;\s*url\s*=\s*(.+)", value, re.I)
            redirects.append(local_route(destination[1].strip().strip("\"'"), route) if destination else None)
        if redirects != [ARCHIVE] or ARCHIVE not in {local_route(a, route) for a in p.links}:
            issues.append(f"{route}: archive redirect/fallback required")
        if p.canonicals != [origin + ARCHIVE]:
            issues.append(f"{route}: archive canonical required")

    try:
        sitemap_file = route_file("/sitemap.xml")
        if sitemap_file is None:
            raise ValueError("outside export root")
        sitemap = ET.parse(sitemap_file).getroot()
        if sitemap.tag.rsplit("}", 1)[-1] != "urlset":
            raise ValueError("not a flat URL set")
        routes = [local_route(loc.text) for loc in sitemap.findall("./{*}url/{*}loc")]
        if (len(routes) != len(set(routes)) or ARCHIVE not in routes
                or set(routes).intersection(LEGACY) or not all(exists(r) for r in routes)):
            issues.append("/sitemap.xml: duplicate, stale, missing, or external route")
    except (OSError, ET.ParseError, ValueError):
        issues.append("/sitemap.xml: missing/unreadable flat sitemap")
    return issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="staged export root, not repository or remote URL")
    parser.add_argument("--origin", required=True, help="public Pages origin")
    args = parser.parse_args()
    issues = check(args.root, args.origin)
    if issues:
        for issue in issues:
            print(f"FAIL {issue}")
        return 1
    print("PASS home/author -> archive, article routes, ad-free redirects and sitemap")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
