import traceback

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import config
import models  # noqa: F401  (registers the tables)
from auth_routes import router as auth_router
from database import Base, SessionLocal, engine
from otp_service import cleanup_expired

if len(config.JWT_SECRET) < 16:
    raise RuntimeError("JWT_SECRET is missing or too short. Set a long secret in the .env file.")

Base.metadata.create_all(bind=engine)

with SessionLocal() as _db:
    cleanup_expired(_db)

app = FastAPI(title="NutritionHeal API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CLIENT_URLS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---- every error is returned as { "success": false, "message": "..." } ----
@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    message = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return JSONResponse(status_code=exc.status_code, content={"success": False, "message": message})


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=400,
        content={"success": False, "message": "Invalid request data. Please check the fields."},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={"success": False, "message": "Something went wrong. Please try again."},
    )


@app.get("/")
def root():
    return {"success": True, "message": "NutritionHeal API is running"}


app.include_router(auth_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=config.PORT, reload=not config.IS_PROD)
