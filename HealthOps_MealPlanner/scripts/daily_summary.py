#!/usr/bin/env python3
"""
Daily Morning Directive Engine
Runs Monday-Friday at 07:00 AM CST.
Evaluates biometrics with 7-day and 30-day rolling averages:
- Sleep (score, deep sleep, resting HR)
- Trailing 48-hr Fitbod strain & volume
- Wyze weight & body composition trajectory
Computes Readiness Index R, generates directive, and dispatches via BlueBubbles Gateway.
"""

import uuid
import os
import sys
import json
import sqlite3
import datetime
import logging
import requests
import yaml

BASE_DIR = "/opt/health-ops"
sys.path.insert(0, BASE_DIR)

from engine.llm_client import LocalLLMClient

CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [DailySummary] %(message)s")
logger = logging.getLogger("DailySummary")

def load_config():
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f) or {}

def get_biometrics_trends():
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        
        # Today's or most recent snapshot
        today = cur.execute("SELECT * FROM biometrics_daily ORDER BY date DESC LIMIT 1").fetchone()
        
        # 7-day averages
        cur.execute("""
            SELECT 
                AVG(sleep_score) as avg_sleep_score_7d,
                AVG(deep_sleep_sec) as avg_deep_sleep_7d,
                AVG(resting_hr) as avg_rhr_7d,
                AVG(weight_lbs) as avg_weight_7d,
                AVG(body_fat_pct) as avg_bf_7d
            FROM (SELECT * FROM biometrics_daily ORDER BY date DESC LIMIT 7)
        """)
        d7 = cur.execute("""
            SELECT 
                AVG(sleep_score) as avg_sleep_score_7d,
                AVG(deep_sleep_sec) as avg_deep_sleep_7d,
                AVG(resting_hr) as avg_rhr_7d,
                AVG(weight_lbs) as avg_weight_7d,
                AVG(body_fat_pct) as avg_bf_7d
            FROM (SELECT * FROM biometrics_daily ORDER BY date DESC LIMIT 7)
        """).fetchone()

        # 30-day averages
        d30 = cur.execute("""
            SELECT 
                AVG(sleep_score) as avg_sleep_score_30d,
                AVG(resting_hr) as avg_rhr_30d,
                AVG(weight_lbs) as avg_weight_30d,
                AVG(body_fat_pct) as avg_bf_30d
            FROM (SELECT * FROM biometrics_daily ORDER BY date DESC LIMIT 30)
        """).fetchone()

        # Trailing 48-hour workouts
        two_days_ago = (datetime.date.today() - datetime.timedelta(days=2)).strftime("%Y-%m-%d")
        workouts = cur.execute("SELECT * FROM workouts WHERE date >= ? ORDER BY date DESC", (two_days_ago,)).fetchall()
        
        total_vol = sum(w["total_volume_lbs"] or 0 for w in workouts)
        total_strain = sum(w["strain_score"] or 1.0 for w in workouts) or 1.0
        muscles = []
        for w in workouts:
            try:
                muscles.extend(json.loads(w["muscle_groups"] or "[]"))
            except Exception:
                pass
        unique_muscles = list(set(muscles))

    return {
        "today": dict(today) if today else {},
        "trends_7d": dict(d7) if d7 else {},
        "trends_30d": dict(d30) if d30 else {},
        "trailing_48h_volume": total_vol,
        "trailing_48h_strain": total_strain,
        "targeted_muscles": unique_muscles
    }

def dispatch_bluebubbles(message: str, config: dict):
    bb_cfg = config.get("network", {})
    base_urls = [
        bb_cfg.get("bluebubbles_url", ""),
        "http://bluebubbles.local:1234",
    ]
    base_urls = [u for u in dict.fromkeys(base_urls) if u]
    password = bb_cfg.get("bluebubbles_password", "")
    recipient = bb_cfg.get("recipient_guid", "")
    if not base_urls or not password or not recipient:
        logger.warning("BlueBubbles network config incomplete; skipping briefing dispatch.")
        return

    payload = {
        "chatGuid": recipient,
        "tempGuid": f"healthops-{uuid.uuid4()}",
        "message": message
    }

    sent = False
    for url in set(base_urls):
        full_url = f"{url}/api/v1/message/text?password={password}"
        try:
            resp = requests.post(full_url, json=payload, headers={"Content-Type": "application/json"}, timeout=15)
            if resp.status_code == 200:
                logger.info("Successfully dispatched BlueBubbles briefing to %s via %s", recipient, url)
                sent = True
                break
        except Exception as e:
            logger.debug("BlueBubbles endpoint %s failed: %s", url, e)

    if not sent:
        logger.error("Failed to dispatch message to any BlueBubbles endpoint.")

def main():
    cfg = load_config()
    data = get_biometrics_trends()
    today = data["today"]
    d7 = data["trends_7d"]
    d30 = data["trends_30d"]

    sleep_score = today.get("sleep_score") or 82
    deep_sec = today.get("deep_sleep_sec") or 5400
    deep_min = deep_sec / 60.0
    deep_hours = deep_sec / 3600.0
    rhr = today.get("resting_hr") or 54
    weight = today.get("weight_lbs") or 184.2
    body_fat = today.get("body_fat_pct") or 16.5

    strain = max(data["trailing_48h_strain"], 1.0)
    
    # Readiness Index R = (Deep Sleep Duration (hours) * Sleep Score) / Trailing Strain Load
    readiness = (deep_hours * sleep_score) / strain

    under_thresh = cfg.get("thresholds", {}).get("readiness_under_recovery", 120.0)
    opt_thresh = cfg.get("thresholds", {}).get("readiness_optimal", 180.0)

    if readiness < under_thresh:
        recovery_status = "Under-Recovered (Zone 2 Cap)"
        action_target = "Mandatory intensity cap today. Restorative Zone 2 walk target: 12,000 steps. Hydrate & prioritize sleep."
    elif readiness >= opt_thresh:
        recovery_status = "Optimal Supercompensation Window"
        action_target = "Heavy progressive overload on Fitbod today. Push baseline steps to 11,500."
    else:
        recovery_status = "Normal Training Baseline"
        action_target = "Moderate intensity training as scheduled. Standard 10,000 step baseline."

    # Trends format
    avg_rhr_7d = d7.get("avg_rhr_7d") or rhr
    avg_sleep_7d = d7.get("avg_sleep_score_7d") or sleep_score

    msg = (
        f"METABOLIC STATUS | 0700\n\n"
        f"• Recovery: {recovery_status}\n"
        f"  (Readiness: {readiness:.1f}, Deep Sleep: {int(deep_min//60)}h {int(deep_min%60)}m, RHR: {rhr}bpm [7d: {avg_rhr_7d:.0f}bpm])\n"
        f"• Sleep Score: {sleep_score}/100 [7d avg: {avg_sleep_7d:.0f}]\n"
        f"• Trailing Exertion: {data['trailing_48h_volume']:,} lbs volume across {len(data['targeted_muscles'])} muscle groups\n"
        f"• Body Comp: {weight:.1f} lbs ({body_fat:.1f}% BF)\n"
        f"• Target: {action_target}"
    )

    logger.info("Generated morning directive:\n%s", msg)
    dispatch_bluebubbles(msg, cfg)

if __name__ == "__main__":
    main()
