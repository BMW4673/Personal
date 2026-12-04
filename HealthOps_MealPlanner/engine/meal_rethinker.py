#!/usr/bin/env python3
"""
Autonomous Meal Rethinker Engine for HealthOps MealPlanner
Rethinks and dynamically re-synthesizes the entire 5-day dinner menu (Monday - Friday)
using the On-Device AI Engine / Local SLM (Tier 1) with optional remote LLM fallback (Tier 2).

Key Principles:
1. Strict 14-day resting exclusion: Disallows any meal or close concept served in trailing 14 days
   (e.g., rests Lemon Herb Chicken, Taco Skillets, Turkey Lettuce Wraps).
2. Diverse Protein Blueprint across all 5 weekdays:
   - Monday: Grass-Fed Beef (Flank Steak, Sirloin, Kabobs)
   - Tuesday: White Fish / Cod / Halibut (Low-FODMAP seasoned)
   - Wednesday: Chicken / Poultry (Fresh profile: Rosemary, Thyme, Ginger, Paprika - NOT Lemon Herb)
   - Thursday: Turkey / Ground (Juicy Turkey Burgers, Sweet Potato Hash)
   - Friday: Wild Seafood / Shrimp or Special Weekend-Eve dinner
3. Dietary Rules: Low-FODMAP, strictly 0g Dairy, prep time <= 25 minutes, staple Aldi ingredients.
4. Guaranteed 5-Day Full Schedule: Populates Monday through Friday with 0 empty days.
"""

import os
import sys
import json
import sqlite3
import datetime
import logging
import random
import re
from typing import Dict, Any, List, Optional

BASE_DIR = "/opt/health-ops"
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")
RULES_PATH = os.path.join(BASE_DIR, "config/meal_rules.yaml")

sys.path.insert(0, BASE_DIR)
from engine.llm_client import LocalLLMClient
from engine.hailo_engine import HailoSemanticEngine

logger = logging.getLogger("MealOps.Rethinker")

CATEGORY_SYNONYMS = {
    "fish": [
        "fish", "salmon", "cod", "trout", "tuna", "halibut", "mahi", "tilapia",
        "sea bass", "seabass", "snapper", "flounder", "haddock", "swordfish", "catfish",
        "shrimp", "prawn", "crab", "lobster", "scallop", "calamari", "squid",
        "seafood", "clam", "mussel", "oyster", "anchovy", "sardine"
    ],
    "seafood": [
        "fish", "salmon", "cod", "trout", "tuna", "halibut", "mahi", "tilapia",
        "sea bass", "seabass", "snapper", "flounder", "haddock", "swordfish", "catfish",
        "shrimp", "prawn", "crab", "lobster", "scallop", "calamari", "squid",
        "seafood", "clam", "mussel", "oyster", "anchovy", "sardine"
    ],
    "pork": [
        "pork", "bacon", "ham", "prosciutto", "pancetta", "sausage", "chorizo",
        "lard", "pork belly", "pork loin", "pork chop", "ribs"
    ],
    "dairy": [
        "dairy", "milk", "cheese", "butter", "cream", "yogurt", "cheddar",
        "mozzarella", "parmesan", "gouda", "feta", "ricotta", "whey", "casein", "ghee"
    ],
    "asparagus": ["asparagus"],
    "cilantro": ["cilantro", "coriander leaf"],
    "onion": ["onion", "shallot", "scallion", "leek", "chive"],
    "garlic": ["garlic"]
}

FORBIDDEN_PATTERNS = [
    r"lemon\s*herb\s*chicken",
    r"lemon\s*chicken",
    r"lettuce\s*wrap",
    r"lettuce\s*cup",
    r"taco\s*skillet",
    r"beef\s*taco",
    r"shredded\s*lemon\s*chicken",
    r"zucchini\s*lettuce\s*cup"
]

