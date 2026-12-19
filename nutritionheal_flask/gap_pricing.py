"""Hot-reloadable dish pricing loader, joiner, and weighted-median calculator."""
import csv
import os
import re

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRICES_CSV_PATH = os.path.join(ROOT_DIR, "dish_prices.csv")

STATE_PRICE_COLS = [
    "price_maharashtra",
    "price_gujarat",
    "price_rajasthan",
    "price_goa",
    "price_telangana",
    "price_punjab_north",
    "price_south_india",
    "price_westbengal_east",
    "price_northeast",
]

CUISINE_PRICE_COL = {
    "Maharashtrian": "price_maharashtra",
    "Gujarati": "price_gujarat",
    "Rajasthani": "price_rajasthan",
    "Goan": "price_goa",
    "Hyderabadi": "price_telangana",
    "Telangana": "price_telangana",
    "Punjabi": "price_punjab_north",
    "North Indian": "price_punjab_north",
    "Kashmiri": "price_punjab_north",
    "South Indian": "price_south_india",
    "Bengali": "price_westbengal_east",
    "North-East": "price_northeast",
    "Indian Street Food": "price_median",
    "Street Food": "price_median",
    "Chinese": "price_median",
    "Others": "price_median",
    "Other": "price_median",
}

_CACHE = {
    "mtime": None,
    "path": None,
    "available": False,
    "by_key": {},
    "by_nss": {},
    "by_ngs": {},
    "by_ns": {},
    "by_n": {},
    "rows": [],
    "join_stats": {"matched": 0, "unmatched": 0, "unmatched_examples": []},
}


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _extract_grams(s):
    m = re.search(r"(\d+(?:\.\d+)?)\s*g\b", (s or "").lower())
    return str(int(round(float(m.group(1))))) if m else ""


def _to_float(val):
    if val is None or val == "":
        return None
    try:
        v = float(val)
        return v if v >= 0 else None
    except (ValueError, TypeError):
        return None


def _weighted_median(pairs):
    """pairs: list of (value, weight) with weight > 0."""
    valid = [(v, w) for v, w in pairs if v is not None and w > 0]
    if not valid:
        return None
    valid.sort(key=lambda x: x[0])
    total = sum(w for _, w in valid)
    half = total / 2.0
    cum = 0.0
    for v, w in valid:
        cum += w
        if cum >= half:
            return v
    return valid[-1][0]


def ensure_loaded(path=None):
    """Load or hot-reload dish_prices.csv when file mtime changes."""
    csv_path = path or PRICES_CSV_PATH
    try:
        mtime = os.path.getmtime(csv_path)
    except OSError:
        _CACHE.update(mtime=None, path=csv_path, available=False, rows=[],
                      by_key={}, by_nss={}, by_ngs={}, by_ns={}, by_n={})
        return _CACHE

    if _CACHE["mtime"] == mtime and _CACHE["path"] == csv_path:
        return _CACHE

    by_key, by_nss, by_ngs, by_ns, by_n = {}, {}, {}, {}, {}
    rows = []
    try:
        with open(csv_path, encoding="utf-8", newline="") as f:
            for raw in csv.DictReader(f):
                nr = (raw.get("needs_review") or "0").strip()
                row = {
                    "dish_key": (raw.get("dish_key") or "").strip(),
                    "dish_name": (raw.get("dish_name") or "").strip(),
                    "home_state": (raw.get("home_state") or "").strip(),
                    "serving": (raw.get("serving") or "").strip(),
                    "serving_grams": _to_float(raw.get("serving_grams")),
                    "price_low": _to_float(raw.get("price_low")),
                    "price_median": _to_float(raw.get("price_median")),
                    "price_high": _to_float(raw.get("price_high")),
                    "confidence": (raw.get("confidence") or "").strip(),
                    "needs_review": 1 if nr in ("1", "true", "True", "yes") else 0,
                }
                for col in STATE_PRICE_COLS:
                    row[col] = _to_float(raw.get(col))
                rows.append(row)
                if row["dish_key"]:
                    by_key[row["dish_key"]] = row
                dn = _norm(row["dish_name"])
                sv = _norm(row["serving"])
                st = _norm(row["home_state"])
                g = str(int(round(row["serving_grams"]))) if row["serving_grams"] is not None else _extract_grams(row["serving"])
                by_nss.setdefault((dn, sv, st), row)
                if g:
                    by_ngs.setdefault((dn, g, st), row)
                by_ns.setdefault((dn, st), row)
                by_n.setdefault(dn, row)
    except Exception:
        _CACHE.update(mtime=None, path=csv_path, available=False, rows=[],
                      by_key={}, by_nss={}, by_ngs={}, by_ns={}, by_n={})
        return _CACHE

    _CACHE.update(
        mtime=mtime,
        path=csv_path,
        available=True,
        rows=rows,
        by_key=by_key,
        by_nss=by_nss,
        by_ngs=by_ngs,
        by_ns=by_ns,
        by_n=by_n,
    )
    return _CACHE


