"""Fixture checks for the staged navigation build; no Ghost or GitHub required."""
import ast
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from build_pages_navigation import build, disk_file, route
from check_pages_export import check

ORIGIN = "https://example.invalid"
ARCHIVE = "/page/2/"
AUTHOR = "/author/noah/"
HERE = Path(__file__).resolve().parent

HOME = """<!doctype html><html><head>
<meta property="og:site_name" content="Noah &amp; unit test">
<link rel="next" href="https://example.invalid/page/2/">
<script src="/assets/theme.js"></script></head><body><main data-theme="unchanged">
<article class="gh-card post"><a class="gh-card-link" href="/coming-soon/"><h2>Coming soon</h2></a></article>
<article class="gh-card post"><a class="gh-card-link" href="/one/"><h2>Article one</h2></a></article>
<a class="gh-navigation" href="https://example.invalid/page/2/">See all <svg></svg></a>
</main></body></html>"""
AUTHOR_PAGE = """<html><head><link href="./page/2/" rel="next"></head><body><main>
<a class="gh-navigation" href="page/2/">See all <svg></svg></a>
</main></body></html>"""
BOILERPLATE = '<html><body>Temporary<script>adsbygoogle;</script></body></html>'


def put(root, url, body):
    path = disk_file(root, url)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def post(root, url, heading, day):
    return put(root, url, f"""<html><head><meta property="og:title" content="Different SEO label">
<meta property="article:published_time" content="{day}T22:00:00Z"></head>
<body><h1 class="gh-article-title">{heading}</h1>
<time class="gh-article-meta-date" datetime="{day}"></time><p>Original article body.</p></body></html>""")


class NavigationBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.manifest = {"posts": ["/one/", "/old/", "/coming-soon/", "/one/"],
                         "pages": ["/about/", "/optional-missing/"],
                         "authors": [AUTHOR], "tags": ["/tag/news/", "/tag/sysml/"]}
        self.first = post(self.root, "/one/", "원본 제목 &amp; 세부", "2026-10-14")
        self.old = post(self.root, "/old/", "First blog post", "2021-01-01")
        put(self.root, "/", HOME)
        put(self.root, AUTHOR, AUTHOR_PAGE)
        for p in ("/about/", "/tag/sysml/"):
            put(self.root, p, "<h1>public route</h1>")
        for p in ("/coming-soon/", "/tag/news/"):
            put(self.root, p, BOILERPLATE)

    def read(self, url):
        return disk_file(self.root, url).read_text(encoding="utf-8")

    def test_build_both_navigation_pages_and_guard(self):
        n, s, missing = build(self.root, self.manifest, ORIGIN)
        self.assertEqual((n, s, missing), (2, 7, ["/optional-missing/"]))
        self.assertEqual(check(self.root, ORIGIN), [])
        home = self.read("/")
        self.assertIn('<script src="/assets/theme.js"></script>', home)
        self.assertIn('data-theme="unchanged"', home)
        self.assertIn('<article class="gh-card post"><a class="gh-card-link" href="/one/">', home)
        self.assertNotIn("Coming soon", home)
        self.assertNotIn('rel="next"', home)
        self.assertNotIn('rel="next"', self.read(AUTHOR))
        archive = self.read(ARCHIVE)
        self.assertIn('원본 제목 &amp; 세부', archive)
        self.assertNotIn('Different SEO label', archive)
        self.assertNotIn("Original article body.", archive)
        self.assertLess(archive.index("/one/"), archive.index("/old/"))
        self.assertIn('id="y2026"', archive)
        self.assertIn('id="y2021"', archive)

    def test_repeat_build_and_add_new_post(self):
        build(self.root, self.manifest, ORIGIN)
        before = {f.relative_to(self.root): f.read_bytes() for f in self.root.rglob("*") if f.is_file()}
        build(self.root, self.manifest, ORIGIN)
        self.assertEqual(before, {f.relative_to(self.root): f.read_bytes() for f in self.root.rglob("*") if f.is_file()})
        post(self.root, "/new/", "New native title", "2027-01-01")
        self.manifest["posts"].append("/new/")
        build(self.root, self.manifest, ORIGIN)
        self.assertLess(self.read(ARCHIVE).index("/new/"), self.read(ARCHIVE).index("/one/"))
        self.assertIn(ORIGIN + "/new/", (self.root / "sitemap.xml").read_text(encoding="utf-8"))
        self.assertEqual(check(self.root, ORIGIN), [])

    def test_missing_manifest_post_fails_before_writing(self):
        self.manifest["posts"].append("/missing/")
        with self.assertRaisesRegex(ValueError, r"published post not readable in export: /missing/"):
            build(self.root, self.manifest, ORIGIN)
        self.assertEqual(self.read("/"), HOME)
        self.assertEqual(self.read("/coming-soon/"), BOILERPLATE)
        self.assertFalse(disk_file(self.root, ARCHIVE).exists())

    def test_non_card_legacy_link_requires_review(self):
        put(self.root, "/", '<main><a class="unknown-new-template" href="/tag/news/">News</a></main>')
        with self.assertRaisesRegex(ValueError, "outside a known Ghost preview card"):
            build(self.root, self.manifest, ORIGIN)

    def test_no_native_archive_link_uses_non_destructive_fallback(self):
        put(self.root, AUTHOR, "<html><body><main><p>Keep current author bio</p></main></body></html>")
        build(self.root, self.manifest, ORIGIN)
        self.assertIn("Keep current author bio", self.read(AUTHOR))
        self.assertIn('href="/page/2/"', self.read(AUTHOR))
        self.assertEqual(check(self.root, ORIGIN), [])

    def test_unicode_route_and_undated_post_title_without_fabricating(self):
        p = "/%ED%95%9C%EA%B8%80/"
        put(self.root, p, "<html><head><meta property='og:title' content='제목 &lt;예시&gt;'></head><body></body></html>")
        self.manifest["posts"].append(p)
        build(self.root, self.manifest, ORIGIN)
        self.assertEqual(route(p)[0], "/한글/")
        self.assertIn('id="yundated"', self.read(ARCHIVE))
        self.assertIn('제목 &lt;예시&gt;', self.read(ARCHIVE))
        xml = ET.parse(self.root / "sitemap.xml")
        self.assertIn(ORIGIN + p, [entry.text for entry in xml.findall(".//{*}loc")])
        self.assertEqual(check(self.root, ORIGIN), [])