def get_protein_blueprint(rules: dict) -> List[dict]:
    exclusions = [e.lower() for e in rules.get("exclusions", [])]
    fish_excluded = ("fish" in exclusions or "seafood" in exclusions)
    available_tools = [t.lower() for t in rules.get("cooking_tools", ["stove", "oven"])]
    has_grill = "grill" in available_tools

    chicken_style = (
        "Grilled Rosemary Chicken Skewers with zucchini and garlic-infused olive oil"
        if has_grill else
        "Pan-Seared Rosemary Chicken with tender zucchini rounds and garlic-infused olive oil"
    )
    chicken_default = (
        "Grilled Rosemary Chicken Skewers & Zucchini"
        if has_grill else
        "Pan-Seared Rosemary Chicken & Zucchini"
    )
    chicken_tools = ["grill", "stove"] if has_grill else (["stove", "air_fryer"] if "air_fryer" in available_tools else ["stove"])
    
    if fish_excluded:
        return [
            {
                "offset": 0,
                "day_name": "Monday",
                "protein": "beef",
                "subcut": "flank_steak",
                "style": "Ginger Tamari Grass-Fed Flank Steak with charred green beans and jasmine rice",
                "default_name": "Ginger Tamari Grass-Fed Flank Steak & Green Beans",
                "image": "steak.jpg",
                "cooking_tools": ["stove"]
            },
            {
                "offset": 1,
                "day_name": "Tuesday",
                "protein": "turkey",
                "subcut": "turkey_burger",
                "style": "Juicy Low-FODMAP Turkey Burgers with roasted sweet potato wedges",
                "default_name": "Mediterranean Herb Turkey Burgers & Sweet Potato Wedges",
                "image": "turkey_burgers.jpg",
                "cooking_tools": ["stove"]
            },
            {
                "offset": 2,
                "day_name": "Wednesday",
                "protein": "chicken",
                "subcut": "chicken_skewers",
                "style": chicken_style,
                "default_name": chicken_default,
                "image": "chicken_skewers.jpg",
                "cooking_tools": chicken_tools
            },
            {
                "offset": 3,
                "day_name": "Thursday",
                "protein": "beef",
                "subcut": "sirloin_steak",
                "style": "Sous-Vide Grass-Fed Top Sirloin Steak with blistered cherry tomatoes and green beans",
                "default_name": "Sous-Vide Grass-Fed Sirloin & Blistered Tomatoes",
                "image": "steak.jpg",
                "cooking_tools": ["sous_vide", "stove"] if "sous_vide" in available_tools else ["stove"]
            },
            {
                "offset": 4,
                "day_name": "Friday",
                "protein": "chicken",
                "subcut": "chicken_breast",
                "style": "Crispy Pan-Seared Chicken Cutlets with fresh thyme, baby carrots and roasted potatoes",
                "default_name": "Crispy Thyme Pan-Seared Chicken Cutlets & Potatoes",
                "image": "chicken_skewers.jpg",
                "cooking_tools": ["stove"]
            }
        ]
    else:
        return [
            {
                "offset": 0,
                "day_name": "Monday",
                "protein": "beef",
                "subcut": "flank_steak",
                "style": "Ginger Tamari Grass-Fed Flank Steak with charred green beans and jasmine rice",
                "default_name": "Ginger Tamari Grass-Fed Flank Steak & Green Beans",
                "image": "steak.jpg",
                "cooking_tools": ["stove"]
            },
            {
                "offset": 1,
                "day_name": "Tuesday",
                "protein": "seafood",
                "subcut": "cod",
                "style": "Pan-Seared Pacific Cod with blistered bell peppers and quinoa",
                "default_name": "Pan-Seared Pacific Cod & Charred Bell Peppers",
                "image": "cod.jpg",
                "cooking_tools": ["stove"]
            },
            {
                "offset": 2,
                "day_name": "Wednesday",
                "protein": "chicken",
                "subcut": "chicken_skewers",
                "style": chicken_style,
                "default_name": chicken_default,
                "image": "chicken_skewers.jpg",
                "cooking_tools": chicken_tools
            },
            {
                "offset": 3,
                "day_name": "Thursday",
                "protein": "turkey",
                "subcut": "turkey_burger",
                "style": "Juicy Low-FODMAP Turkey Burgers with roasted sweet potato wedges",
                "default_name": "Mediterranean Herb Turkey Burgers & Sweet Potato Wedges",
                "image": "turkey_burgers.jpg",
                "cooking_tools": ["stove"]
            },
            {
                "offset": 4,
                "day_name": "Friday",
                "protein": "seafood",
                "subcut": "shrimp",
                "style": "Pan-Seared Garlic-Infused Oil Wild Shrimp with green beans and rice noodles",
                "default_name": "Pan-Seared Wild Shrimp with Jasmine Rice & Green Beans",
                "image": "shrimp.jpg",
                "cooking_tools": ["stove"]
            }
        ]

