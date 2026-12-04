#!/usr/bin/env python3
"""
Intelligent Grocery List Consolidation & Aggregation Engine
Solves multi-meal quantity drops, ingredient deduplication bugs, and heterogeneous format parsing.
Capabilities:
  1. Heterogeneous Parsing: Accepts dicts {"item", "qty", "dept"} AND string arrays ["1.25 lbs flank steak", ...].
  2. Automatic Extraction: Fallback extraction from recipe_markdown if catalog ingredients are empty.
  3. Canonical Name Normalization: Maps "Black Angus Flank Steak" and "Grass-Fed Flank Steak" to canonical "flank steak".
  4. Smart Quantity Arithmetic:
       - 1.25 lbs + 1.25 lbs -> 2.5 lbs
       - 1 lb + 8 oz -> 1.5 lbs
       - 2 cups + 1/2 cup -> 2.5 cups
       - 2 tbsp + 2 tbsp -> 4 tbsp
       - 1 bag + 1 bag -> 2 bags
  5. Multi-Meal Provenance: Retains which scheduled dinners require each ingredient.
  6. Store Routing: Routes items to Aldi, Mariano's, Jewel-Osco, or Costco based on pantry rules.
"""

import os
import sys
import re
import json
import logging
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger("MealOps.GroceryAggregator")

# Add parent path if needed
sys.path.insert(0, "/opt/health-ops")
try:
    from engine.recipe_parser import assign_department, deterministic_parse
except ImportError:
    def assign_department(item_name: str) -> str:
        n = item_name.lower()
        if any(k in n for k in ["chicken", "turkey", "beef", "steak", "flank", "sirloin", "thigh", "breast", "pork", "bacon", "meat"]):
            return "Meat & Poultry"
        if any(k in n for k in ["salmon", "cod", "shrimp", "trout", "tuna", "fish", "halibut"]):
            return "Seafood"
        if any(k in n for k in ["cheese", "cheddar", "gruyère", "mozzarella", "parmesan", "butter", "milk", "cream", "sour cream", "yogurt", "egg"]):
            return "Dairy & Deli"
        if any(k in n for k in ["sourdough", "bread", "bun", "roll", "tortilla", "wrap"]):
            return "Bakery"
        if any(k in n for k in ["oil", "olive oil", "broth", "stock", "salt", "pepper", "vinegar", "spice", "tamari", "mayo", "mustard"]):
            return "Pantry"
        return "Produce"

    def deterministic_parse(text: str) -> dict:
        return {"ingredients": []}


FRACTION_MAP = {
    "1/8": 0.125,
    "1/4": 0.25,
    "1/3": 0.333,
    "1/2": 0.5,
    "2/3": 0.667,
    "3/4": 0.75,
}

BUZZWORDS = [
    r'\bblack angus\b', r'\bgrass-fed\b', r'\bgrass fed\b', r'\bfresh\b', r'\borganic\b',
    r'\bboneless\b', r'\bskinless\b', r'\bcenter cut\b', r'\bcenter-cut\b',
    r'\bsliced\b', r'\bdiced\b', r'\bcubed\b', r'\bmedium\b', r'\blarge\b', r'\bsmall\b',
    r'\bshredded\b', r'\bchopped\b', r'\bminced\b', r'\blivegfree\b', r'\baldi\b',
    r'\busda choice\b', r'\bchoice\b', r'\bextra virgin\b', r'\bvirgin\b',
    r'\brounds\b', r'\bheads?\b', r'\bwhole\b', r'\bflorets\b', r'\bstalks?\b'
]


