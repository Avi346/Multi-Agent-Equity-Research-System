import math
import re
from collections import Counter

K1 = 1.5
B = 0.75


def tokenize(text: str) -> list[str]:
    # filings spell the same word two ways ("realization", "realisation"; "volume", "volumes")
    words = []
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        word = word.replace("ization", "isation")
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.append(word)
    return words


def build_index(texts: list[str]) -> dict:
    counts = []
    doc_freq = Counter()
    for text in texts:
        words = Counter(tokenize(text))
        counts.append(words)
        doc_freq.update(words.keys())
    total_length = 0
    for words in counts:
        total_length += sum(words.values())
    average_length = total_length / max(1, len(counts))
    return {"counts": counts, "doc_freq": doc_freq, "average_length": average_length}


def bm25_score(index: dict, words: Counter, query: list[str]) -> float:
    n = len(index["counts"])
    length = sum(words.values())
    score = 0.0
    for term in query:
        tf = words.get(term, 0)
        if tf == 0:
            continue
        df = index["doc_freq"][term]
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        score += idf * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / index["average_length"]))
    return score


def search(index: dict, query: str, top_k: int = 5) -> list[int]:
    terms = tokenize(query)
    scored = []
    for position, words in enumerate(index["counts"]):
        score = bm25_score(index, words, terms)
        if score > 0:
            scored.append((score, position))
    scored.sort(reverse=True)
    best = []
    for score, position in scored[:top_k]:
        best.append(position)
    return best
