#!/usr/bin/env python3
"""
Withings Sleep API Fallback Ingester
Runs daily at 06:45 CST.
Checks if today's sleep metrics were already ingested via Apple Health.
If missing and OAuth credentials exist, queries Withings Sleep API (https://wbsapi.withings.net/v2/sleep).
"""

import os
import sys
import json
import sqlite3
import datetime
import logging
import requests
import yaml

BASE_DIR = "/opt/health-ops"
CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [WithingsIngest] %(message)s")
logger = logging.getLogger("WithingsIngest")

def main():
    today_str = datetime.date.today().strftime("%Y-%m-%d")
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        row = cur.execute("SELECT sleep_score, deep_sleep_sec FROM biometrics_daily WHERE date = ?", (today_str,)).fetchone()
        if row and row["sleep_score"] is not None and row["deep_sleep_sec"] is not None:
            logger.info("Today's sleep metrics already present in database from Apple Health. Skipping Withings API call.")
            return

    with open(CONFIG_PATH, "r") as f:
        cfg = yaml.safe_load(f) or {}

    withings_cfg = cfg.get("withings", {})
    client_id = withings_cfg.get("client_id")
    client_secret = withings_cfg.get("client_secret")
    refresh_token = withings_cfg.get("refresh_token")

    if not client_id or not refresh_token:
        logger.info("No direct Withings OAuth credentials configured in config.yaml. Relying on Apple Health sync.")
        return

    try:
        # Refresh OAuth token
        token_resp = requests.post("https://wbsapi.withings.net/v2/oauth2", data={
            "action": "requesttoken",
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token
        }, timeout=10)
        token_data = token_resp.json()
        if token_data.get("status") != 0:
            logger.error("Withings token refresh failed: %s", token_data)
            return

        access_token = token_data["body"]["access_token"]
        start_date = int(datetime.datetime.now().replace(hour=0, minute=0, second=0).timestamp())
        end_date = int(datetime.datetime.now().timestamp())

        sleep_resp = requests.get("https://wbsapi.withings.net/v2/sleep", headers={
            "Authorization": f"Bearer {access_token}"
        }, params={
            "action": "getsummary",
            "startdateymd": today_str,
            "enddateymd": today_str
        }, timeout=10)

        data = sleep_resp.json()
        series = data.get("body", {}).get("series", [])
        if series:
            s = series[0]
            fields = s.get("data", {})
            sleep_score = fields.get("sleep_score", 80)
            duration = fields.get("duration", 0)
            deep_sleep = fields.get("deepsleepduration", 0)
            rem_sleep = fields.get("remsleepduration", 0)
            hr_avg = fields.get("hr_average", 55)

            with sqlite3.connect(DB_PATH) as conn:
                conn.execute("""
                    INSERT INTO biometrics_daily (
                        date, source, sleep_score, sleep_duration_sec, deep_sleep_sec, rem_sleep_sec, resting_hr
                    ) VALUES (?, 'withings', ?, ?, ?, ?, ?)
                    ON CONFLICT(date) DO UPDATE SET
                        sleep_score = COALESCE(excluded.sleep_score, biometrics_daily.sleep_score),
                        sleep_duration_sec = COALESCE(excluded.sleep_duration_sec, biometrics_daily.sleep_duration_sec),
                        deep_sleep_sec = COALESCE(excluded.deep_sleep_sec, biometrics_daily.deep_sleep_sec),
                        rem_sleep_sec = COALESCE(excluded.rem_sleep_sec, biometrics_daily.rem_sleep_sec),
                        resting_hr = COALESCE(excluded.resting_hr, biometrics_daily.resting_hr)
                """, (today_str, sleep_score, duration, deep_sleep, rem_sleep, hr_avg))
                conn.commit()
            logger.info("Successfully fetched and saved Withings sleep summary for %s", today_str)
    except Exception as e:
        logger.error("Error communicating with Withings API: %s", e)

if __name__ == "__main__":
    main()
