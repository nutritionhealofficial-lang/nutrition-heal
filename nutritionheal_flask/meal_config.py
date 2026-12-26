"""Central meal-type configuration (single source of truth).

Used by the profile questionnaire, meal logging, photo scanning, manual logging, meal nutrition
analysis, gap filling, My Goals & Plans and Nutrition History.

Stable internal IDs never change. Display labels are translated through i18n keys ``meal_<id>``.
Weights are illustrative planning defaults (not medical requirements): main meals carry more of
the day than snacks, and weights are always re-normalised across the meals a user selected.
"""
from decimal import ROUND_HALF_UP, Decimal

# (id, english label, weight, kind, suggested time range, icon)
MEAL_TYPES = [
    ("em", "Early Morning Meal", 0.08, "snack", "5:00 – 7:00 AM", "dawn"),
    ("b", "Breakfast", 0.30, "main", "7:00 – 10:00 AM", "sunrise"),
    ("ms", "Mid-Morning Snack", 0.08, "snack", "10:00 – 11:30 AM", "apple"),
    ("br", "Brunch", 0.32, "main", "10:30 AM – 12:30 PM", "plate"),
    ("l", "Lunch", 0.40, "main", "12:00 – 3:00 PM", "sun"),
    ("s", "Evening Snack (High Tea)", 0.10, "snack", "4:00 – 6:30 PM", "tea"),
    ("d", "Dinner", 0.30, "main", "7:00 – 10:00 PM", "moon"),
    ("bs", "Bedtime Snack", 0.06, "snack", "9:30 – 11:00 PM", "night"),
]

MEAL_IDS = [m[0] for m in MEAL_TYPES]
MEAL_ORDER = {m[0]: i for i, m in enumerate(MEAL_TYPES)}
MEAL_LABEL = {m[0]: m[1] for m in MEAL_TYPES}
MEAL_WEIGHT = {m[0]: m[2] for m in MEAL_TYPES}
MEAL_KIND = {m[0]: m[3] for m in MEAL_TYPES}
MEAL_TIME_RANGE = {m[0]: m[4] for m in MEAL_TYPES}
MEAL_ICON = {m[0]: m[5] for m in MEAL_TYPES}

# Legacy IDs that may exist on records created before this upgrade. They are displayed as-is but
# are never offered for new selections and are never silently re-mapped to another meal type.
LEGACY_LABEL = {"n": "Late Night Meal", "o": "Other Meal"}
LEGACY_ICON = {"n": "night", "o": "plate"}

DEFAULT_ROUTINE = ["b", "l", "d"]

# Rounding precision per nutrient (decimal places) used for daily and meal-wise targets.
PRECISION = {"kcal": 0, "protein": 1, "carbs": 1, "fats": 1, "fiber": 1, "vitc": 1, "calcium": 0, "iron": 1}


def label(mid):
    return MEAL_LABEL.get(mid) or LEGACY_LABEL.get(mid) or "Meal"


def icon(mid):
    return MEAL_ICON.get(mid) or LEGACY_ICON.get(mid) or "plate"


def is_valid(mid):
    return mid in MEAL_ORDER


def sort_meals(ids):
    """Chronological order using the central configuration; legacy ids go last."""
    return sorted(dict.fromkeys(ids), key=lambda m: MEAL_ORDER.get(m, 99))


def parse_routine(val):
    """Return a clean, ordered list of valid meal ids from JSON text / list / csv, or []."""
    import json

    if val is None:
        return []
    raw = val
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        try:
            raw = json.loads(s)
        except (TypeError, ValueError):
            raw = [x.strip() for x in s.split(",")]
    if not isinstance(raw, (list, tuple)):
        return []
    return sort_meals([str(x).strip() for x in raw if str(x).strip() in MEAL_ORDER])


def _q(value, places):
    exp = Decimal(1).scaleb(-places)
    return Decimal(str(value)).quantize(exp, rounding=ROUND_HALF_UP)


def round_targets(daily):
    """Round daily targets to their display precision (water kept separately at 2 dp)."""
    out = {}
    for k, v in daily.items():
        if k in PRECISION:
            out[k] = float(_q(v or 0.0, PRECISION[k]))
        else:
            out[k] = round(float(v or 0.0), 2)
    return out


def shares(routine):
    """Normalised weight per selected meal (sums to exactly 1.0 over the routine)."""
    ids = sort_meals([m for m in routine if m in MEAL_ORDER])
    total = sum(MEAL_WEIGHT[m] for m in ids)
    if not ids or total <= 0:
        return {}
    return {m: MEAL_WEIGHT[m] / total for m in ids}


def distribute(daily, routine):
    """Split rounded daily targets across the routine meals only.

    Uses the largest-remainder method on integer units of each nutrient's precision so the sum of
    the meal targets equals the (rounded) daily target exactly - nothing lost, nothing added.
    Water is intentionally excluded (hydration stays a daily target).
    """
    sh = shares(routine)
    if not sh:
        return {}
    ids = list(sh.keys())
    out = {m: {} for m in ids}
    for k, places in PRECISION.items():
        if k not in daily:
            continue
        unit = Decimal(1).scaleb(-places)
        total_units = int((_q(daily[k] or 0.0, places) / unit).to_integral_value())
        raw = {m: total_units * sh[m] for m in ids}
        base = {m: int(raw[m]) for m in ids}
        left = total_units - sum(base.values())
        # Largest fractional remainder first; ties broken by heavier (main) meal then chronology.
        order = sorted(ids, key=lambda m: (-(raw[m] - base[m]), -sh[m], MEAL_ORDER[m]))
        for m in order[:left]:
            base[m] += 1
        for m in ids:
            out[m][k] = float(Decimal(base[m]) * unit)
    return out


def options(routine=None, translate=None):
    """Options for UI pickers in chronological order, flagging routine membership."""
    routine = set(routine or [])
    tr = translate or (lambda key: None)
    res = []
    for mid, eng, w, kind, rng, ico in MEAL_TYPES:
        lbl = tr("meal_" + mid)
        if not lbl or lbl == "meal_" + mid:
            lbl = eng
        res.append({"id": mid, "label": lbl, "label_en": eng, "kind": kind, "time_range": rng,
                    "icon": ico, "in_routine": mid in routine, "weight": w})
    return res
