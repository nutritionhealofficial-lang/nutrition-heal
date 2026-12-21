"""Strict, deterministic indexed food matcher for NutritionHeal hybrid food scan.

Rules:
  - Indexes canonical names, normalized names, validated aliases (aliases.json),
    and genuine parenthetical synonyms ONLY.
  - Preserves meaningful qualifiers (preparation, flavour, brand, variant,
    ingredients). Never strips e.g. "(With Ghee)", "(Fried)", "(Sweetened)",
    "(Roasted and Salted)", "(Grilled)".
  - NO automatic fuzzy, substring, prefix, edit-distance, semantic, or
    closest-dish matching.
  - Accepts ONLY a unique compatible database record. Ambiguous matches
    (>= 2 distinct compatible records) return match_type="ambiguous" with
    food=None and up to 3 suggestions.
  - Packaged/branded foods require compatible brand/product/variant; never
    substitute a generic record.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from difflib import SequenceMatcher

_ALIASES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "aliases.json")
_ALIAS_CACHE: dict = {"mtime": -1.0, "to_group": {}, "groups": []}

# Qualifiers that change the food identity/preparation and MUST NEVER be stripped.
_MEANINGFUL_QUALIFIER_WORDS = {
    "with", "without", "no", "in", "on", "of", "and", "or",
    "fried", "deep", "shallow", "stir", "pan", "roasted", "roast", "salted", "unsalted",
    "sweet", "sweetened", "unsweetened", "sugar", "sugared", "jaggery", "honey", "syrup",
    "grilled", "baked", "boiled", "steamed", "raw", "uncooked", "cooked", "toasted",
    "spiced", "spicy", "masala", "tadka", "tempered", "seasoned", "flavored", "flavoured",
    "ghee", "butter", "oil", "oily", "cheese", "cheesy", "cream", "creamy", "malai",
    "garlic", "ginger", "onion", "tomato", "coconut", "peanut", "almond", "cashew",
    "egg", "chicken", "mutton", "fish", "prawn", "pork", "beef", "meat", "paneer",
    "stuffed", "filled", "dry", "wet", "gravy", "curry", "soup", "chutney", "pickle",
    "chivda", "halwa", "katli", "chikki", "barfi", "ladoo", "laddu", "kheer", "payasam",
    "raita", "bhurji", "usal", "rassa", "chaat", "fry",
    "style", "homestyle", "home", "restaurant", "street", "stall", "instant", "packed",
    "salted", "classic", "original", "zero", "diet", "light", "lite", "low", "high",
    "whole", "brown", "white", "black", "green", "red", "yellow", "cold", "hot", "iced",
}

# Nonsemantic serving metadata stripped only when appearing inside parentheses or suffix
_SERVING_META_RE = re.compile(
    r"\(\s*(?:\d+(?:\.\d+)?\s*(?:g|gm|gms|gram|grams|kg|ml|l|oz|pc|pcs|piece|pieces|katori|bowl|cup|glass|tbsp|tsp|serving|servings|slice|slices|medium|small|large))\s*\)",
    re.I,
)
_PAREN_RE = re.compile(r"\(([^()]+)\)")


def _load_aliases() -> tuple[dict[str, int], list[set[str]]]:
    try:
        mtime = os.path.getmtime(_ALIASES_PATH)
    except OSError:
        return {}, []
    if mtime == _ALIAS_CACHE["mtime"]:
        return _ALIAS_CACHE["to_group"], _ALIAS_CACHE["groups"]
    to_group: dict[str, int] = {}
    groups: list[set[str]] = []
    try:
        with open(_ALIASES_PATH, encoding="utf-8") as f:
            data = json.load(f)
        for raw_group in data.get("groups", []):
            if not isinstance(raw_group, list):
                continue
            gset: set[str] = set()
            gid = len(groups)
            for term in raw_group:
                nt = normalize_name(str(term))
                if nt:
                    gset.add(nt)
                    to_group[nt] = gid
            if gset:
                groups.append(gset)
    except Exception:
        return {}, []
    _ALIAS_CACHE["mtime"] = mtime
    _ALIAS_CACHE["to_group"] = to_group
    _ALIAS_CACHE["groups"] = groups
    return to_group, groups


def normalize_name(text: str) -> str:
    """Normalize Unicode, case, whitespace, safe punctuation, and nonsemantic serving metadata."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).strip().lower()
    s = _SERVING_META_RE.sub(" ", s)
    # Replace safe punctuation with spaces; keep Unicode letters/marks/digits
    out_chars = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M", "N"):
            out_chars.append(ch)
        elif ch in (" ", "\t", "\n", "-", "_", "/", "(", ")", ",", ".", "'", "\u2019", "&"):
            out_chars.append(" ")
        else:
            out_chars.append(" ")
    cleaned = re.sub(r"\s+", " ", "".join(out_chars)).strip()
    return cleaned


