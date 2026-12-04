#!/usr/bin/env python3
"""
Taste Insights & Everyday Recipe Discovery Engine
1. Analyzes household collected ratings, served history, and dietary rules to build
   a live Household Taste Profile.
2. Discovers new real-world recipes from everyday-ingredient sources (Budget Bytes
   RSS + TheMealDB open API) and supports Apple News / web recipe adaptation.
3. Rejects recipes containing rare or expensive gourmet ingredients.
4. Leverages configured LLM (or local SLM fallback) to adapt top
   matches to Low-FODMAP & household exclusion rules.
"""

import os
import re
import sys
import json
import html
import time
import hashlib
import logging
import sqlite3
import datetime
import urllib.request
import xml.etree.ElementTree as ET
from typing import Dict, Any, List, Optional, Tuple

import yaml

BASE_DIR = "/opt/health-ops"
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")
RULES_PATH = os.path.join(BASE_DIR, "config/meal_rules.yaml")
INSIGHTS_CACHE_PATH = os.path.join(BASE_DIR, "db/taste_insights_cache.json")
DISCOVERY_CACHE_PATH = os.path.join(BASE_DIR, "db/discovery_cache.json")

sys.path.insert(0, BASE_DIR)
from engine.llm_client import LocalLLMClient
from engine.hailo_engine import CATEGORY_SYNONYMS
from engine.recipe_parser import assign_department, detect_cooking_tools

logger = logging.getLogger("HealthOps.Discovery")

RARE_EXPENSIVE_INGREDIENTS = [
    "truffle", "truffle oil", "saffron", "caviar", "foie gras",
    "wagyu", "kobe", "veal", "rack of lamb", "lamb chop", "lamb shank",
    "duck breast", "duck leg", "duck confit", "venison", "bison", "elk", "rabbit",
    "lobster", "king crab", "crabmeat", "crab meat", "scallop", "scallops",
    "abalone", "uni", "oyster", "oysters", "squid ink", "escargot",
    "morel", "chanterelle", "porcini", "matsutake", "black garlic",
    "pine nut", "pine nuts", "macadamia", "marcona",
    "vanilla bean", "vanilla pod", "yuzu", "finger lime", "edible gold",
    "preserved lemon", "harissa paste", "saffron threads", "bone marrow",
    "jamon iberico", "prosciutto di parma", "goose fat"
]

BUDGET_BYTES_FEEDS = [
    ("Budget Bytes Chicken", "https://www.budgetbytes.com/category/recipes/meat-and-poultry/chicken/feed/"),
    ("Budget Bytes Beef", "https://www.budgetbytes.com/category/recipes/meat-and-poultry/beef/feed/"),
    ("Budget Bytes Turkey", "https://www.budgetbytes.com/category/recipes/meat-and-poultry/turkey/feed/"),
    ("Budget Bytes Slow Cooker", "https://www.budgetbytes.com/category/recipes/slow-cooker/feed/"),
    ("Budget Bytes Main Dish", "https://www.budgetbytes.com/category/recipes/main-dish/feed/"),
]