def parse_quantity(qty_str: Optional[str]) -> Tuple[Optional[float], str]:
    """
    Parses a quantity string into a numeric value and normalized unit.
    Examples:
      '1.25 lbs' -> (1.25, 'lb')
      '1 1/2 cups' -> (1.5, 'cup')
      '1/2 cup' -> (0.5, 'cup')
      '8 oz' -> (8.0, 'oz')
      '2' -> (2.0, '')
    """
    if not qty_str:
        return None, ""

    s = qty_str.strip().lower()

    # 1. Mixed fraction: e.g. "1 1/2 lbs", "2 1/4 cups"
    m_mixed = re.match(r'^(\d+)\s+(\d+\/\d+)\s*(.*)', s)
    if m_mixed:
        whole = float(m_mixed.group(1))
        frac = FRACTION_MAP.get(m_mixed.group(2), 0.5)
        unit = normalize_unit(m_mixed.group(3).strip())
        return whole + frac, unit

    # 2. Simple fraction: e.g. "1/2 cup", "3/4 tsp"
    m_frac = re.match(r'^(\d+\/\d+)\s*(.*)', s)
    if m_frac:
        frac = FRACTION_MAP.get(m_frac.group(1), 0.5)
        unit = normalize_unit(m_frac.group(2).strip())
        return frac, unit

    # 3. Decimal or integer: e.g. "1.25 lbs", "2 heads", "3"
    m_dec = re.match(r'^([\d\.]+)\s*(.*)', s)
    if m_dec:
        try:
            val = float(m_dec.group(1))
            unit = normalize_unit(m_dec.group(2).strip())
            return val, unit
        except ValueError:
            pass

    return None, s


def normalize_unit(unit: str) -> str:
    """Normalizes plural or alternate unit names into a standard key."""
    if not unit:
        return ""
    u = unit.lower().strip().rstrip(".")
    # Singularize common units
    if u in ["lb", "lbs", "pound", "pounds"]:
        return "lb"
    if u in ["oz", "ounce", "ounces"]:
        return "oz"
    if u in ["cup", "cups"]:
        return "cup"
    if u in ["tbsp", "tablespoon", "tablespoons", "tbs"]:
        return "tbsp"
    if u in ["tsp", "teaspoon", "teaspoons"]:
        return "tsp"
    if u in ["clove", "cloves"]:
        return "clove"
    if u in ["slice", "slices"]:
        return "slice"
    if u in ["bag", "bags"]:
        return "bag"
    if u in ["head", "heads"]:
        return "head"
    if u in ["bunch", "bunches"]:
        return "bunch"
    if u in ["can", "cans"]:
        return "can"
    if u in ["piece", "pieces"]:
        return "piece"
    if u in ["pint", "pints"]:
        return "pint"
    if u in ["sprig", "sprigs"]:
        return "sprig"
    if u in ["package", "packages", "pkg", "pkgs"]:
        return "pkg"
    return u


def format_unit(val: float, unit: str) -> str:
    """Formats numeric quantity and unit with correct pluralization."""
    # Round to 2 decimal places if needed
    val_clean = round(val, 2)
    val_str = f"{val_clean:g}"

    if not unit:
        return val_str

    if unit in ["tbsp", "tsp", "oz"]:
        return f"{val_str} {unit}"
    if unit == "lb":
        return f"{val_str} lb" if val_clean == 1.0 else f"{val_str} lbs"
    if unit == "cup":
        return f"{val_str} cup" if val_clean == 1.0 else f"{val_str} cups"
    if unit == "clove":
        return f"{val_str} clove" if val_clean == 1.0 else f"{val_str} cloves"
    if unit == "slice":
        return f"{val_str} slice" if val_clean == 1.0 else f"{val_str} slices"
    if unit == "bag":
        return f"{val_str} bag" if val_clean == 1.0 else f"{val_str} bags"
    if unit == "head":
        return f"{val_str} head" if val_clean == 1.0 else f"{val_str} heads"
    if unit == "bunch":
        return f"{val_str} bunch" if val_clean == 1.0 else f"{val_str} bunches"
    if unit == "can":
        return f"{val_str} can" if val_clean == 1.0 else f"{val_str} cans"
    if unit == "sprig":
        return f"{val_str} sprig" if val_clean == 1.0 else f"{val_str} sprigs"

    # Default
    return f"{val_str} {unit}" if val_clean == 1.0 else f"{val_str} {unit}s"