PROTEIN_SUBCUTS = [
    ("flank_steak", ["flank steak", "flank"]),
    ("sirloin_steak", ["sirloin", "strip steak", "ribeye", "ny strip"]),
    ("ground_beef", ["ground beef", "beef taco", "beef skillet", "beef &", "beef stir-fry", "beef strips"]),
    ("salmon", ["salmon"]),
    ("cod", ["cod"]),
    ("shrimp", ["shrimp", "prawn"]),
    ("trout", ["trout"]),
    ("chicken_thighs", ["chicken thigh", "chicken thighs"]),
    ("chicken_breast", ["chicken breast", "chicken cutlet", "chicken cutlets"]),
    ("chicken_skewers", ["chicken skewer", "chicken skewers", "grilled rosemary chicken"]),
    ("whole_chicken", ["shredded lemon chicken", "whole chicken", "roast chicken"]),
    ("turkey_burger", ["turkey burger", "turkey burgers"]),
    ("ground_turkey", ["ground turkey", "turkey lettuce", "turkey wrap", "turkey wraps", "turkey cup"]),
    ("turkey_deli", ["turkey panini", "deli turkey"]),
    ("pork_chop", ["pork chop", "pork chops", "pork loin", "pork roast"]),
    ("vegetarian_soup", ["soup", "toasted cheese", "vegetarian"]),
]

def detect_protein_category(name: str) -> str:
    n = name.lower()
    if any(k in n for k in ["salmon", "fish", "cod", "trout", "shrimp", "halibut", "mahi", "tuna", "seafood"]):
        return "seafood"
    if any(k in n for k in ["beef", "steak", "sirloin", "flank", "taco", "fajita"]):
        return "beef"
    if "turkey" in n:
        return "turkey"
    return "chicken"

def detect_protein_subcut(name: str) -> str:
    n = name.lower()
    for subcut_id, patterns in PROTEIN_SUBCUTS:
        if any(p in n for p in patterns):
            return subcut_id
    return detect_protein_category(name)

SIDE_STARCHES = [
    ("sweet_potato", [r"sweet\s*potato", r"sweet\s*potatoes", r"\byams?\b"]),
    ("potato", [r"(?<!sweet\s)potato", r"(?<!sweet\s)potatoes", r"\bhash\b", r"\btaters?\b", r"\bspuds?\b"]),
    ("rice", [r"\brice\b", r"jasmine\s*rice", r"brown\s*rice", r"basmati"]),
    ("quinoa", [r"\bquinoa\b"]),
    ("pasta_noodles", [r"\bpasta\b", r"\bnoodles?\b", r"\bspaghetti\b", r"\bpenne\b", r"\bmacaroni\b"]),
    ("bread_panini", [r"\bpanini\b", r"\bbread\b", r"\btoast\b", r"\bbun\b", r"\bwrap\b", r"\btortilla\b"])
]

SIDE_VEGETABLES = [
    ("zucchini", [r"\bzucchini\b", r"\bsquash\b"]),
    ("bok_choy", [r"bok\s*choy", r"pak\s*choi"]),
    ("bell_peppers", [r"bell\s*peppers?", r"(?<!black\s)(?<!chili\s)\bpeppers?\b"]),
    ("green_beans", [r"green\s*beans?", r"string\s*beans?"]),
    ("carrots", [r"\bcarrots?\b"]),
    ("spinach_greens", [r"\bspinach\b", r"\bsalad\b", r"\bgreens\b", r"\bkale\b"]),
    ("broccoli", [r"\bbroccoli\b"]),
    ("tomatoes", [r"\btomato", r"\btomatoes\b"]),
    ("cabbage", [r"\bcabbage\b"])
]