def _is_synonym_parenthetical(base_part: str, inside_part: str) -> bool:
    """Return True iff parenthetical text looks like a genuine synonym, NOT a qualifier."""
    inside_norm = normalize_name(inside_part)
    if not inside_norm:
        return False
    tokens = inside_norm.split()
    if len(tokens) > 3:
        return False
    # If any word is a meaningful preparation/flavour/ingredient qualifier, DO NOT strip
    for tok in tokens:
        if tok in _MEANINGFUL_QUALIFIER_WORDS:
            return False
    # Reject numeric-only or unit-only strings already handled by serving metadata
    if all(re.match(r"^\d+$", t) for t in tokens):
        return False
    # Must be a short synonym term (e.g., Roti, Dahi, Kaju, Kanda, Mungfali, Poli)
    return bool(normalize_name(base_part))


def index_keys_for_name(raw_name: str) -> list[str]:
    """Return strict lookup keys for a single food name.

    Example:
      - "Chapati (Roti)" -> ["chapati roti", "chapati", "roti"]
      - "Chapati (With Ghee)" -> ["chapati with ghee"]
      - "Cashew (Roasted and Salted)" -> ["cashew roasted and salted"]
      - "Curd (Dahi)" -> ["curd dahi", "curd", "dahi"]
    """
    if not raw_name:
        return []
    keys: list[str] = []
    full = normalize_name(raw_name)
    if full:
        keys.append(full)

    # Check parentheticals carefully
    no_meta = _SERVING_META_RE.sub(" ", str(raw_name))
    matches = list(_PAREN_RE.finditer(no_meta))
    if len(matches) == 1:
        m = matches[0]
        inside = m.group(1)
        outside = (no_meta[:m.start()] + " " + no_meta[m.end():]).strip()
        # Handle comma suffix like "Chapati (poli), plain" -> preserve trailing qualifier
        if _is_synonym_parenthetical(outside, inside):
            # If outside has a trailing comma qualifier like ", plain", keep it attached to synonym too
            base_norm = normalize_name(outside)
            syn_norm = normalize_name(inside)
            for k in (base_norm, syn_norm):
                if k and k not in keys:
                    keys.append(k)
            # If outside contains comma qualifier (e.g. "plain"), also index "syn, qualifier"
            if "," in outside:
                parts = [normalize_name(p) for p in outside.split(",") if normalize_name(p)]
                if len(parts) == 2:
                    alt_k = normalize_name(f"{syn_norm} {parts[1]}")
                    if alt_k and alt_k not in keys:
                        keys.append(alt_k)
    return keys


