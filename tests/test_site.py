"""The GitHub Pages site must be whole by itself, and match the guides it is made from.

The guides used to be links into the GitHub repository. It was private, so every visitor who pressed
"User Guide" got a 404 while the owner, who was signed in, saw the page.
"""
from __future__ import annotations

import importlib.util
import os
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")

_spec = importlib.util.spec_from_file_location("gen_site", os.path.join(ROOT, "scripts", "gen-site.py"))
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

ALL = sorted((*gen.PAGES, *gen.HAND_WRITTEN))


class _Page(HTMLParser):
    def __init__(self, name):
        super().__init__()
        self.links, self.ids = [], set()
        with open(os.path.join(DOCS, name + ".html"), encoding="utf-8") as fh:
            self.text = fh.read()
        self.feed(self.text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.links += [a[k] for k in ("href", "src") if a.get(k)]
        if a.get("id"):
            self.ids.add(a["id"])


def test_generated_pages_match_their_guides():
    stale = [n for n in gen.PAGES if "fingerprint:" + gen.fingerprint(n) not in _Page(n).text]
    assert not stale, "%s out of date. Run ./scripts/gen-site.py and commit the pages." % stale


def test_every_page_has_the_same_menu():
    for name in ALL:
        active = gen.PAGES[name][2] if name in gen.PAGES else name + ".html"
        assert gen.header(active) in _Page(name).text, name + ".html: run ./scripts/gen-site.py"


def test_every_link_inside_the_site_leads_somewhere():
    pages, broken = {n: _Page(n) for n in ALL}, []
    for name, page in pages.items():
        for link in page.links:
            u = urlsplit(link)
            if u.scheme or u.netloc:
                continue
            target = unquote(u.path) or name + ".html"
            if not os.path.isfile(os.path.join(DOCS, target)):
                broken.append((name, link))
            elif u.fragment and unquote(u.fragment) not in pages[target[:-len(".html")]].ids:
                broken.append((name, link))
    assert not broken, broken


def test_no_page_sends_the_reader_to_a_document_on_github():
    found = [(n, x) for n in ALL for x in _Page(n).links if x.startswith(gen.REPO + "/") or x.endswith(".md")]
    assert not found, found