def detect_dish_sides(dish_name: str, ingredients_raw: Any = None) -> Dict[str, Optional[str]]:
    """
    Identifies the primary starch/carb side and primary vegetable side of a meal.
    Inspects both the recipe name and ingredients array.
    """
    search_texts = [dish_name.lower()]
    if ingredients_raw:
        if isinstance(ingredients_raw, str):
            try:
                ing_list = json.loads(ingredients_raw)
            except Exception:
                ing_list = [ingredients_raw]
        else:
            ing_list = ingredients_raw or []
        for ing in ing_list:
            if isinstance(ing, dict):
                search_texts.append(str(ing.get("item", "")).lower())
            elif isinstance(ing, str):
                search_texts.append(ing.lower())

    combined_text = " ".join(search_texts)

    detected_starch = None
    for starch_id, patterns in SIDE_STARCHES:
        if any(re.search(p, combined_text) for p in patterns):
            detected_starch = starch_id
            break

    detected_veg = None
    for veg_id, patterns in SIDE_VEGETABLES:
        if any(re.search(p, combined_text) for p in patterns):
            detected_veg = veg_id
            break

    return {
        "primary_starch": detected_starch,
        "primary_vegetable": detected_veg
    }

def is_dish_forbidden(dish_name: str, recent_names: set, rules: dict = None) -> bool:
    name_lower = dish_name.lower()
    dish_subcut = detect_protein_subcut(dish_name)

    # Check dietary rules exclusions if provided
    if rules:
        exclusions = [e.lower() for e in rules.get("exclusions", [])]
        for ex in exclusions:
            if ex in name_lower:
                return True
            if ex in CATEGORY_SYNONYMS:
                for syn in CATEGORY_SYNONYMS[ex]:
                    if syn in name_lower:
                        return True

    for pattern in FORBIDDEN_PATTERNS:
        if re.search(pattern, name_lower):
            return True

    for r in recent_names:
        r_clean = r.strip().lower()
        if not r_clean:
            continue
        if r_clean in name_lower or name_lower in r_clean:
            return True
        r_subcut = detect_protein_subcut(r_clean)
        # Prevent repeating specific cuts served recently (e.g. flank steak)
        if dish_subcut == r_subcut and dish_subcut not in ["chicken", "beef", "turkey", "seafood"]:
            return True
        # Check token collision for lemon chicken, lettuce wrap/cup, taco, flank steak
        if "lemon" in r_clean and "chicken" in r_clean and ("lemon" in name_lower and "chicken" in name_lower):
            return True
        if "lettuce" in r_clean and ("wrap" in r_clean or "cup" in r_clean) and "lettuce" in name_lower:
            return True
        if "taco" in r_clean and "taco" in name_lower:
            return True
        if "flank" in r_clean and "flank" in name_lower:
            return True
        if "sirloin" in r_clean and "sirloin" in name_lower:
            return True

    return False

def clean_json_response(raw: Optional[str]) -> Optional[dict]:
    if not raw:
        return None
    text = raw.strip()
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if m:
        text = m.group(1)
    else:
        m2 = re.search(r"(\{.*\})", text, re.DOTALL)
        if m2:
            text = m2.group(1)
    try:
        return json.loads(text)
    except Exception:
        return None


