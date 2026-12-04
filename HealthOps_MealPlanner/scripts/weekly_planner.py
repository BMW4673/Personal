#!/usr/bin/env python3
"""
Sunday Adaptive Meal Ops Engine
Runs Sundays at 09:00 AM CST.
- Analyzes Tuesday Wyze weigh-in + Friday scan for LBM vs Fat Mass trajectory.
- Evaluates meal ratings, family feedback, and past 14-day history:
  - Excludes any meal served or scheduled in the past 14 days from identical repetition.
  - Re-imagines favorites via Local / Remote LLM if served recently.
  - Repeats high-scoring favorites (rating >= 4.0) only if NOT served recently (>14 days).
  - Actively prompts language models (Local / Remote SLM)
    to synthesize fresh Low-FODMAP, dairy-free dinner candidates.
  - Ensures protein rotation (Chicken, Beef, Seafood, Turkey) to prevent duplicate menus.
- Pre-populates scheduled_dinners for the upcoming week.
- Posts interactive ranking poll via BlueBubbles to family members.
- Records plan as pending_vote in weekly_plans table.
"""

import uuid
import os
import sys
import json
import sqlite3
import datetime
import logging
import random
import re
import requests
import yaml
from typing import Dict, Any, List, Optional

BASE_DIR = "/opt/health-ops"
sys.path.insert(0, BASE_DIR)

from engine.llm_client import LocalLLMClient
from engine.hailo_engine import HailoSemanticEngine
from engine.meal_rethinker import is_dish_forbidden, get_protein_blueprint, CATEGORY_SYNONYMS, synthesize_recipe_via_slm, detect_protein_subcut, detect_dish_sides

CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
RULES_PATH = os.path.join(BASE_DIR, "config/meal_rules.yaml")
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [WeeklyPlanner] %(message)s")
logger = logging.getLogger("WeeklyPlanner")

def load_config():
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f) or {}

def load_rules():
    with open(RULES_PATH, "r") as f:
        return yaml.safe_load(f) or {}