class ManifestCollector(unittest.TestCase):
    def test_feature_script_keeps_sitemap_categories_before_media_reuse(self):
        # Run just the embedded manifest parser with an in-memory URL fixture.
        # Never execute the shell script, wget, GitHub actions, or remote requests.
        script = (HERE.parent / "deploy.sh").read_text(encoding="utf-8")
        block = re.search(r'"\$ROUTE_MANIFEST" >"\$URLS" <<\'PY\'\n(.*?)\nPY\b', script, re.S)
        self.assertIsNotNone(block)
        tree = ast.parse(block[1])
        supplied = "https://ghost.example.invalid"
        internal = "http://fixture.invalid"
        categories = {"posts": ["/one/", "/two/"], "pages": ["/about/"], "authors": [AUTHOR], "tags": ["/tag/sysml/"]}
        index = "<sitemapindex>" + "".join(f"<sitemap><loc>{supplied}/sitemap-{k}.xml</loc></sitemap>" for k in categories) + "</sitemapindex>"
        docs = {internal + "/sitemap.xml": index}
        for k, paths in categories.items():
            docs[f"{internal}/sitemap-{k}.xml"] = "<urlset>" + "".join(f"<url><loc>{supplied}{v}</loc></url>" for v in paths) + "</urlset>"

        class Response(io.BytesIO):
            status = 200

        def offline(req, timeout):
            self.assertIn(req.full_url, docs)
            return Response(docs[req.full_url].encode("utf-8"))

        with tempfile.TemporaryDirectory() as scratch:
            manifest = Path(scratch) / "routes.json"
            out, report = io.StringIO(), io.StringIO()
            with patch("urllib.request.urlopen", offline), patch.object(sys, "argv", ["fixture", internal, supplied, str(manifest)]), redirect_stdout(out), redirect_stderr(report):
                exec(compile(tree, "offline-collector.py", "exec"), {})
            self.assertEqual(json.loads(manifest.read_text()), categories)
            self.assertEqual(set(out.getvalue().splitlines()), {internal + "/"} | {internal+p for paths in categories.values() for p in paths})
            self.assertIn("posts=2, pages=1, authors=1, tags=1", report.getvalue())
        guard_at = script.index('"$PROJECT_DIR/scripts/check_pages_export.py"')
        self.assertLess(guard_at, script.index('mv "$STAGE" "$PROJECT_DIR/docs"'))
        self.assertLess(guard_at, script.index('git push origin "$PAGES_BRANCH"'))


if __name__ == "__main__":
    unittest.main()
