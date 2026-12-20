#!/usr/bin/env python3
"""Build Pages navigation from one Ghost static staging tree, without network IO."""
import argparse
from collections import defaultdict
from datetime import date
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.parse import quote, unquote, urljoin, urlsplit
from xml.etree import ElementTree as ET

ARCHIVE = "/page/2/"
AUTHOR = "/author/noah/"
LEGACY = ("/coming-soon/", "/tag/news/")
KINDS = {"posts", "pages", "authors", "tags"}
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def route(value):
    """Validate directory URLs, then return disk and canonical URL paths."""
    if not isinstance(value, str) or not value.startswith("/") or not value.endswith("/"):
        raise ValueError(f"not a directory route: {value!r}")
    if value == "/":
        return "/", "/"
    parts = [unquote(x, encoding="utf-8", errors="strict") for x in value[1:-1].split("/")]
    if any(p in {"", ".", ".."} or any(ord(c) < 32 or c in "/\\?#" for c in p) for p in parts):
        raise ValueError(f"invalid directory route: {value!r}")
    return "/" + "/".join(parts) + "/", "/" + "/".join(quote(p, safe="-._~") for p in parts) + "/"


def origin_only(value):
    p = urlsplit(value)
    if (p.scheme not in {"http", "https"} or not p.hostname or p.username or p.password
            or p.path.rstrip("/") or p.query or p.fragment):
        raise ValueError("expected a public HTTP(S) origin with no path")
    return f"{p.scheme}://{p.netloc}"


def disk_file(root, value):
    disk, _ = route(value)
    path = (root / (disk.lstrip("/") + "index.html")).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"route escapes staging tree: {value!r}")
    return path


def relative_route(origin, current, href):
    resolved = urlsplit(urljoin(origin + current, href or ""))
    site = urlsplit(origin)
    if (resolved.scheme, resolved.netloc) != (site.scheme, site.netloc):
        return None
    try:
        return route(resolved.path or "/")[1]
    except ValueError:
        return None


