"""Clinic knowledge base: markdown files -> heading-level chunks -> BM25 search.

BM25 instead of embeddings on purpose: the corpus is a few dozen short chunks written by the clinic,
queries are full of exact terms ("Invisalign", "Daman", "AED"), it needs no API key or vector store,
and it is fully deterministic, so the retrieval eval in evals/retrieval.jsonl is reproducible in CI.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

KB_DIR = Path(__file__).resolve().parent / "kb"

_STOP = set("""a an and are as at be but by can do does for from has have how i if in is it its me my of on or
our please so that the their them there they this to was we what when where which who will with you your
would could should any about after before am been get got hi hello just much need want like""".split())

# Patients and the KB use different words for the same thing.
_SYNONYMS = {
    "cost": "price", "costs": "price", "fee": "price", "fees": "price", "charge": "price", "expensive": "price",
    "cleaning": "scale polish cleaning", "clean": "scale polish cleaning",
    "botox": "botox anti-wrinkle", "wrinkle": "anti-wrinkle", "wrinkles": "anti-wrinkle",
    "invisalign": "invisalign aligner", "aligners": "aligner", "braces": "aligner",
    "open": "opening hours", "timings": "opening hours", "hours": "opening hours",
    "instalment": "payment plans instalment", "installments": "payment plans instalment", "emi": "payment plans",
    "tabby": "payment plans tabby", "where": "location", "address": "location", "park": "parking",
    "kids": "children", "kid": "children", "child": "children", "son": "children", "daughter": "children",
    "lady": "female", "woman": "female", "female": "female",
    "pulled": "extraction", "removed": "extraction",
    "today": "same-day today", "beach": "sun exposure", "sun": "sun exposure", "tan": "sun exposure",
}


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", text.lower())
    out: list[str] = []
    for w in words:
        if w in _STOP:
            continue
        stem = _stem(w)
        for x in _SYNONYMS.get(w, _SYNONYMS.get(stem, stem)).split():
            out.append(_stem(x))
    return out


@dataclass(frozen=True)
class Chunk:
    id: str
    title: str
    text: str


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


def load_chunks(kb_dir: Path = KB_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(kb_dir.glob("*.md")):
        if path.name.lower() == "readme.md":
            continue
        for block in re.split(r"^## ", path.read_text(encoding="utf-8"), flags=re.M)[1:]:
            title, _, body = block.partition("\n")
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
            chunks.append(Chunk(id=f"{path.stem}#{slug}", title=title.strip(), text=body.strip()))
    return chunks


class BM25:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.7):
        self.chunks = chunks
        self.k1, self.b = k1, b
        # The title is repeated so a heading match counts more than a passing mention.
        self.docs = [Counter(tokenize(f"{c.title} {c.title} {c.text}")) for c in chunks]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = sum(self.lens) / max(1, len(self.lens))
        df = Counter(t for d in self.docs for t in d)
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3) -> list[Hit]:
        q = tokenize(query)
        scored = []
        for i, d in enumerate(self.docs):
            s = 0.0
            for t in q:
                if t in d:
                    tf = d[t]
                    s += self.idf[t] * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * self.lens[i] / self.avg))
            if s > 0:
                scored.append(Hit(self.chunks[i], round(s, 3)))
        scored.sort(key=lambda h: -h.score)
        return scored[:k]


@lru_cache(maxsize=1)
def default_index() -> BM25:
    return BM25(load_chunks())


def search(query: str, k: int = 3) -> list[Hit]:
    return default_index().search(query, k)


def get(chunk_id: str) -> Chunk | None:
    return next((c for c in default_index().chunks if c.id == chunk_id), None)