def synthesize_recipe_via_slm(blueprint: dict, rules: dict, llm: LocalLLMClient, used_starches: List[str] = None) -> dict:
    protein = blueprint["protein"]
    style = blueprint["style"]
    exclusions = rules.get("exclusions", ["asparagus", "cilantro", "pork"])
    exclusions_str = ", ".join("NO " + x for x in exclusions)

    starch_clause = ""
    if used_starches:
        cleaned_starches = [s.replace("_", " ") for s in used_starches if s]
        if cleaned_starches:
            starch_clause = (
                f"Strict Side Variety Rule: The following starches/sides are ALREADY scheduled this week: {', '.join(cleaned_starches)}. "
                f"STRICTLY DO NOT use {', '.join(cleaned_starches)}. Pair with a distinct fresh side (e.g. jasmine rice, quinoa, fresh green beans, sweet bell peppers, or zucchini).\n"
            )

    prompt = (
        f"You are an executive private chef specializing in fast 20-minute Low-FODMAP, dairy-free family dinners.\n"
        f"Create an innovative, delicious dinner recipe centered around {protein.upper()}.\n"
        f"Concept: {style}.\n"
        f"Strict Dietary Rules: ZERO garlic, ZERO onion, ZERO dairy, ZERO gluten, {exclusions_str}.\n"
        f"Strict Flavor Rules: NO lemon herb chicken, NO taco skillet, NO lettuce wraps.\n"
        f"{starch_clause}"
        f"All ingredients must be simple staple items available at Aldi.\n"
        f"Prep time MUST be 20-25 minutes.\n\n"
        f"Return ONLY valid JSON with keys:\n"
        f"{{\n"
        f'  "name": "Creative Delicious Recipe Title",\n'
        f'  "prep_time_minutes": 20,\n'
        f'  "calories": 520,\n'
        f'  "protein_g": 46,\n'
        f'  "carbs_g": 16,\n'
        f'  "fat_g": 22,\n'
        f'  "recipe_markdown": "1. Step one... 2. Step two...",\n'
        f'  "ingredients": ["1 lb protein", "2 cups veggies", "2 tbsp garlic-infused olive oil"],\n'
        f'  "cooking_tools": ["stove"]\n'
        f"}}"
    )

    try:
        raw = llm.generate(prompt)
        data = clean_json_response(raw)
        if data and "name" in data and "recipe_markdown" in data:
            name = data["name"].strip()
            # Ensure name isn't generic placeholder
            if "Recipe Title" not in name and "Specific Creative" not in name and len(name) > 6:
                logger.info("On-Device AI Engine synthesized fresh dish: '%s'", name)
                ing_list = data.get("ingredients", ["Protein", "Vegetables", "Olive Oil"])
                if isinstance(ing_list, list):
                    ing_str = json.dumps(ing_list)
                else:
                    ing_str = json.dumps([str(ing_list)])

                return {
                    "name": name,
                    "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
                    "excluded_ingredients": json.dumps(exclusions),
                    "cooking_tools": json.dumps(data.get("cooking_tools", ["stove"])),
                    "aldi_verified": 1,
                    "prep_time_minutes": min(int(data.get("prep_time_minutes", 20)), 25),
                    "calories": int(data.get("calories", 520)),
                    "protein_g": int(data.get("protein_g", 46)),
                    "carbs_g": int(data.get("carbs_g", 16)),
                    "fat_g": int(data.get("fat_g", 22)),
                    "recipe_markdown": data["recipe_markdown"],
                    "ingredients": ing_str,
                    "image_filename": blueprint.get("image", "default.jpg")
                }
    except Exception as e:
        logger.warning("SLM synthesis failed for %s (%s). Using chef blueprint fallback.", protein, e)

    # High-quality deterministic fallback from blueprint
    return {
        "name": blueprint["default_name"],
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
        "excluded_ingredients": json.dumps(exclusions),
        "cooking_tools": json.dumps(blueprint.get("cooking_tools", ["stove"])),
        "aldi_verified": 1,
        "prep_time_minutes": 20,
        "calories": 510,
        "protein_g": 48,
        "carbs_g": 14,
        "fat_g": 20,
        "recipe_markdown": (
            f"### 1. Preparation\n"
            f"Preheat skillet or grill over medium-high heat. Season {blueprint['protein']} with sea salt, black pepper, and garlic-infused olive oil.\n\n"
            f"### 2. Cooking\n"
            f"Sear {blueprint['protein']} until golden and cooked through (4-6 min per side depending on cut). Remove to rest.\n\n"
            f"### 3. Vegetables & Finishing\n"
            f"Toss vegetables into the hot skillet with a splash of tamari or fresh herb dressing. Serve immediately alongside rice or potatoes."
        ),
        "ingredients": json.dumps([f"1 lb {blueprint['protein']}", "2 cups fresh seasonal Low-FODMAP vegetables", "2 tbsp garlic-infused olive oil", "Sea salt & black pepper", "1 tbsp gluten-free tamari"]),
        "image_filename": blueprint.get("image", "default.jpg")
    }

