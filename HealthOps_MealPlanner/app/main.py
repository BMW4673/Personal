#!/usr/bin/env python3
"""
FastAPI Server for Health-Ops & MealPlanner.local
Listens on port 8420:
- Apple Health Ingestion Webhook (/api/v1/apple-health)
- BlueBubbles Inbound Webhook (/api/v1/bluebubbles-webhook)
  - Nightly 1-5 dinner ratings & feedback from household members
  - Sunday weekly meal rank voting (e.g. 1, 3, 2, 4)
- MealPlanner UI (/), Interactive Ranking (/rank), Engine Settings (/config)
- Meal Rating Submission (/api/v1/rate-meal)
- Manual Trigger Operations (/config/trigger/{action})
"""

import os
import sys
import re
import uuid
import json
import base64
import plistlib
import sqlite3
import datetime
import logging
import urllib.parse
from typing import Dict, Any, List, Optional
from fastapi import FastAPI, Request, Form, BackgroundTasks, Response, File, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
import yaml
import requests

# Add engine & scripts to path
BASE_DIR = "/opt/health-ops"
sys.path.insert(0, BASE_DIR)

from engine.llm_client import LocalLLMClient
from engine.hailo_engine import HailoSemanticEngine
from engine.meal_rethinker import rethink_weekly_meals
from engine.recipe_parser import extract_text_from_file_bytes, parse_recipe_input, assign_department
from engine.recipe_discovery import compute_taste_insights, discover_recipes, import_discovered_recipe

hailo = HailoSemanticEngine()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [HealthOps] %(message)s"
)
logger = logging.getLogger("health-ops")

app = FastAPI(title="Autonomous Biometric Intelligence & Meal Ops", version="1.1.0")

DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")
CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
RULES_PATH = os.path.join(BASE_DIR, "config/meal_rules.yaml")

# Mount static files if present
static_dir = os.path.join(BASE_DIR, "static")
os.makedirs(static_dir, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_dir), name="static")

@app.api_route("/manifest.json", methods=["GET", "HEAD"])
async def get_manifest():
    return JSONResponse({
        "name": "MealPlanner",
        "short_name": "MealPlanner",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#10b981",
        "theme_color": "#10b981",
        "description": "Autonomous Biometric Intelligence & Meal Ops Engine",
        "icons": [
            {
                "src": "/apple-touch-icon.png?v=2",
                "sizes": "180x180",
                "type": "image/png",
                "purpose": "any maskable"
            },
            {
                "src": "/static/icon-192.png?v=2",
                "sizes": "192x192",
                "type": "image/png",
                "purpose": "any maskable"
            },
            {
                "src": "/static/icon-512.png?v=2",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "any maskable"
            }
        ]
    }, headers={"Cache-Control": "no-cache"})

@app.api_route("/apple-touch-icon.png", methods=["GET", "HEAD"])
@app.api_route("/apple-touch-icon-precomposed.png", methods=["GET", "HEAD"])
async def get_apple_touch_icon():
    icon_path = os.path.join(static_dir, "apple-touch-icon.png")
    if os.path.exists(icon_path):
        return FileResponse(icon_path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=404)

@app.api_route("/favicon.ico", methods=["GET", "HEAD"])
async def get_favicon():
    icon_path = os.path.join(static_dir, "apple-touch-icon.png")
    if os.path.exists(icon_path):
        return FileResponse(icon_path, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})
    return Response(status_code=404)

@app.api_route("/api/v1/ios-profile", methods=["GET", "HEAD"])
async def download_ios_profile(request: Request):
    """
    Generates and returns an Apple WebClip configuration profile (.mobileconfig)
    that installs MealPlanner directly onto iOS & iPadOS desktops,
    routed through the configured remote URL.
    """
    icon_path = os.path.join(static_dir, "apple-touch-icon.png")
    icon_bytes = b""
    if os.path.exists(icon_path):
        with open(icon_path, "rb") as f:
            icon_bytes = f.read()

    cfg = load_config()
    net_cfg = cfg.get("network", {})
    remote_url = net_cfg.get("remote_url") or str(request.base_url)
    bundle_prefix = net_cfg.get("ios_bundle_prefix", "com.example.mealplanner")
    
    payload = {
        "PayloadContent": [
            {
                "FullScreen": True,
                "Icon": icon_bytes,
                "IsRemovable": True,
                "Label": "MealPlanner",
                "PayloadDescription": "MealPlanner Remote Desktop WebClip",
                "PayloadDisplayName": "MealPlanner",
                "PayloadIdentifier": f"{bundle_prefix}.webclip",
                "PayloadType": "com.apple.webClip.managed",
                "PayloadUUID": "8C7D21F0-497D-4620-80A5-A6D47B3E09F1",
                "PayloadVersion": 1,
                "Precomposed": True,
                "URL": remote_url
            }
        ],
        "PayloadDescription": f"Installs MealPlanner onto iOS and iPadOS Home Screen / Desktop routed via {remote_url}.",
        "PayloadDisplayName": "MealPlanner (Remote)",
        "PayloadIdentifier": f"{bundle_prefix}.profile",
        "PayloadOrganization": "HealthOps",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": "9B8E32D1-5A8E-4731-90B6-B7E58C4F1A02",
        "PayloadVersion": 1
    }

    xml_bytes = plistlib.dumps(payload)
    return Response(
        content=xml_bytes,
        media_type="application/x-apple-aspen-config",
        headers={
            "Content-Disposition": 'attachment; filename="MealPlanner-Tailscale.mobileconfig"',
            "Cache-Control": "no-cache, no-store, must-revalidate"
        }
    )

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return yaml.safe_load(f) or {}
    return {}

def load_rules():
    if os.path.exists(RULES_PATH):
        with open(RULES_PATH, "r") as f:
            return yaml.safe_load(f) or {}
    return {}

def send_bluebubbles_reply(guid: str, message: str, config: dict) -> bool:
    bb_cfg = config.get("network", {})
    base_urls = [
        bb_cfg.get("bluebubbles_url", ""),
        "http://bluebubbles.local:1234",
    ]
    base_urls = [u for u in dict.fromkeys(base_urls) if u]
    password = bb_cfg.get("bluebubbles_password", "")
    if not base_urls or not password:
        logger.debug("BlueBubbles network config incomplete; skipping reply.")
        return False
    payload = {
        "chatGuid": guid,
        "tempGuid": f"reply-{uuid.uuid4()}",
        "message": message
    }
    for url in base_urls:
        try:
            resp = requests.post(f"{url}/api/v1/message/text?password={password}", json=payload, timeout=6)
            if resp.status_code == 200:
                logger.info("Sent BlueBubbles reply to %s via %s", guid, url)
                return True
        except Exception as e:
            logger.debug("Failed BlueBubbles reply via %s: %s", url, e)
    return False

# -------------------------------------------------------------
# 1. Wyze Scale & Apple Health Ingestion Webhooks
# -------------------------------------------------------------
@app.post("/api/v1/apple-health")
@app.post("/api/v1/wyze-scale")
@app.post("/api/v1/biometrics")
async def ingest_apple_health(request: Request):
    """
    Ingests JSON payloads from Wyze Scale, Health Auto Export, or Apple Shortcuts.
    Extracts Scale biometrics & Fitbod data, upserting into SQLite across all reported dates.
    """
    try:
        data = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Invalid JSON"})

    today_str = datetime.date.today().strftime("%Y-%m-%d")
    by_date: Dict[str, Dict[str, Any]] = {}

    def get_or_create(d_str: str) -> Dict[str, Any]:
        if d_str not in by_date:
            by_date[d_str] = {}
        return by_date[d_str]

    # Handle Flat Payload (e.g. from an Apple Shortcut or direct Wyze webhook)
    if any(k in data for k in ("weight", "weight_lbs", "body_fat", "body_fat_pct", "muscle_mass", "muscle_mass_lbs")):
        p_date = str(data.get("date") or today_str)[:10]
        entry = get_or_create(p_date)
        w = data.get("weight") or data.get("weight_lbs")
        if w is not None:
            w_float = float(w)
            entry["weight_lbs"] = round(w_float * 2.20462, 1) if w_float < 110 else round(w_float, 1)
        bf = data.get("body_fat") or data.get("body_fat_pct") or data.get("body_fat_percentage")
        if bf is not None:
            bf_float = float(bf)
            entry["body_fat_pct"] = round(bf_float * 100, 1) if 0 < bf_float < 1.0 else round(bf_float, 1)
        mm = data.get("muscle_mass") or data.get("muscle_mass_lbs") or data.get("lean_body_mass")
        if mm is not None:
            mm_float = float(mm)
            entry["muscle_mass_lbs"] = round(mm_float * 2.20462, 1) if mm_float < 80 else round(mm_float, 1)
        if "sleep_score" in data:
            entry["sleep_score"] = int(data["sleep_score"])
        if "resting_hr" in data or "rhr" in data:
            entry["resting_hr"] = int(data.get("resting_hr") or data.get("rhr"))

    # Handle Health Auto Export / HealthKit schema
    metrics = data.get("data", {}).get("metrics", [])
    if isinstance(data, list):
        metrics = data

    for m in metrics:
        if not isinstance(m, dict):
            continue
        raw_name = (m.get("name") or "").lower()
        data_points = m.get("data", [])
        if not data_points:
            continue

        for pt in data_points:
            val = pt.get("qty")
            if val is None:
                continue
            pt_date = str(pt.get("date") or today_str)[:10]
            entry = get_or_create(pt_date)

            if any(k in raw_name for k in ["weight", "body_mass", "bodymass"]):
                w_val = float(val)
                entry["weight_lbs"] = round(w_val * 2.20462, 1) if w_val < 110 else round(w_val, 1)
            elif any(k in raw_name for k in ["body_fat", "bodyfat", "fat_percentage"]):
                bf_val = float(val)
                entry["body_fat_pct"] = round(bf_val * 100, 1) if 0 < bf_val < 1.0 else round(bf_val, 1)
            elif any(k in raw_name for k in ["lean_body_mass", "muscle_mass", "muscle"]):
                mm_val = float(val)
                entry["muscle_mass_lbs"] = round(mm_val * 2.20462, 1) if mm_val < 80 else round(mm_val, 1)
            elif "basal_energy_burned" in raw_name or "bmr" in raw_name:
                entry["bmr_kcal"] = round(float(val), 1)
            elif "resting_heart_rate" in raw_name:
                entry["resting_hr"] = int(float(val))
            elif "sleep_analysis" in raw_name:
                entry["sleep_duration_sec"] = int(float(val) * 3600) if float(val) < 24 else int(float(val))

    # Upsert into biometrics_daily
    with get_db() as conn:
        cur = conn.cursor()
        for d_str, fields in by_date.items():
            cur.execute("""
                INSERT INTO biometrics_daily (
                    date, source, weight_lbs, body_fat_pct, muscle_mass_lbs, bmr_kcal, sleep_score, resting_hr
                ) VALUES (?, 'wyze', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    source = 'wyze',
                    weight_lbs = COALESCE(excluded.weight_lbs, biometrics_daily.weight_lbs),
                    body_fat_pct = COALESCE(excluded.body_fat_pct, biometrics_daily.body_fat_pct),
                    muscle_mass_lbs = COALESCE(excluded.muscle_mass_lbs, biometrics_daily.muscle_mass_lbs),
                    bmr_kcal = COALESCE(excluded.bmr_kcal, biometrics_daily.bmr_kcal),
                    sleep_score = COALESCE(excluded.sleep_score, biometrics_daily.sleep_score),
                    resting_hr = COALESCE(excluded.resting_hr, biometrics_daily.resting_hr)
            """, (
                d_str,
                fields.get("weight_lbs"),
                fields.get("body_fat_pct"),
                fields.get("muscle_mass_lbs"),
                fields.get("bmr_kcal"),
                fields.get("sleep_score"),
                fields.get("resting_hr")
            ))
        
        # Workouts
        workouts_list = data.get("data", {}).get("workouts", [])
        for w in workouts_list:
            w_id = w.get("id") or str(uuid.uuid4())
            w_name = w.get("name", "Workout")
            w_date = str(w.get("start") or w.get("date") or today_str)[:10]
            w_vol = w.get("total_volume", 0)
            w_cal = w.get("active_calories", 0)
            cur.execute("""
                INSERT INTO workouts (id, date, exercise_name, total_volume_lbs, active_calories)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    total_volume_lbs = excluded.total_volume_lbs,
                    active_calories = excluded.active_calories
            """, (w_id, w_date, w_name, w_vol, w_cal))

        conn.commit()

    logger.info("Successfully ingested biometrics across %d dates: %s", len(by_date), list(by_date.keys()))
    return JSONResponse(content={"status": "success", "dates_updated": list(by_date.keys())})

@app.post("/api/v1/record-biometrics")
async def record_biometrics_manual(
    date_str: str = Form(""),
    weight_lbs: Optional[float] = Form(None),
    body_fat_pct: Optional[float] = Form(None),
    muscle_mass_lbs: Optional[float] = Form(None),
    sleep_score: Optional[int] = Form(None),
    resting_hr: Optional[int] = Form(None)
):
    target_date = date_str.strip() or datetime.date.today().strftime("%Y-%m-%d")
    with get_db() as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO biometrics_daily (
                date, source, weight_lbs, body_fat_pct, muscle_mass_lbs, sleep_score, resting_hr
            ) VALUES (?, 'wyze_manual', ?, ?, ?, ?, ?)
            ON CONFLICT(date) DO UPDATE SET
                source = 'wyze_manual',
                weight_lbs = COALESCE(excluded.weight_lbs, biometrics_daily.weight_lbs),
                body_fat_pct = COALESCE(excluded.body_fat_pct, biometrics_daily.body_fat_pct),
                muscle_mass_lbs = COALESCE(excluded.muscle_mass_lbs, biometrics_daily.muscle_mass_lbs),
                sleep_score = COALESCE(excluded.sleep_score, biometrics_daily.sleep_score),
                resting_hr = COALESCE(excluded.resting_hr, biometrics_daily.resting_hr)
        """, (target_date, weight_lbs, body_fat_pct, muscle_mass_lbs, sleep_score, resting_hr))
        conn.commit()
    logger.info("Manual biometrics saved for %s: %s lbs, %s%% bf", target_date, weight_lbs, body_fat_pct)
    return RedirectResponse(url="/?saved_bio=1", status_code=303)

# -------------------------------------------------------------
# 2. BlueBubbles Inbound Webhook (Nightly Ratings & Weekly Polls)
# -------------------------------------------------------------
@app.post("/api/v1/bluebubbles-webhook")
async def bluebubbles_webhook(request: Request, background_tasks: BackgroundTasks):
    """
    Receives incoming text messages from BlueBubbles Gateway.
    Handles:
      1. Single rating score (1-5) with comments for tonight's dinner feedback.
      2. Multi-number rankings (e.g. '1, 3, 2, 4') for Sunday weekly menu voting.
    """
    try:
        payload = await request.json()
    except Exception:
        return {"status": "error", "message": "Invalid JSON"}

    event_type = payload.get("type")
    data = payload.get("data", {})

    if event_type not in ("new-message", "message"):
        return {"status": "ignored", "reason": f"Event {event_type} not handled"}

    if data.get("isFromMe", False):
        return {"status": "ignored", "reason": "Self-sent"}

    sender = ""
    if data.get("handle"):
        sender = data["handle"].get("address", "")
    if not sender and data.get("chats") and len(data["chats"]) > 0:
        sender = data["chats"][0].get("chatIdentifier", "")

    sender_guid = ""
    if data.get("chats") and len(data["chats"]) > 0:
        sender_guid = data["chats"][0].get("guid", "")
    if not sender_guid:
        sender_guid = f"iMessage;-;{sender}"

    message_text = (data.get("text") or "").strip()
    logger.info("Inbound text from %s (%s): '%s'", sender, sender_guid, message_text)

    cfg = load_config()

    # Determine friendly rater name from family_recipients
    family = cfg.get("family_recipients", [])
    rater_name = "Family Member"
    sender_clean = sender.lower().replace("imessage;-;", "").strip()

    for f_member in family:
        if isinstance(f_member, dict):
            f_guid = f_member.get("guid", "").lower().replace("imessage;-;", "").strip()
            f_contact = f_member.get("contact", "").lower().strip()
            if sender_clean and (
                (f_guid and (sender_clean in f_guid or f_guid in sender_clean))
                or (f_contact and (sender_clean in f_contact or f_contact in sender_clean))
            ):
                rater_name = f_member.get("name", "Family Member")
                break

    # Check for multi-item rankings (e.g. "1, 3, 2, 4" or "1 4 2 5") -> Weekly Plan Voting
    numbers = [int(n) for n in re.findall(r"\b([1-6])\b", message_text)]
    if len(numbers) >= 2:
        with get_db() as conn:
            cur = conn.cursor()
            plan = cur.execute("SELECT plan_id FROM weekly_plans WHERE status = 'pending_vote' ORDER BY plan_id DESC LIMIT 1").fetchone()
            if plan:
                plan_id = plan["plan_id"]
                cur.execute("""
                    INSERT INTO meal_votes (plan_id, voter_name, phone_number, meal_rankings, raw_message)
                    VALUES (?, ?, ?, ?, ?)
                """, (plan_id, rater_name, sender, json.dumps(numbers), message_text))
                conn.commit()

                reply_msg = f"🗳️ Thanks {rater_name}! Recorded your weekly dinner votes: {numbers}."
                background_tasks.add_task(send_bluebubbles_reply, sender_guid, reply_msg, cfg)
                logger.info("Recorded weekly vote for plan %s from %s (%s): %s", plan_id, rater_name, sender, numbers)
                return {"status": "vote_recorded", "plan_id": plan_id, "rankings": numbers}

    # Check for single rating (1 to 5) for tonight's dinner
    # Examples: "5", "5!", "5/5", "4 - loved it", "3 needs more salt", "I give it a 4"
    rating_val = None
    feedback_val = ""

    m_rating = re.match(r"^(?:(?:i(?:'d| would)?\s+give\s+it\s+(?:a\s+)?)|(?:rate\s+))?([1-5])(?:\s*(?:/|out of)\s*5|\s*stars?)?(?:[\s:\-–—\.]+(.*))?$", message_text, re.IGNORECASE)
    if m_rating:
        rating_val = int(m_rating.group(1))
        feedback_val = (m_rating.group(2) or "").strip()
    elif len(numbers) == 1 and 1 <= numbers[0] <= 5:
        rating_val = numbers[0]
        feedback_val = re.sub(r"^\b[1-5]\b[\s:\-–—\.]*", "", message_text).strip()

    if rating_val is not None:
        today_str = datetime.date.today().strftime("%Y-%m-%d")
        yesterday_str = (datetime.date.today() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        with get_db() as conn:
            cur = conn.cursor()
            # Find tonight's dinner first, or yesterday's (for late evening / next morning replies)
            dinner = cur.execute("""
                SELECT * FROM scheduled_dinners 
                WHERE date = ? AND meal_id IS NOT NULL AND status IN ('scheduled', 'served')
            """, (today_str,)).fetchone()
            if not dinner:
                dinner = cur.execute("""
                    SELECT * FROM scheduled_dinners 
                    WHERE date = ? AND meal_id IS NOT NULL AND status IN ('scheduled', 'served')
                """, (yesterday_str,)).fetchone()

            if dinner:
                meal_id = dinner["meal_id"]
                meal_name = dinner["meal_name"]

                cur.execute("""
                    INSERT INTO meal_ratings (meal_id, meal_name, rater_name, phone_or_handle, rating, feedback_text, rated_date)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (meal_id, meal_name, rater_name, sender, rating_val, feedback_val, today_str))

                # Update meal_catalog average_rating, total_ratings, times_served
                cur.execute("""
                    UPDATE meal_catalog SET
                        average_rating = (SELECT ROUND(AVG(rating), 2) FROM meal_ratings WHERE meal_id = ?),
                        total_ratings = (SELECT COUNT(*) FROM meal_ratings WHERE meal_id = ?),
                        times_served = (SELECT COUNT(DISTINCT rated_date) FROM meal_ratings WHERE meal_id = ?),
                        last_served_date = ?
                    WHERE id = ?
                """, (meal_id, meal_id, meal_id, today_str, meal_id))
                conn.commit()

                reply_msg = f"⭐ Thanks {rater_name}! Recorded your {rating_val}/5 rating for '{meal_name}'."
                if feedback_val:
                    reply_msg += f"\nNote: \"{feedback_val}\""
                reply_msg += "\nYour rating is saved to MealPlanner.local."

                background_tasks.add_task(send_bluebubbles_reply, sender_guid, reply_msg, cfg)
                logger.info("Recorded rating %d/5 for '%s' from %s (%s)", rating_val, meal_name, rater_name, sender)
                return {"status": "rating_recorded", "meal": meal_name, "rating": rating_val, "rater": rater_name}

    return {"status": "acknowledged", "message": "No voting or rating pattern matched"}

# -------------------------------------------------------------
# 3. Direct Web Meal Rating Submission (/api/v1/rate-meal)
# -------------------------------------------------------------
@app.post("/api/v1/rate-meal")
async def rate_meal_web(
    meal_id: int = Form(...),
    rating: int = Form(...),
    rater_name: str = Form(...),
    feedback: Optional[str] = Form("")
):
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    with get_db() as conn:
        cur = conn.cursor()
        meal = cur.execute("SELECT name FROM meal_catalog WHERE id = ?", (meal_id,)).fetchone()
        meal_name = meal["name"] if meal else "Meal"

        cur.execute("""
            INSERT INTO meal_ratings (meal_id, meal_name, rater_name, phone_or_handle, rating, feedback_text, rated_date)
            VALUES (?, ?, ?, 'web-ui', ?, ?, ?)
        """, (meal_id, meal_name, rater_name, rating, feedback or "", today_str))

        cur.execute("""
            UPDATE meal_catalog SET
                average_rating = (SELECT ROUND(AVG(rating), 2) FROM meal_ratings WHERE meal_id = ?),
                total_ratings = (SELECT COUNT(*) FROM meal_ratings WHERE meal_id = ?),
                times_served = (SELECT COUNT(DISTINCT rated_date) FROM meal_ratings WHERE meal_id = ?),
                last_served_date = ?
            WHERE id = ?
        """, (meal_id, meal_id, meal_id, today_str, meal_id))
        conn.commit()

    return RedirectResponse(url="/?rated=1", status_code=303)

def format_date_with_day(date_str: str) -> str:
    try:
        dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        return dt.strftime(f"%A, %b {dt.day}")
    except Exception:
        return date_str

# -------------------------------------------------------------
# 4. Schedule Operations & Meal Updates
# -------------------------------------------------------------
@app.post("/api/v1/schedule/update")
@app.post("/api/v1/set-scheduled-dinner")
async def update_scheduled_dinner(
    meal_id: int = Form(...),
    date_str: Optional[str] = Form(None)
):
    target_date = date_str or datetime.date.today().strftime("%Y-%m-%d")
    with get_db() as conn:
        cur = conn.cursor()
        meal = cur.execute("SELECT id, name FROM meal_catalog WHERE id = ?", (meal_id,)).fetchone()
        if meal:
            cur.execute("""
                INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                VALUES (?, ?, ?, 'scheduled', 0)
                ON CONFLICT(date) DO UPDATE SET
                    meal_id = excluded.meal_id,
                    meal_name = excluded.meal_name,
                    status = 'scheduled',
                    poll_sent = 0
            """, (target_date, meal["id"], meal["name"]))
            conn.commit()
    return RedirectResponse(url="/?scheduled=1", status_code=303)