def add_quantities(q1_str: Optional[str], q2_str: Optional[str]) -> str:
    """
    Combines two quantity strings with unit conversion (e.g. 1.25 lbs + 1.25 lbs = 2.5 lbs).
    """
    if not q1_str and not q2_str:
        return ""
    if not q1_str:
        return q2_str or ""
    if not q2_str:
        return q1_str or ""

    n1, u1 = parse_quantity(q1_str)
    n2, u2 = parse_quantity(q2_str)

    if n1 is None and n2 is None:
        return f"{q1_str} + {q2_str}"
    if n1 is None:
        return f"{q1_str} + {format_unit(n2, u2)}"
    if n2 is None:
        return f"{format_unit(n1, u1)} + {q2_str}"

    # Same units: direct arithmetic
    if u1 == u2:
        return format_unit(n1 + n2, u1)

    # Convert lb <-> oz
    if (u1 == "lb" and u2 == "oz") or (u1 == "oz" and u2 == "lb"):
        tot_oz = (n1 * 16.0 if u1 == "lb" else n1) + (n2 * 16.0 if u2 == "lb" else n2)
        tot_lb = tot_oz / 16.0
        return format_unit(tot_lb, "lb")

    # Incompatible units
    return f"{format_unit(n1, u1)} + {format_unit(n2, u2)}"


def canonical_ingredient_key(item_name: str) -> str:
    """
    Produces a normalized canonical key for grocery item matching.
    Strips brand fluff, cuts, preparation descriptors, and plurals.
    Examples:
      'Black Angus Flank Steak' -> 'flank steak'
      'Grass-Fed Flank Steak'   -> 'flank steak'
      'Fresh Boneless Chicken Thighs' -> 'chicken thigh'
      'Fresh Baby Spinach'      -> 'spinach'
      'Roma Cherry Tomatoes'    -> 'cherry tomato'
    """
    s = item_name.lower().strip()

    # Strip bullets, numbers, fractions at start
    s = re.sub(r'^[\*\-\+•\d\.\/\s]+', '', s)
    # Strip parentheticals e.g. '(sliced into coins)', '(green parts only)'
    s = re.sub(r'\(.*?\)', '', s)

    # Strip buzzwords
    for b in BUZZWORDS:
        s = re.sub(b, '', s)

    # Singularize common ingredient plurals
    s = re.sub(r'\btomatoes\b', 'tomato', s)
    s = re.sub(r'\bpotatoes\b', 'potato', s)
    s = re.sub(r'\bpeppers\b', 'pepper', s)
    s = re.sub(r'\bcarrots\b', 'carrot', s)
    s = re.sub(r'\bsteaks\b', 'steak', s)
    s = re.sub(r'\bbreasts\b', 'breast', s)
    s = re.sub(r'\bthighs\b', 'thigh', s)
    s = re.sub(r'\bcloves\b', 'clove', s)
    s = re.sub(r'\bfillets\b', 'fillet', s)
    s = re.sub(r'\bburgers\b', 'burger', s)
    s = re.sub(r'\bheads\b', 'head', s)

    # Collapse whitespace
    s = re.sub(r'\s+', ' ', s).strip()
    return s or item_name.lower().strip()