def is_available():
    return bool(ensure_loaded()["available"])


def lookup_price_row(food):
    c = ensure_loaded()
    if not c["available"]:
        return None
    dk = food.get("dish_key") or food.get("id")
    if dk and dk in c["by_key"]:
        return c["by_key"][dk]
    dn = _norm(food.get("name"))
    sv = _norm(food.get("unit"))
    st = _norm(food.get("state_section"))
    if (dn, sv, st) in c["by_nss"]:
        return c["by_nss"][(dn, sv, st)]
    g = _extract_grams(food.get("unit"))
    if g and (dn, g, st) in c["by_ngs"]:
        return c["by_ngs"][(dn, g, st)]
    if (dn, st) in c["by_ns"]:
        return c["by_ns"][(dn, st)]
    if dn in c["by_n"]:
        return c["by_n"][dn]
    return None


def compute_join_stats(foods):
    c = ensure_loaded()
    matched = 0
    unmatched = 0
    examples = []
    for f in foods:
        row = lookup_price_row(f)
        if row is not None:
            matched += 1
        else:
            unmatched += 1
            if len(examples) < 20:
                examples.append({
                    "id": f.get("id"),
                    "name": f.get("name"),
                    "unit": f.get("unit"),
                    "state": f.get("state_section"),
                })
    stats = {"matched": matched, "unmatched": unmatched, "unmatched_examples": examples}
    c["join_stats"] = stats
    return stats


def get_food_price(food, cuisine_group=None, qty=1.0):
    """Return pricing dict for a food item scaled by qty, or None if unavailable/unpriced/needs_review."""
    row = lookup_price_row(food)
    if row is None or row.get("needs_review") == 1:
        return None
    target_col = CUISINE_PRICE_COL.get(cuisine_group or "", "price_median")
    if target_col == "price_median":
        base = row.get("price_median")
        if base is None:
            pairs = [(row.get(col), 1) for col in STATE_PRICE_COLS]
            base = _weighted_median(pairs)
    else:
        pairs = [(row.get(col), 3 if col == target_col else 1) for col in STATE_PRICE_COLS]
        base = _weighted_median(pairs)
        if base is None:
            base = row.get("price_median")
    if base is None:
        return None

    low = row.get("price_low") if row.get("price_low") is not None else base
    high = row.get("price_high") if row.get("price_high") is not None else base
    q = float(qty or 1.0)
    price = round(base * q)
    low_q = round(low * q)
    high_q = round(high * q)
    conf = row.get("confidence") or ""
    return {
        "price": price,
        "low": low_q,
        "high": high_q,
        "range": f"₹{low_q}–₹{high_q}",
        "confidence": conf,
        "is_estimated": conf.lower() == "low",
        "needs_review": 0,
    }