@app.post("/api/v1/schedule/skip")
async def skip_scheduled_dinner(
    date_str: str = Form(...),
    reason: str = Form("Eating Out")
):
    with get_db() as conn:
        cur = conn.cursor()
        meal_name = f"🍽️ {reason}"
        cur.execute("""
            INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
            VALUES (?, NULL, ?, 'eating_out', 0)
            ON CONFLICT(date) DO UPDATE SET
                meal_id = NULL,
                meal_name = excluded.meal_name,
                status = 'eating_out',
                poll_sent = 0
        """, (date_str, meal_name))
        conn.commit()
    return RedirectResponse(url="/?scheduled=1", status_code=303)

# -------------------------------------------------------------
# 4b. Schedule Swap Endpoint
# -------------------------------------------------------------
@app.post("/api/v1/schedule/swap")
async def swap_scheduled_dinners(date_a: str = Form(...), date_b: str = Form(...)):
    with get_db() as conn:
        cur = conn.cursor()
        da = cur.execute("SELECT * FROM scheduled_dinners WHERE date = ?", (date_a,)).fetchone()
        db = cur.execute("SELECT * FROM scheduled_dinners WHERE date = ?", (date_b,)).fetchone()

        meal_id_a = da["meal_id"] if da else None
        meal_name_a = da["meal_name"] if da else "Open Dinner"
        status_a = da["status"] if da else "scheduled"

        meal_id_b = db["meal_id"] if db else None
        meal_name_b = db["meal_name"] if db else "Open Dinner"
        status_b = db["status"] if db else "scheduled"

        cur.execute("""
            INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(date) DO UPDATE SET
                meal_id = excluded.meal_id,
                meal_name = excluded.meal_name,
                status = excluded.status,
                poll_sent = 0
        """, (date_a, meal_id_b, meal_name_b, status_b))

        cur.execute("""
            INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(date) DO UPDATE SET
                meal_id = excluded.meal_id,
                meal_name = excluded.meal_name,
                status = excluded.status,
                poll_sent = 0
        """, (date_b, meal_id_a, meal_name_a, status_a))

        conn.commit()
    return JSONResponse({"status": "success", "swapped": [date_a, date_b]})

# -------------------------------------------------------------
# 4c. Custom Meal & Chef Override Quick-Add Endpoint
# -------------------------------------------------------------
@app.post("/api/v1/schedule/custom-meal")
async def schedule_custom_meal(
    meal_name: str = Form(...),
    date_str: str = Form(...),
    prep_time: int = Form(25),
    cooking_tool: str = Form("stove"),
    cook_ahead: int = Form(0),
    notes: Optional[str] = Form(""),
    ingredients: Optional[str] = Form("")
):
    name_clean = meal_name.strip()
    if not name_clean:
        return RedirectResponse(url="/?error=invalid_name", status_code=303)

    # Build ingredients list if supplied
    ing_list = []
    if ingredients and ingredients.strip():
        for line in ingredients.split("\n"):
            line = line.strip()
            if line:
                clean_item = re.sub(r'^[\*\-\+•\d\.]+\s*', '', line).strip()
                dept = assign_department(clean_item)
                ing_list.append({"item": clean_item, "qty": "", "dept": dept, "query": clean_item.lower()})

    recipe_steps = notes.strip() if notes and notes.strip() else f"1. Prepare fresh ingredients for {name_clean}.\n2. Cook using {cooking_tool} according to taste and desired doneness.\n3. Serve piping hot."
    tools_json = json.dumps([cooking_tool])
    diet_tags = json.dumps(["chef-override", "custom"])

    with get_db() as conn:
        cur = conn.cursor()
        existing = cur.execute("SELECT id, name FROM meal_catalog WHERE LOWER(name) = LOWER(?)", (name_clean,)).fetchone()
        if existing:
            meal_id = existing["id"]
            cur.execute("""
                UPDATE meal_catalog SET
                    cooking_tools = ?, cook_ahead = ?, prep_time_minutes = ?
                WHERE id = ?
            """, (tools_json, cook_ahead, prep_time, meal_id))
        else:
            cur.execute("""
                INSERT INTO meal_catalog (
                    name, diet_tags, excluded_ingredients, prep_time_minutes,
                    calories, protein_g, carbs_g, fat_g, recipe_markdown,
                    cooking_tools, aldi_verified, ingredients, cook_ahead
                ) VALUES (?, ?, '[]', ?, 540, 38, 35, 24, ?, ?, 1, ?, ?)
            """, (name_clean, diet_tags, prep_time, recipe_steps, tools_json, json.dumps(ing_list), cook_ahead))
            meal_id = cur.lastrowid

        # Schedule dinner for target date (overriding eating_out or unscheduled)
        cur.execute("""
            INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
            VALUES (?, ?, ?, 'scheduled', 0)
            ON CONFLICT(date) DO UPDATE SET
                meal_id = excluded.meal_id,
                meal_name = excluded.meal_name,
                status = 'scheduled',
                poll_sent = 0
        """, (date_str, meal_id, name_clean))
        conn.commit()

    return RedirectResponse(url="/?scheduled=1", status_code=303)


