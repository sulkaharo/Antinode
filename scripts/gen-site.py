#!/usr/bin/env python3
"""Regenerate the GitHub Pages site's pages from the guides in docs/.

    ./scripts/gen-site.py            (needs pandoc)

GitHub Pages serves docs/ as it is. `index.html` and `algorithm.html` are written by hand; the pages
in PAGES are made from the Markdown beside them, so that a visitor never has to leave the site to read
a guide. This script also writes the menu into every page, the hand-written ones included: MENU is the
only place it is defined.

Run it after changing one of those guides, or this file. tests/test_site.py fails until you do. It
compares a fingerprint of the sources, so it does not need pandoc.
"""
import hashlib
import html
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = os.path.join(ROOT, "docs")
REPO = "https://github.com/sulkaharo/Antinode"

# page name -> (title, description, the menu entry it sits under)
PAGES = {
    "user-guide": ("User Guide", "Build the Raspberry Pi appliance, wire the speakers, measure the room and "
                   "listen: the step-by-step Antinode manual.", "user-guide.html"),
    "hardware": ("Hardware Guide", "Parts list, wiring, boot configuration and latency notes for the "
                 "Antinode Raspberry Pi appliance.", "hardware.html"),
    "toslink-hardware": ("TOSLINK Input", "Building an optical S/PDIF receiver for the Antinode appliance.",
                         "hardware.html"),
    "toslink-parts": ("TOSLINK Parts List", "What to buy for the Antinode optical input.", "hardware.html"),
}
MENU = [("index.html", "Overview"), ("tour.html", "Tour"), ("user-guide.html", "User Guide"),
        ("hardware.html", "Hardware"), ("algorithm.html", "Algorithm"), (REPO, "GitHub")]
HAND_WRITTEN = ("index", "tour", "algorithm")
TITLES = {**{k: v[0] for k, v in PAGES.items()}, "algorithm": "Algorithm Reference", "tour": "Interactive Tour"}


def fingerprint(name):
    """What a generated page was made from: its guide and this script."""
    h = hashlib.sha256()
    for path in (os.path.join(DOCS, name + ".md"), os.path.abspath(__file__)):
        with open(path, "rb") as fh:
            h.update(fh.read().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:16]


def header(active):
    links = "\n".join(
        '        <a %shref="%s">%s</a>' % ('class="active" ' if href == active else "", href, label)
        for href, label in MENU)
    return ('<header>\n    <nav class="nav">\n      <a class="brand" href="index.html">\n'
            '        <img src="antinode-logo.svg" alt="Antinode" />\n      </a>\n'
            '      <div class="nav-links">\n%s\n      </div>\n    </nav>\n  </header>' % links)


def local_link(m):
    """A link to another guide becomes a link to its page; to a file that has no page, plain text."""
    name, anchor, text = m[1], m[2] or "", m[3]
    if re.fullmatch(r"(docs/)?[\w-]+\.md", re.sub(r"<.*?>", "", text)):
        text = TITLES.get(name, "the project " + name)
    return '<a href="%s.html%s">%s</a>' % (name, anchor, text) if name in TITLES else text


def page(name):
    title, description, active = PAGES[name]
    body = subprocess.run(
        ["pandoc", "-f", "gfm", "-t", "html5", "--wrap=none", "--no-highlight", os.path.join(DOCS, name + ".md")],
        check=True, capture_output=True, text=True).stdout
    body = re.sub(r'<a href="([\w-]+)\.md(#[^"]*)?"[^>]*>(.*?)</a>', local_link, body, flags=re.S)
    # every picture opens at full size, and a wide table scrolls inside its own box
    body = re.sub(r'<img src="([^"]+)"([^>]*?)\s*/?>', r'<a class="shot" href="\1"><img src="\1"\2 /></a>', body)
    # pandoc wraps a lone picture in a figure whose caption repeats the alt text it also hides
    body = body.replace('<figcaption aria-hidden="true">', "<figcaption>")
    body = body.replace("<table>", '<div class="table"><table>').replace("</table>", "</table></div>")
    body = re.sub(r"<colgroup>.*?</colgroup>\s*", "", body, flags=re.S)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>\s*", body, re.S)
    body = body[:h1.start()] + body[h1.end():]
    toc = "\n".join('      <a href="#%s">%s</a>' % (i, re.sub(r"<(?!/?code).*?>", "", t))
                    for i, t in re.findall(r'<h2 id="([^"]+)">(.*?)</h2>', body, re.S))
    return f"""<!DOCTYPE html>
<!-- Made by scripts/gen-site.py from docs/{name}.md. Edit that file. fingerprint:{fingerprint(name)} -->
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} — Antinode</title>
  <meta name="description" content="{html.escape(description)}" />
  <meta property="og:type" content="website" />
  <meta property="og:url" content="https://antinode.sulka.net/{name}.html" />
  <meta property="og:title" content="{html.escape(title)} — Antinode" />
  <meta property="og:description" content="{html.escape(description)}" />
  <meta property="og:image" content="https://antinode.sulka.net/og-card.png" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:image" content="https://antinode.sulka.net/og-card.png" />
  <link rel="stylesheet" href="site.css" />
</head>
<body>
  {header(active)}

  <main class="container">
    <h1>{h1[1]}</h1>
    <nav class="contents" aria-label="On this page">
{toc}
    </nav>
    <article class="guide">
{body}
    </article>

    <footer>
      <span>Antinode — Mixed-Phase Room Correction</span>
      <span><a href="index.html">← Back to Overview</a></span>
    </footer>
  </main>
</body>
</html>
"""


def main():
    for name in PAGES:
        with open(os.path.join(DOCS, name + ".html"), "w", encoding="utf-8") as fh:
            fh.write(page(name))
    for name in HAND_WRITTEN:
        path = os.path.join(DOCS, name + ".html")
        with open(path, encoding="utf-8") as fh:
            old = fh.read()
        new, n = re.subn(r"<header>.*?</header>", lambda m: header(name + ".html"), old, count=1, flags=re.S)
        assert n == 1, path
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(new)
    print("wrote", ", ".join(n + ".html" for n in (*PAGES, *HAND_WRITTEN)))


if __name__ == "__main__":
    main()