def load_rules(rules_path: str = RULES_PATH) -> Dict[str, Any]:
    if os.path.exists(rules_path):
        with open(rules_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def detect_rare_expensive_ingredients(text: str) -> List[str]:
    """Returns any rare or expensive specialty ingredients detected in recipe text."""
    low = (text or "").lower()
    hits = []
    for item in RARE_EXPENSIVE_INGREDIENTS:
        if re.search(rf"\b{re.escape(item)}\b", low):
            hits.append(item)
    return hits


def _strip_html(raw: str) -> str:
    txt = re.sub(r"<[^>]+>", " ", raw or "")
    txt = html.unescape(txt)
    return re.sub(r"\s+", " ", txt).strip()


def _detect_protein(text: str) -> str:
    low = text.lower()
    if any(w in low for w in ("beef", "steak", "sirloin", "flank", "chuck", "brisket", "burger", "meatball")):
        return "Beef"
    if "turkey" in low:
        return "Turkey"
    if "chicken" in low:
        return "Chicken"
    if any(w in low for w in ("salmon", "cod", "trout", "shrimp", "fish", "tuna")):
        return "Seafood"
    if any(w in low for w in ("pork", "bacon", "ham", "sausage")):
        return "Pork"
    return "Other"


def compute_taste_insights(
    db_path: str = DB_PATH,
    rules_path: str = RULES_PATH,
    use_llm: bool = False,
    force_refresh: bool = False
) -> Dict[str, Any]:
    """Builds a household culinary profile from ratings, served frequency, and rules."""
    if not force_refresh and os.path.exists(INSIGHTS_CACHE_PATH):
        try:
            with open(INSIGHTS_CACHE_PATH, "r", encoding="utf-8") as f:
                cached = json.load(f)
            # Reuse cache if under 6 hours old and not upgrading with LLM
            age = time.time() - cached.get("generated_ts", 0)
            if age < 21600 and (not use_llm or cached.get("llm_powered")):
                return cached
        except Exception:
            pass

    rules = load_rules(rules_path)
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        catalog = [dict(r) for r in conn.execute("SELECT * FROM meal_catalog").fetchall()]
        ratings = [dict(r) for r in conn.execute("SELECT * FROM meal_ratings ORDER BY rating_id DESC").fetchall()]
        sched = [dict(r) for r in conn.execute("SELECT * FROM scheduled_dinners ORDER BY date DESC LIMIT 40").fetchall()]

    # Weight meals by rating & times served
    protein_weights: Dict[str, float] = {}
    flavor_hits: Dict[str, float] = {}
    tool_weights: Dict[str, float] = {}
    prep_samples: List[int] = []
    protein_g_samples: List[int] = []
    top_favorites: List[Dict[str, Any]] = []

    flavor_themes = {
        "Herb & Citrus Seared": ["lemon", "herb", "rosemary", "thyme", "oregano", "mediterranean", "mint"],
        "Tamari / Ginger Savory": ["tamari", "ginger", "stir-fry", "stir fry", "sesame"],
        "Crispy Cutlets & Roasted Potatoes": ["crispy", "cutlet", "cutlets", "potato", "sweet potato", "sheet-pan", "sheet pan"],
        "Skillet & Burger Classics": ["skillet", "burger", "burgers", "sirloin", "flank", "steak"],
        "Slow Cooker & Comfort Bowls": ["slow cooker", "birria", "soup", "bowl", "bowls", "instant pot"],
    }

    for m in catalog:
        avg_r = float(m.get("average_rating") or 0.0)
        tot_r = int(m.get("total_ratings") or 0)
        served = int(m.get("times_served") or 0)
        if tot_r == 0 and served == 0:
            continue

        weight = (avg_r * 2.0 if tot_r > 0 else 4.0) + min(served, 4) * 1.2
        prot = _detect_protein(m["name"])
        if prot not in ("Seafood", "Pork"):
            protein_weights[prot] = protein_weights.get(prot, 0.0) + weight

        low_text = (m["name"] + " " + (m.get("recipe_markdown") or "")).lower()
        for theme, kws in flavor_themes.items():
            if any(kw in low_text for kw in kws):
                flavor_hits[theme] = flavor_hits.get(theme, 0.0) + weight

        try:
            tools = json.loads(m.get("cooking_tools") or '["stove"]')
        except Exception:
            tools = ["stove"]
        for t in tools:
            if t in rules.get("cooking_tools", []):
                tool_weights[t] = tool_weights.get(t, 0.0) + weight

        if avg_r >= 4.0 or tot_r == 0:
            if m.get("prep_time_minutes"):
                prep_samples.append(int(m["prep_time_minutes"]))
            if m.get("protein_g"):
                protein_g_samples.append(int(m["protein_g"]))

        if avg_r >= 4.0 and tot_r > 0:
            top_favorites.append({
                "id": m["id"],
                "name": m["name"],
                "rating": round(avg_r, 1),
                "votes": tot_r,
                "prep": m.get("prep_time_minutes", 25),
                "protein_g": m.get("protein_g", 45),
            })

    top_favorites.sort(key=lambda x: (-x["rating"], -x["votes"], x["name"]))

    # Per-rater household insights
    rater_likes: Dict[str, List[str]] = {}
    for r in ratings:
        if int(r.get("rating") or 0) >= 4:
            rater_likes.setdefault(r.get("rater_name", "Family"), []).append(r.get("meal_name", ""))

    preferred_proteins = [k for k, _ in sorted(protein_weights.items(), key=lambda kv: -kv[1])] or ["Beef", "Turkey", "Chicken"]
    winning_styles = [k for k, _ in sorted(flavor_hits.items(), key=lambda kv: -kv[1])][:4]
    preferred_tools = [k for k, _ in sorted(tool_weights.items(), key=lambda kv: -kv[1])][:4]
    avg_prep = round(sum(prep_samples) / len(prep_samples)) if prep_samples else 22
    avg_prot = round(sum(protein_g_samples) / len(protein_g_samples)) if protein_g_samples else 46

    diet = rules.get("diet", {})
    exclusions = rules.get("exclusions", [])
    cooked_count = sum(1 for s in sched if s.get("status") in ("served", "scheduled"))

    summary_fallback = (
        f"Household ratings strongly favor {', '.join(preferred_proteins[:3])} dinners averaging {avg_prot}g protein in ~{avg_prep} min prep, "
        f"especially {', '.join(winning_styles[:2]).lower() if winning_styles else 'simple seared proteins'}. "
        f"All suggestions enforce {diet.get('type', 'low-fodmap').upper()} rules, everyday grocery staples, and zero rare/expensive ingredients."
    )

    ai_summary = summary_fallback
    llm_powered = False
    if use_llm:
        llm = LocalLLMClient(timeout=12)
        fav_names = ", ".join(f"{f['name']} ({f['rating']}★)" for f in top_favorites[:5]) or "Steak, Turkey Burgers, Chicken Cutlets"
        prompt = (
            f"Summarize our family's dinner recipe preferences in 2 concise, practical sentences for discovering new everyday recipes.\n"
            f"Top rated meals: {fav_names}.\n"
            f"Preferred proteins: {', '.join(preferred_proteins)}. Winning styles: {', '.join(winning_styles)}.\n"
            f"Rules: {diet.get('type', 'low-fodmap')}, max {diet.get('max_prep_minutes', 30)} min prep, "
            f"exclude {', '.join(exclusions)}, and NO rare or expensive ingredients (everyday Aldi/supermarket staples only)."
        )
        res = llm.generate(prompt, system_prompt="You are a concise culinary nutrition analyst. Reply in 2 sentences max, plain text.")
        if res and len(res.strip()) > 20:
            ai_summary = res.strip().strip('"')
            llm_powered = True

    insights = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "generated_ts": time.time(),
        "llm_powered": llm_powered,
        "catalog_count": len(catalog),
        "ratings_count": len(ratings),
        "cooked_tracked": cooked_count,
        "preferred_proteins": preferred_proteins,
        "winning_styles": winning_styles,
        "preferred_tools": preferred_tools,
        "avg_prep_minutes": avg_prep,
        "avg_protein_g": avg_prot,
        "top_favorites": top_favorites[:6],
        "rater_likes": {k: v[:3] for k, v in rater_likes.items()},
        "exclusions": exclusions,
        "diet_type": diet.get("type", "low-fodmap"),
        "ai_summary": ai_summary,
    }

    try:
        os.makedirs(os.path.dirname(INSIGHTS_CACHE_PATH), exist_ok=True)
        with open(INSIGHTS_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(insights, f, indent=2)
    except Exception as e:
        logger.warning("Failed to save taste insights cache: %s", e)

    return insights


def _fetch_budget_bytes_candidates() -> List[Dict[str, Any]]:
    candidates = []
    seen_urls = set()
    for feed_name, feed_url in BUDGET_BYTES_FEEDS:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
            xml_bytes = urllib.request.urlopen(req, timeout=8).read()
            root = ET.fromstring(xml_bytes)
            for item in root.findall("./channel/item"):
                title = html.unescape((item.findtext("title") or "").strip())
                link = (item.findtext("link") or "").strip()
                if not title or not link or link in seen_urls:
                    continue
                seen_urls.add(link)
                content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description") or ""
                ings_raw = re.findall(r'wprm-recipe-ingredient[^>]*>(.*?)</li>', content, re.S)
                steps_raw = re.findall(r'wprm-recipe-instruction-text[^>]*>(.*?)</div>', content, re.S)
                if not steps_raw:
                    steps_raw = re.findall(r'wprm-recipe-instruction[^>]*>(.*?)</li>', content, re.S)

                ings = [_strip_html(x) for x in ings_raw if _strip_html(x)]
                steps = [_strip_html(x) for x in steps_raw if _strip_html(x)]
                if len(ings) < 3 or len(steps) < 2:
                    continue

                prep_m = re.search(r'wprm-recipe-prep_time[^>]*>(\d+)', content)
                cook_m = re.search(r'wprm-recipe-cook_time[^>]*>(\d+)', content)
                prep_mins = int(prep_m.group(1)) if prep_m else 15
                cook_mins = int(cook_m.group(1)) if cook_m else 15

                candidates.append({
                    "title": title,
                    "source": feed_name,
                    "source_url": link,
                    "prep_time_minutes": prep_mins,
                    "total_minutes": prep_mins + cook_mins,
                    "raw_ingredients": ings,
                    "raw_steps": steps,
                })
        except Exception as e:
            logger.debug("Feed %s skipped: %s", feed_name, e)
    return candidates


def _fetch_themealdb_candidates() -> List[Dict[str, Any]]:
    candidates = []
    meal_ids = []
    for cat in ("Chicken", "Beef"):
        try:
            url = f"https://www.themealdb.com/api/json/v1/1/filter.php?c={cat}"
            data = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6).read())
            for m in (data.get("meals") or [])[:8]:
                meal_ids.append(m["idMeal"])
        except Exception as e:
            logger.debug("TheMealDB list %s failed: %s", cat, e)

    for mid in meal_ids[:10]:
        try:
            url = f"https://www.themealdb.com/api/json/v1/1/lookup.php?i={mid}"
            data = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=6).read())
            m = (data.get("meals") or [None])[0]
            if not m:
                continue
            ings = []
            for idx in range(1, 21):
                ing = (m.get(f"strIngredient{idx}") or "").strip()
                meas = (m.get(f"strMeasure{idx}") or "").strip()
                if ing:
                    ings.append(f"{meas} {ing}".strip())
            raw_inst = (m.get("strInstructions") or "").replace("\r\n", "\n")
            steps = [s.strip() for s in re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z])", raw_inst) if len(s.strip()) > 12][:8]
            if len(ings) < 3 or len(steps) < 2:
                continue
            candidates.append({
                "title": m["strMeal"].strip(),
                "source": f"TheMealDB ({m.get('strArea', 'Home')})",
                "source_url": m.get("strSource") or f"https://www.themealdb.com/meal/{mid}",
                "prep_time_minutes": 20,
                "total_minutes": 30,
                "raw_ingredients": ings,
                "raw_steps": steps,
            })
        except Exception:
            continue
    return candidates


