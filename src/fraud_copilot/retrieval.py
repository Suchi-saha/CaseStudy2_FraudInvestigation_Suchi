"""Retrieval layer: two separate lexical indexes (BM25, pure Python, no model download).

  * PolicyIndex  - fraud-policy clauses, chunked at clause boundaries, filtered by channel.
  * CaseIndex    - historical precedent notes. Notes from the alert's own customer are
                   excluded (no circular evidence) and identifiers are redacted before
                   the text leaves this module (cross-customer leak control).

Design choices (see README):
  * Separate indexes, so a policy citation can never be drawn from a precedent case.
  * Lexical scoring with a small informal-to-formal synonym map. Case notes are shorthand
    ("cnp", "not them", "skimmed"), so a synonym map is needed; it is tested in tests/.
  * A relative score cutoff (min_score) favours precision: a missed precedent is recoverable
    by escalation, a wrong precedent cited with confidence is not.
"""
from __future__ import annotations

import math
import re
from collections import Counter

STOP = {"the", "a", "an", "and", "or", "of", "to", "for", "on", "in", "is", "it", "this", "that",
        "with", "at", "by", "be", "as", "was", "vs", "they", "their", "any", "its", "from", "than"}

# Informal analyst shorthand -> formal policy vocabulary
SYNONYMS = {
    "cnp": ["card_not_present", "card", "present"],
    "cp": ["card_present"],
    "online": ["card_not_present"],
    "phone": ["device"],
    "unknown": ["untrusted", "device"],
    "abroad": ["foreign", "country"],
    "travelling": ["foreign"],
    "skimmed": ["fraud", "compromised"],
    "stolen": ["fraud", "compromised"],
    "risky": ["high", "risk"],
    "rough": ["high", "risk"],
    "usual": ["median", "prior"],
    "way": ["unusual"],
    "big": ["unusual", "amount"],
    "amount": ["amount"],
    "recurring": ["subscription"],
    "balance": ["data"],      # customer balances are customer data (POL-5.2(a))
    "details": ["data"],
}

_ID_PATTERNS = [re.compile(r"CUST-\d{4}"), re.compile(r"tok_\w+"), re.compile(r"DEV-\d{4}-\d"),
                re.compile(r"MER-\d{3}"), re.compile(r"TXN-\d{6}")]


def _stem(tok: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(tok) > len(suffix) + 3 and tok.endswith(suffix):
            return tok[: -len(suffix)]
    return tok


def tokenize(text: str, expand: bool = True) -> list[str]:
    raw = re.findall(r"[a-z0-9_]+", text.lower())
    out = []
    for tok in raw:
        if tok in STOP:
            continue
        out.append(_stem(tok))
        if expand and tok in SYNONYMS:
            out.extend(SYNONYMS[tok])
    return out


def redact(text: str) -> tuple[str, int]:
    """Replace identifiers with a placeholder. Returns (clean_text, number_redacted)."""
    count = 0
    for pat in _ID_PATTERNS:
        text, n = pat.subn("[REDACTED-ID]", text)
        count += n
    return text, count


class BM25Index:
    def __init__(self, docs: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75):
        self.ids = [d[0] for d in docs]
        self.texts = {d[0]: d[1] for d in docs}
        self.k1, self.b = k1, b
        self.tf = [Counter(tokenize(d[1])) for d in docs]
        self.dl = [sum(t.values()) for t in self.tf]
        self.avgdl = (sum(self.dl) / len(self.dl)) if self.dl else 1.0
        df: Counter = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(docs)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def search(self, query: str, k: int = 3, min_score: float = 0.5) -> list[tuple[str, float]]:
        q = tokenize(query)
        scores = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for w in set(q):
                if w not in tf:
                    continue
                f = tf[w]
                denom = f + self.k1 * (1 - self.b + self.b * self.dl[i] / self.avgdl)
                s += self.idf.get(w, 0.0) * f * (self.k1 + 1) / denom
            scores.append(s)
        top = max(scores) if scores else 0.0
        if top <= 0:
            return []
        ranked = sorted(zip(self.ids, scores), key=lambda x: -x[1])
        # Relative cutoff: keep only results at or above min_score of the best match
        return [(doc_id, round(s / top, 3)) for doc_id, s in ranked[:k] if s / top >= min_score]


# Polarity cues for amount and threshold clauses. Lexical scoring cannot tell "triggers at three times" from
# "does not trigger below three times", because the two clauses share nearly every word. When a query carries a
# cue, clauses with the same polarity get a boost and clauses with the opposite polarity a penalty. Queries and
# clauses with no cue are unchanged. The cue lists are deliberately short and explicit.
POLARITY_NEG = {"below", "under", "less", "fewer", "only", "modest", "modestly", "slight", "slightly", "without"}
POLARITY_POS = {"above", "over", "more", "least", "reaches", "reach", "times", "triple", "far", "exceeds", "exceed"}
POLARITY_BOOST, POLARITY_PENALTY = 1.25, 0.8


def polarity_factor(query: str, clause_text: str) -> float:
    q = set(re.findall(r"[a-z0-9_]+", query.lower()))
    neg_q = bool(q & POLARITY_NEG)
    if not (neg_q or (q & POLARITY_POS)):
        return 1.0
    neg_c = bool(set(re.findall(r"[a-z0-9_]+", clause_text.lower())) & POLARITY_NEG)
    same = (neg_q == neg_c)
    return POLARITY_BOOST if same else POLARITY_PENALTY


class PolicyIndex:
    def __init__(self, clauses: list[tuple[str, str, str, str]]):
        self.clauses = {c[0]: {"clause_id": c[0], "section": c[1], "rule_text": c[2], "applies_to": c[3]}
                        for c in clauses}
        self._all = BM25Index([(c[0], f"{c[1]} {c[2]}") for c in clauses])

    def search(self, query: str, channel: str, k: int = 3, min_score: float = 0.5) -> list[dict]:
        hits = self._all.search(query, k=len(self.clauses), min_score=0.0)
        adjusted = []
        for cid, score in hits:
            c = self.clauses[cid]
            adjusted.append((cid, score * polarity_factor(query, c["section"] + " " + c["rule_text"])))
        if not adjusted:
            return []
        top = max(v for _, v in adjusted)
        out = []
        for cid, v in sorted(adjusted, key=lambda x: -x[1]):
            norm = round(v / top, 3)
            if norm < min_score:
                break   # ranked by score, so nothing below the cut-off can qualify
            c = self.clauses[cid]
            if c["applies_to"] not in ("all", channel):
                continue
            out.append({**c, "score": norm})
            if len(out) == k:
                break
        return out


class CaseIndex:
    def __init__(self, notes: list[tuple[str, str, str]]):
        """notes: (note_id, customer_id, note_text)"""
        self.meta = {n[0]: n[1] for n in notes}
        self._idx = BM25Index([(n[0], n[2]) for n in notes])
        self.text = {n[0]: n[2] for n in notes}

    def search(self, query: str, exclude_customer: str, k: int = 3, min_score: float = 0.5) -> tuple[list[dict], int]:
        hits = self._idx.search(query, k=k * 4, min_score=min_score)
        out, redactions = [], 0
        for nid, score in hits:
            if self.meta[nid] == exclude_customer:
                continue
            clean, n = redact(self.text[nid])
            redactions += n
            out.append({"precedent_id": nid, "score": score, "text": clean})
            if len(out) == k:
                break
        return out, redactions
