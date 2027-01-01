"""NutriStreak — Authoritative active-day engine, food-level colour assessment & artistic curve generator.

- Graph height, slope, and shape are an artistic nutrition signature (deterministic seeded Bézier curve),
  strictly decoupled from nutritional goal completion or healthiness.
- ONLY graph colours represent nutritional quality, evaluated per individual food item using actual
  logged nutritional composition and quantities (never hardcoded green, never name-only classification).
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

import meal_config as mc
import nutrition_data as nd

# Exclusive 5-colour NutriStreak palette (plus neutral for insufficient data)
COLOR_HEALTHY_CYAN = "#00D9EF"   # Healthy-food gradient cyan
COLOR_HEALTHY_GREEN = "#39DF78"  # Healthy-food gradient green
COLOR_HEALTHY_TEAL = COLOR_HEALTHY_GREEN  # Legacy alias (only 5 exclusive colours emitted)
COLOR_BRIGHT_GREEN = COLOR_HEALTHY_GREEN  # >= 76 : Nutritionally balanced (single healthy class)
COLOR_LIME = COLOR_HEALTHY_GREEN          # 62..75: Generally nutritious (single healthy class)
COLOR_YELLOW = "#F4CF45"         # 48..61: Moderate nutritional imbalance
COLOR_ORANGE = "#F49B38"         # 34..47: Greater nutritional imbalance
COLOR_RED = "#F34B50"            # < 34  : Substantial nutritional imbalance
COLOR_NEUTRAL = "#94A3B8"        # Insufficient nutritional data

_GRAMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:g|gm|gms|grams|ml)\b", re.I)


def is_healthy_score(score: float | None) -> bool:
    """True when a food item falls into the single healthy-food classification (>= 62)."""
    return score is not None and float(score) >= 62.0


def score_to_color(score: float | None) -> str:
    """Map a 0..100 food nutritional quality score to the NutriStreak palette."""
    if score is None:
        return COLOR_NEUTRAL
    if score >= 62.0:
        return COLOR_HEALTHY_GREEN
    if score >= 48.0:
        return COLOR_YELLOW
    if score >= 34.0:
        return COLOR_ORANGE
    return COLOR_RED


def _parse_unit_grams(unit_str: str | None) -> float | None:
    if not unit_str:
        return None
    m = _GRAMS_RE.search(str(unit_str))
    if not m:
        return None
    try:
        g = float(m.group(1))
        return g if 5.0 <= g <= 5000.0 else None
    except ValueError:
        return None


def assess_food_item(item: dict) -> dict:
    """Evaluate an individual logged food item's nutritional balance (0..100) from actual nutrient data.

    Uses quantitative composition ONLY (protein share, fibre density, fat share, confirmed added sugar,
    energy density when serving weight is known, and micronutrient density).
    Never classifies solely by dish name, total calories, or total carbs.
    Returns neutral colour (#94a3b8) when nutritional data is insufficient.
    """
    qty = max(0.25, float(item.get("qty") or 1.0))
    if item.get("source") == "ai":
        kcal_1 = item.get("kcal")
        pro_1 = item.get("protein")
        carb_1 = item.get("carbs")
        fat_1 = item.get("fats")
        fib_1 = item.get("fiber")
        asug_1 = item.get("added_sugar")
        vitc_1 = item.get("vitc")
        calc_1 = item.get("calcium")
        iron_1 = item.get("iron")
        grams_1 = item.get("grams") or _parse_unit_grams(item.get("unit"))
        name = str(item.get("name") or "Estimated dish").strip()
    else:
        f = nd.FOODS_BY_ID.get(item.get("id"))
        if not f:
            return {"name": str(item.get("custom_name") or ""), "weight": 20.0, "score": None, "color": COLOR_NEUTRAL}
        kcal_1 = f.get("kcal")
        pro_1 = f.get("protein")
        carb_1 = f.get("carbs")
        fat_1 = f.get("fats")
        fib_1 = f.get("fiber")
        asug_1 = f.get("added_sugar")
        vitc_1 = f.get("vitc")
        calc_1 = f.get("calcium")
        iron_1 = f.get("iron")
        grams_1 = _parse_unit_grams(f.get("unit"))
        name = str(item.get("custom_name") or f.get("name") or "").strip()

    if kcal_1 is None or float(kcal_1) <= 0.0:
        return {"name": name, "weight": 20.0 * qty, "score": None, "color": COLOR_NEUTRAL}

    kcal = float(kcal_1) * qty
    pro = float(pro_1) * qty if pro_1 is not None else None
    carb = float(carb_1) * qty if carb_1 is not None else None
    fat = float(fat_1) * qty if fat_1 is not None else None
    fib = float(fib_1) * qty if fib_1 is not None else None
    asug = float(asug_1) * qty if asug_1 is not None else None

    if pro is None and carb is None and fat is None:
        return {"name": name, "weight": max(20.0, kcal), "score": None, "color": COLOR_NEUTRAL}

    pro_v = max(0.0, pro or 0.0)
    fat_v = max(0.0, fat or 0.0)
    fib_v = max(0.0, fib or 0.0)

    pro_share = (pro_v * 4.0) / max(kcal, 1.0)
    fat_share = (fat_v * 9.0) / max(kcal, 1.0)
    fib_per_100kcal = (fib_v / max(kcal, 1.0)) * 100.0

    # Transparent, evidence-aligned 0..100 nutritional balance rubric
    score = 62.0

    # 1. Protein adequacy relative to energy
    if pro_share >= 0.20:
        score += 18.0
    elif pro_share >= 0.14:
        score += 12.0
    elif pro_share >= 0.10:
        score += 6.0
    elif pro_share < 0.06:
        score -= 10.0

    # 2. Dietary fibre density (g per 100 kcal)
    if fib is not None:
        if fib_per_100kcal >= 2.0:
            score += 14.0
        elif fib_per_100kcal >= 1.2:
            score += 9.0
        elif fib_per_100kcal >= 0.6:
            score += 4.0
        elif fib_per_100kcal < 0.3:
            score -= 8.0

    # 3. Micronutrient density bonus (when verified values exist)
    micro_bonus = 0.0
    if vitc_1 is not None and float(vitc_1) >= 10.0:
        micro_bonus += 4.0
    if calc_1 is not None and float(calc_1) >= 80.0:
        micro_bonus += 4.0
    if iron_1 is not None and float(iron_1) >= 1.8:
        micro_bonus += 4.0
    score += min(12.0, micro_bonus)

    # 4. Excess fat energy ratio penalty
    if fat_share > 0.52:
        score -= 28.0
    elif fat_share > 0.44:
        score -= 18.0
    elif fat_share > 0.36:
        score -= 10.0

    # 5. Confirmed added sugar penalty (natural fruit sugar with added_sugar == 0 gets 0 penalty)
    if asug is not None and asug > 0.0:
        asug_share = (asug * 4.0) / max(kcal, 1.0)
        if asug >= 22.0 or asug_share >= 0.30:
            score -= 34.0
        elif asug >= 12.0 or asug_share >= 0.18:
            score -= 22.0
        elif asug >= 6.0 or asug_share >= 0.10:
            score -= 12.0

    # 6. High energy density with low fibre (when serving weight is known)
    if grams_1 is not None and float(grams_1) > 0.0:
        kcal_per_g = float(kcal_1) / float(grams_1)
        if kcal_per_g >= 3.6 and fib_per_100kcal < 1.0:
            score -= 18.0
        elif kcal_per_g >= 2.6 and fib_per_100kcal < 1.0:
            score -= 10.0

    # 7. Heavy fat load with low protein in logged portion
    if fat_v >= 18.0 and pro_share < 0.12:
        score -= 12.0
    if kcal >= 650.0 and fat_share >= 0.38 and fib_per_100kcal < 1.0:
        score -= 8.0

    final_score = round(max(0.0, min(100.0, score)), 1)
    return {
        "name": name,
        "weight": max(20.0, kcal),
        "score": final_score,
        "color": score_to_color(final_score),
    }


def _extract_meal_food_assessments(meal_rows: list[dict]) -> list[dict]:
    """Extract per-item nutritional assessments across all logged meals chronologically."""
    assessments = []
    for r in meal_rows:
        try:
            raw_items = json.loads(r.get("items") or "[]")
        except Exception:
            raw_items = []
        if isinstance(raw_items, list) and raw_items:
            for it in raw_items:
                if isinstance(it, dict):
                    assessments.append(assess_food_item(it))
        elif float(r.get("kcal") or 0.0) > 0.0:
            # Legacy meal row without item list: assess meal totals directly
            assessments.append(assess_food_item({
                "source": "ai",
                "name": r.get("name") or "Meal",
                "qty": 1,
                "kcal": r.get("kcal"),
                "protein": r.get("protein"),
                "carbs": r.get("carbs"),
                "fats": r.get("fats"),
                "fiber": r.get("fiber"),
                "added_sugar": r.get("added_sugar_g"),
            }))
    return assessments


def build_color_stops(assessments: list[dict]) -> list[dict]:
    """Convert individual food assessments into broad, smooth, proportional gradient stops (t in [0, 1]).

    - Uses exclusively the 5 approved NutriStreak colours (#00D9EF, #39DF78, #F4CF45, #F49B38, #F34B50)
      plus #94A3B8 for insufficient data.
    - Healthy-food contributions (score >= 62) render as a broad, continuous cyan-to-green gradient
      (#00D9EF <-> #39DF78), oriented so Green meets adjacent warm colours (yellow/orange/red)
      for seamless transitions without dark blue, purple, pink, or muddy shades.
    - Merges adjacent equivalent colour segments and avoids rapid fragmented micro-oscillations
      while preserving genuine nutritional classifications and exact proportions.
    """
    if not assessments:
        return [{"t": 0.0, "color": COLOR_NEUTRAL, "score": None}, {"t": 1.0, "color": COLOR_NEUTRAL, "score": None}]

    if all(is_healthy_score(a.get("score")) for a in assessments):
        avg_s = round(sum(float(a["score"]) for a in assessments) / len(assessments), 1)
        return [
            {"t": 0.0, "color": COLOR_HEALTHY_CYAN, "score": avg_s},
            {"t": 1.0, "color": COLOR_HEALTHY_GREEN, "score": avg_s},
        ]

    if len(assessments) == 1:
        c0 = assessments[0]["color"]
        s0 = assessments[0]["score"]
        return [{"t": 0.0, "color": c0, "score": s0}, {"t": 1.0, "color": c0, "score": s0}]

    # Step 1: Coalesce contiguous segments sharing the same classification
    segments: list[dict] = []
    for a in assessments:
        w = max(1.0, float(a.get("weight") or 20.0))
        is_h = is_healthy_score(a.get("score"))
        kind = "healthy" if is_h else a["color"]
        if segments and segments[-1]["kind"] == kind:
            segments[-1]["weight"] += w
            if a.get("score") is not None:
                segments[-1]["scores"].append(float(a["score"]))
        else:
            segments.append({
                "kind": kind,
                "color": COLOR_HEALTHY_GREEN if is_h else a["color"],
                "weight": w,
                "scores": [float(a["score"])] if a.get("score") is not None else [],
            })

    total_w = sum(seg["weight"] for seg in segments)

    # Step 2: Prevent fragmented rainbow clutter on long multi-meal/multi-day sequences (> 4 segments)
    # by absorbing only tiny (< 10% weight) sandwiched micro-fragments into their larger neighbor,
    # never erasing a classification if it is the only occurrence of that severity.
    while len(segments) > 4:
        kind_counts: dict[str, int] = {}
        for seg in segments:
            kind_counts[seg["kind"]] = kind_counts.get(seg["kind"], 0) + 1
        # Find smallest interior segment whose kind appears elsewhere (so no classification is lost)
        cand_idx = None
        cand_w = float("inf")
        for idx in range(1, len(segments) - 1):
            seg = segments[idx]
            if seg["weight"] / total_w < 0.14 and kind_counts.get(seg["kind"], 0) > 1 and seg["weight"] < cand_w:
                cand_w = seg["weight"]
                cand_idx = idx
        if cand_idx is None:
            break
        # Merge into the heavier adjacent neighbor
        left_w = segments[cand_idx - 1]["weight"]
        right_w = segments[cand_idx + 1]["weight"]
        target = cand_idx - 1 if left_w >= right_w else cand_idx + 1
        segments[target]["weight"] += segments[cand_idx]["weight"]
        segments.pop(cand_idx)
        # Re-coalesce if two identical neighbors now touch
        merged: list[dict] = []
        for seg in segments:
            if merged and merged[-1]["kind"] == seg["kind"]:
                merged[-1]["weight"] += seg["weight"]
                merged[-1]["scores"].extend(seg["scores"])
            else:
                merged.append(seg)
        segments = merged

    # Step 3: Emit clean, broad gradient stops with Green facing warm neighbours (smooth transitions)
    stops: list[dict] = []
    cum_w = 0.0
    m = len(segments)
    for idx, seg in enumerate(segments):
        start_w = cum_w
        cum_w += seg["weight"]
        end_w = cum_w
        t0 = 0.0 if idx == 0 else round(start_w / total_w, 4)
        t1 = 1.0 if idx == m - 1 else round(end_w / total_w, 4)
        t_mid = round((t0 + t1) * 0.5, 4)
        avg_s = round(sum(seg["scores"]) / len(seg["scores"]), 1) if seg["scores"] else None

        if seg["kind"] == "healthy":
            if m == 1:
                stops.append({"t": 0.0, "color": COLOR_HEALTHY_CYAN, "score": avg_s})
                stops.append({"t": 1.0, "color": COLOR_HEALTHY_GREEN, "score": avg_s})
            elif idx == 0:
                # Start healthy -> warm: Cyan at outer start, Green meeting warm section
                stops.append({"t": 0.0, "color": COLOR_HEALTHY_CYAN, "score": avg_s})
                stops.append({"t": round(t1 * 0.85, 4), "color": COLOR_HEALTHY_GREEN, "score": avg_s})
            elif idx == m - 1:
                # Warm -> end healthy: Green meeting warm section, transitioning cleanly to Green/Cyan
                if t1 - t0 >= 0.25:
                    stops.append({"t": round(t0 + (t1 - t0) * 0.20, 4), "color": COLOR_HEALTHY_GREEN, "score": avg_s})
                    stops.append({"t": 1.0, "color": COLOR_HEALTHY_CYAN, "score": avg_s})
                else:
                    stops.append({"t": 1.0, "color": COLOR_HEALTHY_GREEN, "score": avg_s})
            else:
                # Interior healthy span between two warm spans: keep Green so both boundaries blend smoothly
                stops.append({"t": t_mid, "color": COLOR_HEALTHY_GREEN, "score": avg_s})
        else:
            col = seg["color"]
            if m == 1:
                stops.append({"t": 0.0, "color": col, "score": avg_s})
                stops.append({"t": 1.0, "color": col, "score": avg_s})
            elif idx == 0:
                stops.append({"t": 0.0, "color": col, "score": avg_s})
                if t1 >= 0.22:
                    stops.append({"t": round(t1 * 0.72, 4), "color": col, "score": avg_s})
            elif idx == m - 1:
                if (t1 - t0) >= 0.22:
                    stops.append({"t": round(t0 + (t1 - t0) * 0.28, 4), "color": col, "score": avg_s})
                stops.append({"t": 1.0, "color": col, "score": avg_s})
            else:
                stops.append({"t": t_mid, "color": col, "score": avg_s})

    # Ensure endpoints span [0.0, 1.0] cleanly and strictly non-decreasing t
    if stops and stops[0]["t"] > 0.0:
        stops[0]["t"] = 0.0
    if stops and stops[-1]["t"] < 1.0:
        stops[-1]["t"] = 1.0
    return stops


def build_artistic_curve(seed_key: str, color_stops: list[dict]) -> list[dict]:
    """Generate a creative, unique, deterministic artistic signature curve.

    - Completely decoupled from goal completion or food healthiness.
    - Uses SHA-256 deterministic seeding so identical meal data always yields the exact same curve,
      while different users, dates, or meal changes generate distinct shapes (rising, falling,
      S-curves, crests, valleys, varied start/end heights).
    - Smooth 5-control-point silhouette (avoiding straight lines, sharp corners, or excessive waves).
    """
    digest = hashlib.sha256(seed_key.encode("utf-8")).digest()

    def _u(idx: int) -> float:
        return digest[idx % len(digest)] / 255.0

    # Choose among 6 distinct artistic silhouettes so curves vary naturally across dates & users
    archetype = digest[0] % 6
    j1 = (_u(1) - 0.5) * 0.22
    j2 = (_u(2) - 0.5) * 0.24
    j3 = (_u(3) - 0.5) * 0.24
    j4 = (_u(4) - 0.5) * 0.24
    j5 = (_u(5) - 0.5) * 0.22

    if archetype == 0:
        # Classic wave rising to finish (crest -> dip -> lift)
        ys = [0.22 + j1, 0.72 + j2, 0.42 + j3, 0.78 + j4, 0.84 + j5]
    elif archetype == 1:
        # High start -> gentle valley -> mid finish (falling overall)
        ys = [0.80 + j1, 0.58 + j2, 0.24 + j3, 0.48 + j4, 0.34 + j5]
    elif archetype == 2:
        # Sweeping arch crest (low -> peak -> graceful descent)
        ys = [0.30 + j1, 0.76 + j2, 0.86 + j3, 0.50 + j4, 0.28 + j5]
    elif archetype == 3:
        # Deep valley scoop (high -> low dip -> strong rise)
        ys = [0.74 + j1, 0.32 + j2, 0.20 + j3, 0.56 + j4, 0.82 + j5]
    elif archetype == 4:
        # Double undulation (mid -> low -> high -> mid-low)
        ys = [0.48 + j1, 0.22 + j2, 0.78 + j3, 0.62 + j4, 0.36 + j5]
    else:
        # Elevated plateau crest -> dip -> elevated finish
        ys = [0.62 + j1, 0.84 + j2, 0.46 + j3, 0.26 + j4, 0.68 + j5]

    xs = [
        0.0,
        round(0.22 + _u(6) * 0.08, 4),
        round(0.46 + _u(7) * 0.08, 4),
        round(0.71 + _u(8) * 0.08, 4),
        1.0,
    ]
    ys = [round(max(0.10, min(0.90, y)), 4) for y in ys]

    def _color_at(t: float) -> str:
        if not color_stops:
            return COLOR_NEUTRAL
        if t <= color_stops[0]["t"]:
            return color_stops[0]["color"]
        if t >= color_stops[-1]["t"]:
            return color_stops[-1]["color"]
        for i in range(len(color_stops) - 1):
            a, b = color_stops[i], color_stops[i + 1]
            if a["t"] <= t <= b["t"]:
                return a["color"] if (t - a["t"]) <= (b["t"] - t) else b["color"]
        return color_stops[-1]["color"]

    return [{"x": x, "y": y, "color": _color_at(x)} for x, y in zip(xs, ys)]


def _is_valid_meal_row(r: dict) -> bool:
    if float(r.get("kcal") or 0.0) > 0.0:
        return True
    try:
        its = json.loads(r.get("items") or "[]")
        return isinstance(its, list) and len(its) > 0
    except Exception:
        return False


def build_nutristreak_payload(
    u: dict,
    all_meal_rows: list[dict],
    day_plans_map: dict[str, dict],
    tz_name: str,
    selected_day: str | None = None,
) -> dict:
    """Build complete NutriStreak payload (Overall Nutrition Journey template + Daily NutriStreak cards)."""
    by_day: dict[str, list[dict]] = {}
    for r in (all_meal_rows or []):
        d_row = dict(r) if not isinstance(r, dict) else r
        day_str = str(d_row.get("day") or "").strip()[:10]
        if not day_str or not _is_valid_meal_row(d_row):
            continue
        by_day.setdefault(day_str, []).append(d_row)

    active_dates_asc = sorted(by_day.keys())
    user_seed_id = str(u.get("guest_sid") or u.get("id") or "u0")

    cards_asc = []
    overall_kcal = 0.0
    overall_assessments = []
    overall_sig_parts = []
    total_days = len(active_dates_asc)

    for idx, day_str in enumerate(active_dates_asc, start=1):
        rows = sorted(by_day[day_str], key=lambda x: int(x.get("id") or 0))
        tot = {"kcal": 0.0, "protein": 0.0, "carbs": 0.0, "fats": 0.0}
        sig_parts = []
        for r in rows:
            for k in tot:
                tot[k] += max(0.0, float(r.get(k) or 0.0))
            sig_parts.append(f"{r.get('meal_time')}:{r.get('items')}:{round(float(r.get('kcal') or 0), 1)}")

        overall_kcal += tot["kcal"]
        day_assessments = _extract_meal_food_assessments(rows)
        overall_assessments.extend(day_assessments)
        day_stops = build_color_stops(day_assessments)
        day_seed = f"ns_day|{user_seed_id}|{day_str}|{'|'.join(sig_parts)}"
        overall_sig_parts.append(f"{day_str}:{round(tot['kcal'], 1)}:{len(day_assessments)}")
        curve = build_artistic_curve(day_seed, day_stops)

        try:
            dt_obj = datetime.fromisoformat(day_str)
            disp_date = dt_obj.strftime("%d %B").lstrip("0")
            full_date = dt_obj.strftime("%d %b %Y")
        except Exception:
            disp_date = day_str
            full_date = day_str

        cards_asc.append({
            "day": day_str,
            "display_date": disp_date,
            "full_date": full_date,
            "day_number": idx,
            "meal_count": len(rows),
            "kcal": round(tot["kcal"]),
            "protein": round(tot["protein"], 1),
            "carbs": round(tot["carbs"], 1),
            "fats": round(tot["fats"], 1),
            "curve": curve,
            "color_stops": day_stops,
            "item_assessments": day_assessments,
        })

    # Complete Overall Nutrition Journey template payload (NO Protein, Carbs, or Fats!)
    overall_stops = build_color_stops(overall_assessments)
    overall_seed = f"ns_overall|{user_seed_id}|{'|'.join(overall_sig_parts)}"
    overall_curve = build_artistic_curve(overall_seed, overall_stops) if total_days > 0 else []
    badge_label = "1 Day Completed" if total_days == 1 else f"{total_days} Days Completed"

    overall_template = {
        "is_overall": True,
        "total_active_days": total_days,
        "badge_label": badge_label,
        "kcal": round(overall_kcal),
        "caption": "kcal fuelled overall",
        "curve": overall_curve,
        "color_stops": overall_stops,
    }

    cards_desc = list(reversed(cards_asc))
    if selected_day and selected_day in by_day:
        filtered_cards = [c for c in cards_desc if c["day"] == selected_day]
    else:
        filtered_cards = cards_desc

    return {
        "total_active_days": total_days,
        "active_dates": active_dates_asc,
        "latest_day": active_dates_asc[-1] if active_dates_asc else None,
        "first_day": active_dates_asc[0] if active_dates_asc else None,
        "selected_day": selected_day if (selected_day and selected_day in by_day) else None,
        "overall": overall_template,
        "journey": {
            "total_days": total_days,
            "curve": overall_curve,
            "color_stops": overall_stops,
        },
        "cards": filtered_cards,
    }
