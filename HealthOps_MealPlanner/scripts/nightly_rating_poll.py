#!/usr/bin/env python3
"""
Nightly 7:00 PM CST Family Dinner Rating Poller
Dispatches an interactive rating prompt (1 - 5) via BlueBubbles to household members.
Aligns strictly to the active meal schedule:
- Only fires if tonight has an active home-cooked dinner (status == 'scheduled' with valid meal_id).
- Completely skips days with Eating Out, Skipped, or unassigned dinners (e.g. Fri/Sat/Sun if not cooking).
- NEVER fabricates or auto-creates fake dinners for unassigned nights.
- Updates last_served_date and times_served in meal_catalog when served.
"""

import os
import sys
import uuid
import datetime
import logging
import sqlite3
import argparse
import requests
import yaml

BASE_DIR = "/opt/health-ops"
sys.path.insert(0, BASE_DIR)

CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [NightlyRatingPoll] %(message)s"
)
logger = logging.getLogger("NightlyRatingPoll")

def load_config():
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r") as f:
            return yaml.safe_load(f) or {}
    return {}

def dispatch_bluebubbles(guid: str, message: str, config: dict) -> bool:
    bb_cfg = config.get("network", {})
    base_urls = [
        bb_cfg.get("bluebubbles_url", ""),
        "http://bluebubbles.local:1234",
    ]
    base_urls = [u for u in dict.fromkeys(base_urls) if u]
    password = bb_cfg.get("bluebubbles_password", "")
    if not base_urls or not password:
        logger.warning("BlueBubbles config incomplete; skipping rating prompt.")
        return False
    payload = {
        "chatGuid": guid,
        "tempGuid": f"ratingpoll-{uuid.uuid4()}",
        "message": message
    }

    for url in list(dict.fromkeys(base_urls)):
        try:
            resp = requests.post(
                f"{url}/api/v1/message/text?password={password}",
                json=payload,
                timeout=6
            )
            if resp.status_code == 200:
                logger.info("Successfully dispatched rating prompt to %s via %s", guid, url)
                return True
            else:
                logger.warning("BlueBubbles at %s returned status %s: %s", url, resp.status_code, resp.text)
        except requests.exceptions.RequestException as e:
            logger.debug("Could not reach BlueBubbles at %s: %s", url, e)

    logger.error("Failed to dispatch rating prompt to %s across all BlueBubbles endpoints.", guid)
    return False

def get_todays_scheduled_dinner(conn, today_str: str):
    """Retrieves tonight's scheduled dinner. NEVER auto-creates fake dinners."""
    cur = conn.cursor()
    row = cur.execute("SELECT * FROM scheduled_dinners WHERE date = ?", (today_str,)).fetchone()
    return row

def run_nightly_poll(force: bool = False):
    config = load_config()
    poll_cfg = config.get("nightly_poll", {})
    if not force and not poll_cfg.get("enabled", True):
        logger.info("Nightly dinner poll is disabled in config.yaml.")
        return

    today_str = datetime.date.today().strftime("%Y-%m-%d")

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        dinner = get_todays_scheduled_dinner(conn, today_str)

        # Strict check: If no dinner is scheduled for tonight, DO NOT SEND ANY SMS
        if not dinner:
            logger.info("No dinner scheduled in MealPlanner for tonight (%s). Skipping 7:00 PM family rating poll.", today_str)
            return

        meal_id = dinner["meal_id"]
        meal_name = dinner["meal_name"]
        status = dinner["status"]
        poll_sent = dinner["poll_sent"]

        # If dinner is eating out, skipped, or has no meal_id assigned, skip SMS
        if status in ("eating_out", "skipped") or not meal_id or meal_id <= 0:
            logger.info("Tonight (%s) is marked as '%s' (meal_id: %s, name: %s). Skipping family rating poll.", today_str, status, meal_id, meal_name)
            return

        name_lower = (meal_name or "").lower()
        if any(w in name_lower for w in ["eating out", "dining out", "skip", "takeout", "restaurant", "none", "open dinner"]):
            logger.info("Tonight's meal '%s' is an eating out/skip entry. Skipping rating poll.", meal_name)
            return

        # If status is not scheduled (or already served and not forced)
        if status not in ("scheduled", "served"):
            logger.info("Tonight (%s) status is '%s'. Skipping rating poll.", today_str, status)
            return

        if poll_sent and not force:
            logger.info("Poll already sent today for '%s' (date: %s). Use --force to re-send.", meal_name, today_str)
            return

        # Fetch cooking tools and rating stats
        cur = conn.cursor()
        cat = cur.execute("SELECT cooking_tools, average_rating, total_ratings FROM meal_catalog WHERE id = ?", (meal_id,)).fetchone()
        avg_star = f"⭐ {cat['average_rating']:.1f}/5" if cat and cat["total_ratings"] and cat["total_ratings"] > 0 else "New Recipe"

        # Format rating poll message
        message = (
            f"🍽️ TONIGHT'S DINNER RATING | 7:00 PM\n\n"
            f"Tonight's Dinner: {meal_name} ({avg_star})\n\n"
            f"How was tonight's dinner?\n"
            f"Reply with a score 1 - 5 (e.g. '5 loved the chicken!' or '3 need more crunch').\n\n"
            f"Your rating helps shape next week's favorites on MealPlanner!"
        )

        recipients = config.get("family_recipients", [])
        if not recipients:
            fallback_guid = config.get("network", {}).get("recipient_guid", "")
            recipients = [{"name": "Family", "guid": fallback_guid}] if fallback_guid else []

        sent_count = 0
        seen_guids = set()
        for r in recipients:
            guid = r.get("guid") if isinstance(r, dict) else str(r)
            if not guid or guid in seen_guids:
                continue
            seen_guids.add(guid)
            success = dispatch_bluebubbles(guid, message, config)
            if success:
                sent_count += 1

        if sent_count > 0:
            cur.execute("""
                UPDATE scheduled_dinners 
                SET poll_sent = 1, status = 'served' 
                WHERE date = ?
            """, (today_str,))

            # Also update last_served_date and increment times_served in meal_catalog
            cur.execute("""
                UPDATE meal_catalog 
                SET last_served_date = ?,
                    times_served = COALESCE(times_served, 0) + 1
                WHERE id = ?
            """, (today_str, meal_id))

            conn.commit()
            logger.info("Nightly rating poll successfully dispatched to %d recipient(s) for '%s'.", sent_count, meal_name)
        else:
            logger.error("Failed to send rating prompt to any recipient.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Nightly 7:00 PM Dinner Rating Poller")
    parser.add_argument("--force", action="store_true", help="Force send poll even if already sent today")
    args = parser.parse_args()
    run_nightly_poll(force=args.force)
