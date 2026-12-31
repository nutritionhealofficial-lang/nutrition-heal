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

STATE_ALIASES = {
    "maharashtra": "maharashtra",
    "maharashtrian": "maharashtra",
    "gujarat": "gujarat",
    "gujarati": "gujarat",
    "rajasthan": "rajasthan",
    "rajasthani": "rajasthan",
    "goa": "goa",
    "goan": "goa",
    "punjab": "punjab",
    "punjabi": "punjab",
    "west bengal": "west bengal",
    "bengali": "west bengal",
    "telangana": "telangana",
    "hyderabad": "telangana",
    "hyderabadi": "telangana",
    "telangana hyderabad": "telangana",
    "hyderabad telangana": "telangana",
    "indian street food": "pan india street food",
    "street food": "pan india street food",
    "pan india street food": "pan india street food",
    "chinese indo chinese": "pan india indian chinese",
    "pan india indian chinese": "pan india indian chinese",
    "chinese": "pan india indian chinese",
    "kashmir": "jammu kashmir",
    "kashmiri": "jammu kashmir",
    "jammu kashmir": "jammu kashmir",
    "south india": "south india",
    "south indian": "south india",
    "north india": "north india",
    "north indian": "north india",
}

CUISINE_PRICE_COL = {
    "Maharashtrian": "price_maharashtra",
    "Maharashtra": "price_maharashtra",
    "Gujarati": "price_gujarat",
    "Gujarat": "price_gujarat",
    "Rajasthani": "price_rajasthan",
    "Rajasthan": "price_rajasthan",
    "Goan": "price_goa",
    "Goa": "price_goa",
    "Hyderabadi": "price_telangana",
    "Hyderabad": "price_telangana",
    "Telangana": "price_telangana",
    "Punjabi": "price_punjab_north",
    "Punjab": "price_punjab_north",
    "North Indian": "price_punjab_north",
    "Kashmiri": "price_punjab_north",
    "Jammu & Kashmir": "price_punjab_north",
    "South Indian": "price_south_india",
    "South India": "price_south_india",
    "Tamil": "price_south_india",
    "Kerala": "price_south_india",
    "Karnataka": "price_south_india",
    "Andhra": "price_south_india",
    "Bengali": "price_westbengal_east",
    "West Bengal": "price_westbengal_east",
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
    "total_rows": 0,
    "unique_rows": 0,
    "duplicates_dropped": 0,
    "duplicate_keys": [],
    "by_key": {},
    "by_key_all": {},
    "by_row_number": {},
    "by_nss": {},
    "by_ngs": {},
    "by_ns": {},
    "rows": [],
    "all_rows": [],
    "join_stats": {"matched": 0, "unmatched": 0, "unmatched_examples": []},
}


def invalidate_cache():
    """Force hot-reload of dish_prices.csv on next lookup."""
    _CACHE["mtime"] = None