NON_ENTREE_PATTERNS = [
    r"\bseasoning\b", r"\bspice mix\b", r"\brub\b", r"\bmarinade\b", r"\bdressing\b",
    r"\bsauce\b", r"\bgravy\b", r"\bdip\b", r"\bsalsa\b", r"\bbroth\b", r"\bstock\b",
    r"\bcookies?\b", r"\bcake\b", r"\bmuffins?\b", r"\bbread\b", r"\bpancakes?\b",
    r"\bfrench onion\b", r"\bonion soup\b", r"\bgarlic bread\b", r"\bthanksgiving turkey\b"
]


def _score_candidate(cand: Dict[str, Any], insights: Dict[str, Any], rules: Dict[str, Any]) -> Tuple[bool, int, List[str]]:
    """Filters out rule violations & rare/expensive items, then scores vs Taste Insights."""
    title = cand["title"]
    title_low = title.lower()
    if any(re.search(p, title_low) for p in NON_ENTREE_PATTERNS):
        return False, 0, []
    ings_text = " ".join(cand["raw_ingredients"])
    steps_text = " ".join(cand["raw_steps"])
    full_text = f"{title} {ings_text} {steps_text}".lower()

    # 1. Hard dietary exclusions (pork, fish, asparagus, cilantro, bok choy, etc.)
    exclusions = [e.lower() for e in rules.get("exclusions", [])]
    diet = rules.get("diet", {})
    if diet.get("dairy_free"):
        exclusions.append("dairy")

    expanded = set()
    for ex in exclusions:
        expanded.add(ex)
        expanded.update(CATEGORY_SYNONYMS.get(ex, []))

    # Allow cilantro omission only if it's purely a garnish word? Better: reject cilantro-heavy or strip in adaptation if minor,
    # while strictly rejecting core protein exclusions (pork, fish, seafood, asparagus, bok choy).
    core_exclusions = expanded - {"cilantro", "coriander leaf"}
    for term in core_exclusions:
        if re.search(rf"\b{re.escape(term)}\b", full_text):
            return False, 0, []

    # 2. Rare or expensive ingredient guardrail
    rare_hits = detect_rare_expensive_ingredients(full_text)
    if rare_hits:
        logger.info("Rejected '%s' due to rare/expensive ingredients: %s", title, rare_hits)
        return False, 0, []

    # 3. Tool & time checks
    tools = detect_cooking_tools(f"{title} {steps_text}")
    avail_tools = [t.lower() for t in rules.get("cooking_tools", ["stove", "oven"])]
    if not all(any(a in t for a in avail_tools) for t in tools):
        return False, 0, []

    is_slow = "slow_cooker" in tools or "instant_pot" in tools
    max_prep = int(diet.get("max_prep_minutes", 30))
    if cand["prep_time_minutes"] > max_prep + 10 and not is_slow:
        return False, 0, []

    # 4. Taste score alignment
    score = 50
    reasons = ["Everyday supermarket staples (no rare/expensive items)"]
    prot = _detect_protein(f"{title} {ings_text}")
    pref_prots = insights.get("preferred_proteins", ["Beef", "Turkey", "Chicken"])
    if prot in pref_prots[:3]:
        rank_bonus = 22 - pref_prots.index(prot) * 4
        score += rank_bonus
        reasons.append(f"Matches household top protein ({prot})")
    elif prot == "Other":
        score += 5

    # Flavor/style resonance from rated favorites
    style_kws = {
        "Herb/Citrus": ["lemon", "herb", "rosemary", "thyme", "oregano", "mediterranean", "lime"],
        "Tamari/Ginger/Savory": ["ginger", "soy", "tamari", "sesame", "stir fry", "stir-fry", "skillet"],
        "Roasted/Crispy": ["crispy", "roasted", "sheet pan", "sheet-pan", "baked", "sweet potato", "potato"],
        "Slow Cooker/Bowl": ["slow cooker", "crockpot", "bowl", "bowls", "chili", "soup"],
    }
    for label, kws in style_kws.items():
        if any(kw in full_text for kw in kws):
            score += 10
            reasons.append(f"Fits {label} profile")
            break

    if cand["prep_time_minutes"] <= max_prep:
        score += 10
        reasons.append(f"Quick {cand['prep_time_minutes']}m prep")
    elif is_slow:
        score += 8
        reasons.append("Hands-off Slow Cooker / Instant Pot")

    # Slight penalty if heavy cream/pasta/flour carb bomb vs low-carb target
    if diet.get("low_carb") and any(w in title.lower() for w in ("pasta", "tortellini", "mac and cheese", "casserole", "stuffing", "noodle")):
        score -= 18

    return True, min(99, max(30, score)), reasons


