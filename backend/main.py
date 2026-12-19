import random
import string
import os
from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.responses import RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy.orm import Session

# Import the tool to read your hidden .env file
from dotenv import load_dotenv

# Import the modern official Google GenAI library
from google import genai

import database
import models

# Look inside your hidden .env file on your computer
load_dotenv()

# Pull the API key securely out of the environment
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

# Pull the public-facing base URL out of the environment.
# Locally this falls back to 127.0.0.1:8000. On Render, set PUBLIC_BASE_URL
# to your onrender.com URL (or your custom domain once you add one) so the
# API never hands back a broken localhost link.
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# Secret key for dashboard administration.
# Set ADMIN_API_KEY in the environment (Render → Environment). If it is not set,
# the admin endpoints fail closed (refuse the request) rather than allowing anyone in.
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY")

# Initialize the modern production client using your hidden key
if GEMINI_API_KEY:
    ai_client = genai.Client(api_key=GEMINI_API_KEY)
else:
    ai_client = None

app = FastAPI()

# Lock CORS down to just our own frontend instead of allowing every origin ("*").
# The allowed origins are read from the ALLOWED_ORIGINS env var (comma-separated) so
# they can be changed on Render without touching code. If the var is missing we fall
# back to the production Vercel frontend plus the usual localhost dev origins.
_default_origins = (
    "https://securepath-ai.vercel.app,"
    "http://localhost:3000,"
    "http://127.0.0.1:3000,"
    "http://localhost:5500,"
    "http://127.0.0.1:5500"
)
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", _default_origins).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

database.initialize_schema()

# Added custom_alias to the expected payload
class URLCreate(BaseModel):
    original_url: str
    custom_alias: str = None 

def generate_short_code(db: Session, length: int = 6) -> str:
    chars = string.ascii_letters + string.digits
    while True:
        code = "".join(random.choice(chars) for _ in range(length))
        db_exists = db.query(models.URLItem).filter(models.URLItem.short_code == code).first()
        if not db_exists:
            return code

# ---------------------------------------------------------------------------
# Two-stage URL threat classification.
#
#   Stage 1 (heuristic pre-filter): a cheap, deterministic keyword scan that
#           short-circuits the obvious cases. If it is confident, we return
#           immediately and never pay for an LLM call.
#   Stage 2 (LLM inspection): only ambiguous URLs that the pre-filter cannot
#           decide are escalated to Gemini 2.5 Flash for a nuanced verdict.
#
# This saves cost and latency on the common cases and still degrades
# gracefully to the heuristic verdict if the model is unavailable.
# ---------------------------------------------------------------------------

def _heuristic_prefilter(url: str) -> tuple:
    """Stage 1. Returns (status, reason, confident).

    confident=True  -> the verdict is obvious; skip the LLM.
    confident=False -> ambiguous; escalate to the LLM in stage 2.
    """
    lower_url = url.lower()
    if "paypal" in lower_url or "signin" in lower_url or "secure" in lower_url or "update" in lower_url:
        return "Dangerous", "Heuristic pre-filter: high-risk brand-mimicking keyword detected.", True
    if "hack" in lower_url or "free-money" in lower_url:
        return "Dangerous", "Heuristic pre-filter: phishing / credential-harvesting indicator.", True
    if "test" in lower_url or "sketchy" in lower_url:
        return "Suspicious", "Heuristic pre-filter: unusual domain keyword.", True
    # No clear signal from the cheap check -> not confident, let the LLM decide.
    return "Safe", "Heuristic pre-filter cleared the URL.", False


def _gemini_inspect(url: str) -> tuple:
    """Stage 2. Ask Gemini for a nuanced verdict on an ambiguous URL."""
    prompt = (
        f"Analyze this URL for phishing, scam, malware, or suspicious parameters: {url}. "
        "Determine its risk status. Respond in exactly this format and absolutely nothing else:\n"
        "STATUS: <Safe, Suspicious, or Dangerous> | REASON: <one brief sentence explaining why>"
    )
    response = ai_client.models.generate_content(
        model='gemini-2.5-flash',
        contents=prompt,
    )
    if not response.text:
        return "Dangerous", "Blocked by Google Safety Filters: high probability of phishing/fraud mimicry."

    text_result = response.text.strip()
    if "STATUS:" in text_result and "|" in text_result:
        parts = text_result.split("|")
        status = parts[0].replace("STATUS:", "").strip()
        reason = parts[1].replace("REASON:", "").strip()
        return status, reason
    return "Safe", "Analyzed successfully by the LLM inspector."