# -------------------------------------------------------------
# 4d. Recipe Upload & Parsing Endpoint (Local SLM Powered)
# -------------------------------------------------------------
@app.post("/api/v1/recipes/upload")
async def upload_recipe(
    file: Optional[UploadFile] = File(None),
    recipe_text: Optional[str] = Form(None),
    schedule_date: Optional[str] = Form(None),
    cook_ahead: Optional[int] = Form(0)
):
    raw_content = ""
    image_filename = None

    if file and file.filename:
        file_bytes = await file.read()
        if file_bytes:
            raw_content, img_name = extract_text_from_file_bytes(file_bytes, file.filename)
            if img_name:
                static_dir = os.path.join(BASE_DIR, "static/recipes")
                os.makedirs(static_dir, exist_ok=True)
                img_path = os.path.join(static_dir, file.filename)
                with open(img_path, "wb") as f_out:
                    f_out.write(file_bytes)
                image_filename = file.filename

    if recipe_text and recipe_text.strip():
        if raw_content:
            raw_content = raw_content + "\n\n" + recipe_text.strip()
        else:
            raw_content = recipe_text.strip()

    if not raw_content and not image_filename:
        return RedirectResponse(url="/?error=empty_recipe", status_code=303)

    # If user pasted an Apple News or recipe web URL directly, resolve its text/JSON-LD first
    if raw_content.startswith(("http://", "https://")) and "\n" not in raw_content:
        try:
            u_resp = requests.get(raw_content, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            u_html = u_resp.text
            if "apple.news" in raw_content:
                m_canon = re.search(r'redirectToUrl\("(https?://[^"]+)"\)', u_html)
                if m_canon:
                    u_html = requests.get(
                        m_canon.group(1),
                        headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
                        timeout=10,
                    ).text
            ld_blocks = [b for b in re.findall(r'<script[^>]+ld\+json[^>]*>(.*?)</script>', u_html, re.S | re.I) if "Recipe" in b]
            if ld_blocks:
                raw_content = ld_blocks[0].strip()
        except Exception as ue:
            logger.warning("URL resolution warning for %s: %s", raw_content, ue)

    # Parse recipe via local engine (On-Device AI / Local SLM with fallback)
    parsed = parse_recipe_input(raw_content)
    if cook_ahead is not None:
        parsed["cook_ahead"] = cook_ahead

    name = parsed.get("name", "Custom Chef Recipe").strip()
    prep_time = int(parsed.get("prep_time_minutes", 25))
    calories = int(parsed.get("calories", 520))
    protein_g = int(parsed.get("protein_g", 38))
    carbs_g = int(parsed.get("carbs_g", 35))
    fat_g = int(parsed.get("fat_g", 22))
    tools = parsed.get("cooking_tools", ["stove"])
    tools_json = json.dumps(tools if isinstance(tools, list) else [str(tools)])
    diet_tags = json.dumps(parsed.get("diet_tags", ["chef-override", "custom"]))
    ingredients_json = json.dumps(parsed.get("ingredients", []))
    recipe_md = parsed.get("recipe_markdown", "1. Cook and enjoy.")
    c_ahead = int(parsed.get("cook_ahead", 0))

    with get_db() as conn:
        cur = conn.cursor()
        existing = cur.execute("SELECT id FROM meal_catalog WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
        if existing:
            meal_id = existing["id"]
            cur.execute("""
                UPDATE meal_catalog SET
                    diet_tags = ?, prep_time_minutes = ?, calories = ?,
                    protein_g = ?, carbs_g = ?, fat_g = ?, recipe_markdown = ?,
                    cooking_tools = ?, aldi_verified = 1, ingredients = ?,
                    cook_ahead = ?, image_filename = COALESCE(?, image_filename)
                WHERE id = ?
            """, (diet_tags, prep_time, calories, protein_g, carbs_g, fat_g, recipe_md, tools_json, ingredients_json, c_ahead, image_filename, meal_id))
        else:
            cur.execute("""
                INSERT INTO meal_catalog (
                    name, diet_tags, excluded_ingredients, prep_time_minutes,
                    calories, protein_g, carbs_g, fat_g, recipe_markdown,
                    cooking_tools, aldi_verified, ingredients, cook_ahead, image_filename
                ) VALUES (?, ?, '[]', ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """, (name, diet_tags, prep_time, calories, protein_g, carbs_g, fat_g, recipe_md, tools_json, ingredients_json, c_ahead, image_filename))
            meal_id = cur.lastrowid

        # If schedule_date provided and valid, schedule it
        if schedule_date and schedule_date.strip() and schedule_date != "none":
            cur.execute("""
                INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                VALUES (?, ?, ?, 'scheduled', 0)
                ON CONFLICT(date) DO UPDATE SET
                    meal_id = excluded.meal_id,
                    meal_name = excluded.meal_name,
                    status = 'scheduled',
                    poll_sent = 0
            """, (schedule_date.strip(), meal_id, name))
        conn.commit()

    return RedirectResponse(url="/?uploaded=1", status_code=303)

# -------------------------------------------------------------
# 5. Web UI for MealPlanner.local (Dashboard)
# -------------------------------------------------------------
def get_tool_meta(tool_key: str):
    meta = {
        "stove": ("🍳", "Stovetop"),
        "oven": ("♨️", "Oven Roast"),
        "grill": ("🥩", "Outdoor Grill"),
        "instant_pot": ("🍲", "Instant Pot"),
        "sous_vide": ("🌡️", "Sous-Vide"),
        "air_fryer": ("💨", "Air Fryer"),
        "sandwich_press": ("🥪", "Sandwich Press"),
        "rice_cooker": ("🍚", "Rice Cooker"),
        "ice_cream_maker": ("❄️", "Ice Cream Maker"),
        "slow_cooker": ("🥘", "Slow Cooker")
    }
    return meta.get(tool_key, ("🍳", "Stovetop"))

def get_weeks_ago_str(last_served: Optional[str]) -> str:
    if not last_served:
        return "✨ New Dish"
    try:
        last_dt = datetime.datetime.strptime(last_served[:10], "%Y-%m-%d").date()
        days = (datetime.date.today() - last_dt).days
        if days <= 0:
            return "Made today"
        elif days < 7:
            return f"{days}d ago"
        elif days < 14:
            return "1 wk ago"
        else:
            return f"{days // 7} wks ago"
    except Exception:
        return "Past favorite"

def generate_sparkline_svg(values, color="#38bdf8", height=45, width=220):
    if not values or len(values) < 2:
        return ""
    min_v, max_v = min(values), max(values)
    span = max_v - min_v if max_v != min_v else 1.0
    pts = []
    step = width / (len(values) - 1)
    for idx, v in enumerate(values):
        x = idx * step
        y = height - 6 - ((v - min_v) / span) * (height - 12)
        pts.append((x, y))
    
    path_d = f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"
    for x, y in pts[1:]:
        path_d += f" L {x:.1f} {y:.1f}"
    fill_d = path_d + f" L {pts[-1][0]:.1f} {height} L {pts[0][0]:.1f} {height} Z"
    
    circles = "".join(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}" />' for x, y in pts[:-1])
    last_pt = pts[-1]
    last_circle = f'<circle cx="{last_pt[0]:.1f}" cy="{last_pt[1]:.1f}" r="4.5" fill="#fff" stroke="{color}" stroke-width="2.5" />'

    clean_id = color.replace("#", "")
    return f"""<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" style="overflow: visible; display: block;">
        <defs>
            <linearGradient id="grad_{clean_id}" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stop-color="{color}" stop-opacity="0.35"/>
                <stop offset="100%" stop-color="{color}" stop-opacity="0.0"/>
            </linearGradient>
        </defs>
        <path d="{fill_d}" fill="url(#grad_{clean_id})" />
        <path d="{path_d}" fill="none" stroke="{color}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" />
        {circles}
        {last_circle}
    </svg>"""

@app.api_route("/", methods=["GET", "POST"], response_class=HTMLResponse)
async def home_dashboard(request: Request, rated: Optional[int] = 0, scheduled: Optional[int] = 0, rethought: Optional[int] = 0, uploaded: Optional[int] = 0, discovered: Optional[int] = 0):
    today = datetime.date.today()
    today_str = today.strftime("%Y-%m-%d")

    rules_for_week = load_rules()
    plan_days = max(1, min(7, int(rules_for_week.get("plan_duration_days", 4) or 4)))

    # Compute active week (defaults to Mon - Thu when plan_duration_days=4)
    if today.weekday() == 6:  # Sunday
        mon = today + datetime.timedelta(days=1)
    else:
        mon = today - datetime.timedelta(days=today.weekday())
    week_dates = [mon + datetime.timedelta(days=i) for i in range(plan_days)]
    week_date_strs = [d.strftime("%Y-%m-%d") for d in week_dates]
    upload_day_options = "".join(f'<option value="{d.strftime("%Y-%m-%d")}">{d.strftime("%A, %b")} {d.day}</option>' for d in week_dates)

    with get_db() as conn:
        cur = conn.cursor()
        all_catalog = [dict(m) for m in cur.execute("SELECT * FROM meal_catalog ORDER BY average_rating DESC, total_ratings DESC, id ASC").fetchall()]
        catalog_by_id = {m["id"]: m for m in all_catalog}

        # Fetch scheduled dinners for Monday - Friday
        week_dinners = {}
        for d_str in week_date_strs:
            row = cur.execute("SELECT * FROM scheduled_dinners WHERE date = ?", (d_str,)).fetchone()
            if row:
                week_dinners[d_str] = dict(row)
            else:
                week_dinners[d_str] = {"date": d_str, "meal_id": None, "meal_name": "Open Dinner", "status": "scheduled"}


        # Fetch Top 10 Leaderboard (Only meals with real family ratings)
        top10_rows = [dict(m) for m in cur.execute("SELECT * FROM meal_catalog WHERE total_ratings > 0 ORDER BY average_rating DESC, total_ratings DESC, times_served DESC, name ASC LIMIT 10").fetchall()]

        # Fetch Manual Grocery Items
        cur.execute("""
            CREATE TABLE IF NOT EXISTS manual_grocery_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item TEXT NOT NULL,
                dept TEXT DEFAULT 'School Lunches & Snacks',
                store TEXT DEFAULT '',
                checked INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        manual_rows = [dict(m) for m in cur.execute("SELECT * FROM manual_grocery_items ORDER BY checked ASC, id ASC").fetchall()]

    rules = load_rules()
    cfg = load_config()
    chef_display = cfg.get("network", {}).get("chef_name") or rules.get("diet", {}).get("chef", "Chef")
    remote_url = cfg.get("network", {}).get("remote_url") or str(request.base_url)
    remote_host = remote_url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0] or "local"
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    ai_stat = hailo.get_telemetry()
    ai_temp = ai_stat.get("temperature", 48.0)
    ai_status_text = f"⚡ On-Device AI Engine ({ai_temp}°C &bull; Tier 1)" if ai_stat.get("online") else "⚡ On-Device AI Engine (Ready)"

    # Build Meals JSON for Instant Modal
    meals_dict_for_js = {}
    for m in all_catalog:
        raw_tools = m["cooking_tools"]
        try:
            tools = json.loads(raw_tools) if isinstance(raw_tools, str) else (raw_tools or ["stove"])
        except Exception:
            tools = ["stove"]
        t_key = tools[0] if tools else "stove"
        t_icon, t_label = get_tool_meta(t_key)
        
        raw_ing = m["ingredients"]
        ing_list = []
        if raw_ing:
            try:
                parsed_ing = json.loads(raw_ing) if isinstance(raw_ing, str) else raw_ing
                for it in (parsed_ing or []):
                    if isinstance(it, dict):
                        ing_list.append(it)
                    elif isinstance(it, str) and it.strip():
                        ing_list.append({"item": it.strip(), "qty": "", "dept": "Produce", "query": it.strip().lower()})
            except Exception:
                pass

        meals_dict_for_js[m["id"]] = {
            "id": m["id"],
            "name": m["name"],
            "prep_time": m.get("prep_time_minutes", 25),
            "cook_ahead": m.get("cook_ahead", 0),
            "calories": m.get("calories", 520),
            "protein_g": m.get("protein_g", 48),
            "carbs_g": m.get("carbs_g", 8),
            "fat_g": m.get("fat_g", 24),
            "average_rating": m.get("average_rating", 0.0),
            "total_ratings": m.get("total_ratings", 0),
            "times_served": m.get("times_served", 0),
            "last_served": m.get("last_served_date") or "",
            "tool_icon": t_icon,
            "tool_label": t_label,
            "tools_str": ", ".join(t.replace("_", " ").title() for t in tools),
            "recipe_markdown": m.get("recipe_markdown") or "Quick seared with healthy seasoning.",
            "ingredients": ing_list
        }

    # Consolidated Weekly Grocery Checklist across Monday-Friday home dinners
    STORE_META = {
        "aldi": {"name": "Aldi", "color": "#38bdf8", "bg": "rgba(56, 189, 248, 0.15)", "border": "rgba(56, 189, 248, 0.4)"},
        "marianos": {"name": "Mariano's", "color": "#c084fc", "bg": "rgba(192, 132, 252, 0.15)", "border": "rgba(192, 132, 252, 0.4)"},
        "jewel": {"name": "Jewel-Osco", "color": "#f87171", "bg": "rgba(248, 113, 113, 0.15)", "border": "rgba(248, 113, 113, 0.4)"},
        "costco": {"name": "Costco", "color": "#fb923c", "bg": "rgba(251, 146, 60, 0.15)", "border": "rgba(251, 146, 60, 0.4)"}
    }
    raw_stores = rules.get("grocery_stores", ["aldi", "marianos", "jewel", "costco"])
    if not raw_stores or not isinstance(raw_stores, list):
        raw_stores = ["aldi", "marianos", "jewel", "costco"]
    selected_stores = [s.lower() for s in raw_stores if s.lower() in STORE_META]
    if not selected_stores:
        selected_stores = ["aldi", "marianos", "jewel", "costco"]

    def assign_store(item_name: str, dept_name: str) -> str:
        """Assigns the item to the best matching store strictly among selected_stores."""
        if len(selected_stores) == 1:
            return STORE_META[selected_stores[0]]["name"]
        
        i_lower = item_name.lower()
        
        # Check Costco
        if "costco" in selected_stores:
            bulk_terms = ["olive oil", "tamari", "jasmine rice", "rice", "salt", "sea salt", "peppercorns", "pepper", "sesame oil", "chestnuts", "bulk", "almond milk", "bulk greens"]
            if any(bt in i_lower for bt in bulk_terms):
                return "Costco"
            if "aldi" not in selected_stores and any(bt in i_lower for bt in ["chicken thighs", "chicken breasts", "flank steak", "ground beef", "ground turkey"]):
                return "Costco"

        # Check Mariano's
        if "marianos" in selected_stores:
            marianos_terms = ["salmon", "cod", "trout", "halibut", "seafood", "bok choy", "rosemary sprigs", "fresh ginger", "fresh rosemary", "thyme", "dill", "specialty"]
            if any(mt in i_lower for mt in marianos_terms):
                return "Mariano's"

        # Check Jewel-Osco
        if "jewel" in selected_stores:
            jewel_terms = ["bread", "panini", "gluten-free bread", "deli", "wrap", "tortilla", "mayonnaise"]
            if any(jt in i_lower for jt in jewel_terms):
                return "Jewel-Osco"

        # Check Aldi
        if "aldi" in selected_stores:
            return "Aldi"

        return STORE_META[selected_stores[0]]["name"]

    # Consolidate and Aggregate Grocery Items Across Scheduled Dinners
    from engine.grocery_aggregator import consolidate_grocery_list

    active_scheduled_meals = []
    for d_str in week_date_strs:
        d_info = week_dinners.get(d_str, {})
        if d_info.get("status") in ("eating_out", "skipped") or not d_info.get("meal_id"):
            continue
        m_id = d_info["meal_id"]
        m_data = catalog_by_id.get(m_id)
        if m_data:
            active_scheduled_meals.append(m_data)

    grocery_res = consolidate_grocery_list(active_scheduled_meals, selected_stores)
    grocery_dept_map = grocery_res["by_department"]
    store_item_counts = {STORE_META[s]["name"]: grocery_res["store_counts"].get(STORE_META[s]["name"], 0) for s in selected_stores}
    total_grocery_items_count = grocery_res["total_count"]

    grocery_cols_html = ""
    dept_icons = {
        "Meat & Poultry": "🥩",
        "Produce": "🥬",
        "Seafood": "🐟",
        "Pantry": "🧂",
        "Dairy & Deli": "🧀",
        "Bakery": "🍞"
    }
    for dept, items in grocery_dept_map.items():
        if not items:
            continue
        d_icon = dept_icons.get(dept, "🛒")
        items_li_parts = []
        for it in items:
            it_name = it["full_display"]
            it_store = it["store"]
            it_query = urllib.parse.quote_plus(it.get("query") or it.get("raw_item") or it_name)
            st_slug = [k for k, v in STORE_META.items() if v["name"].lower() == it_store.lower()]
            st_color = STORE_META[st_slug[0]]["color"] if st_slug else "var(--accent)"
            st_bg = STORE_META[st_slug[0]]["bg"] if st_slug else "rgba(56, 189, 248, 0.15)"
            aldi_link_html = (
                f'<a href="https://www.aldi.us/store/aldi/s?k={it_query}" target="aldi_shop" rel="noopener" '
                f'onclick="const cb=this.closest(\'li\').querySelector(\'input[type=checkbox]\'); if(cb) cb.checked=true;" '
                f'class="no-print" title="Search on Aldi.us in signed-in tab" '
                f'style="font-size: 0.72rem; color: #38bdf8; background: rgba(56,189,248,0.12); border: 1px solid rgba(56,189,248,0.35); padding: 1px 6px; border-radius: 4px; text-decoration: none; font-weight: 600; white-space: nowrap;">↗</a>'
                if it_store.lower() == "aldi" else ""
            )
            items_li_parts.append(
                f'<li class="grocery-item-row" data-store="{it_store}" style="margin-bottom: 7px;">'
                f'<label style="display: flex; align-items: center; justify-content: space-between; gap: 8px; cursor: pointer; font-size: 0.88rem;">'
                f'<span style="display: flex; align-items: center; gap: 8px;">'
                f'<input type="checkbox" style="accent-color: var(--accent); width: 16px; height: 16px;">'
                f'<span class="grocery-item-text">{it_name}</span>'
                f'</span>'
                f'<span style="display: flex; align-items: center; gap: 4px;">'
                f'{aldi_link_html}'
                f'<span class="store-tag" style="font-size: 0.72rem; color: {st_color}; background: {st_bg}; padding: 1px 6px; border-radius: 4px; font-weight: 600; white-space: nowrap;">{it_store}</span>'
                f'</span>'
                f'</label>'
                f'</li>'
            )
        items_li = "".join(items_li_parts)
        grocery_cols_html += f"""
        <div class="grocery-dept-card" style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
            <div class="grocery-dept-title" style="font-weight: 700; color: var(--accent); margin-bottom: 8px; font-size: 0.92rem; border-bottom: 1px solid var(--border); padding-bottom: 4px; display: flex; justify-content: space-between; align-items: center;">
                <span>{d_icon} {dept}</span>
                <span style="font-size: 0.8rem; color: var(--text-dim); font-weight: normal;">({len(items)})</span>
            </div>
            <ul style="list-style: none; padding: 0; margin: 0;">
                {items_li}
            </ul>
        </div>
        """

    # Build Manual Items HTML
    manual_items_parts = []
    for mit in manual_rows:
        m_id = mit["id"]
        m_name = mit["item"]
        m_dept = mit.get("dept") or "School Lunches & Snacks"
        m_store = mit.get("store") or STORE_META[selected_stores[0]]["name"]
        m_chk = mit.get("checked", 0)

        if m_store in store_item_counts:
            store_item_counts[m_store] += 1
        total_grocery_items_count += 1

        chk_attr = "checked" if m_chk else ""
        strike_style = "text-decoration: line-through; opacity: 0.6;" if m_chk else "color: #fff;"

        st_slug = [k for k, v in STORE_META.items() if v["name"].lower() == m_store.lower()]
        st_color = STORE_META[st_slug[0]]["color"] if st_slug else "var(--accent)"
        st_bg = STORE_META[st_slug[0]]["bg"] if st_slug else "rgba(56, 189, 248, 0.15)"

        manual_items_parts.append(
            f'<li class="grocery-item-row" data-store="{m_store}" style="display: flex; justify-content: space-between; align-items: center; background: #0f172a; padding: 8px 10px; border-radius: 6px; border: 1px solid var(--border); margin-bottom: 6px;">'
            f'<label style="display: flex; align-items: center; gap: 8px; cursor: pointer; font-size: 0.88rem; flex: 1;">'
            f'<input type="checkbox" onchange="toggleManualItem({m_id})" {chk_attr} style="accent-color: var(--accent); width: 17px; height: 17px;">'
            f'<span class="grocery-item-text" id="manualItemText-{m_id}" style="{strike_style} font-weight: 500;">{m_name}</span>'
            f'<span style="font-size: 0.72rem; color: #94a3b8; background: #1e293b; padding: 2px 6px; border-radius: 4px;">{m_dept}</span>'
            f'<span class="store-tag" style="font-size: 0.72rem; color: {st_color}; background: {st_bg}; padding: 2px 6px; border-radius: 4px; font-weight: 600;">{m_store}</span>'
            f'</label>'
            f'<button type="button" class="no-print" onclick="deleteManualItem({m_id})" style="background: none; border: none; color: #ef4444; cursor: pointer; padding: 2px 6px; font-size: 0.95rem; opacity: 0.75;" title="Remove this item">✕</button>'
            f'</li>'
        )
    manual_items_html = "".join(manual_items_parts)

    manual_section_html = ""
    if manual_rows:
        manual_section_html = f"""
        <div id="manualGrocerySection" style="background: rgba(16, 185, 129, 0.08); border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 8px; padding: 12px; margin-bottom: 14px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; border-bottom: 1px solid rgba(16, 185, 129, 0.2); padding-bottom: 4px;">
                <div style="font-weight: 700; color: #34d399; font-size: 0.95rem; display: flex; align-items: center; gap: 6px;">
                    🥪 School Lunches & Ad-Hoc Items <span style="font-size: 0.8rem; color: var(--text-dim); font-weight: normal;">({len(manual_rows)} items for this trip)</span>
                </div>
                <button type="button" class="no-print" onclick="clearManualItems()" style="background: none; border: none; color: #f87171; font-size: 0.78rem; cursor: pointer; text-decoration: underline;" title="Remove all temporary one-off items">
                    Clear Trip Items
                </button>
            </div>
            <ul style="list-style: none; padding: 0; margin: 0;">
                {manual_items_html}
            </ul>
        </div>
        """

    # Badges for Targeted Stores
    targeted_store_badges_parts = []
    for s in selected_stores:
        s_meta = STORE_META[s]
        targeted_store_badges_parts.append(
            f'<span class="badge" style="color: {s_meta["color"]}; background: {s_meta["bg"]}; border: 1px solid {s_meta["border"]};">{s_meta["name"]}</span>'
        )
    targeted_store_badges_html = " ".join(targeted_store_badges_parts)

    # Store Filter Pills (if multiple stores selected)
    store_filter_pills_html = ""
    if len(selected_stores) > 1:
        pills = [f'<button type="button" class="store-filter-btn active" onclick="filterByStore(\'all\', this)" style="background: #334155; color: #fff; border: 1px solid #475569; padding: 4px 10px; border-radius: 6px; font-size: 0.78rem; cursor: pointer; font-weight: 600;">All ({total_grocery_items_count})</button>']
        for s in selected_stores:
            s_name = STORE_META[s]["name"]
            s_cnt = store_item_counts.get(s_name, 0)
            s_color = STORE_META[s]["color"]
            s_border = STORE_META[s]["border"]
            pills.append(
                f'<button type="button" class="store-filter-btn" onclick="filterByStore(\'{s_name}\', this)" style="background: #0f172a; color: {s_color}; border: 1px solid {s_border}; padding: 4px 10px; border-radius: 6px; font-size: 0.78rem; cursor: pointer; font-weight: 600;">{s_name} ({s_cnt})</button>'
            )
        pills_str = "".join(pills)
        store_filter_pills_html = f"""
        <div class="no-print" style="display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px; align-items: center;">
            <span style="font-size: 0.78rem; color: var(--text-dim); font-weight: 500;">Filter by Store:</span>
            {pills_str}
        </div>
        """

    # Store dropdown options for manual add form
    store_options_parts = []
    for s in selected_stores:
        s_name = STORE_META[s]["name"]
        store_options_parts.append(f'<option value="{s_name}">{s_name}</option>')
    store_options_html = "".join(store_options_parts)


    # Build Monday - Friday Week Row HTML
    week_cards_html = ""
    for idx, d_obj in enumerate(week_dates):
        d_str = d_obj.strftime("%Y-%m-%d")
        day_name = d_obj.strftime("%A")
        date_short = d_obj.strftime("%b %-d")
        d_info = week_dinners.get(d_str, {})
        status = d_info.get("status", "scheduled")
        meal_id = d_info.get("meal_id")
        
        prev_date = week_date_strs[idx - 1] if idx > 0 else ""
        next_date = week_date_strs[idx + 1] if idx < len(week_date_strs) - 1 else ""

        btn_prev = f'<button type="button" class="btn-swap" onclick="swapDays(\'{d_str}\', \'{prev_date}\')" title="Swap left">◀</button>' if prev_date else '<span style="width:22px;"></span>'
        btn_next = f'<button type="button" class="btn-swap" onclick="swapDays(\'{d_str}\', \'{next_date}\')" title="Swap right">▶</button>' if next_date else '<span style="width:22px;"></span>'

        swap_btns = f"""
        <div style="display: flex; gap: 4px;">
            {btn_prev}
            {btn_next}
        </div>
        """

        if status in ("eating_out", "skipped") or not meal_id:
            week_cards_html += f"""
            <div class="day-col-card eating-out-card" draggable="true" ondragstart="onDragStart(event, '{d_str}')" ondragover="onDragOver(event)" ondragleave="onDragLeave(event)" ondrop="onDrop(event, '{d_str}')" data-date="{d_str}">
                <div class="day-col-header">
                    <div>
                        <span class="drag-handle" title="Drag left/right to swap">⠿</span>
                        <strong style="color: #fb923c;">{day_name}</strong>
                        <div style="font-size: 0.78rem; color: var(--text-dim);">{date_short}</div>
                    </div>
                    {swap_btns}
                </div>
                <div style="padding: 16px 8px; text-align: center; flex: 1; display: flex; flex-direction: column; justify-content: center; align-items: center;">
                    <div style="font-size: 1.8rem; margin-bottom: 6px;">🍽️</div>
                    <div style="font-weight: 700; color: #fb923c; font-size: 0.95rem;">Dining Out</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">Rest Evening • No prep</div>
                </div>
                <div style="border-top: 1px solid var(--border); padding-top: 8px; margin-top: 6px;">
                    <button type="button" class="btn btn-outline" style="width: 100%; padding: 6px; font-size: 0.8rem; min-height: 34px;" onclick="openMealPicker('{d_str}', '{day_name}, {date_short}')">
                        ➕ Cook Home Meal
                    </button>
                </div>
            </div>
            """
        else:
            m = catalog_by_id.get(meal_id, {})
            raw_tools = m.get("cooking_tools", "[\"stove\"]")
            try:
                tools = json.loads(raw_tools) if isinstance(raw_tools, str) else (raw_tools or ["stove"])
            except Exception:
                tools = ["stove"]
            t_key = tools[0] if tools else "stove"
            t_icon, t_label = get_tool_meta(t_key)
            
            cook_ahead = m.get("cook_ahead", 0)
            cook_ahead_badge = '<span class="badge badge-ahead">🧊 Make-Ahead</span>' if cook_ahead else '<span class="badge badge-fresh">🔥 Cook Fresh</span>'
            weeks_str = get_weeks_ago_str(m.get("last_served_date"))
            avg_r = m.get("average_rating", 0.0)
            tot_r = m.get("total_ratings", 0)
            rating_str = f"⭐ {avg_r:.1f} ({tot_r}v)" if tot_r > 0 else "⭐ Unrated"

            week_cards_html += f"""
            <div class="day-col-card" draggable="true" ondragstart="onDragStart(event, '{d_str}')" ondragover="onDragOver(event)" ondragleave="onDragLeave(event)" ondrop="onDrop(event, '{d_str}')" data-date="{d_str}">
                <div class="day-col-header">
                    <div>
                        <span class="drag-handle" title="Drag left/right to swap">⠿</span>
                        <strong style="color: #fff;">{day_name}</strong>
                        <div style="font-size: 0.78rem; color: var(--text-dim);">{date_short}</div>
                    </div>
                    {swap_btns}
                </div>
                
                <div class="day-col-body" onclick="openRecipeModal({m.get('id', 1)})" title="Click to view recipe instructions">
                    <div class="meal-card-title">{m.get('name', 'Dinner')}</div>
                    
                    <div style="display: flex; gap: 4px; flex-wrap: wrap; margin-bottom: 8px;">
                        <span class="badge badge-tool">{t_icon} {t_label}</span>
                        {cook_ahead_badge}
                        <span class="badge badge-prep">⏱️ {m.get('prep_time_minutes', 25)}m</span>
                    </div>

                    <div style="display: flex; justify-content: space-between; font-size: 0.8rem; margin-bottom: 8px; color: var(--text-dim);">
                        <span style="color: #facc15; font-weight: 600;">{rating_str}</span>
                        <span>🕒 {weeks_str}</span>
                    </div>

                    <div class="macro-strip">
                        <span><strong>{m.get('calories', 500)}</strong> kcal</span>
                        <span style="color: var(--accent-green); font-weight: 700;">{m.get('protein_g', 45)}g P</span>
                        <span>{m.get('carbs_g', 10)}g C</span>
                        <span>{m.get('fat_g', 25)}g F</span>
                    </div>
                </div>

                <div class="day-col-footer">
                    <button type="button" class="card-action-btn" onclick="openRecipeModal({m.get('id', 1)})" title="View full recipe">📖</button>
                    <button type="button" class="card-action-btn" onclick="openMealPicker('{d_str}', '{day_name}, {date_short}')" title="Change meal">🔍</button>
                    <form method="POST" action="/api/v1/schedule/skip" style="margin: 0; flex: 1;">
                        <input type="hidden" name="date_str" value="{d_str}">
                        <button type="submit" class="card-action-btn" style="width: 100%; color: #fb923c;" title="Eat out / skip tonight">🍽️ Skip</button>
                    </form>
                </div>
            </div>
            """

    # Build Top 10 Leaderboard HTML
    leaderboard_rows_html = ""
    medals = {1: "🥇 #1", 2: "🥈 #2", 3: "🥉 #3"}
    if not top10_rows:
        leaderboard_rows_html = """
        <tr class="leaderboard-row">
            <td colspan="4" style="text-align: center; padding: 28px 16px; color: var(--text-dim); font-size: 0.92rem; line-height: 1.5;">
                🍽️ <em>No family ratings submitted yet. Dinners will appear here ranked by family score once nightly 7:00 PM SMS reviews are submitted!</em>
            </td>
        </tr>
        """
    else:
        for idx, m in enumerate(top10_rows, 1):
            m_id = m["id"]
            rank_badge = medals.get(idx, f"#{idx}")
            raw_tools = m.get("cooking_tools", "[\"stove\"]")
            try:
                tools = json.loads(raw_tools) if isinstance(raw_tools, str) else (raw_tools or ["stove"])
            except Exception:
                tools = ["stove"]
            t_key = tools[0] if tools else "stove"
            t_icon, t_label = get_tool_meta(t_key)
            ca = m.get("cook_ahead", 0)
            ca_badge = '<span class="badge badge-ahead">🧊 Make-Ahead</span>' if ca else '<span class="badge badge-fresh">🔥 Fresh</span>'
            avg_r = m.get("average_rating", 0.0)
            tot_r = m.get("total_ratings", 0)
            score_display = f"⭐ {avg_r:.1f}/5 ({tot_r}v)" if tot_r > 0 else "⭐ Unrated"
            served_cnt = m.get("times_served", 0)

            leaderboard_rows_html += f"""
            <tr class="leaderboard-row" onclick="openRecipeModal({m_id})">
                <td style="padding: 10px 8px; font-weight: 700; width: 50px; color: var(--accent);">{rank_badge}</td>
                <td style="padding: 10px 8px;">
                    <div style="font-weight: 600; color: #fff; font-size: 0.92rem;">{m['name']}</div>
                    <div style="display: flex; gap: 6px; align-items: center; margin-top: 3px; font-size: 0.78rem; color: var(--text-dim);">
                        <span>{t_icon} {t_label}</span> &bull; 
                        <span>⏱️ {m.get('prep_time_minutes', 25)}m</span> &bull; 
                        {ca_badge}
                    </div>
                </td>
                <td style="padding: 10px 8px; text-align: center;">
                    <div style="color: #facc15; font-weight: 600; font-size: 0.88rem;">{score_display}</div>
                    <div style="font-size: 0.75rem; color: var(--text-dim);">{served_cnt}x served</div>
                </td>
                <td style="padding: 10px 8px; text-align: right;">
                    <div style="font-weight: 600; color: var(--accent-green); font-size: 0.88rem;">{m.get('protein_g', 45)}g P</div>
                    <div style="font-size: 0.75rem; color: var(--text-dim);">{m.get('calories', 500)} kcal</div>
                </td>
                <td style="padding: 10px 8px; text-align: right; width: 85px;">
                    <button type="button" class="btn btn-outline" style="padding: 4px 10px; font-size: 0.78rem; min-height: 28px;" onclick="event.stopPropagation(); openRecipeModal({m_id});">View</button>
                </td>
            </tr>
            """

    # Build Modal Meal Picker Cards
    picker_cards_html = ""
    for m in all_catalog:
        raw_tools = m.get("cooking_tools", "[\"stove\"]")
        try:
            tools = json.loads(raw_tools) if isinstance(raw_tools, str) else (raw_tools or ["stove"])
        except Exception:
            tools = ["stove"]
        t_key = tools[0] if tools else "stove"
        t_icon, t_label = get_tool_meta(t_key)
        ca = m.get("cook_ahead", 0)
        ca_badge = '<span class="badge badge-ahead">🧊 Make-Ahead</span>' if ca else '<span class="badge badge-fresh">🔥 Fresh</span>'

        picker_cards_html += f"""
        <div class="meal-picker-item" data-name="{m['name'].lower()}" data-tools="{t_key}" data-prep="{m.get('prep_time_minutes', 30)}" style="background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-bottom: 10px;">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; gap: 8px;">
                <div style="flex: 1;">
                    <div style="font-weight: 700; font-size: 0.95rem; color: #fff; margin-bottom: 4px;">{m['name']}</div>
                    <div style="display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 6px;">
                        <span class="badge badge-tool">{t_icon} {t_label}</span>
                        {ca_badge}
                        <span class="badge badge-prep">⏱️ {m.get('prep_time_minutes', 25)}m</span>
                        <span class="badge badge-green">💪 {m.get('protein_g', 45)}g P</span>
                        <span class="badge badge-blue">⚡ {m.get('calories', 500)} kcal</span>
                    </div>
                </div>
                <form method="POST" action="/api/v1/schedule/update" style="margin: 0;">
                    <input type="hidden" name="meal_id" value="{m['id']}">
                    <input type="hidden" name="date_str" class="picker-target-date-input" value="{today_str}">
                    <button type="submit" class="btn" style="padding: 8px 14px; font-size: 0.85rem; min-height: 38px;">
                        Select
                    </button>
                </form>
            </div>
        </div>
        """

    # Build Taste Insights & Everyday Recipe Discovery Section (non-blocking cached read)
    insights_data = compute_taste_insights(db_path=DB_PATH, rules_path=RULES_PATH, use_llm=False)
    disc_cache_file = os.path.join(BASE_DIR, "db/discovery_cache.json")
    disc_data = {"recipes": [], "generated_at": "", "pool_scanned": 0, "qualified_count": 0}
    if os.path.exists(disc_cache_file):
        try:
            with open(disc_cache_file, "r", encoding="utf-8") as df:
                disc_data = json.load(df)
        except Exception:
            pass

    for dr in disc_data.get("recipes", []):
        d_key = f"disc_{dr['discovery_id']}"
        d_tools = dr.get("cooking_tools", ["stove"])
        t_icon, t_label = get_tool_meta(d_tools[0] if d_tools else "stove")
        meals_dict_for_js[d_key] = {
            "id": d_key,
            "name": dr["name"],
            "prep_time": dr.get("prep_time_minutes", 25),
            "cook_ahead": dr.get("cook_ahead", 0),
            "calories": dr.get("calories", 500),
            "protein_g": dr.get("protein_g", 40),
            "carbs_g": dr.get("carbs_g", 24),
            "fat_g": dr.get("fat_g", 22),
            "average_rating": 0.0,
            "total_ratings": 0,
            "times_served": 0,
            "last_served": "",
            "tool_icon": t_icon,
            "tool_label": t_label,
            "tools_str": ", ".join(t.replace("_", " ").title() for t in d_tools),
            "recipe_markdown": dr.get("recipe_markdown", ""),
            "ingredients": dr.get("ingredients", []),
        }

    prot_pills = "".join(
        f'<span class="badge badge-blue" style="font-size:0.78rem;">🥩 {p}</span>'
        for p in insights_data.get("preferred_proteins", [])[:3]
    )
    style_pills = "".join(
        f'<span class="badge badge-tool" style="font-size:0.78rem;">✨ {s}</span>'
        for s in insights_data.get("winning_styles", [])[:3]
    )

    disc_cards_html = ""
    for dr in disc_data.get("recipes", [])[:6]:
        d_key = f"disc_{dr['discovery_id']}"
        d_tools = dr.get("cooking_tools", ["stove"])
        t_icon, t_label = get_tool_meta(d_tools[0] if d_tools else "stove")
        swaps = dr.get("swaps") or []
        swap_html = (
            f'<div style="font-size:0.74rem; color:#4ade80; margin-top:4px;">🥗 Low-FODMAP swaps: {", ".join(swaps[:2])}</div>'
            if swaps else
            '<div style="font-size:0.74rem; color:#4ade80; margin-top:4px;">🥗 Everyday staples &bull; Rule compliant</div>'
        )
        ai_badge = '<span class="badge badge-green" style="font-size:0.7rem;"> Apple Intelligence</span>' if dr.get("ai_adapted") else '<span class="badge badge-tool" style="font-size:0.7rem;">⚡ Rule-Adapted</span>'
        disc_cards_html += f"""
        <div style="background:#0f172a; border:1px solid var(--border); border-radius:10px; padding:12px; display:flex; flex-direction:column; justify-content:space-between; gap:8px;">
            <div>
                <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; margin-bottom:6px;">
                    <span class="badge badge-green" style="font-size:0.74rem;">{dr.get('taste_score', 85)}% Match</span>
                    {ai_badge}
                </div>
                <div style="font-weight:700; color:#fff; font-size:0.95rem; margin-bottom:4px;">{dr['name']}</div>
                <div style="font-size:0.76rem; color:var(--text-dim); margin-bottom:6px;">{dr.get('source', 'Everyday Feed')} &bull; {t_icon} {t_label} &bull; ⏱️ {dr.get('prep_time_minutes', 25)}m &bull; 💪 {dr.get('protein_g', 40)}g P</div>
                <div style="font-size:0.76rem; color:#94a3b8;">{" &bull; ".join(dr.get("match_reasons", [])[:2])}</div>
                {swap_html}
            </div>
            <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap; border-top:1px solid var(--border); padding-top:8px;">
                <button type="button" class="card-action-btn" style="flex:0 0 auto; padding:6px 10px;" onclick="openRecipeModal('{d_key}')">📖 Preview</button>
                <form method="POST" action="/api/v1/discover/import" style="margin:0; display:flex; gap:6px; flex:1; align-items:center;">
                    <input type="hidden" name="discovery_id" value="{dr['discovery_id']}">
                    <select name="schedule_date" style="margin:0; padding:5px 8px; font-size:0.78rem !important; min-height:32px; background:#1e293b; border:1px solid #334155; color:#fff; border-radius:6px;">
                        <option value="">Catalog only</option>
                        {upload_day_options}
                    </select>
                    <button type="submit" class="btn" style="padding:6px 10px; min-height:32px; font-size:0.78rem !important; white-space:nowrap;">➕ Import</button>
                </form>
            </div>
        </div>
        """

    if not disc_cards_html:
        disc_cards_html = '<div style="color:var(--text-dim); font-size:0.88rem; padding:12px;">Click <strong>Refresh Discovery</strong> to scan everyday recipe libraries (Budget Bytes &amp; TheMealDB) via Local / Remote AI.</div>'

    discovery_section_html = f"""
                <div class="card no-print" style="margin-bottom: 20px;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 10px;">
                        <div>
                            <h3 style="margin: 0; font-size: 1.1rem; color: #fff;">🧠 Taste Insights &amp; Everyday Recipe Discovery</h3>
                            <div style="color: var(--text-dim); font-size: 0.8rem;">
                                Built from {insights_data.get('ratings_count', 0)} family ratings &amp; {insights_data.get('catalog_count', 0)} catalog recipes &bull; Zero rare/expensive ingredients &bull; Local / Remote AI
                            </div>
                        </div>
                        <form method="POST" action="/api/v1/discover/refresh" style="margin: 0;">
                            <button type="submit" class="btn btn-outline" style="padding: 7px 14px; min-height: 36px; font-size: 0.84rem !important;" onclick="this.innerHTML=' Discovering...'; this.disabled=true; this.form.submit();">🔄 Refresh Discovery</button>
                        </form>
                    </div>
                    <div style="background:#0b1329; border:1px solid var(--border); border-radius:10px; padding:12px; margin-bottom:14px;">
                        <div style="color:#e2e8f0; font-size:0.88rem; line-height:1.45; margin-bottom:8px;">{insights_data.get('ai_summary', '')}</div>
                        <div style="display:flex; gap:6px; flex-wrap:wrap; align-items:center;">
                            {prot_pills}
                            {style_pills}
                            <span class="badge badge-prep" style="font-size:0.78rem;">⏱️ ~{insights_data.get('avg_prep_minutes', 22)}m avg prep</span>
                            <span class="badge badge-green" style="font-size:0.78rem;">🛡️ Rare/Expensive Ingredients Blocked</span>
                        </div>
                    </div>
                    <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 10px;">
                        {disc_cards_html}
                    </div>
                </div>
    """

    # Toast banner
    toast = ""
    if rated:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 16px;">⭐ Rating recorded successfully!</div>'
    elif scheduled:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 16px;">📅 Dinner schedule updated successfully!</div>'
    elif uploaded:
        toast = '<div style="background: linear-gradient(135deg, rgba(74, 222, 128, 0.2) 0%, rgba(30, 41, 59, 0.9) 100%); border-left: 4px solid #4ade80; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center;"><div style="display: flex; align-items: center; gap: 10px;"><span style="font-size: 1.4rem;">📤</span><div><div style="color: #fff; font-weight: 700; font-size: 0.95rem;">Recipe Uploaded & Saved!</div><div style="color: #94a3b8; font-size: 0.82rem;">Successfully parsed via On-Device AI Engine and added to your dinner catalog.</div></div></div><a href="/" style="color: #94a3b8; text-decoration: none; font-size: 1.2rem; padding: 4px 8px;">&times;</a></div>'
    elif discovered:
        toast = '<div style="background: rgba(56, 189, 248, 0.18); border: 1px solid #38bdf8; color: #e0f2fe; padding: 12px; border-radius: 8px; margin-bottom: 16px;">🧠 Recipe discovery refreshed using Taste Insights &amp; Local / Remote AI (rare/expensive ingredients excluded)!</div>'
    elif rethought:
        toast = '<div style="background: linear-gradient(135deg, rgba(56, 189, 248, 0.2) 0%, rgba(30, 41, 59, 0.9) 100%); border-left: 4px solid #38bdf8; border-radius: 8px; padding: 12px 16px; margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center; box-shadow: 0 4px 12px rgba(0,0,0,0.3);"><div style="display: flex; align-items: center; gap: 10px;"><span style="font-size: 1.4rem;">✨</span><div><div style="color: #fff; font-weight: 700; font-size: 0.95rem;">On-Device AI Engine Re-thought the Entire Weekly Menu!</div><div style="color: #94a3b8; font-size: 0.82rem;">Rested recent duplicates. 5 fresh Low-FODMAP dinners scheduled with complete protein rotation (Mon&ndash;Fri).</div></div></div><a href="/" style="color: #94a3b8; text-decoration: none; font-size: 1.2rem; padding: 4px 8px;">&times;</a></div>'

    meals_json_payload = json.dumps(meals_dict_for_js)

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
    <meta name="apple-mobile-web-app-title" content="MealPlanner">
    <meta name="theme-color" content="#10b981">
    <meta name="format-detection" content="telephone=no">
    <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=2">
    <link rel="apple-touch-icon-precomposed" sizes="180x180" href="/apple-touch-icon.png?v=2">
    <link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png?v=2">
    <link rel="icon" type="image/png" sizes="512x512" href="/static/icon-512.png?v=2">
    <link rel="shortcut icon" href="/apple-touch-icon.png?v=2">
    <link rel="manifest" href="/manifest.json?v=2">
    <title>MealPlanner | Biometric & Dinner Ops</title>
    <style>
        :root {{
            --bg: #0b1120;
            --card-bg: #1e293b;
            --text: #f8fafc;
            --text-dim: #94a3b8;
            --accent: #38bdf8;
            --accent-green: #4ade80;
            --accent-orange: #fb923c;
            --accent-purple: #c084fc;
            --border: #334155;
            --sat: env(safe-area-inset-top, 0px);
            --sab: env(safe-area-inset-bottom, 0px);
            --sal: env(safe-area-inset-left, 0px);
            --sar: env(safe-area-inset-right, 0px);
        }}
        * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "Segoe UI", Roboto, sans-serif;
            background: var(--bg);
            color: var(--text);
            margin: 0;
            padding-top: max(12px, var(--sat));
            padding-bottom: calc(75px + var(--sab));
            padding-left: max(14px, var(--sal));
            padding-right: max(14px, var(--sar));
            -webkit-font-smoothing: antialiased;
            touch-action: manipulation;
        }}
        @media (min-width: 1025px) {{
            body {{
                padding-bottom: max(24px, var(--sab));
                padding-left: max(24px, var(--sal));
                padding-right: max(24px, var(--sar));
            }}
        }}
        .container {{ max-width: 1360px; margin: 0 auto; }}
        header.app-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border);
            padding-bottom: 12px;
            margin-bottom: 16px;
            flex-wrap: wrap;
            gap: 10px;
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 12px;
            padding: 16px;
            margin-bottom: 16px;
            box-shadow: 0 4px 16px rgba(0, 0, 0, 0.22);
        }}
        .badge {{
            display: inline-flex;
            align-items: center;
            padding: 2px 7px;
            border-radius: 5px;
            font-size: 0.74rem;
            font-weight: 600;
        }}
        .badge-tool {{ background: #0f172a; border: 1px solid var(--border); color: #cbd5e1; }}
        .badge-ahead {{ background: rgba(56, 189, 248, 0.15); border: 1px solid #38bdf8; color: #38bdf8; }}
        .badge-fresh {{ background: rgba(251, 146, 60, 0.15); border: 1px solid #fb923c; color: #fb923c; }}
        .badge-prep {{ background: #0f172a; border: 1px solid var(--border); color: var(--text-dim); }}
        .badge-green {{ background: rgba(74, 222, 128, 0.15); color: #4ade80; border: 1px solid #4ade80; }}
        .badge-blue {{ background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid #38bdf8; }}

        /* Main Operations Full-Width Layout */
        .dashboard-layout {{
            display: flex;
            flex-direction: column;
            gap: 20px;
        }}

        /* Weekly Menu Row (Monday - Friday) */
        .weekly-row-container {{
            display: grid;
            grid-template-columns: repeat(var(--plan-days, 4), minmax(0, 1fr));
            gap: 10px;
            margin-bottom: 18px;
        }}
        @media (max-width: 1024px) {{
            .weekly-row-container {{
                display: flex;
                overflow-x: auto;
                scroll-snap-type: x mandatory;
                -webkit-overflow-scrolling: touch;
                padding-bottom: 8px;
            }}
            .day-col-card {{
                flex: 0 0 260px;
                scroll-snap-align: start;
            }}
        }}

        .day-col-card {{
            background: #1e293b;
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 12px;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            min-height: 250px;
            transition: transform 0.15s ease, border-color 0.15s ease;
            position: relative;
        }}
        .day-col-card.is-dragging {{
            opacity: 0.4;
            border: 2px dashed var(--accent);
        }}
        .day-col-card.drop-target {{
            border-color: var(--accent);
            background: rgba(56, 189, 248, 0.12);
            transform: scale(1.02);
        }}
        .eating-out-card {{
            border: 1px dashed #fb923c;
            background: rgba(251, 146, 60, 0.05);
        }}
        .day-col-header {{
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
            border-bottom: 1px solid var(--border);
            padding-bottom: 8px;
            margin-bottom: 8px;
        }}
        .drag-handle {{
            cursor: grab;
            color: var(--text-dim);
            font-size: 1.1rem;
            margin-right: 4px;
            user-select: none;
        }}
        .btn-swap {{
            background: #0f172a;
            border: 1px solid var(--border);
            color: var(--accent);
            border-radius: 4px;
            font-size: 0.72rem;
            width: 22px;
            height: 22px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            cursor: pointer;
            padding: 0;
        }}
        .day-col-body {{
            cursor: pointer;
            flex: 1;
        }}
        .meal-card-title {{
            font-weight: 700;
            font-size: 0.92rem;
            color: #fff;
            margin-bottom: 6px;
            line-height: 1.3;
            min-height: 2.5em;
            display: -webkit-box;
            -webkit-line-clamp: 2;
            -webkit-box-orient: vertical;
            overflow: hidden;
        }}
        .meal-card-title:hover {{ color: var(--accent); }}
        .macro-strip {{
            background: #0f172a;
            border-radius: 6px;
            padding: 4px 6px;
            font-size: 0.72rem;
            color: var(--text-dim);
            display: flex;
            justify-content: space-between;
            margin-top: 6px;
        }}
        .day-col-footer {{
            display: flex;
            gap: 6px;
            margin-top: 10px;
            border-top: 1px solid var(--border);
            padding-top: 8px;
        }}
        .card-action-btn {{
            background: #0f172a;
            border: 1px solid var(--border);
            color: var(--text);
            border-radius: 6px;
            padding: 6px;
            font-size: 0.8rem;
            cursor: pointer;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            min-height: 32px;
        }}
        .card-action-btn:active {{ transform: scale(0.96); }}

        /* Print Optimization for Consolidated Grocery List */
        @media screen {{
            .print-only {{ display: none !important; }}
        }}
        @media print {{
            body {{
                background: #ffffff !important;
                color: #000000 !important;
                margin: 0 !important;
                padding: 10px !important;
                font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
            }}
            /* Hide non-grocery elements */
            header.app-header, nav.mobile-nav-bar, .weather-banner, .weekly-row-container, 
            .leaderboard-card, .dashboard-layout > div:nth-child(2),
            .modal-overlay, #recipeModal, #mealPickerModal, #pwaModal,
            .btn-swap, .no-print, form,
            .card:not(#grocery-section) {{
                display: none !important;
            }}
            .dashboard-layout {{
                display: block !important;
            }}
            #grocery-section {{
                background: #ffffff !important;
                border: none !important;
                box-shadow: none !important;
                padding: 0 !important;
                margin: 0 !important;
                width: 100% !important;
            }}
            #grocery-section > div:first-child {{
                display: none !important;
            }}
            .print-only {{
                display: block !important;
            }}
            .grocery-grid {{
                display: grid !important;
                grid-template-columns: repeat(2, 1fr) !important;
                gap: 12px !important;
            }}
            .grocery-dept-card {{
                background: #ffffff !important;
                border: 1px solid #cbd5e1 !important;
                border-radius: 6px !important;
                padding: 10px !important;
                break-inside: avoid;
                page-break-inside: avoid;
            }}
            .grocery-dept-title {{
                color: #0f172a !important;
                border-bottom: 1px solid #94a3b8 !important;
                font-size: 10pt !important;
                font-weight: 700 !important;
            }}
            .grocery-item-text {{
                color: #0f172a !important;
                font-size: 9pt !important;
            }}
            .store-tag {{
                border: 1px solid #94a3b8 !important;
                color: #334155 !important;
                background: #f1f5f9 !important;
                font-size: 7.5pt !important;
                font-weight: 600 !important;
            }}
            #manualGrocerySection {{
                background: #f8fafc !important;
                border: 1px solid #94a3b8 !important;
                border-radius: 6px !important;
                padding: 10px !important;
                margin-bottom: 12px !important;
                break-inside: avoid;
                page-break-inside: avoid;
            }}
            #manualGrocerySection div:first-child {{
                color: #0f172a !important;
                font-weight: 700 !important;
                border-bottom: 1px solid #cbd5e1 !important;
            }}
        }}

        /* Buttons & Forms */
        input, select, textarea, button {{
            font-size: 16px !important;
            font-family: inherit;
            border-radius: 8px;
        }}
        .btn {{
            display: inline-flex;
            align-items: center;
            justify-content: center;
            background: var(--accent);
            color: #0b1120;
            padding: 8px 14px;
            border-radius: 8px;
            text-decoration: none;
            font-weight: 600;
            border: none;
            cursor: pointer;
            min-height: 38px;
            transition: transform 0.1s ease;
            touch-action: manipulation;
        }}
        .btn:active {{ transform: scale(0.97); }}
        .btn-outline {{
            background: transparent;
            border: 1px solid var(--accent);
            color: var(--accent);
        }}
        .btn-pwa {{
            background: linear-gradient(135deg, #38bdf8 0%, #818cf8 100%);
            color: #0b1120;
            font-weight: 700;
            border: none;
            box-shadow: 0 2px 10px rgba(56, 189, 248, 0.35);
        }}

        /* Leaderboard */
        .leaderboard-table {{
            width: 100%;
            border-collapse: collapse;
        }}
        .leaderboard-row {{
            border-bottom: 1px solid var(--border);
            cursor: pointer;
            transition: background 0.15s ease;
        }}
        .leaderboard-row:hover {{ background: rgba(56, 189, 248, 0.05); }}

        /* iOS Bottom Navigation */
        .ios-tab-bar {{
            display: none;
            position: fixed;
            bottom: 0;
            left: 0;
            right: 0;
            height: calc(56px + var(--sab));
            padding-bottom: var(--sab);
            background: rgba(11, 17, 32, 0.92);
            backdrop-filter: blur(20px);
            -webkit-backdrop-filter: blur(20px);
            border-top: 1px solid rgba(255, 255, 255, 0.1);
            z-index: 9999;
            justify-content: space-around;
            align-items: center;
        }}
        @media (max-width: 1024px) {{
            .ios-tab-bar {{ display: flex; }}
            .desktop-nav .btn-hide-mobile {{ display: none !important; }}
        }}
        .tab-item {{
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            color: var(--text-dim);
            text-decoration: none;
            font-size: 0.72rem;
            font-weight: 600;
            padding: 4px 20px;
            border-radius: 8px;
        }}
        .tab-item.active {{ color: var(--accent); }}
        .tab-icon {{ font-size: 1.25rem; margin-bottom: 2px; }}

        /* Modals */
        .modal-overlay {{
            display: none;
            position: fixed;
            top: 0; left: 0; right: 0; bottom: 0;
            background: rgba(0, 0, 0, 0.75);
            backdrop-filter: blur(10px);
            -webkit-backdrop-filter: blur(10px);
            z-index: 10000;
            padding: max(16px, var(--sat)) max(14px, var(--sar)) max(16px, var(--sab)) max(14px, var(--sal));
            overflow-y: auto;
        }}
        .modal-card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 14px;
            max-width: 600px;
            margin: 20px auto;
            padding: 20px;
            box-shadow: 0 10px 40px rgba(0,0,0,0.5);
        }}
        .recipe-modal-card {{
            max-width: 900px !important;
            width: 95%;
            margin: 15px auto;
            padding: 24px;
            border-radius: 18px;
            border: 1px solid #334155;
            box-shadow: 0 25px 60px rgba(0,0,0,0.7);
        }}
        @media (min-width: 768px) {{
            .recipe-modal-card {{
                padding: 30px 36px;
            }}
        }}
        .recipe-font-btn {{
            background: #0f172a;
            border: 1px solid var(--border);
            color: var(--text-dim);
            padding: 6px 12px;
            border-radius: 8px;
            font-size: 0.85rem;
            cursor: pointer;
            transition: all 0.15s ease;
        }}
        .recipe-font-btn:hover, .recipe-font-btn.active {{
            background: #10b981;
            color: #0b1120;
            border-color: #10b981;
            font-weight: 700;
        }}
        .recipe-step-item {{
            background: #0f172a;
            border: 1px solid #334155;
            border-radius: 12px;
            padding: 16px 20px;
            margin-bottom: 12px;
            display: flex;
            gap: 16px;
            align-items: flex-start;
            cursor: pointer;
            transition: all 0.2s ease;
        }}
        .recipe-step-item:hover {{
            border-color: #64748b;
        }}
        .recipe-step-item.step-done {{
            opacity: 0.45;
            background: #0b1120;
            border-color: #1e293b;
        }}
        .recipe-step-item.step-done .step-text {{
            text-decoration: line-through;
        }}
        .step-badge {{
            background: #10b981;
            color: #042f2e;
            font-weight: 800;
            font-size: 1.15rem;
            min-width: 36px;
            height: 36px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            flex-shrink: 0;
            margin-top: 2px;
            box-shadow: 0 2px 8px rgba(16, 185, 129, 0.3);
        }}
        .recipe-step-item.step-done .step-badge {{
            background: #475569;
            color: #94a3b8;
            box-shadow: none;
        }}
        .ingredient-item-row {{
            display: flex;
            gap: 12px;
            align-items: center;
            padding: 8px 10px;
            border-radius: 8px;
            transition: background 0.15s ease;
            cursor: pointer;
        }}
        .ingredient-item-row:hover {{
            background: rgba(255, 255, 255, 0.04);
        }}
        .ingredient-checkbox {{
            width: 22px;
            height: 22px;
            accent-color: #10b981;
            cursor: pointer;
            flex-shrink: 0;
        }}
    </style>
</head>
<body>
    <div class="container">
        <header class="app-header">
            <div>
                <h1 style="font-size: 1.5rem; margin: 0; font-weight: 800; letter-spacing: -0.02em;">🍽️ MealPlanner</h1>
                <div style="color: var(--text-dim); font-size: 0.82rem;">Adaptive Dinner Ops &bull; Mon-Fri Protocol &bull; Chef: {chef_display}</div>
            </div>
            <div class="desktop-nav" style="display: flex; gap: 8px; align-items: center;">
                <span class="badge" style="background: rgba(16, 185, 129, 0.15); border: 1px solid rgba(16, 185, 129, 0.4); color: #10b981; font-weight: 700; font-size: 0.82rem; padding: 6px 12px; border-radius: 9999px; display: inline-flex; align-items: center; gap: 6px;">
                    <span style="display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #10b981; box-shadow: 0 0 8px #10b981;"></span>
                    {ai_status_text}
                </span>
                <button type="button" class="btn btn-pwa" onclick="openPwaModal()">📲 Add to iOS/iPadOS</button>
                <a href="/config" class="btn btn-outline btn-hide-mobile">⚙️ Settings & Tools</a>
            </div>
        </header>

        {toast}

        <!-- 🍂 Autumn Weather & Seasonal Synergy Banner -->
        <div class="card" style="background: linear-gradient(135deg, rgba(251, 146, 60, 0.1) 0%, rgba(30, 41, 59, 1) 100%); border-left: 4px solid #fb923c; padding: 12px 16px; margin-bottom: 16px;">
            <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 6px;">
                <div style="font-weight: 700; color: #fb923c; font-size: 0.95rem; display: flex; align-items: center; gap: 6px;">
                    🍂 Autumn Forecast & Seasonal Dietary Synergy
                </div>
                <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                    <span class="badge" style="background: rgba(251, 146, 60, 0.2); color: #fb923c;">🌡️ 48°F Avg</span>
                    <span class="badge" style="background: rgba(56, 189, 248, 0.2); color: #38bdf8;">🍁 Fall Crisp Evenings</span>
                    <span class="badge" style="background: rgba(74, 222, 128, 0.2); color: #4ade80;">💪 Recovery Demand</span>
                </div>
            </div>
            <div style="color: #cbd5e1; font-size: 0.85rem; line-height: 1.45;">
                Autumn temperatures call for warming, restorative meals. High-protein sears and oven roasts (Lemon Herb Chicken, Flank Steak with charred Bok Choy, Turkey Lettuce Wraps, and Wild Salmon) provide sustained thermogenesis and immune-supporting zinc and omega-3s. Anti-inflammatory ginger and fresh lemon cut cold-weather lethargy with zero FODMAP distress.
            </div>
        </div>

        <!-- Dashboard Main Layout -->
        <div class="dashboard-layout">
                <!-- Weekly Dinner Menu Header -->
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; flex-wrap: wrap; gap: 8px;">
                    <div>
                        <h2 style="font-size: 1.2rem; margin: 0;">📅 Weekly Dinner Menu ({week_dates[0].strftime("%A")} &ndash; {week_dates[-1].strftime("%A")})</h2>
                        <div style="color: var(--text-dim); font-size: 0.8rem;">Drag cards left/right or tap arrows to swap days. Click dish to view recipe.</div>
                    </div>
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <button type="button" class="btn btn-outline" style="border-color: #4ade80; color: #4ade80; font-weight: 700; font-size: 0.85rem; padding: 7px 14px; border-radius: 8px; display: inline-flex; align-items: center; gap: 6px; cursor: pointer;" onclick="openRecipeUploadModal()">
                            📤 Upload Recipe
                        </button>
                        <form method="POST" action="/api/v1/rethink-meals" style="margin: 0;">
                            <button type="submit" class="btn btn-outline" style="border-color: #38bdf8; color: #38bdf8; font-weight: 700; font-size: 0.85rem; padding: 7px 14px; border-radius: 8px; display: inline-flex; align-items: center; gap: 6px; cursor: pointer; transition: all 0.2s ease;" onclick="this.innerHTML='🧠 Rethinking with On-Device AI Engine...'; this.disabled=true; this.form.submit();">
                                ✨ Rethink All Meals
                            </button>
                        </form>
                    </div>
                </div>

                <!-- Monday - Friday Cards Row -->
                <div class="weekly-row-container" style="--plan-days: {plan_days};">
                    {week_cards_html}
                </div>

                <!-- Top 10 Meal Leaderboard -->
                <div class="card" style="margin-bottom: 20px;">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 8px;">
                        <div>
                            <h3 style="margin: 0; font-size: 1.1rem; color: #fff;">🏆 Family Meal Leaderboard (Top 10)</h3>
                            <div style="color: var(--text-dim); font-size: 0.8rem;">Ranked by 7:00 PM family ratings, frequency, and repeat score</div>
                        </div>
                    </div>
                    <div style="overflow-x: auto; -webkit-overflow-scrolling: touch;">
                        <table class="leaderboard-table">
                            <tbody>
                                {leaderboard_rows_html}
                            </tbody>
                        </table>
                    </div>
                </div>

                {discovery_section_html}

                <!-- Consolidated Weekly Grocery Checklist -->
                <div class="card" id="grocery-section">
                    <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; flex-wrap: wrap; gap: 8px;">
                        <div>
                            <h3 style="margin: 0; font-size: 1.1rem; color: #fff;">🛒 Consolidated Weekly Grocery Checklist</h3>
                            <div style="color: var(--text-dim); font-size: 0.8rem;">Aggregated across this week's scheduled home dinners + school lunches</div>
                        </div>
                        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                            <div style="font-size: 0.82rem; color: var(--text-dim); display: flex; align-items: center; gap: 6px;">
                                <span>Targeted:</span>
                                {targeted_store_badges_html}
                            </div>
                            <button type="button" onclick="openAldiQuickShop()" class="no-print" style="display: inline-flex; align-items: center; gap: 6px; background: #0ea5e9; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-size: 0.85rem; font-weight: 600; cursor: pointer; box-shadow: 0 2px 6px rgba(14,165,233,0.3);">
                                🛒 Aldi Quick-Shop
                            </button>
                            <button type="button" onclick="printGroceryList()" class="no-print" style="display: inline-flex; align-items: center; gap: 6px; background: #0284c7; color: white; border: none; padding: 6px 14px; border-radius: 6px; font-size: 0.85rem; font-weight: 600; cursor: pointer; box-shadow: 0 2px 6px rgba(2,132,199,0.3);">
                                🖨️ Print Grocery List
                            </button>
                        </div>
                    </div>

                    <!-- Printable Header (shown ONLY during print) -->
                    <div class="print-only" style="margin-bottom: 14px; border-bottom: 2px solid #000; padding-bottom: 8px;">
                        <h2 style="margin: 0 0 4px 0; font-size: 16pt; color: #000;">🛒 WEEKLY GROCERY & SCHOOL LUNCH CHECKLIST</h2>
                        <div style="font-size: 9pt; color: #475569;">
                            Week of {week_dates[0].strftime("%b %-d")} - {week_dates[-1].strftime("%b %-d, %Y")} &bull; 
                            Targeted Stores: {', '.join(STORE_META[s]['name'] for s in selected_stores)} &bull; 
                            Family Dinners & School Lunches &bull; Chef: {chef_display}
                        </div>
                    </div>

                    {store_filter_pills_html}

                    <!-- Inline Quick Add Form for School Lunches and Ad-Hoc items -->
                    <form id="addManualItemForm" action="/api/v1/grocery/manual/add" method="POST" class="no-print" onsubmit="handleManualAdd(event)" style="margin-bottom: 14px; background: #0b1329; border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
                        <input type="text" name="item" id="newManualItem" placeholder="➕ Add school lunch, snacks, or one-off grocery item..." style="flex: 1; min-width: 220px; background: #0f172a; border: 1px solid var(--border); border-radius: 6px; color: #fff; padding: 8px 12px; font-size: 0.9rem;" required>
                        <select name="dept" style="background: #0f172a; border: 1px solid var(--border); border-radius: 6px; color: #cbd5e1; padding: 8px 10px; font-size: 0.85rem;">
                            <option value="School Lunches & Snacks">🥪 School Lunches & Snacks</option>
                            <option value="Produce">🥬 Produce</option>
                            <option value="Meat & Poultry">🥩 Meat & Poultry</option>
                            <option value="Pantry">🧂 Pantry</option>
                            <option value="Household">📦 Household & Misc</option>
                        </select>
                        <select name="store" style="background: #0f172a; border: 1px solid var(--border); border-radius: 6px; color: #cbd5e1; padding: 8px 10px; font-size: 0.85rem;">
                            {store_options_html}
                        </select>
                        <button type="submit" style="background: #10b981; color: white; border: none; border-radius: 6px; padding: 8px 14px; font-size: 0.88rem; font-weight: 600; cursor: pointer; white-space: nowrap;">
                            Add to Trip
                        </button>
                    </form>

                    {manual_section_html}

                    <div class="grocery-grid" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px;">
                        {grocery_cols_html}
                    </div>
                </div>
        </div>
    </div>

    <!-- 📖 Interactive Recipe Modal (Optimized for iPad & Kitchen Meal Prep) -->
    <div id="recipeModal" class="modal-overlay" onclick="if(event.target===this) closeRecipeModal()">
        <div class="modal-card recipe-modal-card">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 16px; gap: 12px;">
                <div style="flex: 1;">
                    <h2 id="modalRecipeTitle" style="font-size: 1.75rem; margin: 0 0 8px 0; color: #fff; font-weight: 800; line-height: 1.25;">Recipe Name</h2>
                    <div id="modalRecipeBadges" style="display: flex; gap: 8px; flex-wrap: wrap;"></div>
                </div>
                <button type="button" class="btn-swap" style="width: 38px; height: 38px; font-size: 1.3rem; color: #fff; flex-shrink: 0;" onclick="closeRecipeModal()">✕</button>
            </div>

            <!-- Prep Bar & Chef Font Controls -->
            <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 12px; padding: 12px 16px; margin-bottom: 16px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px;">
                <div style="display: flex; align-items: center; gap: 8px;">
                    <span style="font-size: 0.85rem; color: var(--text-dim); font-weight: 600;">👨‍🍳 TEXT SIZE:</span>
                    <button type="button" class="recipe-font-btn" id="fontBtnNormal" onclick="setRecipeFontSize('normal')">Standard</button>
                    <button type="button" class="recipe-font-btn active" id="fontBtnLarge" onclick="setRecipeFontSize('large')">Large (Prep)</button>
                    <button type="button" class="recipe-font-btn" id="fontBtnXL" onclick="setRecipeFontSize('xl')">Extra Large</button>
                </div>
                <button type="button" id="wakeLockBtn" class="recipe-font-btn" onclick="toggleWakeLock()" style="display: flex; align-items: center; gap: 6px;">
                    <span id="wakeLockIcon">☀️</span> <span id="wakeLockText">Keep Screen Awake</span>
                </button>
            </div>

            <!-- Macros Bar -->
            <div id="modalRecipeMacros" style="background: #0f172a; border: 1px solid var(--border); border-radius: 12px; padding: 12px; margin-bottom: 18px; display: flex; justify-content: space-around; text-align: center;"></div>

            <!-- Ingredients -->
            <div style="margin-bottom: 20px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                    <h3 style="margin: 0; font-size: 1.15rem; color: #38bdf8; text-transform: uppercase; letter-spacing: 0.05em; font-weight: 800;">🛒 Ingredients</h3>
                    <span style="font-size: 0.82rem; color: var(--text-dim);">Tap item to check off</span>
                </div>
                <div id="modalRecipeIngredients" style="background: #0f172a; border: 1px solid var(--border); border-radius: 12px; padding: 14px 16px;"></div>
            </div>

            <!-- Preparation Steps -->
            <div style="margin-bottom: 22px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                    <h3 style="margin: 0; font-size: 1.15rem; color: #4ade80; text-transform: uppercase; letter-spacing: 0.05em; font-weight: 800;">👨‍🍳 Preparation & Cooking Instructions</h3>
                    <span style="font-size: 0.82rem; color: var(--text-dim);">Tap step when completed</span>
                </div>
                <div id="modalRecipeInstructions" style="display: flex; flex-direction: column;"></div>
            </div>

            <button type="button" class="btn" style="width: 100%; min-height: 48px; font-size: 1.1rem; font-weight: 700; border-radius: 10px;" onclick="closeRecipeModal()">Done / Close Recipe</button>
        </div>
    </div>

    <!-- 🛒 Aldi Quick-Shop Modal (Opens items directly in your signed-in Aldi tab) -->
    <div id="aldiQuickShopModal" class="modal-overlay" onclick="if(event.target===this) closeAldiQuickShop()">
        <div class="modal-card" style="max-width: 720px;">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 12px; gap: 10px;">
                <div>
                    <h3 style="margin: 0; font-size: 1.25rem; color: #fff; font-weight: 800;">🛒 Aldi Quick-Shop Checklist</h3>
                    <div style="color: var(--text-dim); font-size: 0.82rem; margin-top: 2px;">
                        Click <strong>Search Aldi ↗</strong> to add directly inside your signed-in <code>aldi.us</code> tab, or mark staples <strong>In Pantry</strong> to hide them.
                    </div>
                </div>
                <button type="button" class="btn-swap" style="width: 34px; height: 34px; font-size: 1.15rem; color: #fff; flex-shrink: 0;" onclick="closeAldiQuickShop()">✕</button>
            </div>
            <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center; justify-content: space-between; background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 12px;">
                <span id="aldiProgressBadge" style="font-size: 0.84rem; font-weight: 700; color: #38bdf8;">Loading...</span>
                <div style="display: flex; gap: 6px; flex-wrap: wrap;">
                    <a href="https://www.aldi.us/store/aldi/storefront" target="aldi_shop" rel="noopener" style="display: inline-flex; align-items: center; gap: 4px; background: #0284c7; color: #fff; text-decoration: none; padding: 6px 10px; border-radius: 6px; font-size: 0.8rem; font-weight: 600;">
                        Open Aldi Cart ↗
                    </a>
                    <button type="button" onclick="copyRemainingAldiList()" style="background: #1e293b; color: #e2e8f0; border: 1px solid var(--border); padding: 6px 10px; border-radius: 6px; font-size: 0.8rem; font-weight: 600; cursor: pointer;">
                        📋 Copy Unchecked
                    </button>
                    <button type="button" onclick="resetAldiQuickShop()" style="background: #1e293b; color: #f87171; border: 1px solid rgba(248,113,113,0.35); padding: 6px 10px; border-radius: 6px; font-size: 0.8rem; font-weight: 600; cursor: pointer;">
                        ↺ Reset Checks
                    </button>
                </div>
            </div>
            <div id="aldiQuickShopBody" style="max-height: 62vh; overflow-y: auto; padding-right: 4px;"></div>
        </div>
    </div>

    <!-- 🔍 Instant Search Meal Picker Modal & Chef Override Quick Add -->
    <div id="mealPickerModal" class="modal-overlay" onclick="if(event.target===this) closeMealPicker()">
        <div class="modal-card" style="max-width: 620px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px;">
                <div>
                    <h3 style="margin: 0; font-size: 1.2rem; color: #fff; font-weight: 800;">🍽️ Select or Add Meal</h3>
                    <div style="color: var(--accent); font-size: 0.85rem; font-weight: 600;" id="pickerDateLabel">Target Day</div>
                </div>
                <button type="button" class="btn-swap" style="width: 32px; height: 32px; font-size: 1.1rem; color: #fff;" onclick="closeMealPicker()">✕</button>
            </div>

            <!-- View Switcher: Catalog vs Custom Override vs Upload -->
            <div style="display: flex; gap: 6px; margin-bottom: 12px; background: #0f172a; padding: 4px; border-radius: 10px; border: 1px solid var(--border);">
                <button type="button" id="pickerTabBtnCatalog" class="btn" style="flex: 1; padding: 8px 6px; font-size: 0.82rem; font-weight: 700;" onclick="switchPickerTab('catalog')">🔍 Catalog Meals</button>
                <button type="button" id="pickerTabBtnCustom" class="btn btn-outline" style="flex: 1; padding: 8px 6px; font-size: 0.82rem; font-weight: 700; color: #4ade80; border-color: rgba(74, 222, 128, 0.4);" onclick="switchPickerTab('custom')">➕ Add Custom Dish</button>
                <button type="button" class="btn btn-outline" style="flex: 1; padding: 8px 6px; font-size: 0.82rem; font-weight: 700; color: #38bdf8; border-color: rgba(56, 189, 248, 0.4);" onclick="openRecipeUploadModal(currentPickerTargetDate)">📤 Upload Recipe</button>
            </div>

            <!-- VIEW 1: Catalog Search -->
            <div id="pickerCatalogView">
                <input type="text" id="mealSearchInput" placeholder="Type recipe name, protein (chicken, steak, salmon)..." oninput="filterMealCards(this.value)" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 12px; margin-bottom: 10px; border-radius: 8px; font-size: 0.95rem;">

                <div style="display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 12px;">
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, '')">All</button>
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, 'chicken')">Chicken</button>
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, 'beef')">Beef / Steak</button>
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, 'salmon')">Salmon</button>
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, 'turkey')">Turkey</button>
                    <button type="button" class="badge badge-tool" onclick="applyFilter(this, 'fast')">Fast ≤20m</button>
                </div>

                <div id="noMatchCustomCard" style="display: none; background: #0f172a; border: 1px dashed #4ade80; border-radius: 12px; padding: 16px; text-align: center; margin-bottom: 12px;">
                    <div style="font-weight: 700; color: #fff; margin-bottom: 4px; font-size: 0.95rem;">Dish Not in Catalog?</div>
                    <div style="color: var(--text-dim); font-size: 0.84rem; margin-bottom: 10px;">Schedule <strong id="searchedMealName" style="color: #4ade80;"></strong> as a custom chef override!</div>
                    <button type="button" class="btn" style="background: linear-gradient(135deg, #10b981 0%, #059669 100%); padding: 8px 18px; font-size: 0.88rem; font-weight: 700;" onclick="switchToCustomTab(lastSearchedQuery)">
                        ➕ Quick Add This Dish Now
                    </button>
                </div>

                <div id="pickerListContainer" style="max-height: 52vh; overflow-y: auto;">
                    {picker_cards_html}
                </div>
            </div>

            <!-- VIEW 2: Add Custom Dish (Chef Override) -->
            <div id="pickerCustomView" style="display: none;">
                <div style="background: rgba(74, 222, 128, 0.08); border: 1px solid rgba(74, 222, 128, 0.25); border-radius: 10px; padding: 12px; margin-bottom: 14px;">
                    <div style="font-weight: 700; color: #4ade80; font-size: 0.9rem; margin-bottom: 2px;">👨‍🍳 Chef Override Guarantee</div>
                    <div style="font-size: 0.82rem; color: #cbd5e1; line-height: 1.4;">
                        You can always add and schedule any dinner. No dietary or ingredient restrictions apply to custom additions.
                    </div>
                </div>

                <form method="POST" action="/api/v1/schedule/custom-meal" style="margin: 0;">
                    <input type="hidden" name="date_str" id="customMealDateInput" value="{today_str}">

                    <div style="margin-bottom: 12px;">
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">DISH / RECIPE NAME *</label>
                        <input type="text" name="meal_name" id="customMealNameInput" placeholder="e.g. Roasted Tomato Carrot Garlic Soup with Toasted Cheese" required style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 11px 12px; border-radius: 8px; font-size: 0.95rem;">
                    </div>

                    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px;">
                        <div>
                            <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">PRIMARY COOKING TOOL</label>
                            <select name="cooking_tool" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 10px 12px; border-radius: 8px; font-size: 0.88rem;">
                                <option value="stove">🍳 Stovetop Skillet</option>
                                <option value="oven">♨️ Oven Roast / Bake</option>
                                <option value="air_fryer">💨 Air Fryer</option>
                                <option value="sandwich_press">🥪 Sandwich Press</option>
                                <option value="instant_pot">⚡ Instant Pot</option>
                                <option value="slow_cooker">🍲 Slow Cooker</option>
                                <option value="grill">🔥 Outdoor Grill</option>
                                <option value="no_cook">🥗 No-Cook / Fresh</option>
                            </select>
                        </div>
                        <div>
                            <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">PREP TIME (MINS)</label>
                            <input type="number" name="prep_time" value="25" min="5" max="180" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 10px 12px; border-radius: 8px; font-size: 0.88rem;">
                        </div>
                    </div>

                    <div style="margin-bottom: 12px;">
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">PREP STRATEGY</label>
                        <select name="cook_ahead" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 10px 12px; border-radius: 8px; font-size: 0.88rem;">
                            <option value="0">🔥 Cook Fresh</option>
                            <option value="1">🧊 Make-Ahead / Batch</option>
                        </select>
                    </div>

                    <div style="margin-bottom: 12px;">
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">INGREDIENTS (OPTIONAL, ONE PER LINE)</label>
                        <textarea name="ingredients" rows="3" placeholder="e.g.&#10;2 lbs Roma Tomatoes&#10;3 carrots&#10;6 garlic cloves&#10;Sourdough bread & cheddar" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 10px 12px; border-radius: 8px; font-size: 0.85rem; font-family: inherit;"></textarea>
                    </div>

                    <div style="margin-bottom: 16px;">
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">COOKING NOTES / INSTRUCTIONS (OPTIONAL)</label>
                        <textarea name="notes" rows="3" placeholder="e.g. Roast tomatoes and carrots at 400F for 25 mins, blend with broth until smooth. Press sourdough with cheddar cheese." style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 10px 12px; border-radius: 8px; font-size: 0.85rem; font-family: inherit;"></textarea>
                    </div>

                    <div style="display: flex; gap: 10px;">
                        <button type="button" class="btn btn-outline" style="flex: 1;" onclick="switchPickerTab('catalog')">Back to Catalog</button>
                        <button type="submit" class="btn" style="flex: 2; min-height: 44px; font-weight: 700; background: linear-gradient(135deg, #10b981 0%, #059669 100%);">
                            ➕ Save & Schedule Dinner
                        </button>
                    </div>
                </form>
            </div>
        </div>
    </div>

    <!-- 📤 Recipe Upload & Parsing Modal (Local SLM) -->
    <div id="uploadRecipeModal" class="modal-overlay" onclick="if(event.target===this) closeRecipeUploadModal()">
        <div class="modal-card" style="max-width: 600px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px;">
                <div>
                    <h3 style="margin: 0; font-size: 1.25rem; color: #fff; font-weight: 800;">📤 Upload & Extract Recipe</h3>
                    <div style="color: #4ade80; font-size: 0.84rem; font-weight: 600;">⚡ On-Device AI SLM • Zero Cloud</div>
                </div>
                <button type="button" class="btn-swap" style="width: 32px; height: 32px; font-size: 1.1rem; color: #fff;" onclick="closeRecipeUploadModal()">✕</button>
            </div>

            <!-- Upload Method Tabs: File vs Paste -->
            <div style="display: flex; gap: 8px; margin-bottom: 14px; background: #0f172a; padding: 4px; border-radius: 10px; border: 1px solid var(--border);">
                <button type="button" id="tabBtnFile" class="btn" style="flex: 1; padding: 8px; font-size: 0.85rem; font-weight: 700;" onclick="switchUploadMethod('file')">📁 Upload File (.pdf, .txt, .md, img)</button>
                <button type="button" id="tabBtnPaste" class="btn btn-outline" style="flex: 1; padding: 8px; font-size: 0.85rem; font-weight: 700;" onclick="switchUploadMethod('paste')">📝 Paste Recipe Text</button>
            </div>

            <form method="POST" action="/api/v1/recipes/upload" enctype="multipart/form-data" id="recipeUploadForm" onsubmit="onRecipeUploadSubmit(this)">
                <!-- File Upload Container -->
                <div id="fileUploadContainer" style="margin-bottom: 14px;">
                    <div style="border: 2px dashed #334155; border-radius: 12px; padding: 22px; text-align: center; background: #0b1120; cursor: pointer;" onclick="document.getElementById('recipeFileInput').click()">
                        <div style="font-size: 2.2rem; margin-bottom: 6px;">📄</div>
                        <div style="font-weight: 700; color: #fff; margin-bottom: 4px;" id="uploadFileLabel">Choose file or drag here</div>
                        <div style="font-size: 0.8rem; color: var(--text-dim);">Supports .pdf, .txt, .md, .json, and recipe images (.png, .jpg)</div>
                        <input type="file" name="file" id="recipeFileInput" accept=".txt,.md,.markdown,.json,.pdf,.png,.jpg,.jpeg,.webp" style="display: none;" onchange="handleFileChosen(this)">
                    </div>
                </div>

                <!-- Text Paste Container -->
                <div id="pasteUploadContainer" style="display: none; margin-bottom: 14px;">
                    <textarea name="recipe_text" id="recipePasteInput" rows="7" placeholder="Paste ingredients, recipe instructions, or notes here...&#10;&#10;e.g.&#10;Roasted Tomato Soup&#10;* 2 lbs Roma tomatoes&#10;* 3 carrots&#10;* 6 garlic cloves&#10;1. Roast at 400F...&#10;2. Blend smooth..." style="width: 100%; background: #0b1120; border: 1px solid var(--border); border-radius: 10px; color: #fff; padding: 12px; font-family: inherit; font-size: 0.9rem;"></textarea>
                </div>

                <!-- Scheduling Target Dropdown -->
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 16px;">
                    <div>
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">ASSIGN TO WEEKDAY (OPTIONAL):</label>
                        <select name="schedule_date" id="uploadScheduleDateSelect" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 9px 12px; border-radius: 8px; font-size: 0.88rem;">
                            <option value="">Do Not Schedule (Save to Catalog Only)</option>
                            {upload_day_options}
                        </select>
                    </div>
                    <div>
                        <label style="display: block; font-size: 0.82rem; color: var(--text-dim); margin-bottom: 4px; font-weight: 600;">PREP STRATEGY:</label>
                        <select name="cook_ahead" style="width: 100%; background: #0f172a; border: 1px solid var(--border); color: #fff; padding: 9px 12px; border-radius: 8px; font-size: 0.88rem;">
                            <option value="0">🔥 Cook Fresh</option>
                            <option value="1">🧊 Make-Ahead / Batch</option>
                        </select>
                    </div>
                </div>

                <div style="background: rgba(56, 189, 248, 0.08); border: 1px solid rgba(56, 189, 248, 0.2); border-radius: 8px; padding: 10px 14px; margin-bottom: 16px; display: flex; align-items: center; gap: 10px;">
                    <span style="font-size: 1.2rem;">⚡</span>
                    <span style="font-size: 0.82rem; color: #94a3b8; line-height: 1.4;">
                        Extraction is processed locally by the on-device AI engine. Ingredients are itemized and mapped for weekly grocery shopping.
                    </span>
                </div>

                <div style="display: flex; gap: 10px;">
                    <button type="button" class="btn btn-outline" style="flex: 1;" onclick="closeRecipeUploadModal()">Cancel</button>
                    <button type="submit" id="uploadSubmitBtn" class="btn" style="flex: 2; min-height: 44px; font-weight: 700; background: linear-gradient(135deg, #10b981 0%, #059669 100%);">
                        🚀 Parse & Save Recipe
                    </button>
                </div>
            </form>
        </div>
    </div>

    <!-- 📲 Native iOS & iPadOS Web App Install Modal (Tailscale Remote Mesh) -->
    <div id="pwaModal" class="modal-overlay" onclick="if(event.target===this) closePwaModal()">
        <div class="modal-card" style="max-width: 540px; text-align: center; border-radius: 18px; border: 1px solid #334155;">
            <div style="font-size: 2.2rem; margin-bottom: 6px;">📲</div>
            <h3 style="margin: 0 0 6px 0; font-size: 1.4rem; color: #fff; font-weight: 800;">Add to iOS & iPadOS Desktop</h3>
            <div style="display: inline-flex; align-items: center; gap: 6px; background: rgba(16, 185, 129, 0.15); color: #10b981; border: 1px solid rgba(16, 185, 129, 0.4); padding: 4px 14px; border-radius: 20px; font-size: 0.82rem; font-weight: 700; margin-bottom: 14px;">
                🔒 Remote Mesh Enabled ({remote_host})
            </div>
            <p style="color: var(--text-dim); font-size: 0.88rem; line-height: 1.5; margin-bottom: 18px; text-align: left;">
                Install MealPlanner to your iPhone & iPad desktop routed through your <strong>Tailscale network</strong>. This guarantees seamless access whether you are on home Wi-Fi or away, with direct connectivity to your configured AI engine.
            </p>

            <!-- Option 1: One-Click WebClip Profile Download -->
            <div style="background: #0f172a; border: 1px solid #334155; border-radius: 14px; padding: 16px; text-align: left; margin-bottom: 14px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                    <strong style="color: #38bdf8; font-size: 0.95rem;">⚡ Option 1: One-Tap Profile Install</strong>
                    <span class="badge badge-fresh">Recommended</span>
                </div>
                <p style="color: #cbd5e1; font-size: 0.84rem; margin: 0 0 12px 0; line-height: 1.45;">
                    Downloads an authentic Apple WebClip configuration profile with the custom green icon and Tailscale URL built-in:
                </p>
                <a href="/api/v1/ios-profile" download class="btn" style="display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; min-height: 44px; text-decoration: none; font-weight: 700; font-size: 0.95rem; background: linear-gradient(135deg, #10b981 0%, #059669 100%); color: #042f2e; border-radius: 10px;">
                    📥 Download iOS / iPadOS Profile (.mobileconfig)
                </a>
                <div style="margin-top: 10px; font-size: 0.8rem; color: var(--text-dim); line-height: 1.4;">
                    1. Tap <strong>Download</strong> &rarr; Tap <strong>Allow</strong>.<br>
                    2. Open iPad/iPhone <strong>Settings</strong> &rarr; Tap <strong>Profile Downloaded</strong> (top) &rarr; Tap <strong>Install</strong>.
                </div>
            </div>

            <!-- Option 2: Safari Add to Home Screen via Tailscale -->
            <div style="background: #0f172a; border: 1px solid #334155; border-radius: 14px; padding: 16px; text-align: left; margin-bottom: 14px;">
                <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
                    <strong style="color: #c084fc; font-size: 0.95rem;">🌐 Option 2: Safari 'Add to Home Screen'</strong>
                </div>
                <p style="color: #cbd5e1; font-size: 0.84rem; margin: 0 0 12px 0; line-height: 1.45;">
                    Open the website on its permanent Tailscale IP first, so Safari pins the remote connection:
                </p>
                <a href="{remote_url}" target="_blank" class="btn btn-outline" style="display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; min-height: 42px; text-decoration: none; font-weight: 600; font-size: 0.9rem; margin-bottom: 10px; border-radius: 10px;">
                    🚀 Open {remote_url}
                </a>
                <div style="display: flex; flex-direction: column; gap: 6px; font-size: 0.82rem; color: #cbd5e1;">
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <span style="background: var(--accent); color: #0b1120; font-weight: 800; width: 20px; height: 20px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.75rem;">1</span>
                        <span>In Safari on the Tailscale URL, tap <strong>Share</strong> <strong style="color: var(--accent);">[⎋]</strong>.</span>
                    </div>
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <span style="background: var(--accent); color: #0b1120; font-weight: 800; width: 20px; height: 20px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.75rem;">2</span>
                        <span>Scroll down and tap <strong>Add to Home Screen</strong> <strong style="color: var(--accent);">[+]</strong>.</span>
                    </div>
                    <div style="display: flex; gap: 8px; align-items: center;">
                        <span style="background: var(--accent); color: #0b1120; font-weight: 800; width: 20px; height: 20px; border-radius: 50%; display: flex; align-items: center; justify-content: center; font-size: 0.75rem;">3</span>
                        <span>Tap <strong>Add</strong>. It will pin with the custom green icon!</span>
                    </div>
                </div>
            </div>

            <!-- Direct URL & Copy -->
            <div style="display: flex; gap: 8px; margin-bottom: 16px;">
                <input type="text" id="tailscaleUrlInput" value="{remote_url}" readonly style="flex: 1; background: #0b1120; border: 1px solid var(--border); color: #38bdf8; font-family: monospace; font-size: 0.85rem; padding: 10px 12px; border-radius: 8px;">
                <button type="button" class="btn btn-outline" onclick="copyTailscaleUrl()" style="white-space: nowrap; padding: 0 14px; font-size: 0.85rem;" id="copyTailscaleBtn">📋 Copy Link</button>
            </div>

            <button type="button" class="btn" style="width: 100%; min-height: 44px; font-weight: 700; border-radius: 10px;" onclick="closePwaModal()">Close</button>
        </div>
    </div>

    <!-- iOS Native Bottom Tab Bar -->
    <nav class="ios-tab-bar">
        <a href="/" class="tab-item active">
            <div class="tab-icon">🍽️</div>
            <div class="tab-label">Menu & Ops</div>
        </a>
        <a href="javascript:void(0)" class="tab-item" onclick="openRecipeUploadModal()">
            <div class="tab-icon">📤</div>
            <div class="tab-label">Upload</div>
        </a>
        <a href="javascript:void(0)" class="tab-item" onclick="openPwaModal()">
            <div class="tab-icon">📲</div>
            <div class="tab-label">Install App</div>
        </a>
        <a href="/config" class="tab-item">
            <div class="tab-icon">⚙️</div>
            <div class="tab-label">Settings</div>
        </a>
    </nav>

    <script>
    window.MEALS_DATA = {meals_json_payload};

    // Drag and Drop Swap Handlers
    let draggedDate = null;
    function onDragStart(e, dateStr) {{
        draggedDate = dateStr;
        e.dataTransfer.setData('text/plain', dateStr);
        e.dataTransfer.effectAllowed = 'move';
        e.target.classList.add('is-dragging');
    }}
    function onDragOver(e) {{
        e.preventDefault();
        e.currentTarget.classList.add('drop-target');
    }}
    function onDragLeave(e) {{
        e.currentTarget.classList.remove('drop-target');
    }}
    async function onDrop(e, targetDate) {{
        e.preventDefault();
        e.currentTarget.classList.remove('drop-target');
        document.querySelectorAll('.day-col-card').forEach(c => c.classList.remove('is-dragging'));
        if (draggedDate && draggedDate !== targetDate) {{
            await swapDays(draggedDate, targetDate);
        }}
        draggedDate = null;
    }}

    async function swapDays(dateA, dateB) {{
        if (!dateA || !dateB || dateA === dateB) return;
        const form = new FormData();
        form.append('date_a', dateA);
        form.append('date_b', dateB);
        try {{
            const res = await fetch('/api/v1/schedule/swap', {{ method: 'POST', body: form }});
            if (res.ok) {{
                window.location.reload();
            }}
        }} catch(err) {{
            console.error('Swap failed:', err);
        }}
    }}

    // Modal Recipe Details (Chef & Kitchen Prep Enhanced)
    let currentRecipeFontSize = 'large';
    let wakeLockSentinel = null;

    async function toggleWakeLock() {{
        if ('wakeLock' in navigator) {{
            try {{
                if (wakeLockSentinel) {{
                    await wakeLockSentinel.release();
                    wakeLockSentinel = null;
                    document.getElementById('wakeLockIcon').textContent = '☀️';
                    document.getElementById('wakeLockText').textContent = 'Keep Screen Awake';
                    document.getElementById('wakeLockBtn').classList.remove('active');
                }} else {{
                    wakeLockSentinel = await navigator.wakeLock.request('screen');
                    document.getElementById('wakeLockIcon').textContent = '🔒';
                    document.getElementById('wakeLockText').textContent = 'Screen Awake (Active)';
                    document.getElementById('wakeLockBtn').classList.add('active');
                    wakeLockSentinel.addEventListener('release', () => {{
                        wakeLockSentinel = null;
                        document.getElementById('wakeLockIcon').textContent = '☀️';
                        document.getElementById('wakeLockText').textContent = 'Keep Screen Awake';
                        document.getElementById('wakeLockBtn').classList.remove('active');
                    }});
                }}
            }} catch (err) {{
                console.log('Wake Lock error:', err);
            }}
        }} else {{
            alert('Screen Wake Lock is not supported on this browser version.');
        }}
    }}

    function setRecipeFontSize(size) {{
        currentRecipeFontSize = size;
        ['fontBtnNormal', 'fontBtnLarge', 'fontBtnXL'].forEach(id => {{
            const btn = document.getElementById(id);
            if (btn) btn.classList.remove('active');
        }});
        if (size === 'normal') {{
            document.getElementById('fontBtnNormal').classList.add('active');
            document.documentElement.style.setProperty('--recipe-step-size', '1.05rem');
            document.documentElement.style.setProperty('--recipe-ing-size', '1.0rem');
        }} else if (size === 'xl') {{
            document.getElementById('fontBtnXL').classList.add('active');
            document.documentElement.style.setProperty('--recipe-step-size', '1.45rem');
            document.documentElement.style.setProperty('--recipe-ing-size', '1.25rem');
        }} else {{
            // large (prep default)
            document.getElementById('fontBtnLarge').classList.add('active');
            document.documentElement.style.setProperty('--recipe-step-size', '1.22rem');
            document.documentElement.style.setProperty('--recipe-ing-size', '1.15rem');
        }}
    }}

    function toggleStepDone(el) {{
        el.classList.toggle('step-done');
    }}

    function toggleIngRow(rowEl) {{
        const cb = rowEl.querySelector('input[type="checkbox"]');
        if (cb) {{
            cb.checked = !cb.checked;
            rowEl.style.opacity = cb.checked ? '0.45' : '1.0';
            rowEl.style.textDecoration = cb.checked ? 'line-through' : 'none';
        }}
    }}

    function openRecipeModal(mealId) {{
        const m = window.MEALS_DATA[mealId];
        if (!m) return;

        document.getElementById('modalRecipeTitle').textContent = m.name;
        
        let aheadHtml = m.cook_ahead ? '<span class="badge badge-ahead">🧊 Make-Ahead</span>' : '<span class="badge badge-fresh">🔥 Cook Fresh</span>';
        let ratingHtml = m.total_ratings > 0 ? `<span class="badge badge-green">⭐ ${{m.average_rating.toFixed(1)}}/5 (${{m.total_ratings}} votes)</span>` : '<span class="badge badge-tool">⭐ Unrated</span>';
        document.getElementById('modalRecipeBadges').innerHTML = `
            <span class="badge badge-tool">${{m.tool_icon}} ${{m.tool_label}}</span>
            ${{aheadHtml}}
            <span class="badge badge-prep" style="font-size: 0.95rem; font-weight: 700;">⏱️ ${{m.prep_time}}m prep</span>
            ${{ratingHtml}}
        `;

        document.getElementById('modalRecipeMacros').innerHTML = `
            <div><div style="font-weight:800; color:#38bdf8; font-size:1.25rem;">${{m.calories}}</div><div style="color:var(--text-dim); font-size:0.8rem; font-weight:600;">Calories</div></div>
            <div><div style="font-weight:800; color:#4ade80; font-size:1.25rem;">${{m.protein_g}}g</div><div style="color:var(--text-dim); font-size:0.8rem; font-weight:600;">Protein</div></div>
            <div><div style="font-weight:800; color:#fb923c; font-size:1.25rem;">${{m.carbs_g}}g</div><div style="color:var(--text-dim); font-size:0.8rem; font-weight:600;">Carbs</div></div>
            <div><div style="font-weight:800; color:#c084fc; font-size:1.25rem;">${{m.fat_g}}g</div><div style="color:var(--text-dim); font-size:0.8rem; font-weight:600;">Fat</div></div>
        `;

        let ingHtml = "";
        if (m.ingredients && m.ingredients.length > 0) {{
            ingHtml = '<div style="display:flex; flex-direction:column; gap:6px;">' +
                m.ingredients.map(i => `
                    <div class="ingredient-item-row" onclick="toggleIngRow(this)">
                        <input type="checkbox" class="ingredient-checkbox" onclick="event.stopPropagation(); this.closest('.ingredient-item-row').style.opacity = this.checked ? '0.45' : '1.0'; this.closest('.ingredient-item-row').style.textDecoration = this.checked ? 'line-through' : 'none';">
                        <span style="font-size: var(--recipe-ing-size, 1.15rem); color: #f1f5f9; line-height: 1.4;"><strong style="color: #38bdf8;">${{typeof i === 'string' ? '' : (i.qty || '')}}</strong> ${{typeof i === 'string' ? i : (i.item || '')}}</span>
                    </div>
                `).join('') +
                '</div>';
        }} else {{
            ingHtml = '<div style="color:#cbd5e1; font-size:1.05rem; padding: 6px 0;">Whole Low-FODMAP staple ingredients. Strictly garlic-free, onion-free, dairy-free. No asparagus, cilantro, or pork.</div>';
        }}
        document.getElementById('modalRecipeIngredients').innerHTML = ingHtml;

        let steps = m.recipe_markdown.split('\\n').filter(s => s.trim().length > 0);
        let stepsHtml = steps.map((s, idx) => `
            <div class="recipe-step-item" onclick="toggleStepDone(this)" title="Tap to check off as finished">
                <div class="step-badge">${{idx+1}}</div>
                <div class="step-text" style="font-size: var(--recipe-step-size, 1.22rem); line-height: 1.75; color: #f8fafc; font-weight: 500;">
                    ${{s.replace(/^[0-9]+\\.\\s*/, '')}}
                </div>
            </div>
        `).join('');
        document.getElementById('modalRecipeInstructions').innerHTML = stepsHtml;

        // Apply selected font size
        setRecipeFontSize(currentRecipeFontSize);

        document.getElementById('recipeModal').style.display = 'block';
        document.body.style.overflow = 'hidden';
    }}

    function closeRecipeModal() {{
        document.getElementById('recipeModal').style.display = 'none';
        document.body.style.overflow = 'auto';
    }}

    let currentPickerTargetDate = '{today_str}';
    let lastSearchedQuery = '';

    function switchPickerTab(tab) {{
        const btnCat = document.getElementById('pickerTabBtnCatalog');
        const btnCust = document.getElementById('pickerTabBtnCustom');
        const vCat = document.getElementById('pickerCatalogView');
        const vCust = document.getElementById('pickerCustomView');
        if (tab === 'catalog') {{
            if (btnCat) {{ btnCat.className = 'btn'; btnCat.style.color = '#fff'; }}
            if (btnCust) {{ btnCust.className = 'btn btn-outline'; btnCust.style.color = '#4ade80'; }}
            if (vCat) vCat.style.display = 'block';
            if (vCust) vCust.style.display = 'none';
        }} else {{
            if (btnCust) {{ btnCust.className = 'btn'; btnCust.style.color = '#042f2e'; }}
            if (btnCat) {{ btnCat.className = 'btn btn-outline'; btnCat.style.color = '#cbd5e1'; }}
            if (vCust) vCust.style.display = 'block';
            if (vCat) vCat.style.display = 'none';
        }}
    }}

    function switchToCustomTab(initialName) {{
        switchPickerTab('custom');
        const inp = document.getElementById('customMealNameInput');
        if (inp && initialName) {{
            inp.value = initialName;
            inp.focus();
        }}
    }}

    // Modal Meal Picker
    function openMealPicker(dateStr, label) {{
        currentPickerTargetDate = dateStr;
        document.getElementById('pickerDateLabel').textContent = label;
        document.querySelectorAll('.picker-target-date-input').forEach(inp => inp.value = dateStr);
        const custDateInp = document.getElementById('customMealDateInput');
        if (custDateInp) custDateInp.value = dateStr;
        switchPickerTab('catalog');
        document.getElementById('mealPickerModal').style.display = 'block';
        document.body.style.overflow = 'hidden';
    }}

    function closeMealPicker() {{
        document.getElementById('mealPickerModal').style.display = 'none';
        document.body.style.overflow = 'auto';
    }}

    function filterMealCards(query) {{
        lastSearchedQuery = query.trim();
        const q = query.toLowerCase().trim();
        let matchCount = 0;
        document.querySelectorAll('.meal-picker-item').forEach(item => {{
            const name = item.dataset.name || '';
            const match = (name.includes(q) || q === '');
            item.style.display = match ? 'block' : 'none';
            if (match) matchCount++;
        }});

        const noMatchBox = document.getElementById('noMatchCustomCard');
        const searchedNameEl = document.getElementById('searchedMealName');
        if (noMatchBox) {{
            if (q.length > 1 && matchCount === 0) {{
                if (searchedNameEl) searchedNameEl.textContent = `"${{query}}"`;
                noMatchBox.style.display = 'block';
            }} else {{
                noMatchBox.style.display = 'none';
            }}
        }}
    }}

    function applyFilter(btn, keyword) {{
        document.querySelectorAll('#mealPickerModal .badge').forEach(b => b.style.opacity = '0.7');
        btn.style.opacity = '1.0';
        if (keyword === 'fast') {{
            document.querySelectorAll('.meal-picker-item').forEach(item => {{
                const prep = parseInt(item.dataset.prep || '30', 10);
                item.style.display = prep <= 20 ? 'block' : 'none';
            }});
        }} else {{
            filterMealCards(keyword);
        }}
    }}

    // Recipe Upload Modal Handlers
    function openRecipeUploadModal(prefillDate) {{
        const target = prefillDate || currentPickerTargetDate;
        if (target) {{
            const sel = document.getElementById('uploadScheduleDateSelect');
            if (sel) sel.value = target;
        }}
        document.getElementById('uploadRecipeModal').style.display = 'block';
        document.body.style.overflow = 'hidden';
    }}

    function closeRecipeUploadModal() {{
        document.getElementById('uploadRecipeModal').style.display = 'none';
        document.body.style.overflow = 'auto';
    }}

    function switchUploadMethod(method) {{
        const btnF = document.getElementById('tabBtnFile');
        const btnP = document.getElementById('tabBtnPaste');
        const cF = document.getElementById('fileUploadContainer');
        const cP = document.getElementById('pasteUploadContainer');
        if (method === 'file') {{
            btnF.className = 'btn';
            btnP.className = 'btn btn-outline';
            cF.style.display = 'block';
            cP.style.display = 'none';
        }} else {{
            btnP.className = 'btn';
            btnF.className = 'btn btn-outline';
            cP.style.display = 'block';
            cF.style.display = 'none';
        }}
    }}

    function handleFileChosen(input) {{
        if (input.files && input.files[0]) {{
            const f = input.files[0];
            document.getElementById('uploadFileLabel').textContent = 'Selected: ' + f.name + ' (' + (f.size / 1024).toFixed(1) + ' KB)';
        }}
    }}

    function onRecipeUploadSubmit(form) {{
        const btn = document.getElementById('uploadSubmitBtn');
        if (btn) {{
            btn.disabled = true;
            btn.innerHTML = '⚡ Parsing with On-Device AI Engine...';
        }}
    }}

    // PWA Modal
    function openPwaModal() {{
        document.getElementById('pwaModal').style.display = 'block';
        document.body.style.overflow = 'hidden';
    }}
    function closePwaModal() {{
        document.getElementById('pwaModal').style.display = 'none';
        document.body.style.overflow = 'auto';
    }}
    function copyTailscaleUrl() {{
        const inp = document.getElementById('tailscaleUrlInput');
        if (inp) {{
            inp.select();
            navigator.clipboard.writeText(inp.value).then(() => {{
                const btn = document.getElementById('copyTailscaleBtn');
                btn.textContent = '✅ Copied!';
                setTimeout(() => {{ btn.textContent = '📋 Copy Link'; }}, 2000);
            }}).catch(() => {{
                alert('Copied Tailscale Link: ' + inp.value);
            }});
        }}
    }}
    if (new URLSearchParams(window.location.search).get('install') === '1') {{
        window.addEventListener('DOMContentLoaded', openPwaModal);
    }}

    // Grocery Print & Store Filter & Manual Item Handlers
    function printGroceryList() {{
        window.print();
    }}

    function filterByStore(storeName, btnEl) {{
        document.querySelectorAll('.store-filter-btn').forEach(b => {{
            b.style.background = '#0f172a';
            b.classList.remove('active');
        }});
        if (btnEl) {{
            btnEl.style.background = '#334155';
            btnEl.classList.add('active');
        }}
        document.querySelectorAll('.grocery-item-row').forEach(row => {{
            const itemStore = row.dataset.store || '';
            if (storeName === 'all' || itemStore.toLowerCase() === storeName.toLowerCase()) {{
                row.style.display = 'flex';
            }} else {{
                row.style.display = 'none';
            }}
        }});
    }}

    async function handleManualAdd(e) {{
        e.preventDefault();
        const input = document.getElementById('newManualItem');
        const itemVal = input.value.trim();
        if (!itemVal) return;
        const form = document.getElementById('addManualItemForm');
        const formData = new FormData(form);
        try {{
            const res = await fetch('/api/v1/grocery/manual/add', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{
                    item: itemVal,
                    dept: formData.get('dept') || 'School Lunches & Snacks',
                    store: formData.get('store') || ''
                }})
            }});
            if (res.ok) {{
                window.location.hash = 'grocery-section';
                window.location.reload();
            }}
        }} catch(err) {{
            console.error('Failed to add manual grocery item:', err);
            form.submit();
        }}
    }}

    async function toggleManualItem(id) {{
        try {{
            const res = await fetch('/api/v1/grocery/manual/toggle', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ id: id }})
            }});
            const data = await res.json();
            const textEl = document.getElementById(`manualItemText-${{id}}`);
            if (textEl && data.checked !== undefined) {{
                if (data.checked) {{
                    textEl.style.textDecoration = 'line-through';
                    textEl.style.opacity = '0.6';
                }} else {{
                    textEl.style.textDecoration = 'none';
                    textEl.style.opacity = '1.0';
                }}
            }}
        }} catch(err) {{
            console.error('Toggle manual item failed:', err);
        }}
    }}

    async function deleteManualItem(id) {{
        try {{
            const res = await fetch('/api/v1/grocery/manual/delete', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ id: id }})
            }});
            if (res.ok) {{
                window.location.hash = 'grocery-section';
                window.location.reload();
            }}
        }} catch(err) {{
            console.error('Delete manual item failed:', err);
        }}
    }}

    async function clearManualItems() {{
        if (!confirm('Clear all school lunches and temporary ad-hoc items for this shopping trip?')) return;
        try {{
            const res = await fetch('/api/v1/grocery/manual/clear', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }}
            }});
            if (res.ok) {{
                window.location.hash = 'grocery-section';
                window.location.reload();
            }}
        }} catch(err) {{
            console.error('Clear manual items failed:', err);
        }}
    }}

    // Aldi Quick-Shop Modal & Pantry Filtering
    const ALDI_CHECKED_KEY = 'aldi_quickshop_checked_v1';
    let aldiPreviewData = {{ to_buy: [], skipped_pantry: [] }};

    function getAldiCheckedMap() {{
        try {{ return JSON.parse(localStorage.getItem(ALDI_CHECKED_KEY) || '{{}}'); }}
        catch(e) {{ return {{}}; }}
    }}

    function saveAldiCheckedMap(m) {{
        try {{ localStorage.setItem(ALDI_CHECKED_KEY, JSON.stringify(m)); }} catch(e) {{}}
    }}

    function escapeAldiHtml(str) {{
        return String(str || '').replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
    }}

    async function openAldiQuickShop() {{
        const modal = document.getElementById('aldiQuickShopModal');
        const body = document.getElementById('aldiQuickShopBody');
        modal.style.display = 'flex';
        body.innerHTML = '<div style="padding: 20px; text-align: center; color: var(--text-dim);">Loading consolidated Aldi list...</div>';
        await loadAldiQuickShop();
    }}

    function closeAldiQuickShop() {{
        document.getElementById('aldiQuickShopModal').style.display = 'none';
    }}

    async function loadAldiQuickShop() {{
        try {{
            const res = await fetch('/api/v1/grocery/aldi/preview');
            aldiPreviewData = await res.json();
            renderAldiQuickShop();
        }} catch(err) {{
            document.getElementById('aldiQuickShopBody').innerHTML = '<div style="color: #f87171; padding: 12px;">Failed to load Aldi preview.</div>';
        }}
    }}

    function updateAldiProgress() {{
        const items = aldiPreviewData.to_buy || [];
        const checked = getAldiCheckedMap();
        const done = items.filter(it => checked[(it.query || it.name || '').toLowerCase()]).length;
        const badge = document.getElementById('aldiProgressBadge');
        if (badge) {{
            badge.textContent = `${{done}} / ${{items.length}} Shopped (${{(aldiPreviewData.skipped_pantry || []).length}} skipped in pantry)`;
        }}
    }}

    function toggleAldiIdx(idx, checkedVal) {{
        const it = (aldiPreviewData.to_buy || [])[idx];
        if (!it) return;
        const key = (it.query || it.name || '').toLowerCase();
        const m = getAldiCheckedMap();
        if (checkedVal) m[key] = true; else delete m[key];
        saveAldiCheckedMap(m);
        renderAldiQuickShop();
    }}

    function markAldiIdx(idx) {{
        const it = (aldiPreviewData.to_buy || [])[idx];
        if (!it) return;
        const key = (it.query || it.name || '').toLowerCase();
        const m = getAldiCheckedMap();
        m[key] = true;
        saveAldiCheckedMap(m);
        setTimeout(renderAldiQuickShop, 120);
    }}

    async function setAldiPantryStock(itemName, inStock) {{
        try {{
            await fetch('/api/v1/grocery/pantry', {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{ item_name: itemName, in_stock: inStock }})
            }});
            await loadAldiQuickShop();
        }} catch(err) {{
            console.error('Pantry update failed:', err);
        }}
    }}

    function markPantryIdx(idx) {{
        const it = (aldiPreviewData.to_buy || [])[idx];
        if (!it) return;
        setAldiPantryStock(it.raw_item || it.name, 1);
    }}

    function restorePantryIdx(idx) {{
        const name = (aldiPreviewData.skipped_pantry || [])[idx];
        if (!name) return;
        setAldiPantryStock(name, 0);
    }}

    function resetAldiQuickShop() {{
        saveAldiCheckedMap({{}});
        renderAldiQuickShop();
    }}

    async function copyRemainingAldiList() {{
        const items = aldiPreviewData.to_buy || [];
        const checked = getAldiCheckedMap();
        const remaining = items.filter(it => !checked[(it.query || it.name || '').toLowerCase()]).map(it => it.name);
        const text = remaining.join('\\n');
        try {{
            await navigator.clipboard.writeText(text);
            const badge = document.getElementById('aldiProgressBadge');
            if (badge) badge.textContent = `Copied ${{remaining.length}} unchecked items to clipboard!`;
        }} catch(e) {{
            prompt('Copy Aldi list:', text);
        }}
    }}

    function renderAldiQuickShop() {{
        const body = document.getElementById('aldiQuickShopBody');
        const items = aldiPreviewData.to_buy || [];
        const skipped = aldiPreviewData.skipped_pantry || [];
        const checked = getAldiCheckedMap();
        updateAldiProgress();

        if (!items.length) {{
            body.innerHTML = '<div style="padding: 16px; text-align: center; color: #4ade80;">Everything is either already in your pantry or no dinners are scheduled.</div>';
        }} else {{
            const rowsHtml = items.map((it, idx) => {{
                const key = (it.query || it.name || '').toLowerCase();
                const isDone = !!checked[key];
                const rawItem = it.raw_item || it.name;
                const qEnc = encodeURIComponent(it.query || rawItem);
                return `
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 10px; background: #0f172a; border: 1px solid ${{isDone ? 'rgba(74,222,128,0.45)' : 'var(--border)'}}; border-radius: 8px; padding: 9px 11px; margin-bottom: 7px; opacity: ${{isDone ? '0.68' : '1'}};">
                    <label style="display: flex; align-items: flex-start; gap: 9px; cursor: pointer; flex: 1; min-width: 0;">
                        <input type="checkbox" ${{isDone ? 'checked' : ''}} onchange="toggleAldiIdx(${{idx}}, this.checked)" style="accent-color: #38bdf8; width: 17px; height: 17px; margin-top: 2px; flex-shrink: 0;">
                        <div style="min-width: 0;">
                            <div style="font-size: 0.9rem; font-weight: 600; color: #fff; text-decoration: ${{isDone ? 'line-through' : 'none'}};">${{escapeAldiHtml(it.name)}}</div>
                            <div style="font-size: 0.74rem; color: var(--text-dim); margin-top: 2px;">${{escapeAldiHtml(it.dept)}} &bull; ${{escapeAldiHtml(it.meal)}}</div>
                        </div>
                    </label>
                    <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0;">
                        <button type="button" onclick="markPantryIdx(${{idx}})" title="Mark already stocked in pantry" style="background: #1e293b; color: #94a3b8; border: 1px solid var(--border); padding: 5px 8px; border-radius: 6px; font-size: 0.74rem; cursor: pointer;">
                            In Pantry
                        </button>
                        <a href="https://www.aldi.us/store/aldi/s?k=${{qEnc}}" target="aldi_shop" rel="noopener" onclick="markAldiIdx(${{idx}})" style="display: inline-flex; align-items: center; gap: 4px; background: ${{isDone ? '#166534' : '#0284c7'}}; color: #fff; text-decoration: none; padding: 5px 10px; border-radius: 6px; font-size: 0.78rem; font-weight: 600;">
                            ${{isDone ? 'Opened ✓' : 'Search Aldi ↗'}}
                        </a>
                    </div>
                </div>`;
            }}).join('');
            body.innerHTML = rowsHtml;
        }}

        if (skipped.length) {{
            const skippedHtml = skipped.map((name, idx) => `
                <span style="display: inline-flex; align-items: center; gap: 6px; background: #1e293b; color: #cbd5e1; border: 1px solid var(--border); padding: 3px 8px; border-radius: 999px; font-size: 0.76rem;">
                    ${{escapeAldiHtml(name)}}
                    <button type="button" onclick="restorePantryIdx(${{idx}})" title="Move back to buy list" style="background: none; border: none; color: #38bdf8; cursor: pointer; font-weight: 700; padding: 0;">+</button>
                </span>`).join(' ');
            body.innerHTML += `
                <div style="margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border);">
                    <div style="font-size: 0.78rem; color: var(--text-dim); margin-bottom: 6px; font-weight: 600;">Skipped (Already In Pantry &mdash; click + to restore):</div>
                    <div style="display: flex; flex-wrap: wrap; gap: 6px;">${{skippedHtml}}</div>
                </div>`;
        }}
    }}
    </script>
</body>
</html>"""
    return HTMLResponse(content=html)

# Redirect old /rank to dashboard since website voting is removed
@app.get("/rank")
@app.post("/rank")
async def rank_redirect():
    return RedirectResponse(url="/", status_code=303)

# -------------------------------------------------------------
# Manual Grocery Items Endpoints (School Lunches, Ad-Hoc Items)
# -------------------------------------------------------------
@app.post("/api/v1/grocery/manual/add")
async def add_manual_grocery(request: Request):
    content_type = request.headers.get("content-type", "")
    item = ""
    dept = "School Lunches & Snacks"
    store = ""
    if "application/json" in content_type:
        try:
            body = await request.json()
            item = body.get("item", "").strip()
            dept = body.get("dept", "School Lunches & Snacks").strip()
            store = body.get("store", "").strip()
        except Exception:
            pass
    else:
        form = await request.form()
        item = form.get("item", "").strip()
        dept = form.get("dept", "School Lunches & Snacks").strip()
        store = form.get("store", "").strip()
    
    if item:
        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("""
                CREATE TABLE IF NOT EXISTS manual_grocery_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item TEXT NOT NULL,
                    dept TEXT DEFAULT 'School Lunches & Snacks',
                    store TEXT DEFAULT '',
                    checked INTEGER DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute(
                "INSERT INTO manual_grocery_items (item, dept, store) VALUES (?, ?, ?)",
                (item, dept or "School Lunches & Snacks", store or "")
            )
            conn.commit()
            new_id = cur.lastrowid
            
        if "application/json" in content_type:
            return {"status": "ok", "id": new_id, "item": item, "dept": dept, "store": store}
            
    return RedirectResponse(url="/#grocery-section", status_code=303)

@app.post("/api/v1/grocery/manual/toggle")
async def toggle_manual_grocery(request: Request):
    content_type = request.headers.get("content-type", "")
    item_id = None
    if "application/json" in content_type:
        try:
            body = await request.json()
            item_id = body.get("id")
        except Exception:
            pass
    else:
        form = await request.form()
        item_id = form.get("id")
        
    if item_id:
        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("UPDATE manual_grocery_items SET checked = 1 - checked WHERE id = ?", (item_id,))
            conn.commit()
            row = cur.execute("SELECT checked FROM manual_grocery_items WHERE id = ?", (item_id,)).fetchone()
            new_checked = row[0] if row else 0
            
        if "application/json" in content_type:
            return {"status": "ok", "id": item_id, "checked": new_checked}
            
    return RedirectResponse(url="/#grocery-section", status_code=303)

@app.post("/api/v1/grocery/manual/delete")
async def delete_manual_grocery(request: Request):
    content_type = request.headers.get("content-type", "")
    item_id = None
    if "application/json" in content_type:
        try:
            body = await request.json()
            item_id = body.get("id")
        except Exception:
            pass
    else:
        form = await request.form()
        item_id = form.get("id")
        
    if item_id:
        with sqlite3.connect(DB_PATH) as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM manual_grocery_items WHERE id = ?", (item_id,))
            conn.commit()
            
        if "application/json" in content_type:
            return {"status": "ok", "deleted": item_id}
            
    return RedirectResponse(url="/#grocery-section", status_code=303)

@app.post("/api/v1/grocery/manual/clear")
async def clear_manual_grocery(request: Request):
    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM manual_grocery_items")
        conn.commit()
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        return {"status": "ok", "cleared": True}
    return RedirectResponse(url="/#grocery-section", status_code=303)

# -------------------------------------------------------------
# 7. Configuration & Engine Management UI (/config)
# -------------------------------------------------------------
def normalize_contact(raw: str):
    clean = raw.strip()
    if clean.startswith("iMessage;-;"):
        clean = clean[len("iMessage;-;"):]
    if "@" in clean:
        contact = clean.lower()
    else:
        digits = re.sub(r"[^\d+]", "", clean)
        if digits.startswith("+"):
            contact = digits
        elif len(digits) == 10:
            contact = f"+1{digits}"
        elif len(digits) == 11 and digits.startswith("1"):
            contact = f"+{digits}"
        else:
            contact = digits or clean
    guid = f"iMessage;-;{contact}"
    return contact, guid

@app.get("/config", response_class=HTMLResponse)
async def config_ui(
    saved: Optional[int] = 0,
    recipient_added: Optional[int] = 0,
    recipient_removed: Optional[int] = 0,
    calendar_saved: Optional[int] = 0
):
    rules = load_rules()
    cfg = load_config()
    chef_display = cfg.get("network", {}).get("chef_name") or rules.get("diet", {}).get("chef", "Chef")
    remote_url = cfg.get("network", {}).get("remote_url") or str(request.base_url)
    remote_host = remote_url.replace("https://", "").replace("http://", "").split("/")[0].split(":")[0] or "local"
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    ai_stat = hailo.get_telemetry()
    ai_temp = ai_stat.get("temperature", 48.0)
    ai_status_text = f"⚡ On-Device AI Engine ({ai_temp}°C &bull; Tier 1)" if ai_stat.get("online") else "⚡ On-Device AI Engine (Ready)"
    diet = rules.get("diet", {})
    exclusions_str = ", ".join(rules.get("exclusions", []))
    max_prep = diet.get("max_prep_minutes", 30)
    chef = cfg.get("network", {}).get("chef_name") or diet.get("chef", "Chef")
    prep_window = rules.get("schedule_prep", {})
    prep_start = prep_window.get("default_prep_start", "17:30")
    dinner_target = prep_window.get("dinner_target", "18:00")
    plan_days = rules.get("plan_duration_days", 4)
    diet_type = diet.get("type", "low-fodmap")
    active_tools = rules.get("cooking_tools", ["stove", "oven", "grill", "instant_pot", "sous_vide", "air_fryer", "sandwich_press", "rice_cooker", "ice_cream_maker"])
    active_stores = rules.get("grocery_stores", ["aldi", "marianos", "jewel", "costco"])
    meal_prefs = rules.get("meal_preferences", "High protein dinner target, extra ginger & lemon on fish, crispy chicken thighs, low carb vegetables only.")

    tool_labels = {
        "stove": "Stove Top / Range",
        "oven": "Oven / Roasting",
        "grill": "Outdoor BBQ Grill",
        "instant_pot": "Instant Pot / Pressure Cooker",
        "sous_vide": "Sous-Vide Precision Cooker",
        "air_fryer": "Air Fryer",
        "sandwich_press": "Sandwich Press / Panini Maker",
        "rice_cooker": "Rice Cooker",
        "ice_cream_maker": "Ice Cream Maker",
        "slow_cooker": "Slow Cooker / Crock-Pot"
    }

    tools_html = ""
    for t_key, t_label in tool_labels.items():
        is_chk = "checked" if t_key in active_tools else ""
        tools_html += f"""
        <label class="checkbox-label" style="background: #0f172a; padding: 10px; border-radius: 6px; border: 1px solid #334155; display: flex; align-items: center; gap: 8px;">
            <input type="checkbox" name="tools" value="{t_key}" {is_chk} style="accent-color: var(--accent);"> {t_label}
        </label>
        """

    store_labels = {
        "aldi": ("🛒 Aldi US", "Core staples, grass-fed beef, wild salmon, organic produce"),
        "marianos": ("🛒 Mariano's", "Fresh seafood counters, specialty butcher cuts, organic greens"),
        "jewel": ("🛒 Jewel-Osco", "Full-line grocery, local poultry, pantry staples"),
        "costco": ("🛒 Costco Wholesale", "Bulk lean proteins, salmon fillets, bulk olive oil & pantry")
    }
    active_stores_str = ", ".join(store_labels[s][0].replace("🛒 ", "") for s in active_stores if s in store_labels) or "Aldi, Mariano's, Jewel, Costco"

    stores_html = ""
    for s_key, (s_title, s_desc) in store_labels.items():
        is_chk = "checked" if s_key in active_stores else ""
        stores_html += f"""
        <label style="background: #0f172a; padding: 12px; border-radius: 8px; border: 1px solid var(--border); display: flex; align-items: flex-start; gap: 10px; cursor: pointer;">
            <input type="checkbox" name="stores" value="{s_key}" {is_chk} style="accent-color: var(--accent); margin-top: 3px;">
            <div>
                <strong style="color: #fff; font-size: 0.95rem;">{s_title}</strong>
                <div style="font-size: 0.8rem; color: var(--text-dim); margin-top: 2px;">{s_desc}</div>
            </div>
        </label>
        """

    toast = ""
    if saved:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 20px;">✅ Configuration updated successfully!</div>'
    elif calendar_saved:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 20px;">📅 Family calendar feed saved and synced successfully!</div>'
    elif recipient_added:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 20px;">👤 Family recipient added successfully!</div>'
    elif recipient_removed:
        toast = '<div style="background: rgba(74, 222, 128, 0.2); border: 1px solid #4ade80; color: #4ade80; padding: 12px; border-radius: 8px; margin-bottom: 20px;">🗑️ Family recipient removed successfully.</div>'

    # Calendar feed status
    cal_feed_url = cfg.get("calendar", {}).get("feed_url", "")
    if cal_feed_url:
        masked_cal = cal_feed_url[:30] + "..." if len(cal_feed_url) > 33 else cal_feed_url
        cal_status = f'<span style="color: #4ade80; font-weight: 600;">Active & Synced</span> (<code>{masked_cal}</code>)'
    else:
        cal_status = '<span style="color: #fb923c; font-weight: 600;">Not Connected</span> (Paste your iCloud / Apple / Google Calendar link below)'

    # Family recipients table rows
    family_list = cfg.get("family_recipients", [])
    recipients_rows = ""
    for f in family_list:
        if isinstance(f, dict):
            r_name = f.get("name", "Family Member")
            r_guid = f.get("guid", "")
            r_contact = f.get("contact", "")
            if not r_contact and r_guid:
                r_contact = r_guid.replace("iMessage;-;", "")

            recipients_rows += f"""
            <tr style="border-bottom: 1px solid var(--border);">
                <td style="padding: 12px 10px;"><strong>{r_name}</strong></td>
                <td style="padding: 12px 10px;"><code style="background: #0f172a; padding: 4px 8px; border-radius: 4px; border: 1px solid #334155; color: #f8fafc; font-size: 0.95rem;">{r_contact}</code></td>
                <td style="padding: 12px 10px;"><code style="color: var(--accent); font-size: 0.85rem;">{r_guid}</code></td>
                <td style="padding: 12px 10px; text-align: right;">
                    <form method="POST" action="/config/recipients/delete" style="display: inline;" onsubmit="return confirm('Remove {r_name} ({r_contact}) from family recipients?');">
                        <input type="hidden" name="guid" value="{r_guid}">
                        <button type="submit" style="background: rgba(239, 68, 68, 0.15); border: 1px solid #ef4444; color: #ef4444; padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 0.85rem; font-weight: 600;">Remove</button>
                    </form>
                </td>
            </tr>
            """
    if not recipients_rows:
        recipients_rows = """
        <tr>
            <td colspan="4" style="color: var(--text-dim); text-align: center; padding: 20px;">
                No family recipients configured yet. Add your name and phone number or AppleID below!
            </td>
        </tr>
        """

    # Build weekly schedule preview for the family poll card
    poll_schedule_items = []
    with get_db() as conn:
        cur = conn.cursor()
        sched_rows = cur.execute("SELECT date, meal_name, status FROM scheduled_dinners WHERE date >= ? ORDER BY date ASC LIMIT 7", (today_str,)).fetchall()
        for s in sched_rows:
            d_obj = datetime.date.fromisoformat(s["date"])
            d_label = d_obj.strftime("%a %b %-d")
            m_status = s["status"]
            m_name = s["meal_name"] or "Dining Out"
            if m_status in ("eating_out", "skipped") or not s["meal_name"] or "eating out" in m_name.lower():
                poll_schedule_items.append(f'<span style="background: rgba(251, 146, 60, 0.12); border: 1px solid rgba(251, 146, 60, 0.35); color: #fb923c; padding: 4px 9px; border-radius: 6px; font-size: 0.8rem; font-weight: 500;">{d_label}: ⏸️ Dining Out (No SMS)</span>')
            else:
                poll_schedule_items.append(f'<span style="background: rgba(74, 222, 128, 0.12); border: 1px solid rgba(74, 222, 128, 0.35); color: #4ade80; padding: 4px 9px; border-radius: 6px; font-size: 0.8rem; font-weight: 600;">{d_label}: 🟢 {m_name} (7:00 PM SMS)</span>')
    poll_schedule_html = " ".join(poll_schedule_items) if poll_schedule_items else '<span style="color: var(--text-dim); font-size: 0.85rem;">No upcoming dinners scheduled.</span>'

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no, viewport-fit=cover">
    <meta name="apple-mobile-web-app-capable" content="yes">
    <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
    <meta name="apple-mobile-web-app-title" content="MealPlanner">
    <meta name="theme-color" content="#10b981">
    <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=2">
    <link rel="apple-touch-icon-precomposed" sizes="180x180" href="/apple-touch-icon.png?v=2">
    <link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png?v=2">
    <link rel="shortcut icon" href="/apple-touch-icon.png?v=2">
    <link rel="manifest" href="/manifest.json?v=2">
    <title>Settings & Tools | MealPlanner</title>
    <style>
        :root {{
            --bg: #0b1120;
            --card-bg: #1e293b;
            --text: #f8fafc;
            --text-dim: #94a3b8;
            --accent: #38bdf8;
            --accent-green: #4ade80;
            --accent-orange: #fb923c;
            --border: #334155;
            --sat: env(safe-area-inset-top, 0px);
            --sab: env(safe-area-inset-bottom, 0px);
            --sal: env(safe-area-inset-left, 0px);
            --sar: env(safe-area-inset-right, 0px);
        }}
        * {{ box-sizing: border-box; -webkit-tap-highlight-color: transparent; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "Segoe UI", Roboto, sans-serif;
            background: var(--bg);
            color: var(--text);
            margin: 0;
            padding-top: max(16px, var(--sat));
            padding-bottom: calc(85px + var(--sab));
            padding-left: max(16px, var(--sal));
            padding-right: max(16px, var(--sar));
            -webkit-font-smoothing: antialiased;
            touch-action: manipulation;
        }}
        @media (min-width: 769px) {{
            body {{
                padding-bottom: max(32px, var(--sab));
                padding-left: max(24px, var(--sal));
                padding-right: max(24px, var(--sar));
            }}
        }}
        .container {{ max-width: 900px; margin: 0 auto; }}
        header.ios-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            border-bottom: 1px solid var(--border);
            padding-bottom: 16px;
            margin-bottom: 20px;
            flex-wrap: wrap;
            gap: 12px;
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 14px;
            padding: 20px;
            margin-bottom: 20px;
            box-shadow: 0 4px 20px rgba(0, 0, 0, 0.25);
        }}
        label {{ display: block; font-weight: 600; margin-bottom: 6px; font-size: 0.95rem; }}
        input, select, textarea, button {{
            font-size: 16px !important;
            font-family: inherit;
            border-radius: 8px;
        }}
        input[type="text"], input[type="number"], select, textarea {{
            width: 100%;
            box-sizing: border-box;
            background: #0f172a;
            border: 1px solid var(--border);
            color: #fff;
            padding: 12px;
            margin-bottom: 14px;
        }}
        .btn {{
            display: inline-flex;
            align-items: center;
            justify-content: center;
            background: var(--accent);
            color: #0b1120;
            padding: 12px 20px;
            border-radius: 10px;
            text-decoration: none;
            font-weight: 600;
            border: none;
            cursor: pointer;
            min-height: 44px;
            transition: transform 0.1s ease;
            touch-action: manipulation;
        }}
        .btn:active {{ transform: scale(0.97); }}
        .btn-outline {{
            background: transparent;
            border: 1px solid var(--accent);
            color: var(--accent);
        }}
        .btn-action {{
            background: #1e293b;
            color: #fff;
            border: 1px solid var(--border);
            padding: 12px 16px;
            border-radius: 8px;
            cursor: pointer;
            font-weight: 600;
            min-height: 44px;
            width: 100%;
            transition: transform 0.1s ease;
            touch-action: manipulation;
        }}
        .btn-action:active {{ transform: scale(0.97); }}
        .table-responsive {{
            width: 100%;
            overflow-x: auto;
            -webkit-overflow-scrolling: touch;
            border-radius: 8px;
            margin-top: 10px;
        }}
        table {{
            width: 100%;
            border-collapse: collapse;
            min-width: 500px;
        }}
        th, td {{
            text-align: left;
            padding: 12px 10px;
            border-bottom: 1px solid var(--border);
            font-size: 0.95rem;
        }}
        th {{
            color: var(--text-dim);
            font-size: 0.82rem;
            text-transform: uppercase;
            letter-spacing: 0.05em;
        }}
        .responsive-form-3col {{
            display: grid;
            grid-template-columns: 1fr 1.5fr auto;
            gap: 12px;
            align-items: flex-end;
        }}
        @media (max-width: 768px) {{
            .responsive-form-3col {{ grid-template-columns: 1fr !important; }}
            .responsive-form-3col .btn {{ width: 100%; }}
        }}
        .ios-tab-bar {{
            display: none;
            position: fixed;
            bottom: 0; left: 0; right: 0;
            height: calc(58px + var(--sab));
            padding-bottom: var(--sab);
            background: rgba(11, 17, 32, 0.88);
            backdrop-filter: blur(20px);
            -webkit-backdrop-filter: blur(20px);
            border-top: 1px solid rgba(255, 255, 255, 0.1);
            z-index: 9999;
            justify-content: space-around;
            align-items: center;
        }}
        @media (max-width: 768px) {{
            .ios-tab-bar {{ display: flex; }}
            .desktop-nav-buttons {{ display: none !important; }}
        }}
        .tab-item {{
            display: flex;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            color: var(--text-dim);
            text-decoration: none;
            font-size: 0.72rem;
            font-weight: 600;
            padding: 6px 16px;
            border-radius: 8px;
        }}
        .tab-item.active {{ color: var(--accent); }}
        .tab-icon {{ font-size: 1.3rem; margin-bottom: 2px; }}
    </style>
</head>
<body>
    <div class="container">
        <header class="ios-header">
            <div>
                <h1 style="font-size: 1.6rem; margin-bottom: 2px;">Settings & Tools</h1>
                <div style="color: var(--text-dim); font-size: 0.88rem;">Configure kitchen appliances, diet rules, grocery stores, and family poll recipients</div>
            </div>
            <div class="desktop-nav-buttons" style="display: flex; gap: 10px;">
                <a href="/" class="btn btn-outline">← Back to Dashboard</a>
            </div>
        </header>

        {toast}

        <!-- Manual Triggers -->
        <div class="card">
            <h2>⚡ Instant Run Operations</h2>
            <p style="color: var(--text-dim); margin-bottom: 14px; font-size: 0.92rem;">Trigger instant execution outside scheduled systemd timers:</p>
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px;">
                <form method="POST" action="/api/v1/rethink-meals" style="margin: 0;">
                    <button type="submit" class="btn-action" style="border-color: #38bdf8; color: #38bdf8;" onclick="this.innerHTML='🧠 Rethinking with AI Hat...'; this.disabled=true; this.form.submit();">✨ Rethink Weekly Menu</button>
                </form>
                <form method="POST" action="/config/trigger/nightly_poll" style="margin: 0;">
                    <button type="submit" class="btn-action">🍽️ Trigger 7:00 PM Poll</button>
                </form>
                <form method="POST" action="/config/trigger/planner" style="margin: 0;">
                    <button type="submit" class="btn-action">🥗 Run Sunday Planner</button>
                </form>
                <form method="POST" action="/config/trigger/print" style="margin: 0;">
                    <button type="submit" class="btn-action">🖨️ Print Menu Booklet</button>
                </form>
            </div>
        </div>

        <!-- Family Poll Recipients Card -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; margin-bottom: 16px;">
                <div style="flex: 1; min-width: 260px;">
                    <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
                        <h2 style="margin: 0;">📱 Family Recipients (Nightly 7:00 PM Poll)</h2>
                        <span style="background: rgba(74, 222, 128, 0.2); color: #4ade80; border: 1px solid #4ade80; padding: 3px 8px; border-radius: 6px; font-size: 0.8rem; font-weight: 700;">
                            🟢 ACTIVE &bull; 7:00 PM CST
                        </span>
                    </div>
                    <div style="color: var(--text-dim); margin-top: 6px; font-size: 0.9rem;">
                        Interactive 1 - 5 dinner feedback prompts dispatched to family via BlueBubbles iMessage. <strong>Strictly triggers only on nights with an active home-cooked meal.</strong> Days marked as Dining Out, Skipped, or unassigned are automatically suppressed.
                    </div>
                    <div style="margin-top: 10px; display: flex; flex-wrap: wrap; gap: 8px;">
                        {poll_schedule_html}
                    </div>
                </div>
                <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                    <form method="POST" action="/config/trigger/nightly_poll" style="display:inline;">
                        <button type="submit" class="btn-action" style="border-color: #38bdf8; color: #38bdf8; font-size: 0.85rem; padding: 8px 14px; width: auto;">
                            🚀 Test Poll All Now
                        </button>
                    </form>
                </div>
            </div>

            <!-- Recipients Table -->
            <div class="table-responsive">
                <table>
                    <thead>
                        <tr>
                            <th>Name</th>
                            <th>Contact (Phone / AppleID)</th>
                            <th>iMessage GUID</th>
                            <th style="text-align: right;">Action</th>
                        </tr>
                    </thead>
                    <tbody>
                        {recipients_rows}
                    </tbody>
                </table>
            </div>

            <!-- Add Recipient Form -->
            <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 10px; padding: 18px; margin-top: 16px;">
                <h3 style="margin: 0 0 12px 0; font-size: 1.05rem; color: var(--accent);">➕ Add Family Member / Recipient</h3>
                <form method="POST" action="/config/recipients/add" class="responsive-form-3col">
                    <div>
                        <label style="font-size: 0.85rem; color: var(--text-dim); margin-bottom: 4px;">Recipient Name</label>
                        <input type="text" name="name" required placeholder="e.g. Alex, Sam" style="margin-bottom: 0;">
                    </div>
                    <div>
                        <label style="font-size: 0.85rem; color: var(--text-dim); margin-bottom: 4px;">Contact (Phone or AppleID)</label>
                        <input type="text" name="contact" required placeholder="e.g. +15551234567 or name@icloud.com" style="margin-bottom: 0;">
                    </div>
                    <div>
                        <button type="submit" class="btn" style="padding: 12px 20px; white-space: nowrap;">Add Recipient</button>
                    </div>
                </form>
            </div>
        </div>

        <!-- Operational & Hardware Alignment Card -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; flex-wrap: wrap; gap: 8px;">
                <div>
                    <h2 style="margin: 0; font-size: 1.2rem; color: #fff;">🥗 Operational & Hardware Alignment</h2>
                    <div style="color: var(--text-dim); font-size: 0.85rem;">System architecture, local AI inference, diet protocol, and automated store routing</div>
                </div>
                <span class="badge" style="background: rgba(16, 185, 129, 0.15); border: 1px solid rgba(16, 185, 129, 0.4); color: #10b981; font-weight: 700; font-size: 0.82rem; padding: 6px 12px; border-radius: 9999px;">
                    {ai_status_text}
                </span>
            </div>

            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; font-size: 0.9rem;">
                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Local Inference Engine</div>
                    <div style="color: #38bdf8; font-weight: 700; font-size: 1.05rem;">On-Device AI Engine (26 TOPS &bull; Tier 1)</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">Primary: llama3.2:1b &bull; Fallback: llama3.2:3b on Local Ollama</div>
                </div>

                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Hailo-8 NPU / VDevice</div>
                    <div style="color: #10b981; font-weight: 700; font-size: 1.05rem;">{ai_temp}°C &bull; Shared Round-Robin</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">Multi-process service active for concurrent local inference</div>
                </div>

                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Diet Protocol & Protein</div>
                    <div style="color: #fff; font-weight: 700; font-size: 1.05rem;">{diet_type.upper()}{" (Strict Dairy-Free)" if diet.get("dairy_free") else ""}</div>
                    <div style="color: #4ade80; font-size: 0.8rem; margin-top: 4px; font-weight: 600;">+15g Target Protein Surplus per dinner</div>
                </div>

                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Kitchen Prep Window</div>
                    <div style="color: #fff; font-weight: 700; font-size: 1.05rem;">{chef} ({prep_start} &ndash; {dinner_target})</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">{max_prep}-minute max cook time ceiling enforced</div>
                </div>

                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Active Grocery Stores</div>
                    <div style="color: var(--accent); font-weight: 700; font-size: 1.05rem;">{active_stores_str}</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">Automatic ingredient store routing with quantity aggregation</div>
                </div>

                <div style="background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 12px;">
                    <div style="color: var(--text-dim); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 4px;">Family Notification Polling</div>
                    <div style="color: #4ade80; font-weight: 700; font-size: 1.05rem;">🟢 Active (7:00 PM CST)</div>
                    <div style="color: var(--text-dim); font-size: 0.8rem; margin-top: 4px;">Only fires on nights with active home-cooked meals</div>
                </div>
            </div>
        </div>

        <!-- Family Calendar Integration Card -->
        <div class="card">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; margin-bottom: 12px;">
                <div>
                    <h2>📅 Family Calendar Integration (Apple / iCloud / Google)</h2>
                    <div style="color: var(--text-dim); margin-top: 4px; font-size: 0.9rem;">
                        Automatically syncs dinner plans with your family schedule. Events matching "eating out", "dinner out", "date night", or "restaurant" will automatically set that dinner to Eating Out.
                    </div>
                </div>
                <form method="POST" action="/config/calendar/sync" style="display:inline;">
                    <button type="submit" class="btn-action" style="border-color: #38bdf8; color: #38bdf8; font-size: 0.85rem; padding: 8px 14px; width: auto;">
                        🔄 Sync Calendar Now
                    </button>
                </form>
            </div>

            <div style="background: rgba(56, 189, 248, 0.08); border: 1px solid #38bdf8; border-radius: 10px; padding: 14px; margin-bottom: 16px;">
                <div style="color: #38bdf8; font-weight: 700; margin-bottom: 4px;">ℹ️ How to Connect Your Apple Calendar:</div>
                <div style="color: #cbd5e1; font-size: 0.9rem; line-height: 1.5;">
                    1. On your Mac or iPhone, open <strong>Calendar</strong>.<br>
                    2. Right-click or tap the ℹ️ button next to your shared Family or Personal calendar.<br>
                    3. Check <strong>Public Calendar</strong>, click <strong>Share Link...</strong> and copy the URL.<br>
                    4. Paste the <code>webcal://...</code> or <code>https://...</code> link below and click <strong>Save Calendar Feed</strong>.
                </div>
            </div>

            <form method="POST" action="/config/calendar">
                <label style="font-size: 0.85rem; color: var(--text-dim); margin-bottom: 4px;">
                    Calendar Feed URL (<code>webcal://</code> or <code>https://</code>):
                </label>
                <div style="display: flex; gap: 10px; flex-wrap: wrap;">
                    <input type="text" name="feed_url" value="{cal_feed_url}" placeholder="webcal://p123-caldav.icloud.com/published/2/..." style="flex: 1; margin-bottom: 0;">
                    <button type="submit" class="btn" style="padding: 12px 18px; white-space: nowrap;">Save Calendar Feed</button>
                </div>
                <div style="color: var(--text-dim); font-size: 0.85rem; margin-top: 8px;">
                    Feed Status: {cal_status}
                </div>
            </form>
        </div>

        <!-- Main Configuration Form (Tools, Stores, Preferences, Diet) -->
        <form method="POST" action="/config">
            <!-- Kitchen Cooking Tools & Appliances -->
            <div class="card">
                <h2>🍳 Available Kitchen Appliances & Cooking Tools</h2>
                <p style="color: var(--text-dim); margin-bottom: 16px; font-size: 0.92rem;">
                    Select the tools currently available in your kitchen. Recipes requiring unselected appliances will be strictly excluded from planning:
                </p>
                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 8px;">
                    {tools_html}
                </div>
            </div>

            <!-- Grocery Store Selection -->
            <div class="card">
                <h2>🛒 Grocery Store Selection & Coverage</h2>
                <p style="color: var(--text-dim); margin-bottom: 14px; font-size: 0.92rem;">
                    Select active grocery stores. This defines the groceries available and thus the menus that can be planned and cooked:
                </p>
                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 8px;">
                    {stores_html}
                </div>
            </div>

            <!-- Meal Preferences & Chef Notes -->
            <div class="card">
                <h2>📝 Meal Preferences & Chef Directives</h2>
                <p style="color: var(--text-dim); margin-bottom: 10px; font-size: 0.92rem;">
                    Custom chef instructions, favored preparation styles, or family preferences considered during weekly generation:
                </p>
                <textarea name="meal_preferences" rows="3" placeholder="e.g. Extra lean grass-fed cuts, fresh ginger & lemon on fish, crispy chicken thighs, low carb vegetables only, hearty fall herbs...">{meal_prefs}</textarea>
            </div>

            <!-- Dietary Protocols Form -->
            <div class="card">
                <h2>🥗 Dietary Protocols & Chef Schedule</h2>
                <label>Primary Diet Type:</label>
                <select name="diet_type">
                    <option value="low-fodmap" {"selected" if diet_type=="low-fodmap" else ""}>Low-FODMAP Protocol (Strict Gut Reset)</option>
                    <option value="keto" {"selected" if diet_type=="keto" else ""}>Ketogenic Protocol (Ultra Low-Carb)</option>
                    <option value="mediterranean" {"selected" if diet_type=="mediterranean" else ""}>Mediterranean Diet</option>
                    <option value="high-protein" {"selected" if diet_type=="high-protein" else ""}>High-Protein Paleo</option>
                </select>

                <div style="display: flex; gap: 16px; flex-wrap: wrap; margin-bottom: 16px;">
                    <label style="background: #0f172a; padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); display: flex; align-items: center; gap: 8px;">
                        <input type="checkbox" name="high_protein" value="1" {"checked" if diet.get('high_protein', True) else ""} style="accent-color: var(--accent);"> High Protein Target
                    </label>
                    <label style="background: #0f172a; padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); display: flex; align-items: center; gap: 8px;">
                        <input type="checkbox" name="low_carb" value="1" {"checked" if diet.get('low_carb', True) else ""} style="accent-color: var(--accent);"> Low Carb
                    </label>
                    <label style="background: #0f172a; padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); display: flex; align-items: center; gap: 8px;">
                        <input type="checkbox" name="dairy_free" value="1" {"checked" if diet.get('dairy_free', True) else ""} style="accent-color: var(--accent);"> Strict Dairy-Free
                    </label>
                </div>

                <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px;">
                    <div>
                        <label>Chef & Meal Prep Target (Minutes):</label>
                        <input type="number" name="max_prep_minutes" value="{max_prep}">
                    </div>
                    <div>
                        <label>Chef Name:</label>
                        <input type="text" name="chef" value="{chef}">
                    </div>
                    <div>
                        <label>Default Weekly Days (4 = Mon–Thu):</label>
                        <input type="number" name="plan_duration_days" min="1" max="7" value="{plan_days}">
                    </div>
                </div>

                <label>Hard Excluded Ingredients (Comma-separated):</label>
                <input type="text" name="exclusions" value="{exclusions_str}" placeholder="e.g. asparagus, cilantro, pork, mahi mahi, garlic, onion">

                <button type="submit" class="btn" style="width: 100%; min-height: 48px; margin-top: 8px; font-weight: 700;">Save All Settings & Rules</button>
            </div>
        </form>
    </div>

    <!-- iOS Native Bottom Tab Bar -->
    <nav class="ios-tab-bar">
        <a href="/" class="tab-item">
            <div class="tab-icon">🍽️</div>
            <div class="tab-label">Menu & Ops</div>
        </a>
        <a href="/?install=1" class="tab-item">
            <div class="tab-icon">📲</div>
            <div class="tab-label">Install App</div>
        </a>
        <a href="/config" class="tab-item active">
            <div class="tab-icon">⚙️</div>
            <div class="tab-label">Settings</div>
        </a>
    </nav>
</body>
</html>"""
    return HTMLResponse(content=html)

@app.post("/config/recipients/add")
async def add_recipient_form(name: str = Form(...), contact: str = Form(...)):
    name_clean = name.strip()
    contact_clean, guid = normalize_contact(contact)
    if not name_clean or not contact_clean:
        return RedirectResponse(url="/config", status_code=303)

    cfg = load_config()
    recipients = cfg.get("family_recipients", [])

    found = False
    for r in recipients:
        if isinstance(r, dict) and (r.get("guid") == guid or r.get("contact") == contact_clean):
            r["name"] = name_clean
            r["contact"] = contact_clean
            r["guid"] = guid
            found = True
            break
    if not found:
        recipients.append({
            "name": name_clean,
            "contact": contact_clean,
            "guid": guid
        })
    cfg["family_recipients"] = recipients

    senders = cfg.get("network", {}).get("authorized_senders", [])
    if contact_clean not in senders:
        senders.append(contact_clean)
        cfg.setdefault("network", {})["authorized_senders"] = senders

    if not cfg.get("network", {}).get("recipient_guid"):
        cfg.setdefault("network", {})["recipient_guid"] = guid

    with open(CONFIG_PATH, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)

    return RedirectResponse(url="/config?recipient_added=1", status_code=303)

@app.post("/config/recipients/delete")
async def delete_recipient_form(guid: str = Form(...)):
    guid_clean = guid.strip()
    if "iMessage;-; " in guid_clean:
        guid_clean = guid_clean.replace("iMessage;-; ", "iMessage;-;+")
    elif " " in guid_clean and "@" not in guid_clean:
        guid_clean = guid_clean.replace(" ", "+")

    cfg = load_config()
    recipients = cfg.get("family_recipients", [])
    updated = []
    for r in recipients:
        if isinstance(r, dict):
            r_guid = (r.get("guid") or "").strip()
            r_contact = (r.get("contact") or "").strip()
            if r_guid in (guid_clean, guid.strip()) or r_contact in (guid_clean, guid.strip()):
                continue
            updated.append(r)
    cfg["family_recipients"] = updated

    with open(CONFIG_PATH, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)

    return RedirectResponse(url="/config?recipient_removed=1", status_code=303)

@app.post("/config/calendar")
async def save_calendar_feed(feed_url: str = Form(""), background_tasks: BackgroundTasks = None):
    feed_clean = feed_url.strip()
    cfg = load_config()
    cfg.setdefault("calendar", {})["feed_url"] = feed_clean
    with open(CONFIG_PATH, "w") as f:
        yaml.safe_dump(cfg, f, sort_keys=False)

    if feed_clean and background_tasks:
        try:
            from engine.calendar_reader import sync_calendar_rules
            background_tasks.add_task(sync_calendar_rules, None, feed_clean)
        except Exception as e:
            logger.error("Error scheduling calendar sync: %s", e)

    return RedirectResponse(url="/config?calendar_saved=1", status_code=303)

@app.post("/config/calendar/sync")
async def trigger_calendar_sync(background_tasks: BackgroundTasks):
    cfg = load_config()
    feed_url = cfg.get("calendar", {}).get("feed_url", "")
    if feed_url:
        try:
            from engine.calendar_reader import sync_calendar_rules
            background_tasks.add_task(sync_calendar_rules, None, feed_url)
        except Exception as e:
            logger.error("Error triggering calendar sync: %s", e)
    return RedirectResponse(url="/config?calendar_saved=1", status_code=303)

@app.post("/config")
async def save_config_form(request: Request):
    form_data = await request.form()
    diet_type = form_data.get("diet_type", "low-fodmap")
    high_protein = form_data.get("high_protein")
    low_carb = form_data.get("low_carb")
    dairy_free = form_data.get("dairy_free")
    exclusions = form_data.get("exclusions", "")
    max_prep_minutes = int(form_data.get("max_prep_minutes", 30))
    chef = form_data.get("chef", "Chef")
    plan_duration_days = int(form_data.get("plan_duration_days", 4))
    selected_tools = form_data.getlist("tools")
    if not selected_tools:
        selected_tools = ["stove"]

    selected_stores = form_data.getlist("stores")
    if not selected_stores:
        selected_stores = ["aldi", "marianos", "jewel", "costco"]

    meal_preferences = form_data.get("meal_preferences", "").strip()

    ex_list = [x.strip().lower() for x in exclusions.split(",") if x.strip()]

    updated_rules = {
        "diet": {
            "type": diet_type,
            "high_protein": high_protein is not None,
            "low_carb": low_carb is not None,
            "dairy_free": dairy_free is not None,
            "max_prep_minutes": max_prep_minutes,
            "chef": chef
        },
        "cooking_tools": selected_tools,
        "grocery_stores": selected_stores,
        "meal_preferences": meal_preferences,
        "exclusions": ex_list,
        "aldi_inventory": {
            "strict_grounding": True,
            "disallowed_ingredients": list(ex_list)
        },
        "plan_duration_days": plan_duration_days,
        "candidates_count": 6,
        "schedule_prep": {
            "default_prep_start": "17:30",
            "dinner_target": "18:00"
        }
    }
    with open(RULES_PATH, "w") as f:
        yaml.safe_dump(updated_rules, f, sort_keys=False)
    return RedirectResponse(url="/config?saved=1", status_code=303)

@app.api_route("/api/v1/rethink-meals", methods=["GET", "POST"])
async def handle_rethink_meals():
    """
    Triggers On-Device AI Engine to re-synthesize and rethink all 5 meals (Mon-Fri),
    resting recent dishes and ensuring full protein diversity.
    """
    try:
        rethink_weekly_meals(db_path=DB_PATH, rules_path=RULES_PATH)
        return RedirectResponse(url="/?rethought=1", status_code=303)
    except Exception as e:
        logger.error("Failed to rethink meals via On-Device AI Engine: %s", e)
        return RedirectResponse(url="/?error=rethink_failed", status_code=303)

@app.post("/config/trigger/{action}")
async def trigger_action(action: str, background_tasks: BackgroundTasks):
    import subprocess
    script_map = {
        "planner": ["/opt/health-ops/venv/bin/python3", "/opt/health-ops/scripts/weekly_planner.py"],
        "print": ["/opt/health-ops/venv/bin/python3", "/opt/health-ops/scripts/print_menu.py", "--preview"],
        "briefing": ["/opt/health-ops/venv/bin/python3", "/opt/health-ops/scripts/daily_summary.py"],
        "nightly_poll": ["/opt/health-ops/venv/bin/python3", "/opt/health-ops/scripts/nightly_rating_poll.py", "--force"]
    }
    if action in script_map:
        cmd = script_map[action]
        background_tasks.add_task(
            subprocess.run,
            cmd,
            capture_output=True,
            timeout=60
        )
        return RedirectResponse(url="/config?saved=1", status_code=303)
    return RedirectResponse(url="/config", status_code=303)

@app.post("/api/v1/discover/refresh")
async def handle_discover_refresh():
    try:
        discover_recipes(db_path=DB_PATH, rules_path=RULES_PATH, limit=6, use_llm=True, force_refresh=True)
        return RedirectResponse(url="/?discovered=1", status_code=303)
    except Exception as e:
        logger.error("Failed to refresh recipe discovery: %s", e)
        return RedirectResponse(url="/?error=discover_failed", status_code=303)

@app.post("/api/v1/discover/import")
async def handle_discover_import(discovery_id: str = Form(...), schedule_date: Optional[str] = Form("")):
    s_date = schedule_date.strip() if schedule_date and schedule_date.strip() else None
    res = import_discovered_recipe(discovery_id, db_path=DB_PATH, rules_path=RULES_PATH, schedule_date=s_date)
    if not res:
        return RedirectResponse(url="/?error=discover_not_found", status_code=303)
    return RedirectResponse(url="/?scheduled=1" if s_date else "/?uploaded=1", status_code=303)

@app.get("/api/v1/calendar/logistics")
async def get_calendar_logistics(days: int = 7, use_llm: bool = False):
    from engine.calendar_reader import analyze_weekly_logistics
    return analyze_weekly_logistics(db_path=DB_PATH, days=max(1, min(days, 30)), use_llm=use_llm)

@app.post("/api/v1/calendar/push")
async def push_calendar_events(request: Request):
    from engine.calendar_reader import save_pushed_events
    body = await request.json()
    events = body if isinstance(body, list) else (body.get("events") or [])
    cal_name = body.get("calendar") if isinstance(body, dict) else None
    count = save_pushed_events(events, source_calendar=cal_name, db_path=DB_PATH)
    return {"status": "saved", "events_saved": count}

@app.get("/api/v1/grocery/pantry")
async def get_pantry_inventory():
    from scripts.aldi_cart import list_pantry
    return {"items": list_pantry(db_path=DB_PATH)}

@app.post("/api/v1/grocery/pantry")
async def upsert_pantry_inventory(request: Request):
    from scripts.aldi_cart import set_pantry_item
    body = await request.json()
    item_name = (body.get("item_name") or "").strip()
    if not item_name:
        return JSONResponse({"error": "item_name required"}, status_code=400)
    in_stock = 1 if body.get("in_stock", 1) else 0
    notes = str(body.get("notes") or "")
    return set_pantry_item(item_name, in_stock=in_stock, notes=notes, db_path=DB_PATH)

@app.get("/api/v1/grocery/spend")
async def get_grocery_spend(limit: int = 10):
    from scripts.aldi_cart import ensure_shopper_tables
    ensure_shopper_tables(DB_PATH)
    with sqlite3.connect(DB_PATH, timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, run_date, store, item_count, estimated_total, cart_total_text, status, created_at "
            "FROM grocery_spend_log ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 50)),),
        ).fetchall()
    return {"runs": [dict(r) for r in rows]}

@app.get("/api/v1/grocery/aldi/preview")
async def preview_aldi_cart():
    from scripts.aldi_cart import get_grocery_items
    to_buy, skipped = get_grocery_items(db_path=DB_PATH)
    return {
        "to_buy_count": len(to_buy),
        "to_buy": to_buy,
        "skipped_pantry_count": len(skipped),
        "skipped_pantry": [s["name"] for s in skipped],
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8420)