def _deterministic_adapt_recipe(cand: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    """Deterministically adapts ingredients/steps to Low-FODMAP & structured dict schema."""
    swaps = []
    structured_ings = []
    for raw_line in cand["raw_ingredients"]:
        line = raw_line.strip()
        low = line.lower()
        if re.search(r"\bgarlic\b", low) and "garlic-infused" not in low:
            line = "1 tbsp Garlic-Infused Olive Oil (Low-FODMAP swap for garlic)"
            swaps.append("garlic → garlic-infused olive oil")
        elif any(re.search(rf"\b{o}\b", low) for o in ("onion", "onions", "shallot", "shallots", "leek", "leeks")):
            line = "1/3 cup Scallion Green Tops, sliced (Low-FODMAP swap for onion)"
            swaps.append("onion → scallion green tops")
        elif "cilantro" in low:
            line = "2 tbsp Fresh Parsley, chopped (swap for cilantro)"
            swaps.append("cilantro → fresh parsley")

        m = re.match(r"^([\d\/\.\-\s]+(?:lbs?\.?|oz\.?|cups?|tbsp\.?|tsp\.?|tablespoons?|teaspoons?|cloves?|cans?|bunch|heads?|medium|large|small)?)\s+(.*)$", line, re.I)
        if m and m.group(1).strip():
            qty, item = m.group(1).strip(), m.group(2).strip()
        else:
            qty, item = "", line

        structured_ings.append({
            "item": item,
            "qty": qty,
            "dept": assign_department(item),
            "query": re.sub(r"[^a-zA-Z0-9\s]", "", item.split("(")[0]).lower().strip()
        })

    cleaned_steps = []
    for idx, st in enumerate(cand["raw_steps"], 1):
        s = re.sub(r"\b(?:garlic|minced garlic|garlic cloves?)\b", "garlic-infused olive oil", st, flags=re.I)
        s = re.sub(r"\b(?:chopped |diced |red |yellow |white )?onions?\b", "scallion green tops", s, flags=re.I)
        s = re.sub(r"\bcilantro\b", "fresh parsley", s, flags=re.I)
        cleaned_steps.append(f"{idx}. {s}")

    tools = detect_cooking_tools(f"{cand['title']} {' '.join(cand['raw_steps'])}")
    return {
        "ingredients": structured_ings,
        "recipe_markdown": "\n".join(cleaned_steps),
        "cooking_tools": tools,
        "prep_time_minutes": min(int(cand.get("prep_time_minutes", 25)), 30),
        "calories": 490,
        "protein_g": 40,
        "carbs_g": 24,
        "fat_g": 22,
        "swaps": sorted(set(swaps)),
        "cook_ahead": 1 if "slow_cooker" in tools else 0,
    }


def _adapt_with_apple_intelligence(cand: Dict[str, Any], rules: Dict[str, Any], llm: LocalLLMClient) -> Optional[Dict[str, Any]]:
    """Uses Local / Remote AI to adapt a discovered recipe cleanly."""
    exclusions = ", ".join(rules.get("exclusions", []))
    diet_type = rules.get("diet", {}).get("type", "low-fodmap")
    ing_text = "\n".join(f"- {x}" for x in cand["raw_ingredients"][:16])
    step_text = "\n".join(f"{i+1}. {s}" for i, s in enumerate(cand["raw_steps"][:8]))

    prompt = (
        f"Adapt this everyday recipe to {diet_type.upper()} rules (NO garlic cloves/powder -> use garlic-infused olive oil; "
        f"NO onions/shallots -> use scallion green tops; exclude {exclusions}; NO rare/expensive ingredients).\n"
        f"Title: {cand['title']}\n"
        f"Ingredients:\n{ing_text}\n"
        f"Steps:\n{step_text[:1200]}\n\n"
        f"Return ONLY valid JSON with keys: "
        f"name, prep_time_minutes (int <=30), calories (int), protein_g (int), carbs_g (int), fat_g (int), "
        f"cooking_tools (array from stove,oven,air_fryer,instant_pot,slow_cooker,sandwich_press,sous_vide), "
        f"swaps (array of strings), ingredients (array of {{\"item\",\"qty\",\"dept\"}}), "
        f"recipe_markdown (numbered steps string)."
    )
    raw = llm.generate(prompt, system_prompt="Return ONLY valid JSON. No markdown fences.")
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        if not isinstance(data, dict) or not data.get("ingredients") or not data.get("recipe_markdown"):
            return None
        norm_ings = []
        for it in data["ingredients"]:
            if isinstance(it, dict) and it.get("item"):
                item_s = str(it["item"]).strip()
                norm_ings.append({
                    "item": item_s,
                    "qty": str(it.get("qty", "")).strip(),
                    "dept": it.get("dept") or assign_department(item_s),
                    "query": re.sub(r"[^a-zA-Z0-9\s]", "", item_s).lower().strip(),
                })
            elif isinstance(it, str) and it.strip():
                norm_ings.append({
                    "item": it.strip(),
                    "qty": "",
                    "dept": assign_department(it.strip()),
                    "query": re.sub(r"[^a-zA-Z0-9\s]", "", it.strip()).lower().strip(),
                })
        if len(norm_ings) < 2:
            return None
        rmd = data["recipe_markdown"]
        if isinstance(rmd, list):
            rmd = "\n".join(f"{i+1}. {s}" for i, s in enumerate(rmd))
        tools = data.get("cooking_tools") or ["stove"]
        if not isinstance(tools, list):
            tools = ["stove"]
        return {
            "name": str(data.get("name") or cand["title"]).strip(),
            "ingredients": norm_ings,
            "recipe_markdown": str(rmd).strip(),
            "cooking_tools": tools,
            "prep_time_minutes": min(int(data.get("prep_time_minutes", 25)), 30),
            "calories": int(data.get("calories", 500)),
            "protein_g": int(data.get("protein_g", 40)),
            "carbs_g": int(data.get("carbs_g", 24)),
            "fat_g": int(data.get("fat_g", 22)),
            "swaps": [str(s) for s in (data.get("swaps") or [])],
            "cook_ahead": 1 if "slow_cooker" in tools else 0,
            "ai_adapted": True,
        }
    except Exception as e:
        logger.debug("Apple Intelligence adaptation JSON parse failed for '%s': %s", cand["title"], e)
        return None


def discover_recipes(
    db_path: str = DB_PATH,
    rules_path: str = RULES_PATH,
    limit: int = 8,
    use_llm: bool = True,
    force_refresh: bool = False
) -> Dict[str, Any]:
    """Discovers, scores, filters, and adapts everyday recipes matching Taste Insights."""
    if not force_refresh and os.path.exists(DISCOVERY_CACHE_PATH):
        try:
            with open(DISCOVERY_CACHE_PATH, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if time.time() - cached.get("generated_ts", 0) < 21600 and cached.get("recipes"):
                return cached
        except Exception:
            pass

    rules = load_rules(rules_path)
    insights = compute_taste_insights(db_path=db_path, rules_path=rules_path, use_llm=use_llm, force_refresh=force_refresh)

    with sqlite3.connect(db_path) as conn:
        existing_names = {r[0].strip().lower() for r in conn.execute("SELECT name FROM meal_catalog").fetchall()}

    raw_pool = _fetch_budget_bytes_candidates() + _fetch_themealdb_candidates()
    scored = []
    for cand in raw_pool:
        if cand["title"].strip().lower() in existing_names:
            continue
        ok, score, reasons = _score_candidate(cand, insights, rules)
        if ok:
            cand["taste_score"] = score
            cand["match_reasons"] = reasons
            scored.append(cand)

    scored.sort(key=lambda c: (-c["taste_score"], c["prep_time_minutes"]))

    # Diversify proteins (max 2 per protein first, then fill) so Beef/Chicken/Turkey all appear
    diversified = []
    prot_counts: Dict[str, int] = {}
    for cand in scored:
        prot = _detect_protein(f"{cand['title']} {' '.join(cand['raw_ingredients'])}")
        if prot_counts.get(prot, 0) < 2:
            diversified.append(cand)
            prot_counts[prot] = prot_counts.get(prot, 0) + 1
        if len(diversified) >= limit:
            break
    if len(diversified) < limit:
        seen_urls = {c["source_url"] for c in diversified}
        for cand in scored:
            if cand["source_url"] not in seen_urls:
                diversified.append(cand)
                if len(diversified) >= limit:
                    break

    top_candidates = diversified[:limit]

    llm = LocalLLMClient(timeout=25) if use_llm else None
    results = []
    # Use Apple Intelligence on top 3 picks to keep refresh snappy, deterministic on rest
    for idx, cand in enumerate(top_candidates):
        adapted = None
        if llm and idx < 3:
            adapted = _adapt_with_apple_intelligence(cand, rules, llm)
        if not adapted:
            adapted = _deterministic_adapt_recipe(cand, rules)
            adapted["name"] = cand["title"]
            adapted["ai_adapted"] = False

        cid = hashlib.sha1(cand["source_url"].encode("utf-8")).hexdigest()[:12]
        results.append({
            "discovery_id": cid,
            "name": adapted["name"],
            "source": cand["source"],
            "source_url": cand["source_url"],
            "taste_score": cand["taste_score"],
            "match_reasons": cand["match_reasons"],
            "swaps": adapted.get("swaps", []),
            "ai_adapted": adapted.get("ai_adapted", False),
            "prep_time_minutes": adapted["prep_time_minutes"],
            "calories": adapted["calories"],
            "protein_g": adapted["protein_g"],
            "carbs_g": adapted["carbs_g"],
            "fat_g": adapted["fat_g"],
            "cooking_tools": adapted["cooking_tools"],
            "cook_ahead": adapted["cook_ahead"],
            "ingredients": adapted["ingredients"],
            "recipe_markdown": adapted["recipe_markdown"],
        })

    payload = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "generated_ts": time.time(),
        "pool_scanned": len(raw_pool),
        "qualified_count": len(scored),
        "recipes": results,
    }
    try:
        os.makedirs(os.path.dirname(DISCOVERY_CACHE_PATH), exist_ok=True)
        with open(DISCOVERY_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except Exception as e:
        logger.warning("Failed to save discovery cache: %s", e)

    return payload


def import_discovered_recipe(
    discovery_id: str,
    db_path: str = DB_PATH,
    rules_path: str = RULES_PATH,
    schedule_date: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """Imports a discovered recipe from cache into meal_catalog (and optionally schedules it)."""
    if not os.path.exists(DISCOVERY_CACHE_PATH):
        return None
    with open(DISCOVERY_CACHE_PATH, "r", encoding="utf-8") as f:
        cache = json.load(f)
    match = next((r for r in cache.get("recipes", []) if r.get("discovery_id") == discovery_id), None)
    if not match:
        return None

    rules = load_rules(rules_path)
    exclusions = rules.get("exclusions", [])
    diet_tags = [rules.get("diet", {}).get("type", "low-fodmap"), "everyday-staples", "discovered"]

    with sqlite3.connect(db_path) as conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO meal_catalog (
                name, diet_tags, excluded_ingredients, cooking_tools, aldi_verified,
                prep_time_minutes, calories, protein_g, carbs_g, fat_g,
                recipe_markdown, ingredients, cook_ahead
            ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                recipe_markdown = excluded.recipe_markdown,
                ingredients = excluded.ingredients,
                cooking_tools = excluded.cooking_tools,
                prep_time_minutes = excluded.prep_time_minutes
        """, (
            match["name"],
            json.dumps(diet_tags),
            json.dumps(exclusions),
            json.dumps(match["cooking_tools"]),
            match["prep_time_minutes"],
            match["calories"],
            match["protein_g"],
            match["carbs_g"],
            match["fat_g"],
            match["recipe_markdown"],
            json.dumps(match["ingredients"]),
            match["cook_ahead"],
        ))
        meal_id = cur.execute("SELECT id FROM meal_catalog WHERE name = ?", (match["name"],)).fetchone()[0]
        if schedule_date:
            cur.execute("""
                INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                VALUES (?, ?, ?, 'scheduled', 0)
                ON CONFLICT(date) DO UPDATE SET
                    meal_id = excluded.meal_id,
                    meal_name = excluded.meal_name,
                    status = 'scheduled',
                    poll_sent = 0
            """, (schedule_date, meal_id, match["name"]))
        conn.commit()
    return {"meal_id": meal_id, "name": match["name"], "scheduled_date": schedule_date}