def scan_url_safety(url: str) -> tuple:
    """Two-stage classifier: heuristic pre-filter, then LLM only if needed."""
    # Stage 1: cheap deterministic pre-filter.
    status, reason, confident = _heuristic_prefilter(url)
    if confident:
        return status, reason  # obvious case handled without an LLM call

    # Stage 2: escalate ambiguous URLs to the model, if it is available.
    if not ai_client:
        return status, reason  # no model configured -> trust the pre-filter
    try:
        return _gemini_inspect(url)
    except Exception as e:
        print(f"\nAI Scanner Exception Caught: {e}\n")
        return status, reason  # graceful degradation to the pre-filter verdict

@app.get("/")
def read_root():
    return {"message": "Welcome to the SecurePath AI Pipeline!"}

@app.get("/health")
def health_check():
    # Deliberately does NOT touch the database or Gemini API.
    # This is the endpoint your uptime monitor (UptimeRobot, cron-job.org, etc.)
    # should ping every 5-10 minutes to prevent the free Render instance from
    # spinning down after 15 minutes of inactivity.
    return {"status": "alive"}

@app.post("/shorten")
def shorten_url(payload: URLCreate, db: Session = Depends(database.get_db)):
    url_to_shorten = payload.original_url.strip()
    if not url_to_shorten:
        raise HTTPException(status_code=400, detail="URL cannot be empty")
    
    # Check if user passed a custom alias
    if payload.custom_alias and payload.custom_alias.strip():
        short_code = payload.custom_alias.strip()
        # Hidden aliases stay reserved so shared links can never be reassigned.
        db_exists = db.query(models.URLItem).filter(models.URLItem.short_code == short_code).first()
        if db_exists:
            raise HTTPException(status_code=400, detail="This custom alias is already taken!")
    else:
        # No alias passed, generate a random short code like normal
        short_code = generate_short_code(db)
        
    # Verdict cache: if we've already classified this exact URL before, reuse
    # that stored verdict instead of re-inspecting it. This skips a redundant
    # (and billable) LLM call and returns the verdict almost instantly.
    cached = db.query(models.URLItem).filter(
        models.URLItem.original_url == url_to_shorten
    ).first()
    if cached:
        status, reason = cached.safety_status, cached.safety_reason
    else:
        status, reason = scan_url_safety(url_to_shorten)

    new_url_entry = models.URLItem(
        original_url=url_to_shorten,
        short_code=short_code,
        safety_status=status,
        safety_reason=reason
    )
    
    db.add(new_url_entry)
    db.commit()
    db.refresh(new_url_entry)
    
    return {
        "original_url": new_url_entry.original_url,
        "short_code": new_url_entry.short_code,
        "short_url": f"{PUBLIC_BASE_URL}/{new_url_entry.short_code}",
        "safety_status": new_url_entry.safety_status,
        "safety_reason": new_url_entry.safety_reason
    }

@app.get("/analytics")
def get_visible_links(db: Session = Depends(database.get_db)):
    return db.query(models.URLItem).filter(models.URLItem.hidden.is_(False)).all()

@app.post("/clear-all")
@app.delete("/clear-all", include_in_schema=False)  # Support cached dashboards.
def clear_all_links(
    db: Session = Depends(database.get_db),
    x_admin_key: str = Header(None),
):
    # Keep the shared dashboard protected even when the key is missing.
    if not ADMIN_API_KEY:
        raise HTTPException(status_code=503, detail="Admin key not configured on the server.")
    # Reject the request unless the caller sent the matching secret key.
    if x_admin_key != ADMIN_API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized: invalid or missing admin key.")

    try:
        db.query(models.URLItem).filter(models.URLItem.hidden.is_(False)).update(
            {models.URLItem.hidden: True}, synchronize_session=False
        )
        db.commit()
        return {"message": "Dashboard cleared. Short links remain active."}
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail="Could not clear dashboard.") from exc

@app.get("/{short_code}")
def redirect_to_original(short_code: str, db: Session = Depends(database.get_db)):
    # Dashboard visibility never affects redirects or click tracking.
    db_entry = db.query(models.URLItem).filter(models.URLItem.short_code == short_code).first()
    if not db_entry:
        raise HTTPException(status_code=404, detail="Short URL not found")
    
    db_entry.clicks += 1
    db.commit()
    return RedirectResponse(url=db_entry.original_url)