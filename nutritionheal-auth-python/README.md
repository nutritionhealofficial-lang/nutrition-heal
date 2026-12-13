# NutritionHeal - Authentication Backend (Python / FastAPI)

Python + FastAPI + SQLite (no database install needed).
Covers: Sign up with REAL email OTP, Login, Logout, Forgot/Reset password (OTP),
bcrypt password hashing, JWT (Authorization header + httpOnly cookie).

## Run
1. `python -m venv venv`
2. Activate it: Windows `venv\Scripts\activate`, Mac/Linux `source venv/bin/activate`
3. `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and fill it (JWT_SECRET, SMTP_USER, SMTP_PASS)
5. `uvicorn main:app --reload --port 5000`   (or `python main.py`)

Open http://localhost:5000/docs to test every API in the browser (Swagger).

## Sending real OTP emails (Gmail)
Google Account > Security > turn ON 2-Step Verification > App passwords > create one.
Put your Gmail in SMTP_USER and the 16 letter app password in SMTP_PASS.
If email is not configured, the API returns an error (it never pretends to send).
For testing only, set DEV_PRINT_OTP=true to print the OTP in the terminal.

## API (base: /api/auth)

| Method | Route | Body | Use |
|---|---|---|---|
| POST | /send-otp | { email } | "Send OTP" button on Sign Up |
| POST | /signup | { email, otp, password, confirmPassword, rememberMe } | "Create Account" |
| POST | /login | { email, password, rememberMe } | "Login / Continue" |
| POST | /logout | - | Logout |
| POST | /forgot-password | { email } | "Forgot Password?" (sends OTP) |
| POST | /reset-password | { email, otp, newPassword, confirmPassword } | Set new password |
| GET | /me | - (needs token) | Check logged-in user |

Success reply for signup/login: `{ success, message, token, user: { id, email, profileCompleted } }`
Error reply: `{ success: false, message }`

## Frontend usage
- Cookie method: `fetch(url, { method:'POST', credentials:'include', headers:{'Content-Type':'application/json'}, body: JSON.stringify(data) })`
- Header method: send `Authorization: Bearer <token>` on protected routes.
- Protect future routes: `from deps import get_current_user` and add `user: User = Depends(get_current_user)`.
- CLIENT_URL in .env must match the frontend address (with port), otherwise the browser blocks requests (CORS).
