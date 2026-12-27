import base64
import os
import sys
from unittest import mock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ai_providers as ap
import app as nh_app
import db as nh_db
import nutrition_data as nd
import vision

SAMPLE_PNG = (
    "data:image/png;base64,"
    + base64.b64encode(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
    ).decode("ascii")
)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_fl_scan.db")
    monkeypatch.setattr(nh_app, "DB_PATH", db_file)
    nh_db.init(db_file)
    nh_app.app.config["TESTING"] = True
    nh_app.app.config["SECRET_KEY"] = "test-fl-secret"
    vision._RESULT_CACHE.clear()
    with nh_app.app.test_client() as c:
        c.get("/demo")
        with nh_app.app.app_context():
            nh_app.run("DELETE FROM meals")
        with c.session_transaction() as sess:
            sess["csrf"] = "test-csrf"
            sess["lang"] = "en"
        yield c


@pytest.mark.parametrize("count", [1, 5, 6, 16, 20, 50])
def test_overview_logged_meal_standardized_food_tags_across_counts(client, count):
    sample_foods = nd.FOODS[:count]
    items = [
        {
            "source": "db",
            "id": f["id"],
            "qty": 1,
            "custom_name": (
                "Authentic Traditional Maharashtrian Festive Puran Poli with Katachi Amti and Clarified Ghee"
                if idx == 0 else f["name"]
            ),
        }
        for idx, f in enumerate(sample_foods)
    ]
    expected_kcal = sum(float(f["kcal"] or 0.0) for f in sample_foods)

    r = client.post(
        "/api/meals",
        json={"meal_time": "b", "items": items, "idempotency_key": f"fl_cnt_{count}"},
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert r.status_code == 200

    ov_resp = client.get("/analysis/overview?meal_time=b")
    assert ov_resp.status_code == 200
    html = ov_resp.get_data(as_text=True)

    # Oversized green oval pill is eliminated; standardized food-list component is rendered
    assert "nh-logged-pill" not in html
    assert "data-food-list" in html
    assert "nh-mb-logged-box" in html
    assert f"{count} {'food item' if count == 1 else 'food items'}" in html

    if count <= 5:
        assert "data-fl-toggle" not in html
    else:
        assert "data-fl-toggle" in html
        assert f"+{count - 5} more" in html

    # Nutritional calculations include ALL items regardless of 5-tag collapse
    ma = client.get("/api/meal-analysis?meal_time=b").get_json()
    assert abs(ma["consumed"]["kcal"] - expected_kcal) < 1.0


def test_history_renders_independent_food_lists_per_meal(client):
    b_items = [{"source": "db", "id": f["id"], "qty": 1} for f in nd.FOODS[:6]]
    l_items = [{"source": "db", "id": f["id"], "qty": 1} for f in nd.FOODS[6:14]]
    assert client.post(
        "/api/meals",
        json={"meal_time": "b", "items": b_items, "idempotency_key": "hist_b"},
        headers={"X-CSRF-Token": "test-csrf"},
    ).status_code == 200
    assert client.post(
        "/api/meals",
        json={"meal_time": "l", "items": l_items, "idempotency_key": "hist_l"},
        headers={"X-CSRF-Token": "test-csrf"},
    ).status_code == 200

    h_html = client.get("/history").get_data(as_text=True)
    # Independent food lists for Breakfast (+1 more) and Lunch (+3 more)
    assert h_html.count("data-food-list") >= 4  # desktop + mobile per meal
    assert "+1 more" in h_html
    assert "+3 more" in h_html


def test_non_food_image_clears_stale_scan_and_returns_non_food_title(client):
    # Pre-seed flow with a previous scan item to prove it gets cleared
    f0 = nd.FOODS[0]
    assert client.post(
        "/api/flow/items",
        json={"items": [{"id": f0["id"], "qty": 1}]},
        headers={"X-CSRF-Token": "test-csrf"},
    ).status_code == 200

    fake_non_food = {
        "is_food": False,
        "rejection_reason": "non_food",
        "items": [],
        "provider_used": "gemini",
        "model_used": "gemini-3.6-flash",
    }
    with mock.patch("ai_providers.analyze_food_image", return_value=fake_non_food):
        resp = client.post("/api/scan", json={"image": SAMPLE_PNG}, headers={"X-CSRF-Token": "test-csrf"})

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "no_food"
    assert data["is_food"] is False
    assert data["rejection_reason"] == "non_food"
    assert data["title"] == "Non-Food Item Detected"
    assert data["items"] == []
    assert data["nutrition"] == {}

    # Previous scan results must be cleared — /analysis/detected must redirect back to /analysis/log
    det = client.get("/analysis/detected", follow_redirects=False)
    assert det.status_code in (301, 302)
    assert "/analysis/log" in det.headers["Location"]


def test_blurry_image_returns_unable_to_identify_food(client):
    fake_blurry = {
        "is_food": False,
        "rejection_reason": "unidentifiable",
        "items": [],
        "provider_used": "gemini",
        "model_used": "gemini-3.6-flash",
    }
    with mock.patch("ai_providers.analyze_food_image", return_value=fake_blurry):
        resp = client.post("/api/scan", json={"image": SAMPLE_PNG}, headers={"X-CSRF-Token": "test-csrf"})

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["status"] == "no_food"
    assert data["is_food"] is False
    assert data["rejection_reason"] == "unidentifiable"
    assert data["title"] == "Unable to Identify Food"
    assert data["items"] == []
    assert data["nutrition"] == {}


def test_api_failure_is_distinct_from_non_food(client):
    with mock.patch(
        "ai_providers.analyze_food_image",
        side_effect=ap.VisionScanError("service_unavailable", "upstream 503", http_status=503),
    ):
        resp = client.post("/api/scan", json={"image": SAMPLE_PNG}, headers={"X-CSRF-Token": "test-csrf"})

    assert resp.status_code == 503
    data = resp.get_json()
    assert data["status"] == "error"
    assert data["error_code"] == "service_unavailable"
    assert "Non-Food" not in (data.get("message") or "")