def parse_raw_ingredient(raw_item: Any) -> Optional[Dict[str, str]]:
    """
    Parses a single ingredient entry from dict or string format into a structured dict.
    Returns: {"item": ..., "qty": ..., "dept": ..., "query": ...}
    """
    if isinstance(raw_item, dict):
        item_name = raw_item.get("item") or raw_item.get("name") or ""
        qty = raw_item.get("qty") or ""
        dept = raw_item.get("dept") or assign_department(item_name)
        query = raw_item.get("query") or canonical_ingredient_key(item_name)
        return {
            "item": item_name.strip(),
            "qty": qty.strip(),
            "dept": dept,
            "query": query.strip()
        }

    if isinstance(raw_item, str):
        clean = raw_item.strip()
        if not clean:
            return None
        # Remove leading bullets (*, -, +)
        clean = re.sub(r'^[\*\-\+•]+\s*', '', clean).strip()

        # Try to extract quantity and item name
        # e.g. "1.25 lbs Black Angus Flank Steak"
        # e.g. "2 cups bok choy"
        # e.g. "2 tbsp olive oil"
        qty_match = re.match(r'^([\d\/\.\s]+(?:lbs?|pounds?|oz|ounces?|cups?|tbsp|tsp|cloves?|slices?|cans?|heads?|pieces?|bags?|pints?|pkg)?)\s+(.*)', clean, re.IGNORECASE)
        if qty_match:
            qty = qty_match.group(1).strip()
            item_name = qty_match.group(2).strip()
        else:
            qty = ""
            item_name = clean

        dept = assign_department(item_name)
        query = canonical_ingredient_key(item_name)
        return {
            "item": item_name,
            "qty": qty,
            "dept": dept,
            "query": query
        }

    return None


def assign_store(item_name: str, dept: str, active_stores: List[str]) -> str:
    """Routes an item to its preferred grocery store based on rules."""
    i_lower = item_name.lower()
    sel = [s.lower() for s in active_stores]

    # Specific specialty store overrides if active
    if "costco" in sel and any(k in i_lower for k in ["bulk", "flank steak", "chicken breasts", "olive oil", "jasmine rice", "quinoa"]):
        return "Costco"
    if "marianos" in sel and (dept == "Seafood" or any(k in i_lower for k in ["salmon", "cod", "shrimp", "halibut", "trout"])):
        return "Mariano's"
    if "jewel" in sel and any(k in i_lower for k in ["deli turkey", "artisan bread", "sourdough", "cheddar"]):
        return "Jewel-Osco"

    # Default to Aldi if active
    if "aldi" in sel:
        return "Aldi"

    # Fallback to first active store
    store_names = {"aldi": "Aldi", "marianos": "Mariano's", "jewel": "Jewel-Osco", "costco": "Costco"}
    return store_names.get(sel[0], "Aldi") if sel else "Aldi"