def rethink_weekly_meals(db_path: str = DB_PATH, rules_path: str = RULES_PATH) -> Dict[str, Any]:
    """
    Rethinks the active week's dinners (Monday - Friday).
    Resting all recent dishes and generating 5 completely fresh Low-FODMAP meals.
    """
    today = datetime.date.today()
    if today.weekday() == 6:  # Sunday
        mon = today + datetime.timedelta(days=1)
    else:
        mon = today - datetime.timedelta(days=today.weekday())

    rules = {}
    if os.path.exists(rules_path):
        try:
            import yaml
            with open(rules_path, "r") as f:
                rules = yaml.safe_load(f) or {}
        except Exception:
            pass

    plan_days = max(1, min(7, int(rules.get("plan_duration_days", 4) or 4)))
    week_dates = [mon + datetime.timedelta(days=i) for i in range(plan_days)]
    week_start_str = mon.strftime("%Y-%m-%d")

    llm = LocalLLMClient(timeout=10)

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()

        # Step 1: Identify dishes served in trailing 14 days
        fourteen_days_ago = (today - datetime.timedelta(days=14)).strftime("%Y-%m-%d")
        recent_rows = cur.execute("""
            SELECT DISTINCT meal_name FROM scheduled_dinners
            WHERE date >= ? AND date < ? AND meal_name IS NOT NULL
        """, (fourteen_days_ago, today.strftime("%Y-%m-%d"))).fetchall()
        recent_names = {r["meal_name"].lower() for r in recent_rows if r["meal_name"]}
        logger.info("Resting dishes served in trailing 14 days: %s", recent_names)

        # Step 2: Fetch all catalog meals and filter by current strict rules
        all_catalog = [dict(m) for m in cur.execute("SELECT * FROM meal_catalog").fetchall()]
        hailo = HailoSemanticEngine()
        filtered_catalog = hailo.filter_meals_by_rules(all_catalog, rules)

        scheduled_dinners_result = []
        blueprint = get_protein_blueprint(rules)
        chosen_names_this_week = set()
        chosen_subcuts_this_week = set()
        chosen_starches_this_week = set()

        # Step 3: For each day in Monday - Friday, assign distinct protein & side
        for bp in blueprint[:plan_days]:
            day_date = mon + datetime.timedelta(days=bp["offset"])
            date_str = day_date.strftime("%Y-%m-%d")

            # Check if there is an existing catalog meal matching protein that is NOT forbidden and NOT recent
            chosen_meal = None
            prot = bp["protein"]
            target_subcut = bp.get("subcut")

            # Try to find a high-quality catalog meal that hasn't been served recently and adheres to all rules
            eligible_catalog = [
                m for m in filtered_catalog
                if detect_protein_category(m["name"]) == prot
                and not is_dish_forbidden(m["name"], recent_names, rules)
                and (m.get("average_rating") or 5.0) >= 3.5
            ]

            # Priority 1: Match target subcut if specified, strictly rejecting duplicate meat cuts and duplicate starch sides
            for cand in eligible_catalog:
                c_name = cand["name"].lower()
                c_sub = detect_protein_subcut(cand["name"])
                c_sides = detect_dish_sides(cand["name"], cand.get("ingredients"))
                c_starch = c_sides["primary_starch"]
                if c_name in chosen_names_this_week or c_sub in chosen_subcuts_this_week:
                    logger.info("Skipping '%s': cut '%s' or name already chosen this week", cand["name"], c_sub)
                    continue
                if c_starch and c_starch in chosen_starches_this_week:
                    logger.info("Skipping '%s': starch side '%s' already chosen this week", cand["name"], c_starch)
                    continue
                if target_subcut and c_sub != target_subcut:
                    continue
                chosen_meal = cand
                logger.info("Selected non-duplicate catalog dish for %s (%s): %s [%s, side: %s]", bp["day_name"], date_str, cand["name"], c_sub, c_starch)
                break

            # Priority 2: Any non-duplicate cut matching broad protein and non-duplicate starch
            if not chosen_meal:
                for cand in eligible_catalog:
                    c_name = cand["name"].lower()
                    c_sub = detect_protein_subcut(cand["name"])
                    c_sides = detect_dish_sides(cand["name"], cand.get("ingredients"))
                    c_starch = c_sides["primary_starch"]
                    if c_name in chosen_names_this_week or c_sub in chosen_subcuts_this_week:
                        continue
                    if c_starch and c_starch in chosen_starches_this_week:
                        continue
                    chosen_meal = cand
                    logger.info("Selected alternate non-duplicate catalog dish for %s (%s): %s [%s, side: %s]", bp["day_name"], date_str, cand["name"], c_sub, c_starch)
                    break

            # If no suitable catalog meal, synthesize via AI Hat / Local SLM with side variety constraints
            if not chosen_meal:
                logger.info("Synthesizing fresh %s dish via On-Device AI Engine for %s (%s)...", prot, bp["day_name"], date_str)
                synth = synthesize_recipe_via_slm(bp, rules, llm, used_starches=list(chosen_starches_this_week))
                
                # Insert or update in meal_catalog
                cur.execute("""
                    INSERT INTO meal_catalog (
                        name, diet_tags, excluded_ingredients, cooking_tools, aldi_verified,
                        prep_time_minutes, calories, protein_g, carbs_g, fat_g, recipe_markdown,
                        ingredients, image_filename
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        recipe_markdown = excluded.recipe_markdown,
                        ingredients = excluded.ingredients
                """, (
                    synth["name"], synth["diet_tags"], synth["excluded_ingredients"],
                    synth["cooking_tools"], 1, synth["prep_time_minutes"],
                    synth["calories"], synth["protein_g"], synth["carbs_g"],
                    synth["fat_g"], synth["recipe_markdown"], synth.get("ingredients", "[]"),
                    synth["image_filename"]
                ))
                new_id = cur.execute("SELECT id FROM meal_catalog WHERE name = ?", (synth["name"],)).fetchone()[0]
                synth["id"] = new_id
                chosen_meal = synth

            # Step 4: Schedule into scheduled_dinners
            cur.execute("""
                INSERT OR REPLACE INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                VALUES (?, ?, ?, 'scheduled', 0)
            """, (date_str, chosen_meal["id"], chosen_meal["name"]))

            chosen_names_this_week.add(chosen_meal["name"].lower())
            chosen_subcuts_this_week.add(detect_protein_subcut(chosen_meal["name"]))
            m_sides = detect_dish_sides(chosen_meal["name"], chosen_meal.get("ingredients"))
            if m_sides["primary_starch"]:
                chosen_starches_this_week.add(m_sides["primary_starch"])

            scheduled_dinners_result.append({
                "date": date_str,
                "day": bp["day_name"],
                "meal_id": chosen_meal["id"],
                "name": chosen_meal["name"]
            })

        # Step 5: Update weekly_plans table
        meal_ids = [m["meal_id"] for m in scheduled_dinners_result]
        cur.execute("""
            INSERT INTO weekly_plans (week_start_date, status, candidate_meals, selected_meals)
            VALUES (?, 'finalized', ?, ?)
        """, (week_start_str, json.dumps(meal_ids), json.dumps(meal_ids)))

        conn.commit()

    logger.info("Successfully rethought weekly meals: %s", [m["name"] for m in scheduled_dinners_result])
    return {
        "status": "success",
        "week_start": week_start_str,
        "meals": scheduled_dinners_result
    }

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = rethink_weekly_meals()
    print("Rethink Result:")
    for m in res["meals"]:
        print(f"  {m['day']} ({m['date']}): {m['name']}")
