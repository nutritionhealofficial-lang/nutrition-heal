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

## Multi-Provider Food Vision Pipeline (`ai_providers.py` + `vision.py`)
`ai_providers.py` automatically tries configured vision providers in silent fallback order (15s timeout, 60s cooldown on HTTP `429`, SHA-256 response cache, plain `requests`):
1. **Google Gemini Flash** (`GEMINI_API_KEY`, reusing key/error helpers from `gemini_ai.py`)
2. **xAI Grok** (`XAI_API_KEY` or `GROK_API_KEY`)
3. **OpenRouter Free** (`OPENROUTER_API_KEY` across `nvidia/nemotron-3.5-super-vl:free`, `google/gemma-4-31b-it:free`, `google/gemma-4-26b-a4b-it:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`)
4. **Groq Vision** (`GROQ_API_KEY`)
5. **Mistral Vision** (`MISTRAL_API_KEY`)
6. **OpenRouter Paid** (`OPENROUTER_API_KEY` + `OPENROUTER_PAID_MODEL`)

Detected dish names (and alternatives) are matched against our verified dish database first (`source: "database"`); unmatched dishes fall back to a second text call through the same chain (`source: "ai_estimate"`, labeled **"Estimated by AI"**). Missing keys are skipped cleanly without errors or UI messages.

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

## Deploy (Render)
1. Push to GitHub (Render deploys from `nutritionheal_flask/`).
2. Env vars: `FLASK_ENV=production`, `SECRET_KEY`, `DATABASE_PATH=/tmp/nutritionheal.db`, `DEV_SHOW_OTP=0`, email keys, and any of `GEMINI_API_KEY`, `XAI_API_KEY`, `OPENROUTER_API_KEY`, `GROQ_API_KEY`, `MISTRAL_API_KEY`, `OPENROUTER_PAID_MODEL`.
3. Start command: `gunicorn app:app --workers 2 --timeout 65 --bind 0.0.0.0:$PORT`.

## Known limits
Nutrition values in the database are compiled from Indian regional food datasets; AI-estimated nutrition for out-of-database items is marked **"Estimated by AI"**; Hindi/Marathi/Gujarati strings need native review; nutrition output is general wellness guidance, not medical advice.