class Metadata(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.meta = {}
        self.title = []
        self.h1 = []
        self.local_date = None
        self.in_title = self.in_headline = False
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "meta":
            self.meta.setdefault(a.get("property") or a.get("name"), a.get("content") or "")
        elif tag == "h1" and "gh-article-title" in classes and not self.h1:
            self.in_headline = True
        elif tag == "title":
            self.in_title = True
        elif tag == "time" and "gh-article-meta-date" in classes:
            self.local_date = a.get("datetime")

    def handle_endtag(self, tag):
        if tag == "h1":
            self.in_headline = False
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_headline:
            self.h1.append(data)
        if self.in_title:
            self.title.append(data)

    def article(self):
        title = next((clean for raw in (
            "".join(self.h1), self.meta.get("og:title", ""), "".join(self.title)
        ) if (clean := " ".join(raw.split()))), "")
        for raw in (self.local_date, self.meta.get("article:published_time")):
            if raw:
                try:
                    return title, date.fromisoformat(raw[:10])
                except ValueError:
                    pass
        return title, None


class Navigation(HTMLParser):
    """Only change explicit archive links or a preview card for a legacy page."""
    def __init__(self, text, origin, current):
        super().__init__(convert_charrefs=True)
        self.text, self.origin, self.current = text, origin, current
        self.lines = [0, *(m.end() for m in re.finditer("\n", text))]
        self.edits, self.remove = [], []
        self.cards = []
        self.main_end = self.body_end = None
        self.archive_found = False
        self.feed(text)
        self.close()

    def pos(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        start = self.pos()
        end = start + len(self.get_starttag_text())
        item = relative_route(self.origin, self.current, a.get("href")) if a.get("href") else None
        if tag == "article":
            self.cards.append([start, "gh-card" in (a.get("class") or "").split(), False])
        elif tag == "link" and item in {ARCHIVE, AUTHOR + "page/2/"} and "next" in (a.get("rel") or "").lower().split():
            self.edits.append((start, end, ""))
        elif tag == "a":
            if item in LEGACY:
                card = next((card for card in reversed(self.cards) if card[1]), None)
                if card is None:
                    raise ValueError(f"{self.current}: legacy link outside a known Ghost preview card: {item}")
                card[2] = True
            elif item in {ARCHIVE, AUTHOR + "page/2/"}:
                self.archive_found = True
                if a["href"] != ARCHIVE:
                    new = [(k, ARCHIVE if k == "href" else v) for k, v in attrs]
                    serial = "".join(f' {k}="{escape(v, quote=True)}"' if v is not None else f" {k}" for k, v in new)
                    self.edits.append((start, end, f"<a{serial}>"))

    def handle_endtag(self, tag):
        start = self.pos()
        if tag == "article" and self.cards:
            begin, _, remove = self.cards.pop()
            if remove:
                end = self.text.find(">", start)
                if end == -1:
                    raise ValueError("invalid closing article tag")
                self.remove.append((begin, end + 1, ""))
        elif tag == "main":
            self.main_end = start
        elif tag == "body":
            self.body_end = start

    def rewritten(self):
        if any(card[2] for card in self.cards):
            raise ValueError(f"{self.current}: cannot safely locate the end of the legacy preview")
        edits = list(self.remove)
        edits.extend(e for e in self.edits if not any(r[0] <= e[0] < r[1] for r in self.remove))
        if not self.archive_found:
            pos = self.main_end if self.main_end is not None else self.body_end
            if pos is None:
                raise ValueError(f"{self.current}: no way to add visible archive navigation")
            edits.append((pos, pos, '<p class="gh-archive-link"><a href="/page/2/" lang="ko">전체 글 보기</a></p>\n'))
        result = self.text
        previous = len(result)
        for a, b, replacement in sorted(edits, reverse=True):
            if b > previous:
                raise ValueError(f"{self.current}: overlapping navigation edits")
            result = result[:a] + replacement + result[b:]
            previous = a
        return result


STYLE = """*{box-sizing:border-box}body{margin:0 auto;padding:1rem clamp(1rem,5vw,3rem) 3rem;max-width:65rem;font:1rem/1.6 system-ui,sans-serif;color:#17181a;background:#fff}
header,nav{display:flex;align-items:center;gap:1rem;flex-wrap:wrap}header{justify-content:space-between;border-bottom:1px solid #ddd;padding:1rem 0}
a{color:inherit}a:focus-visible{outline:2px solid #165a99;outline-offset:3px}h1{margin-top:2rem;font-size:clamp(2rem,6vw,3.6rem);line-height:1.2}h2{margin:2rem 0 .75rem}
ul{margin:0;padding:0;list-style:none;border-top:2px solid #17181a}.row{display:flex;align-items:baseline;gap:1rem;padding:.9rem 0;border-bottom:1px solid #ddd}
time{flex:none;color:#525a63;font-variant-numeric:tabular-nums}span{overflow-wrap:anywhere}@media(max-width:36rem){.row{display:block}.row time{display:block}}"""


def archive_html(origin, brand, articles, has_about):
    groups = defaultdict(list)
    for path, title, published in articles:
        when = f'<time datetime="{published.isoformat()}">{published.isoformat()}</time>' if published else ""
        groups[str(published.year) if published else "undated"].append(
            f'<li><a class="row" href="{escape(path, quote=True)}">{when}<span>{escape(title)}</span></a></li>'
        )
    yearlinks = []
    sections = []
    for key, rows in groups.items():
        label = key if key != "undated" else "발행일 미표기"
        yearlinks.append(f'<a href="#y{key}">{label}</a>')
        sections.append(f'<section id="y{key}"><h2>{label}</h2><ul>{"".join(rows)}</ul></section>')
    about = '<a href="/about/">소개</a>' if has_about else ""
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>전체 글 | {escape(brand)}</title><link rel="canonical" href="{escape(origin + ARCHIVE, quote=True)}">
<style>{STYLE}</style></head><body><header><a href="/">{escape(brand)}</a><nav aria-label="주요 메뉴"><a href="/">홈</a>{about}</nav></header>
<main><h1>전체 글</h1><p>공개 글 {len(articles)}편</p><nav aria-label="연도별 목록">{"".join(yearlinks)}</nav>
{"".join(sections)}</main></body></html>
"""


def redirect_html(origin):
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>전체 글로 이동</title><meta name="robots" content="noindex"><meta http-equiv="refresh" content="0; url={ARCHIVE}">
<link rel="canonical" href="{escape(origin + ARCHIVE, quote=True)}"></head>
<body><p><a href="{ARCHIVE}">전체 글 보기</a></p></body></html>
"""


def build(root, manifest, origin):
    root = Path(root).resolve()
    origin = origin_only(origin)
    if not isinstance(manifest, dict) or set(manifest) != KINDS or any(not isinstance(v, list) for v in manifest.values()):
        raise ValueError("invalid Ghost sitemap manifest")
    categories = {kind: {route(p)[1] for p in group} for kind, group in manifest.items()}
    outputs = {}
    old_home = disk_file(root, "/").read_text(encoding="utf-8")
    brand = Metadata(old_home).meta.get("og:site_name", "").strip() or "블로그"
    for path in ("/", AUTHOR):
        f = disk_file(root, path)
        page = old_home if path == "/" else f.read_text(encoding="utf-8")
        outputs[f] = Navigation(page, origin, path).rewritten()

    posts = categories["posts"] - {*LEGACY, "/", ARCHIVE, AUTHOR}
    if not posts:
        raise ValueError("no published post routes in Ghost sitemap")
    articles = []
    for path in sorted(posts):
        try:
            title, published = Metadata(disk_file(root, path).read_text(encoding="utf-8")).article()
        except (OSError, UnicodeError) as e:
            raise ValueError(f"published post not readable in export: {path}") from e
        if not title:
            raise ValueError(f"published post missing a display title: {path}")
        articles.append((path, title, published))
    articles.sort(key=lambda r: (-(r[2] or date.min).toordinal(), r[0]))

    outputs[disk_file(root, ARCHIVE)] = archive_html(origin, brand, articles, disk_file(root, "/about/").is_file())
    for path in LEGACY:
        outputs[disk_file(root, path)] = redirect_html(origin)
    indexable = set.union(*categories.values()) - set(LEGACY)
    missing_nonposts = {p for p in indexable - {ARCHIVE} if not disk_file(root, p).is_file()}
    indexable = (indexable - missing_nonposts) | {"/", AUTHOR, ARCHIVE}
    xml = ET.Element("urlset", xmlns=SITEMAP_NS)
    for path in sorted(indexable):
        ET.SubElement(ET.SubElement(xml, "url"), "loc").text = origin + path
    sitemap = (root / "sitemap.xml").resolve()
    if not sitemap.is_relative_to(root):
        raise ValueError("sitemap escapes staging tree")
    outputs[sitemap] = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(xml, encoding="unicode") + "\n"

    # All inputs have been read and checked before this write loop. A failed
    # write only affects the throwaway stage; deploy.sh promotes after preflight.
    for f, payload in outputs.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists() or f.read_text(encoding="utf-8") != payload:
            f.write_text(payload, encoding="utf-8")
    return len(articles), len(indexable), sorted(missing_nonposts)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--origin", required=True)
    args = parser.parse_args()
    try:
        n, s, missing = build(args.root, json.loads(args.manifest.read_text(encoding="utf-8")), args.origin)
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"Pages export navigation: {exc}\n")
    print(f"Pages export navigation: {n} published post(s), {s} sitemap URL(s)")
    if missing:
        print(f"Missing optional sitemap routes (not advertised): {', '.join(missing)}")


if __name__ == "__main__":
    main()
