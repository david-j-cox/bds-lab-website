#!/usr/bin/env python3
"""Build data/corpus.json from the Dropbox article + book corpus.

Parses article filenames of the form "(YEAR) Title, Authors.pdf" and pulls
page 1-2 text via pdftotext to give the topic-layout step richer signal.
Books are taken from folder names. PDFs themselves are never copied into the
repo (publisher copyright) - only derived metadata + abstract text.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ARTICLES = Path.home() / "Dropbox/Articles/My Articles"
BOOKS = Path.home() / "Dropbox/Articles/My Books"
OUT = Path(__file__).resolve().parent.parent / "data" / "corpus.json"

YEAR_RE = re.compile(r"^\((\d{4})\)\s*(.*)$")


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60]


def parse_article_name(stem: str):
    """'(2021) Title, Authors' -> (year, title, authors)."""
    m = YEAR_RE.match(stem)
    if not m:
        return None, stem.strip(), ""
    year = int(m.group(1))
    rest = m.group(2).strip()
    # Authors are the trailing chunk after the last comma; titles may contain
    # commas, so split on the LAST ', '.
    if ", " in rest:
        title, authors = rest.rsplit(", ", 1)
    else:
        title, authors = rest, ""
    # Normalise a few quirks
    authors = authors.rstrip(".").strip()
    title = title.strip()
    return year, title, authors


# Lines matching these are journal/affiliation boilerplate, not topic signal.
NOISE_LINE = re.compile(
    r"(university|department|institute|college|@|http|www\.|doi|"
    r"contents lists|sciencedirect|elsevier|springer|wiley|sage|taylor|"
    r"journal homepage|published online|copyright|©|all rights reserved|"
    r"^\s*\d|drive|street|gainesville|berkeley|llc|corresponding author)",
    re.IGNORECASE,
)
# Tolerate spaced letters ("a b s t r a c t") that Elsevier/Springer PDFs emit.
ABSTRACT_RE = re.compile(r"a\s?b\s?s\s?t\s?r\s?a\s?c\s?t", re.IGNORECASE)
STOP_AT = re.compile(r"(keywords?|introduction|©|\b1\.\s)", re.IGNORECASE)
DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")


def extract_doi(raw: str):
    m = DOI_RE.search(raw)
    if not m:
        return None
    # Trim trailing punctuation that regex tends to grab.
    return m.group(0).rstrip(".,;)")


def _pdftotext(path: Path, first: int, last: int):
    try:
        out = subprocess.run(
            ["pdftotext", "-f", str(first), "-l", str(last), "-nopgbrk", str(path), "-"],
            capture_output=True, timeout=30,
        )
        return out.stdout.decode("utf-8", "ignore")
    except Exception:
        return None


def pdf_extract(path: Path, max_chars: int = 1500):
    """Return (abstract, doi) from the front matter of a PDF.

    Pages 1-2 hold the abstract for nearly every paper. A long author block can
    push it further back (a 50-author crowdsourced paper runs three pages of
    affiliations), so widen the scan when no abstract heading turns up.
    """
    raw = _pdftotext(path, 1, 2)
    if raw is None:
        return "", None
    doi = extract_doi(raw)
    if not _abstract_marks(raw):
        wider = _pdftotext(path, 1, 4)
        if wider and _abstract_marks(wider, window=9000):
            return _abstract_from_raw(wider, max_chars, window=9000), doi
    return _abstract_from_raw(raw, max_chars), doi


def _polish(text: str) -> str:
    """Strip leftover journal-header signatures from the front of an abstract."""
    # Journal name + volume + (year) + pages, sometimes doubled by column order.
    for _ in range(2):
        text = re.sub(r"^\s*[A-Z][A-Za-z.&\- ]{3,40}\s+\d{1,4}\s*\(\d{4}\)\s*[\d:–—\-]*\s*", "", text)
    text = re.sub(r"^(BOOK REVIEW|RESEARCH ARTICLE|ORIGINAL ARTICLE|ARTICLE HISTORY|ARTICLE)\b[:\s]*", "", text, flags=re.I)
    # Leading run of ALL-CAPS words (journal / title / author block in caps).
    text = re.sub(r"^([A-Z][A-Z.]+[,]?\s+){2,}", "", text)
    return text.strip()


def _abstract_marks(raw: str, window: int = 3500):
    """Abstract headings inside the front matter, in document order."""
    return [mm for mm in ABSTRACT_RE.finditer(raw) if mm.start() < window]


def _abstract_from_raw(raw: str, max_chars: int, window: int = 3500) -> str:
    # Prefer the real abstract: the chunk after an "Abstract" heading, cut at
    # "Keywords"/"Introduction".
    # Use the last marker within the front matter (Elsevier puts the spaced
    # "a b s t r a c t" after the keywords block).
    marks = _abstract_marks(raw, window)
    if marks:
        m = marks[-1]
        chunk = raw[m.end(): m.end() + 2500]
        stop = STOP_AT.search(chunk)
        if stop:
            chunk = chunk[: stop.start()]
        text = _polish(re.sub(r"\s+", " ", chunk).strip())
        if len(text) > 120:
            return text[:max_chars]
    # Fallback: drop affiliation/journal lines, keep prose lines.
    keep = [ln for ln in raw.splitlines() if ln.strip() and not NOISE_LINE.search(ln)]
    text = _polish(re.sub(r"\s+", " ", " ".join(keep)).strip())
    return text[:max_chars]


def load_links():
    """Hosted links for articles without a DOI (e.g., magazine pieces, chapters
    self-hosted in documents/), from data/links.json: {corpus id: url}."""
    path = OUT.parent / "links.json"
    if not path.exists():
        return {}
    return {k: v for k, v in json.loads(path.read_text()).items() if not k.startswith("_")}


# Article-folder PDFs held off the map until their entries are settled (a copy
# of one already listed, or a piece still carried in preprints.json).
EXCLUDE_ARTICLES = {
    "(2026) Dear Reader- I Cordially Invite You to Uplevel \u201cBehavior Analysis\u201d as Historically Known. Yours Truly, AI.pdf",
    "(2027) AI has felled yet another. What should we tell our students, Cox.pdf",
}


def build_articles():
    items = []
    if not ARTICLES.exists():
        print(f"WARN: {ARTICLES} not found", file=sys.stderr)
        return items
    links = load_links()
    for p in sorted(ARTICLES.iterdir()):
        if p.suffix.lower() not in (".pdf", ".docx") or p.name in EXCLUDE_ARTICLES:
            continue
        year, title, authors = parse_article_name(p.stem)
        abstract, doi = pdf_extract(p) if p.suffix.lower() == ".pdf" else ("", None)
        item = {
            "id": slugify(f"{year}-{title}"),
            "type": "article",
            "year": year,
            "title": title,
            "authors": authors,
            "filename": p.name,
            "abstract": abstract,
            "doi": doi,
        }
        if item["id"] in links:
            item["url"] = links[item["id"]]
        items.append(item)
    unused = set(links) - {it["id"] for it in items}
    if unused:
        print(f"WARN: links.json ids not in corpus: {sorted(unused)}", file=sys.stderr)
    return items


# Book folders to exclude from the corpus / topic map.
EXCLUDE_BOOKS = {"CodingForBehaviorAnalysts"}


def build_books():
    items = []
    if not BOOKS.exists():
        return items
    for d in sorted(BOOKS.iterdir()):
        if not d.is_dir() or d.name in EXCLUDE_BOOKS:
            continue
        name = d.name
        # Strip a trailing ", Cox et al." style author tag from the title
        title = re.sub(r",\s*Cox.*$", "", name).strip()
        items.append({
            "id": slugify(f"book-{title}"),
            "type": "book",
            "year": None,
            "title": title,
            "authors": "",
            "filename": name,
            "abstract": "",
        })
    return items


def build_preprints():
    """Curated preprints/in-press manuscripts (not in the article folder), from
    data/preprints.json. Most are "preprint"; a manuscript accepted but not yet
    assigned a DOI/volume can be marked "type": "inpress", and one still under
    peer review can be marked "type": "inreview". One published before its PDF
    reaches the article folder can be marked "type": "article" with its "year"
    and DOI url, which keeps its map id (and label) until the PDF arrives."""
    path = OUT.parent / "preprints.json"
    if not path.exists():
        return []
    items = []
    for p in json.loads(path.read_text()):
        items.append({
            "id": p["id"],
            "type": p.get("type", "preprint"),
            "year": p.get("year"),
            "title": p["title"],
            "authors": p.get("authors", ""),
            "filename": None,
            "abstract": "",
            "doi": None,
            "url": p.get("url"),
            "label": p.get("label"),
        })
    return items


def main():
    articles = build_articles()
    books = build_books()
    preprints = build_preprints()
    corpus = articles + books + preprints
    print(f"preprints={len(preprints)}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(corpus, indent=2, ensure_ascii=False))
    n_abs = sum(1 for a in articles if a["abstract"])
    print(f"articles={len(articles)} (abstracts={n_abs}) books={len(books)} -> {OUT}")


if __name__ == "__main__":
    main()
