"""End-to-end smoke test: python smoke_test.py"""
import base64
import json
import os
import tempfile
from unittest import mock

os.environ["DATABASE_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["DEV_SHOW_OTP"] = "1"
os.environ["GROQ_API_KEY"] = "gsk_test_smoke_key_123456"

import app as A
import vision

c = A.app.test_client()
H = lambda: {"X-CSRF-Token": s()}


def s():
    with c.session_transaction() as ss:
        ss.setdefault("csrf", "tok")
        return ss["csrf"]


def post(u, j=None, **kw):
    return c.post(u, json=j, headers=H(), **kw)


def get(u):
    r = c.get(u)
    assert r.status_code in (200, 302), (u, r.status_code)
    return r


for u in ("/", "/auth", "/auth?mode=signup", "/healthz"):
    get(u)
assert post("/api/auth/send-otp", {"email": "a@b.co"}).status_code == 200
otp = post("/api/auth/send-otp", {"email": "x@b.co"}).get_json()["dev_otp"]
r = post("/api/auth/signup", {"email": "x@b.co", "otp": otp, "password": "secret123", "confirm": "secret123"})
assert r.status_code == 200, r.get_json()
assert get("/dashboard").status_code == 302  # needs onboarding
get("/onboarding")
r = post("/api/profile", {"name": "Aryan", "age": 26, "gender": "Male", "height": 175, "weight": 72,
                          "goal": "Weight Loss", "target_weight": 66, "diet": "Vegetarian",
                          "activity": "Moderately Active", "water": "2 - 3 L", "allergies": "None", "notes": ""})
assert r.status_code == 200, r.get_json()
assert r.get_json()["summary"]["targets"]["kcal"] > 1200
r_bad = post("/api/profile", {"name": "Aryan", "age": 26, "gender": "Male", "height": 175, "weight": 72,
                              "goal": "Weight Loss", "target_weight": 80, "diet": "Vegetarian",
                              "activity": "Moderately Active", "water": "2 - 3 L"})
assert r_bad.status_code == 400
r_upd = c.put("/api/profile", json={"name": "Aryan", "age": 26, "gender": "Male", "height": 175, "weight": 70,
                                    "goal": "Maintain Health", "diet": "Vegetarian",
                                    "activity": "Moderately Active", "water": "2 - 3 L", "allergies": "None", "notes": ""}, headers=H())
assert r_upd.status_code == 200 and r_upd.get_json()["profile"]["target_weight"] is None, r_upd.get_json()
for u in ("/dashboard", "/dashboard?open=analysis", "/my-dashboard", "/settings", "/fasting", "/recipes", "/remedy",
          "/analysis/start", "/analysis/cuisine", "/analysis/meal-time", "/analysis/preferences", "/analysis/log",
          "/analysis/camera"):
    get(u)
assert post("/api/flow", {"cuisine": "Maharashtrian", "meal_time": "l",
                          "prefs": {"meal_type": "Vegetarian", "food_pref": "Homemade Food",
                                    "cooking_time": "Under 15 Minutes"}}).status_code == 200
assert len(c.get("/api/foods?q=dal").get_json()) >= 2
secs = c.get("/api/foods/sections").get_json()
assert len(secs) >= 15 and any(s["name"] == "Maharashtra" for s in secs), secs
mh_res = c.get("/api/foods?q=bhakri&section=Maharashtra").get_json()
assert mh_res and mh_res[0]["state_section"] == "Maharashtra", mh_res
assert c.get(mh_res[0]["img"]).status_code == 200, mh_res[0]["img"]
si_res = c.get("/api/foods?cuisine=South+Indian&q=idli").get_json()
assert si_res and c.get(si_res[0]["img"]).status_code == 200, si_res
pb_res = c.get("/api/foods?section=Punjab&q=kheer").get_json()
assert pb_res and pb_res[0]["state_section"] == "Punjab", pb_res
# Multi-dish selection without uploading photo
multi_items = [{"id": mh_res[0]["id"], "qty": 2}, {"id": pb_res[0]["id"], "qty": 1}, {"id": "roti", "qty": 2}]
assert post("/api/flow/items", {"items": multi_items}).status_code == 200
assert c.get("/analysis/detected").status_code == 200
assert post("/api/meals", {"meal_time": "l", "items": multi_items}).status_code == 200
sm_multi = c.get("/api/summary").get_json()
assert sm_multi["consumed"]["kcal"] > 300 and sm_multi["left"]["kcal"] < sm_multi["targets"]["kcal"], sm_multi
assert post(f"/api/meals/{sm_multi['today_meals'][0]['id']}/delete", {}).status_code == 200
assert post("/api/flow/items", {"items": [{"id": "roti", "qty": 2}, {"id": "sabji", "qty": 1}]}).status_code == 200
get("/analysis/detected")
# scan: valid data:image URL -> multi-provider detection + DB match (mocked offline)
png = b"\x89PNG\r\n\x1a\n" + b"0" * 50
data_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
vision.reset_scan_caches()
fake_resp = mock.MagicMock()
fake_resp.status_code = 200
fake_resp.json.return_value = {
    "choices": [{"message": {"content": json.dumps({
        "food_name": "Veg Pulao", "confidence": 0.92, "is_food": True, "alternatives": ["Vegetable Pulao"],
    })}}]
}
with mock.patch("ai_providers.requests.post", return_value=fake_resp):
    r = post("/api/scan", {"image": data_url})
assert r.status_code == 200 and r.get_json()["status"] == "ok" and r.get_json()["source"] == "database", r.get_json()
assert post("/api/scan", {"image": "not-a-data-url"}).status_code == 400
r = post("/api/meals", {"meal_time": "l", "items": [{"id": "veg_pulao", "qty": 1}]})
assert r.status_code == 200
for u in ("/analysis/overview", "/analysis/gap", "/analysis/recommendations?cuisine=North+Indian&budget=medium"):
    get(u)
r = c.get("/api/recommendations?cuisine=Indian+Street+Food&budget=budget").get_json()
assert r["foods"], r
assert post("/api/favorites", {"food_id": r["foods"][0]["id"]}).get_json()["fav"] is True
no_food_data_url = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"9" * 50).decode("ascii")
no_food_resp = mock.MagicMock()
no_food_resp.status_code = 200
no_food_resp.json.return_value = {
    "choices": [{"message": {"content": json.dumps({"food_name": "", "confidence": 0.0, "is_food": False, "alternatives": []})}}]
}
with mock.patch("ai_providers.requests.post", return_value=no_food_resp):
    nf = post("/api/scan", {"image": no_food_data_url}).get_json()
    assert nf["status"] == "no_food" and nf["is_food"] is False, nf
    print("scan results ->", nf["status"])
sm = c.get("/api/summary").get_json()
assert sm["consumed"]["kcal"] > 0 and sm["left"]["kcal"] >= 0 and sm["today_meals"], sm
assert post(f"/api/meals/{sm['today_meals'][0]['id']}/delete", {}).status_code == 200
assert post("/api/fast/start", {"plan": "16:8"}).get_json()["fast"]
assert post("/api/fast/stop", {}).get_json()["fast"] is None
assert post("/api/lang", {"lang": "hi"}).status_code == 200
assert "\u0939\u094b\u092e" in get("/").get_data(as_text=True)
assert c.post("/api/profile", json={}).status_code == 400  # CSRF enforced
get("/demo")
get("/dashboard")
assert post("/api/account/delete", {}).get_json()["ok"]
print("ALL OK")