def _norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def norm_state(s):
    n = _norm(s)
    return STATE_ALIASES.get(n, n)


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
    """Load or hot-reload dish_prices.csv when file mtime changes.

    Retains ALL rows in `all_rows` / `by_row_number` / `by_key_all` (zero records lost)
    while keeping `by_key` / `rows` deterministically deduplicated on first occurrence.
    """
    csv_path = path or PRICES_CSV_PATH
    try:
        mtime = os.path.getmtime(csv_path)
    except OSError:
        _CACHE.update(mtime=None, path=csv_path, available=False, rows=[], all_rows=[],
                      total_rows=0, unique_rows=0, duplicates_dropped=0, duplicate_keys=[],
                      by_key={}, by_key_all={}, by_row_number={}, by_nss={}, by_ngs={}, by_ns={})
        return _CACHE

    if _CACHE["mtime"] == mtime and _CACHE["path"] == csv_path:
        return _CACHE

    by_key, by_key_all, by_row_number, by_nss, by_ngs, by_ns = {}, {}, {}, {}, {}, {}
    rows = []
    all_rows = []
    total_rows = 0
    dup_keys = []
    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            for raw in csv.DictReader(f):
                total_rows += 1
                dk = (raw.get("dish_key") or "").strip()
                nr = (raw.get("needs_review") or "0").strip()
                row = {
                    "pricing_row_number": total_rows,
                    "dish_key": dk,
                    "group_id": (raw.get("group_id") or "").strip(),
                    "dish_name": (raw.get("dish_name") or "").strip(),
                    "home_state": (raw.get("home_state") or "").strip(),
                    "serving": (raw.get("serving") or "").strip(),
                    "serving_grams": _to_float(raw.get("serving_grams")),
                    "price_low": _to_float(raw.get("price_low")),
                    "price_median": _to_float(raw.get("price_median")),
                    "price_high": _to_float(raw.get("price_high")),
                    "price_basis": (raw.get("price_basis") or "").strip(),
                    "confidence": (raw.get("confidence") or "").strip(),
                    "price_date": (raw.get("price_date") or "").strip(),
                    "needs_review": 1 if nr in ("1", "true", "True", "yes") else 0,
                }
                for col in STATE_PRICE_COLS:
                    row[col] = _to_float(raw.get(col))
                all_rows.append(row)
                by_row_number[total_rows] = row
                if dk:
                    by_key_all.setdefault(dk, []).append(row)
                if dk and dk in by_key:
                    dup_keys.append(dk)
                    continue
                rows.append(row)
                if dk:
                    by_key[dk] = row
                dn = _norm(row["dish_name"])
                sv = _norm(row["serving"])
                st = norm_state(row["home_state"])
                g = str(int(round(row["serving_grams"]))) if row["serving_grams"] is not None else _extract_grams(row["serving"])
                by_nss.setdefault((dn, sv, st), row)
                if g:
                    by_ngs.setdefault((dn, g, st), row)
                by_ns.setdefault((dn, st), row)
    except Exception:
        _CACHE.update(mtime=None, path=csv_path, available=False, rows=[], all_rows=[],
                      total_rows=0, unique_rows=0, duplicates_dropped=0, duplicate_keys=[],
                      by_key={}, by_key_all={}, by_row_number={}, by_nss={}, by_ngs={}, by_ns={})
        return _CACHE

    _CACHE.update(
        mtime=mtime,
        path=csv_path,
        available=True,
        total_rows=total_rows,
        unique_rows=len(rows),
        duplicates_dropped=len(dup_keys),
        duplicate_keys=dup_keys,
        rows=rows,
        all_rows=all_rows,
        by_key=by_key,
        by_key_all=by_key_all,
        by_row_number=by_row_number,
        by_nss=by_nss,
        by_ngs=by_ngs,
        by_ns=by_ns,
    )
    return _CACHE


def is_available():
    return bool(ensure_loaded()["available"])


def schema_stats():
    c = ensure_loaded()
    return {
        "available": c["available"],
        "total_rows": c["total_rows"],
        "unique_rows": c["unique_rows"],
        "duplicates_dropped": c["duplicates_dropped"],
        "duplicate_keys": list(c["duplicate_keys"]),
    }


def lookup_price_row(food):
    """Exact dish_key first; fallback to normalized (dish_name, serving/grams, state). No loose name-only join."""
    c = ensure_loaded()
    if not c["available"]:
        return None
    dk = food.get("dish_key") or food.get("id")
    if dk and dk in c["by_key"]:
        return c["by_key"][dk]
    dn = _norm(food.get("name"))
    sv = _norm(food.get("unit"))
    st = norm_state(food.get("state_section"))
    if (dn, sv, st) in c["by_nss"]:
        return c["by_nss"][(dn, sv, st)]
    g = _extract_grams(food.get("unit"))
    if g and (dn, g, st) in c["by_ngs"]:
        return c["by_ngs"][(dn, g, st)]
    if st and (dn, st) in c["by_ns"]:
        return c["by_ns"][(dn, st)]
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
    stats = {
        "matched": matched,
        "unmatched": unmatched,
        "unmatched_examples": examples,
        "total_price_rows": c["total_rows"],
        "unique_price_rows": c["unique_rows"],
        "duplicates_dropped": c["duplicates_dropped"],
        "duplicate_keys": list(c["duplicate_keys"]),
    }
    c["join_stats"] = stats
    return stats


def get_food_price(food, cuisine_group=None, price_region=None, qty=1.0):
    """Return pricing dict for a food item scaled by qty, or None if unavailable/unpriced/needs_review.
    Separates cuisine_group from user's pricing region; falls back to price_median.
    """
    row = lookup_price_row(food)
    if row is None or row.get("needs_review") == 1:
        return None
    region_key = (price_region or cuisine_group or "").strip()
    target_col = CUISINE_PRICE_COL.get(region_key, "price_median")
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
        "region_col": target_col,
    }