def evaluate_body_comp_delta():
    """Compares Tuesday weigh-in vs Friday scan for Lean Mass vs Fat Mass delta."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        rows = cur.execute("""
            SELECT date, weight_lbs, body_fat_pct, muscle_mass_lbs 
            FROM biometrics_daily 
            WHERE weight_lbs IS NOT NULL AND body_fat_pct IS NOT NULL 
            ORDER BY date DESC LIMIT 14
        """).fetchall()

    if len(rows) < 2:
        return {"protein_adj_g": 0, "calorie_adj_kcal": 0, "notes": "Baseline stable"}

    latest = rows[0]
    prior = rows[-1]
    
    wt_now = latest["weight_lbs"] or 180.0
    bf_now = latest["body_fat_pct"] or 16.0
    lbm_now = wt_now * (1 - (bf_now / 100.0))
    fat_now = wt_now * (bf_now / 100.0)

    wt_old = prior["weight_lbs"] or 180.0
    bf_old = prior["body_fat_pct"] or 16.0
    lbm_old = wt_old * (1 - (bf_old / 100.0))
    fat_old = wt_old * (bf_old / 100.0)

    delta_lbm = lbm_now - lbm_old
    delta_fat = fat_now - fat_old

    protein_adj = 0
    calorie_adj = 0
    notes = []

    if delta_lbm < -0.5:
        protein_adj = 15
        notes.append("Lean mass down: +15g protein daily")
    if delta_fat > 0.5 and abs(wt_now - wt_old) < 1.0:
        calorie_adj = -150
        notes.append("Fat mass up while weight flat: -150 kcal baseline, step floor 11k")

    return {
        "protein_adj_g": protein_adj,
        "calorie_adj_kcal": calorie_adj,
        "notes": "; ".join(notes) if notes else "Body composition stable"
    }

def clean_json_response(res: str) -> Optional[dict]:
    """Strips markdown code fences and parses JSON robustly."""
    if not res:
        return None
    clean = res.strip()
    match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean)
    if match:
        clean = match.group(1).strip()
    try:
        return json.loads(clean)
    except Exception:
        # Try finding the first { and last }
        start = clean.find("{")
        end = clean.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(clean[start:end+1])
            except Exception:
                pass
    return None

def reimagine_favorite_dish(favorite: dict, rules: dict, llm: LocalLLMClient) -> Optional[dict]:
    """Calls Local / Remote LLM to create an exciting new variation of a high-scoring favorite."""
    fav_name = favorite["name"]
    fav_rating = favorite.get("average_rating", 5.0)
    active_tools = rules.get("cooking_tools", ["stove", "oven", "grill", "instant_pot"])
    tools_str = ", ".join(active_tools)
    active_stores = rules.get("grocery_stores", ["aldi", "marianos", "jewel", "costco"])
    store_map = {"aldi": "Aldi", "marianos": "Mariano's", "jewel": "Jewel-Osco", "costco": "Costco"}
    stores_str = ", ".join(store_map.get(s, s.title()) for s in active_stores)

    exclusions_list = rules.get("exclusions", [])
    exclusions_str = ", ".join("NO " + x for x in exclusions_list) if exclusions_list else "NO asparagus, NO cilantro, NO pork"

    prompt = (
        f"You are an executive private chef specializing in Low-FODMAP, dairy-free family dining. "
        f"All ingredients MUST be staple grocery items sold at {stores_str} stores.\n\n"
        f"The family's favorite meal is '{fav_name}', rated {fav_rating:.1f}/5 by the kids. "
        f"Because this dish was served recently, design a fresh, re-imagined variation for this week's dinner.\n"
        f"Keep the same core protein and ensure prep time is 25 minutes or less.\n"
        f"Dietary exclusions: STRICTLY NO garlic, NO onion, NO dairy, NO gluten, {exclusions_str}.\n"
        f"Available kitchen tools: {tools_str}.\n\n"
        f"Return ONLY valid JSON with keys:\n"
        f"{{\n"
        f'  "name": "Creative Recipe Name",\n'
        f'  "prep_time_minutes": 20,\n'
        f'  "calories": 520,\n'
        f'  "protein_g": 48,\n'
        f'  "carbs_g": 8,\n'
        f'  "fat_g": 26,\n'
        f'  "recipe_markdown": "1. Step one... 2. Step two...",\n'
        f'  "cooking_tools": ["stove"]\n'
        f"}}"
    )

    try:
        res = llm.generate(prompt)
        data = clean_json_response(res)
        if data and "name" in data and "recipe_markdown" in data:
            logger.info("LLM successfully re-imagined '%s' into '%s'", fav_name, data["name"])
            return {
                "name": data["name"],
                "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
                "excluded_ingredients": json.dumps(rules.get("exclusions", [])),
                "cooking_tools": json.dumps(data.get("cooking_tools", ["stove"])),
                "aldi_verified": 1,
                "prep_time_minutes": min(int(data.get("prep_time_minutes", 25)), 30),
                "calories": int(data.get("calories", 500)),
                "protein_g": int(data.get("protein_g", 45)),
                "carbs_g": int(data.get("carbs_g", 10)),
                "fat_g": int(data.get("fat_g", 25)),
                "recipe_markdown": data["recipe_markdown"],
                "image_filename": favorite.get("image_filename", "lemon_chicken.jpg"),
                "reimagined_from": fav_name
            }
    except Exception as e:
        logger.warning("Failed to parse LLM re-imagination for '%s': %s", fav_name, e)
    return None

def synthesize_fresh_dish(target_protein: str, rules: dict, llm: LocalLLMClient, used_starches: List[str] = None) -> Optional[dict]:
    """Prompts Local / Remote LLM to invent an original Low-FODMAP, dairy-free dinner candidate."""
    active_tools = [t.lower() for t in rules.get("cooking_tools", ["stove", "oven"])]
    tools_str = ", ".join(active_tools)
    exclusions_list = rules.get("exclusions", [])
    exclusions_str = ", ".join("NO " + x for x in exclusions_list) if exclusions_list else "NO asparagus, NO cilantro, NO pork"

    starch_clause = ""
    if used_starches:
        cleaned_starches = [s.replace("_", " ") for s in used_starches if s]
        if cleaned_starches:
            starch_clause = (
                f"Side Dish Rule: The following starches/sides are ALREADY used: {', '.join(cleaned_starches)}. "
                f"STRICTLY DO NOT repeat these sides or starches. Pair with a distinct fresh side.\n"
            )

    chef = rules.get("diet", {}).get("chef", config.get("network", {}).get("chef_name", "Chef")) if "config" in locals() else rules.get("diet", {}).get("chef", "Chef")
    max_prep = rules.get("diet", {}).get("max_prep_minutes", 25)
    prompt = (
        f"You are an executive private chef specializing in 30-minute Low-FODMAP, dairy-free family dinners.\n"
        f"Create an innovative, delicious dinner recipe centered around {target_protein.upper()}.\n"
        f"Ingredients MUST be simple staple items available at Aldi.\n"
        f"Prep time MUST be {max_prep} minutes or less ({chef} cooks fast after work).\n"
        f"Dietary exclusions: STRICTLY NO garlic, NO onion, NO dairy, NO gluten, {exclusions_str}.\n"
        f"Available kitchen tools: {tools_str}. Strictly only use tools from this list.\n"
        f"{starch_clause}"
        f"Return ONLY valid JSON (replace placeholder text with your recipe):\n"
        f"{{\n"
        f'  "name": "Specific Creative Recipe Name featuring {target_protein.title()}",\n'
        f'  "prep_time_minutes": 20,\n'
        f'  "calories": 520,\n'
        f'  "protein_g": 46,\n'
        f'  "carbs_g": 12,\n'
        f'  "fat_g": 22,\n'
        f'  "recipe_markdown": "1. Step one... 2. Step two...",\n'
        f'  "cooking_tools": ["stove"]\n'
        f"}}"
    )
    try:
        res = llm.generate(prompt)
        data = clean_json_response(res)
        if data and "name" in data and "recipe_markdown" in data:
            name = data["name"].strip()
            if "Distinctive" in name or "Recipe Title" in name or "Placeholder" in name or "Specific Creative" in name:
                name = f"Pan-Seared {target_protein.title()} with Garden Vegetables"
            logger.info("LLM synthesized new recipe concept: '%s'", name)
            return {
                "name": name,
                "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
                "excluded_ingredients": json.dumps(rules.get("exclusions", [])),
                "cooking_tools": json.dumps(data.get("cooking_tools", ["stove"])),
                "aldi_verified": 1,
                "prep_time_minutes": min(int(data.get("prep_time_minutes", 25)), 30),
                "calories": int(data.get("calories", 510)),
                "protein_g": int(data.get("protein_g", 46)),
                "carbs_g": int(data.get("carbs_g", 12)),
                "fat_g": int(data.get("fat_g", 22)),
                "recipe_markdown": data["recipe_markdown"],
                "image_filename": "lemon_chicken.jpg"
            }
    except Exception as e:
        logger.warning("Failed to synthesize fresh recipe for protein '%s': %s", target_protein, e)
    return None

def detect_protein_category(name: str) -> str:
    n = name.lower()
    if "salmon" in n or "fish" in n or "cod" in n or "trout" in n or "shrimp" in n:
        return "seafood"
    if "beef" in n or "steak" in n or "sirloin" in n or "flank" in n or "taco" in n:
        return "beef"
    if "turkey" in n:
        return "turkey"
    return "chicken"

def dispatch_bluebubbles(message: str, config: dict):
    bb_cfg = config.get("network", {})
    url = bb_cfg.get("bluebubbles_url", "")
    password = bb_cfg.get("bluebubbles_password", "")
    recipient = bb_cfg.get("recipient_guid", "")
    if not url or not password or not recipient:
        logger.warning("BlueBubbles network config incomplete; skipping poll dispatch.")
        return False

    payload = {
        "chatGuid": recipient,
        "tempGuid": f"planner-{uuid.uuid4()}",
        "message": message
    }
    try:
        resp = requests.post(f"{url}/api/v1/message/text?password={password}", json=payload, timeout=15)
        if resp.status_code == 200:
            logger.info("Dispatched meal voting poll to %s via %s", recipient, url)
            return True
        else:
            logger.warning("BlueBubbles returned status %s: %s", resp.status_code, resp.text)
    except Exception as e:
        logger.error("Failed to dispatch meal poll: %s", e)
    return False

def main():
    cfg = load_config()
    rules = load_rules()
    hailo = HailoSemanticEngine()
    ai_stat = hailo.get_telemetry()
    logger.info("NPU AI Accelerator: %s (Online: %s, Temp: %s°C, Multi-Process: %s)", 
                ai_stat.get("name"), ai_stat.get("online"), ai_stat.get("temperature"), ai_stat.get("multi_process"))
    llm = LocalLLMClient()
    comp = evaluate_body_comp_delta()
    today = datetime.date.today()
    today_str = today.strftime("%Y-%m-%d")

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        # Step 1: Ensure meal_catalog last_served_date reflects actual history from scheduled_dinners
        cur.execute("""
            UPDATE meal_catalog SET
                last_served_date = (
                    SELECT MAX(sd.date) FROM scheduled_dinners sd
                    WHERE sd.meal_id = meal_catalog.id
                    AND (sd.status = 'served' OR sd.date < ?)
                )
            WHERE EXISTS (
                SELECT 1 FROM scheduled_dinners sd
                WHERE sd.meal_id = meal_catalog.id
                AND (sd.status = 'served' OR sd.date < ?)
            )
        """, (today_str, today_str))
        conn.commit()

        # Step 2: Retrieve all meals served or scheduled in the trailing 14 days
        fourteen_days_ago = (today - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
        recent_rows = cur.execute("""
            SELECT DISTINCT meal_id FROM scheduled_dinners
            WHERE date >= ? AND date < ? AND meal_id IS NOT NULL
        """, (fourteen_days_ago, today_str)).fetchall()
        recent_meal_ids = {r["meal_id"] for r in recent_rows if r["meal_id"]}

        # Also get names of recently served dinners
        recent_name_rows = cur.execute("""
            SELECT DISTINCT meal_name FROM scheduled_dinners
            WHERE date >= ? AND date < ? AND meal_name IS NOT NULL
        """, (fourteen_days_ago, today_str)).fetchall()
        recent_meal_names = {r["meal_name"].lower() for r in recent_name_rows if r["meal_name"]}

        all_meals = [dict(m) for m in cur.execute("SELECT * FROM meal_catalog").fetchall()]

    # Sync calendar rules first to catch any eating out events
    try:
        from engine.calendar_reader import sync_calendar_rules
        cal_sync = sync_calendar_rules()
        logger.info("Calendar sync result: %s", cal_sync)
    except Exception as e:
        logger.warning("Calendar sync during weekly planner skipped: %s", e)

    # Filter strictly by exclusions, cooking tools, and <= 30 min prep
    eligible = hailo.filter_meals_by_rules(all_meals, rules)

    candidate_list = []
    used_names = set()

    # Step 3: Handle Favorites
    # Favorites (rating >= 4.0):
    # - If served in trailing 14 days: STRICTLY REST to prevent duplicate weekly menus.
    # - If NOT served in trailing 14 days: Can repeat at most 1 family favorite.
    favorites = [
        m for m in eligible 
        if (m.get("total_ratings") or 0) > 0 and (m.get("average_rating") or 0.0) >= 4.0
    ]

    for fav in favorites:
        is_recent = (fav["id"] in recent_meal_ids) or is_dish_forbidden(fav["name"], recent_meal_names, rules)
        if is_recent:
            logger.info("Favorite '%s' was served within past 14 days or conflicts with recent dishes. Resting.", fav["name"])
            continue
        else:
            if fav["name"].lower() not in used_names and len(candidate_list) < 1:
                fav["tag"] = f"⭐ {fav['average_rating']:.1f}/5 (Family Favorite)"
                candidate_list.append(fav)
                used_names.add(fav["name"].lower())
                logger.info("Repeating family favorite '%s' (not served in last 14 days)", fav["name"])

    # Step 4: Actively synthesize 1-2 brand new recipes via LLM for variety
    exclusions = [e.lower() for e in rules.get("exclusions", [])]
    fish_excluded = ("fish" in exclusions or "seafood" in exclusions)
    proteins_needed = ["beef", "turkey", "chicken"] if fish_excluded else ["seafood", "beef", "chicken", "turkey"]
    existing_proteins = [detect_protein_category(m["name"]) for m in candidate_list]
    missing_proteins = [p for p in proteins_needed if p not in existing_proteins]

    existing_starches = [detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"] for c in candidate_list if detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"]]
    if missing_proteins and len(candidate_list) < 4:
        synth_target = missing_proteins[0]
        logger.info("Actively prompting LLM to synthesize fresh %s recipe for weekly rotation...", synth_target)
        synth_meal = synthesize_fresh_dish(synth_target, rules, llm, used_starches=existing_starches)
        if synth_meal and synth_meal["name"].lower() not in used_names and not is_dish_forbidden(synth_meal["name"], recent_meal_names, rules):
            with sqlite3.connect(DB_PATH) as conn:
                cur = conn.cursor()
                cur.execute("""
                    INSERT INTO meal_catalog (
                        name, diet_tags, excluded_ingredients, cooking_tools, aldi_verified,
                        prep_time_minutes, calories, protein_g, carbs_g, fat_g, recipe_markdown, image_filename
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO NOTHING
                """, (
                    synth_meal["name"], synth_meal["diet_tags"], synth_meal["excluded_ingredients"],
                    synth_meal["cooking_tools"], 1, synth_meal["prep_time_minutes"],
                    synth_meal["calories"], synth_meal["protein_g"], synth_meal["carbs_g"],
                    synth_meal["fat_g"], synth_meal["recipe_markdown"], synth_meal["image_filename"]
                ))
                new_id = cur.execute("SELECT id FROM meal_catalog WHERE name = ?", (synth_meal["name"],)).fetchone()[0]
                conn.commit()
            synth_meal["id"] = new_id
            synth_meal["tag"] = "✨ AI-Crafted Fresh Recipe"
            candidate_list.append(synth_meal)
            used_names.add(synth_meal["name"].lower())

    # Step 5: Fill remaining candidate slots from eligible meals NOT served in past 14 days
    # Prioritize meals with oldest / null last_served_date and mix protein categories
    unserved_eligible = [
        m for m in eligible
        if m["id"] not in recent_meal_ids 
        and not is_dish_forbidden(m["name"], recent_meal_names, rules)
        and m["name"].lower() not in used_names
        and (m.get("average_rating") or 5.0) > 2.5
    ]
    # Shuffle randomly within unserved to guarantee weekly variety
    random.shuffle(unserved_eligible)

    for m in unserved_eligible:
        if len(candidate_list) >= 6:
            break
        m_prot = detect_protein_category(m["name"])
        m_subcut = detect_protein_subcut(m["name"])
        if fish_excluded and m_prot == "seafood":
            continue
        existing_subcuts = [detect_protein_subcut(c["name"]) for c in candidate_list]
        if m_subcut in existing_subcuts:
            # Prevent duplicate cut in candidate list (e.g. only 1 flank steak option)
            continue
        m_sides = detect_dish_sides(m["name"], m.get("ingredients"))
        m_starch = m_sides["primary_starch"]
        existing_starches = [detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"] for c in candidate_list if detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"]]
        if m_starch and m_starch in existing_starches:
            # Prevent duplicate side / starch (e.g. only 1 sweet potato option)
            continue
        current_prot_counts = [detect_protein_category(c["name"]) for c in candidate_list].count(m_prot)
        # Cap any single protein at 2 out of the 6 options
        if current_prot_counts < 2:
            candidate_list.append(m)
            used_names.add(m["name"].lower())

    # If still fewer than 6, fill from blueprint
    available_tools = [t.lower() for t in rules.get("cooking_tools", ["stove", "oven"])]
    if len(candidate_list) < 6:
        blueprint = get_protein_blueprint(rules)
        for bp in blueprint:
            bp_subcut = bp.get("subcut") or detect_protein_subcut(bp["default_name"])
            existing_subcuts = [detect_protein_subcut(c["name"]) for c in candidate_list]
            if bp_subcut in existing_subcuts:
                continue
            bp_sides = detect_dish_sides(bp["default_name"])
            bp_starch = bp_sides["primary_starch"]
            existing_starches = [detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"] for c in candidate_list if detect_dish_sides(c["name"], c.get("ingredients"))["primary_starch"]]
            if bp_starch and bp_starch in existing_starches:
                continue

            if bp["default_name"].lower() not in used_names and not is_dish_forbidden(bp["default_name"], recent_meal_names, rules):
                # Look up or insert
                with sqlite3.connect(DB_PATH) as conn:
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    existing = cur.execute("SELECT * FROM meal_catalog WHERE name = ?", (bp["default_name"],)).fetchone()
                    if existing:
                        cand = dict(existing)
                        # Verify cooking tools strictly match kitchen capabilities
                        cand_tools_raw = cand.get("cooking_tools", "[\"stove\"]")
                        try:
                            cand_tools = json.loads(cand_tools_raw) if isinstance(cand_tools_raw, str) else (cand_tools_raw or ["stove"])
                        except Exception:
                            cand_tools = ["stove"]
                        if not all(any(avail in tool.lower() for avail in available_tools) for tool in cand_tools):
                            logger.info("Skipping '%s': required tools %s not in available tools %s", cand["name"], cand_tools, available_tools)
                            continue
                    else:
                        synth = synthesize_recipe_via_slm(bp, rules, llm, used_starches=existing_starches)
                        cur.execute("""
                            INSERT INTO meal_catalog (
                                name, diet_tags, excluded_ingredients, cooking_tools, aldi_verified,
                                prep_time_minutes, calories, protein_g, carbs_g, fat_g, recipe_markdown,
                                ingredients, image_filename
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(name) DO NOTHING
                        """, (
                            synth["name"], synth["diet_tags"], synth["excluded_ingredients"],
                            synth["cooking_tools"], 1, synth["prep_time_minutes"],
                            synth["calories"], synth["protein_g"], synth["carbs_g"],
                            synth["fat_g"], synth["recipe_markdown"], synth.get("ingredients", "[]"),
                            synth["image_filename"]
                        ))
                        new_id = cur.execute("SELECT id FROM meal_catalog WHERE name = ?", (synth["name"],)).fetchone()[0]
                        synth["id"] = new_id
                        cand = synth
                    conn.commit()
                candidate_list.append(cand)
                used_names.add(cand["name"].lower())
                if len(candidate_list) >= 6:
                    break

    plan_days = max(1, min(7, int(rules.get("plan_duration_days", 4) or 4)))

    # Fallback: guarantee at least plan_days candidates from eligible catalog meals
    # if strict 14-day/subcut/starch filters + offline LLM yielded fewer than plan_days.
    if len(candidate_list) < plan_days:
        chosen_ids = {m.get("id") for m in candidate_list if m.get("id")}
        fallback_pool = [
            m for m in eligible
            if m.get("id") not in chosen_ids
            and m["name"].lower() not in used_names
            and (m.get("average_rating") or 5.0) > 2.5
        ]
        # Prefer meals not served in last 14 days first, then oldest served
        fallback_pool.sort(key=lambda m: (
            1 if m.get("id") in recent_meal_ids else 0,
            m.get("last_served_date") or "0000-00-00"
        ))
        for m in fallback_pool:
            if len(candidate_list) >= plan_days:
                break
            candidate_list.append(m)
            used_names.add(m["name"].lower())
            chosen_ids.add(m.get("id"))
            logger.info("Fallback eligible meal added to meet %d-day menu: %s", plan_days, m["name"])

    candidates = candidate_list[:6]

    # Calculate next Monday
    days_to_monday = (0 - today.weekday()) % 7
    if days_to_monday == 0:
        days_to_monday = 7
    next_monday = today + datetime.timedelta(days=days_to_monday)
    week_start = next_monday.strftime("%Y-%m-%d")

    # Record into weekly_plans
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO weekly_plans (week_start_date, status, macro_targets, candidate_meals)
            VALUES (?, 'pending_vote', ?, ?)
        """, (
            week_start,
            json.dumps({"protein_adj_g": comp["protein_adj_g"], "calorie_adj_kcal": comp["calorie_adj_kcal"]}),
            json.dumps([m["id"] for m in candidates])
        ))
        plan_id = cur.lastrowid

        # Pre-schedule candidate dinners for plan_days (default Mon-Thu, 4 days)
        for offset, c in enumerate(candidates[:plan_days]):
            sched_date = (next_monday + datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
            existing = cur.execute("SELECT status FROM scheduled_dinners WHERE date = ?", (sched_date,)).fetchone()
            if existing and existing[0] in ('eating_out', 'skipped'):
                logger.info("Preserving existing '%s' status for %s", existing[0], sched_date)
                continue
            cur.execute("""
                INSERT OR REPLACE INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                VALUES (?, ?, ?, 'scheduled', 0)
            """, (sched_date, c["id"], c["name"]))

        conn.commit()

    # Format voting poll message for BlueBubbles
    active_tools_str = ", ".join(t.replace("_", " ").title() for t in rules.get("cooking_tools", ["stove"]))
    active_stores = rules.get("grocery_stores", ["aldi", "marianos", "jewel", "costco"])
    store_map = {"aldi": "Aldi", "marianos": "Mariano's", "jewel": "Jewel-Osco", "costco": "Costco"}
    stores_str = ", ".join(store_map.get(s, s.title()) for s in active_stores)
    chef = rules.get("diet", {}).get("chef") or cfg.get("network", {}).get("chef_name", "Chef")
    max_prep = rules.get("diet", {}).get("max_prep_minutes", 30)
    lines = [
        f"WEEKLY DINNER DRAFT | WEEK OF {week_start}\n",
        f"Target: 4-Day Adaptive Menu (Mon-Thu, {chef} <={max_prep}m prep)",
        f"Kitchen Tools: {active_tools_str}",
        f"Inventory: Strictly Grounded to {stores_str}",
        f"Metabolic Target: {comp['notes']}\n",
        f"Vote for your top 4 dinners (reply with numbers, e.g. '1, 4, 2, 5' or visit http://MealPlanner.local:8420):\n"
    ]
    for idx, c in enumerate(candidates, 1):
        raw_tools = c.get("cooking_tools", "[\"stove\"]")
        if isinstance(raw_tools, str):
            try:
                tools_list = json.loads(raw_tools)
            except Exception:
                tools_list = ["stove"]
        else:
            tools_list = raw_tools or ["stove"]
        tools_tag = "/".join(t.replace("_", " ").title() for t in tools_list)
        tag_str = f" - {c['tag']}" if "tag" in c else ""
        lines.append(f"{idx}. {c['name']} [{tools_tag}] ({c.get('prep_time_minutes', 25)} min, {c.get('protein_g', 45)}g P){tag_str}")

    poll_msg = "\n".join(lines)
    logger.info("Dispatching voting poll:\n%s", poll_msg)
    dispatch_bluebubbles(poll_msg, cfg)

if __name__ == "__main__":
    main()
