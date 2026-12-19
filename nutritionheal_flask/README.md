# NutritionHeal

Nutrition and wellness web app (Flask + SQLite + vanilla JS). 22 screens from the design template, responsive (desktop and phone).

## Run locally
```bash
python -m venv .venv && source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                               # optional; defaults work for local testing
python app.py                                      # http://localhost:5000
python smoke_test.py                               # automated end-to-end check
```
OTP codes appear on screen while `DEV_SHOW_OTP=1`. Set `SMTP_*` variables to send real emails.

## Groq Food Vision
`vision.py` uses Groq's OpenAI-compatible Chat Completions endpoint (`GROQ_API_KEY`, model `GROQ_VISION_MODEL=qwen/qwen3.6-27b`) via `requests` to identify food items from uploaded or captured plate photos.

## Screen map
| Template page | Route |
|---|---|
| 1 Landing | `/` |
| 2-3 Login / Sign up (OTP) | `/auth` |
| 4-7 Onboarding (4 steps) | `/onboarding` |
| 8 Dashboard, 9 My Dashboard modal, 10 Smart Tools modal, 11 Nutritional Analysis modal | `/dashboard` |
| 12 Cuisine, 13 Meal time, 14 Preferences | `/analysis/cuisine`, `/analysis/meal-time`, `/analysis/preferences` |
| 15 Log meal | `/analysis/log` |
| 16 Food camera | `/analysis/camera` |
| 17 Detected food, 18 Multiple detections | `/analysis/detected`, `/analysis/choose` |
| 19 Nutrition overview | `/analysis/overview` |
| 20 Personalize, 21 Recommendations | `/analysis/gap`, `/analysis/recommendations` |
| 22 Updated dashboard | `/my-dashboard` |
| Fasting, Recipes, Remedy, Settings | `/fasting`, `/recipes`, `/remedy`, `/settings` |

## Deploy (permanent)
1. Push to GitHub. 2. Create a Web Service on Render/Railway/Fly.io from the repo.
3. Env vars: `FLASK_ENV=production`, `SECRET_KEY=<random>`, `DATABASE_PATH=<path on a persistent disk>`, `DEV_SHOW_OTP=0`, `SMTP_*`.
4. Start command: `gunicorn app:app --workers 2 --bind 0.0.0.0:$PORT`.
SQLite needs a persistent disk; otherwise move `db.py` to PostgreSQL.

## Known limits
Set `GROQ_API_KEY` for food photo scanning; nutrition values in the database are compiled from Indian regional food datasets; Hindi/Marathi/Gujarati strings need native review; nutrition output is general wellness guidance, not medical advice.