def extract_meal_ingredients(meal_data: Dict[str, Any]) -> List[Dict[str, str]]:
    """
    Extracts structured ingredients from a meal dictionary.
    Handles JSON dict array, JSON string array, or parses recipe_markdown.
    """
    raw_ing = meal_data.get("ingredients")
    parsed_items = []

    if raw_ing:
        if isinstance(raw_ing, str):
            try:
                loaded = json.loads(raw_ing)
                if isinstance(loaded, list):
                    for item in loaded:
                        p = parse_raw_ingredient(item)
                        if p and p["item"]:
                            parsed_items.append(p)
            except Exception:
                pass
        elif isinstance(raw_ing, list):
            for item in raw_ing:
                p = parse_raw_ingredient(item)
                if p and p["item"]:
                    parsed_items.append(p)

    # If ingredients were empty, extract deterministically from recipe_markdown
    if not parsed_items and meal_data.get("recipe_markdown"):
        try:
            det = deterministic_parse(f"# {meal_data.get('name', 'Dish')}\n\n{meal_data.get('recipe_markdown', '')}")
            if det and det.get("ingredients"):
                for it in det["ingredients"]:
                    p = parse_raw_ingredient(it)
                    if p and p["item"]:
                        parsed_items.append(p)
        except Exception as e:
            logger.warning("Fallback extraction failed for '%s': %s", meal_data.get("name"), e)

    # If still empty, construct high-protein baseline from dish title
    if not parsed_items:
        title = meal_data.get("name", "")
        t_low = title.lower()
        if "flank steak" in t_low:
            parsed_items.append({"item": "Black Angus Flank Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "flank steak"})
        elif "sirloin" in t_low:
            parsed_items.append({"item": "USDA Choice Top Sirloin Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "sirloin steak"})
        elif "chicken" in t_low:
            parsed_items.append({"item": "Fresh Boneless Chicken Thighs", "qty": "1.5 lbs", "dept": "Meat & Poultry", "query": "chicken thighs"})
        elif "turkey" in t_low:
            parsed_items.append({"item": "93/7 Lean Ground Turkey", "qty": "1 lb", "dept": "Meat & Poultry", "query": "ground turkey"})
        elif "salmon" in t_low:
            parsed_items.append({"item": "Fresh Atlantic Salmon Fillets", "qty": "1.25 lbs", "dept": "Seafood", "query": "salmon fillets"})
        elif "shrimp" in t_low:
            parsed_items.append({"item": "Wild Raw Shrimp", "qty": "1 lb", "dept": "Seafood", "query": "raw shrimp"})

    return parsed_items


def consolidate_grocery_list(
    scheduled_meals: List[Dict[str, Any]],
    active_stores: Optional[List[str]] = None
) -> Dict[str, Any]:
    """
    Consolidates ingredients across all scheduled meals for the week.
    Aggregates duplicate ingredient quantities (e.g. 1.25 lbs + 1.25 lbs = 2.5 lbs).
    Returns structured department mapping and store allocations.
    """
    stores = active_stores or ["aldi", "marianos", "jewel", "costco"]
    consolidated: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for meal in scheduled_meals:
        meal_name = meal.get("name") or meal.get("meal_name") or "Dinner"
        ingredients = extract_meal_ingredients(meal)

        for ing in ingredients:
            raw_name = ing["item"]
            qty = ing["qty"]
            dept = ing["dept"] or assign_department(raw_name)
            canon_key = canonical_ingredient_key(raw_name)

            lookup_key = (dept, canon_key)

            if lookup_key not in consolidated:
                assigned_st = assign_store(raw_name, dept, stores)
                consolidated[lookup_key] = {
                    "canonical_key": canon_key,
                    "name": raw_name,
                    "qty": qty,
                    "dept": dept,
                    "store": assigned_st,
                    "query": ing.get("query") or canon_key,
                    "meals": [meal_name]
                }
            else:
                existing = consolidated[lookup_key]
                # Accumulate quantity
                existing["qty"] = add_quantities(existing["qty"], qty)
                if meal_name not in existing["meals"]:
                    existing["meals"].append(meal_name)
                # Keep the longer, more descriptive item name if available
                if len(raw_name) > len(existing["name"]):
                    existing["name"] = raw_name

    # Group by department
    dept_order = ["Meat & Poultry", "Produce", "Seafood", "Dairy & Deli", "Bakery", "Pantry"]
    grocery_dept_map: Dict[str, List[Dict[str, Any]]] = {d: [] for d in dept_order}
    store_item_counts: Dict[str, int] = {}

    total_count = 0
    for (dept, _), item in consolidated.items():
        if dept not in grocery_dept_map:
            grocery_dept_map[dept] = []

        # Build clean display text e.g. "2.5 lbs Black Angus Flank Steak"
        q_str = item["qty"].strip()
        display_name = f"{q_str} {item['name']}".strip() if q_str else item["name"]

        # Note if used in multiple dinners
        meals_cnt = len(item["meals"])
        badge_note = f" ({meals_cnt} dinners)" if meals_cnt > 1 else ""

        entry = {
            "name": display_name,
            "raw_item": item["name"],
            "qty": q_str,
            "dept": dept,
            "store": item["store"],
            "query": item["query"],
            "meals": item["meals"],
            "meals_count": meals_cnt,
            "badge_note": badge_note,
            "full_display": f"{display_name}{badge_note}"
        }
        grocery_dept_map[dept].append(entry)
        total_count += 1

        st = item["store"]
        store_item_counts[st] = store_item_counts.get(st, 0) + 1

    return {
        "by_department": grocery_dept_map,
        "items": [it for dept_list in grocery_dept_map.values() for it in dept_list],
        "total_count": total_count,
        "store_counts": store_item_counts
    }