class StrictFoodIndex:
    """Reusable inverted index over nd.FOODS for exact/alias/synonym-only lookup."""

    def __init__(self, foods: list[dict]):
        self._foods_count = len(foods)
        self._by_key: dict[str, list[dict]] = {}
        self._by_id: dict[str, dict] = {}
        self._foods = foods
        for f in foods:
            fid = f.get("id")
            if not fid:
                continue
            self._by_id[fid] = f
            names = [f.get("name", "")]
            for lk in ("name_hi", "name_mr", "name_gu"):
                if f.get(lk):
                    names.append(f[lk])
            seen_keys: set[str] = set()
            for nm in names:
                for k in index_keys_for_name(nm):
                    if k and k not in seen_keys:
                        seen_keys.add(k)
                        self._by_key.setdefault(k, []).append(f)

    def _expand_keys(self, term: str) -> list[str]:
        """Return normalized lookup keys + validated alias group equivalents."""
        to_group, groups = _load_aliases()
        base_keys = index_keys_for_name(term)
        expanded: list[str] = []
        seen: set[str] = set()
        for k in base_keys:
            if k not in seen:
                seen.add(k)
                expanded.append(k)
            gid = to_group.get(k)
            if gid is not None:
                for syn in groups[gid]:
                    if syn not in seen:
                        seen.add(syn)
                        expanded.append(syn)
        return expanded

    def _brand_compatible(self, food: dict, brand: str | None, variant: str | None) -> bool:
        """If the detected item is branded/packaged, require brand (and variant if given) in DB name."""
        if not brand and not variant:
            return True
        fname = normalize_name(food.get("name", ""))
        if brand:
            b_norm = normalize_name(brand)
            if b_norm and b_norm not in fname:
                return False
        if variant:
            v_norm = normalize_name(variant)
            if v_norm and v_norm not in fname:
                return False
        return True

    def _dedupe_foods(self, foods: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for f in foods:
            fid = f.get("id")
            if fid and fid not in seen:
                seen.add(fid)
                out.append(f)
        return out

    def match(
        self,
        name: str,
        alternatives: list[str] | None = None,
        brand: str | None = None,
        variant: str | None = None,
        preparation: str | None = None,
    ) -> dict:
        """Strictly match a detected food item against the index.

        Returns:
          {
            "match_type": "exact" | "alias" | "ambiguous" | "none",
            "food": dict | None,
            "candidates": list[dict] (<= 3),
          }
        """
        clean_name = (name or "").strip()
        if not clean_name:
            return {"match_type": "none", "food": None, "candidates": []}

        # When preparation is explicitly given (e.g. "fried", "with ghee", "spiced"),
        # build the qualified query FIRST so plain records cannot shadow it.
        prep_norm = normalize_name(preparation or "")
        primary_terms = [clean_name]
        if prep_norm and prep_norm not in normalize_name(clean_name):
            primary_terms.insert(0, f"{clean_name} {prep_norm}")

        # Helper to check a single term strictly
        def _lookup_term(term: str, is_primary: bool) -> list[tuple[str, dict]]:
            hits: list[tuple[str, dict]] = []
            exact_key = normalize_name(term)
            # 1. Exact canonical match first
            for f in self._by_key.get(exact_key, []):
                if self._brand_compatible(f, brand, variant):
                    hits.append(("exact" if is_primary else "alias", f))
            if hits:
                return hits
            # 2. Strict parenthetical synonym / validated alias group match
            for k in self._expand_keys(term):
                if k == exact_key:
                    continue
                for f in self._by_key.get(k, []):
                    if self._brand_compatible(f, brand, variant):
                        hits.append(("alias", f))
            return hits

        # Try exact primary qualified term first
        # If an explicit preparation was supplied and isn't already in name,
        # do NOT fall back to the unqualified name if the qualified term fails.
        if prep_norm and prep_norm not in normalize_name(clean_name):
            prep_hits = _lookup_term(f"{clean_name} {prep_norm}", is_primary=True)
            deduped = self._dedupe_foods([f for _, f in prep_hits])
            if len(deduped) == 1:
                return {"match_type": prep_hits[0][0], "food": deduped[0], "candidates": deduped}
            if len(deduped) > 1:
                return {"match_type": "ambiguous", "food": None, "candidates": deduped[:3]}
            return {"match_type": "none", "food": None, "candidates": self.suggestions(f"{clean_name} {prep_norm}", limit=3)}

        # Check primary name
        hits = _lookup_term(clean_name, is_primary=True)
        if not hits and alternatives:
            for alt in alternatives:
                alt_s = str(alt or "").strip()
                if not alt_s:
                    continue
                alt_hits = _lookup_term(alt_s, is_primary=False)
                if alt_hits:
                    hits.extend(alt_hits)
                    break

        deduped = self._dedupe_foods([f for _, f in hits])
        if len(deduped) == 1:
            return {"match_type": hits[0][0], "food": deduped[0], "candidates": deduped}
        if len(deduped) > 1:
            return {"match_type": "ambiguous", "food": None, "candidates": deduped[:3]}

        return {"match_type": "none", "food": None, "candidates": self.suggestions(clean_name, limit=3)}

    def suggestions(self, query: str, limit: int = 3) -> list[dict]:
        """Optional 'Did you mean?' suggestions ONLY. Never used for auto-matching."""
        q = normalize_name(query)
        if not q or len(q) < 2:
            return []
        q_tokens = set(q.split())
        scored: list[tuple[float, dict]] = []
        for f in self._foods:
            fn = normalize_name(f.get("name", ""))
            if not fn:
                continue
            f_tokens = set(fn.split())
            overlap = len(q_tokens & f_tokens)
            if overlap == 0 and abs(len(fn) - len(q)) > 12:
                continue
            sim = SequenceMatcher(None, q, fn).ratio()
            score = overlap * 0.45 + sim
            if score >= 0.45:
                scored.append((score, f))
        scored.sort(key=lambda x: (-x[0], len(x[1].get("name", ""))))
        return [f for _, f in scored[:limit]]


_INDEX_CACHE: dict = {"id": None, "count": -1, "index": None}


def get_index(foods: list[dict]) -> StrictFoodIndex:
    """Return a cached StrictFoodIndex keyed by list identity & length."""
    if _INDEX_CACHE["id"] == id(foods) and _INDEX_CACHE["count"] == len(foods) and _INDEX_CACHE["index"] is not None:
        return _INDEX_CACHE["index"]
    idx = StrictFoodIndex(foods)
    _INDEX_CACHE["id"] = id(foods)
    _INDEX_CACHE["count"] = len(foods)
    _INDEX_CACHE["index"] = idx
    return idx


def clear_index_cache() -> None:
    _INDEX_CACHE["id"] = None
    _INDEX_CACHE["count"] = -1
    _INDEX_CACHE["index"] = None
    _ALIAS_CACHE["mtime"] = -1.0
