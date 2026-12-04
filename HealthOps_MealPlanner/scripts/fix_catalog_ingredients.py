#!/usr/bin/env python3
"""
Backfill structured ingredients for catalog meals and fix Thursday dinner schedule.
"""

import sqlite3
import json
import os

DB_PATH = "/opt/health-ops/db/health_ops.db"

MEAL_UPDATES = {
    42: [
        {"item": "Black Angus Flank Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "flank steak"},
        {"item": "Fresh Baby Spinach", "qty": "1 bag (8 oz)", "dept": "Produce", "query": "spinach"},
        {"item": "Fresh Lemon", "qty": "1 whole", "dept": "Produce", "query": "lemon"},
        {"item": "Gluten-Free Tamari Sauce", "qty": "2 tbsp", "dept": "Pantry", "query": "tamari"},
        {"item": "Extra Virgin Olive Oil", "qty": "1 tbsp", "dept": "Pantry", "query": "olive oil"},
        {"item": "Black Pepper", "qty": "to taste", "dept": "Pantry", "query": "black pepper"}
    ],
    46: [
        {"item": "Black Angus Flank Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "flank steak"},
        {"item": "Baby Bok Choy", "qty": "3 heads", "dept": "Produce", "query": "bok choy"},
        {"item": "Jasmine Rice", "qty": "1 cup", "dept": "Pantry", "query": "jasmine rice"},
        {"item": "Gluten-Free Tamari Sauce", "qty": "2 tbsp", "dept": "Pantry", "query": "tamari"},
        {"item": "Fresh Ginger Root", "qty": "1 knob", "dept": "Produce", "query": "ginger root"},
        {"item": "Toasted Sesame Oil", "qty": "1 tbsp", "dept": "Pantry", "query": "sesame oil"}
    ],
    50: [
        {"item": "Lean Beef Strips", "qty": "1 lb", "dept": "Meat & Poultry", "query": "beef strips"},
        {"item": "Sweet Potatoes", "qty": "2 medium", "dept": "Produce", "query": "sweet potatoes"},
        {"item": "Sweet Bell Peppers", "qty": "2 medium", "dept": "Produce", "query": "bell peppers"},
        {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
        {"item": "Sea Salt & Black Pepper", "qty": "to taste", "dept": "Pantry", "query": "sea salt"}
    ],
    51: [
        {"item": "93/7 Lean Ground Turkey", "qty": "1 lb", "dept": "Meat & Poultry", "query": "ground turkey"},
        {"item": "Sweet Potatoes", "qty": "2 medium", "dept": "Produce", "query": "sweet potatoes"},
        {"item": "Fresh Zucchini", "qty": "1 medium", "dept": "Produce", "query": "zucchini"},
        {"item": "Garlic-Infused Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
        {"item": "Dried Oregano & Thyme", "qty": "1 tsp each", "dept": "Pantry", "query": "oregano"}
    ],
    56: [
        {"item": "Fresh Chicken Cutlets", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "chicken breasts"},
        {"item": "Baby Carrots", "qty": "1 bag (16 oz)", "dept": "Produce", "query": "baby carrots"},
        {"item": "Small Yellow Potatoes", "qty": "1 lb", "dept": "Produce", "query": "yellow potatoes"},
        {"item": "Fresh Thyme Sprigs", "qty": "3 sprigs", "dept": "Produce", "query": "fresh thyme"},
        {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"}
    ]
}

def run():
    if not os.path.exists(DB_PATH):
        print(f"Database not found at {DB_PATH}")
        return

    with sqlite3.connect(DB_PATH) as conn:
        cur = conn.cursor()
        for m_id, ing_list in MEAL_UPDATES.items():
            cur.execute("UPDATE meal_catalog SET ingredients = ? WHERE id = ?", (json.dumps(ing_list), m_id))
            print(f"Updated meal {m_id} with {len(ing_list)} itemized ingredients")

        # Fix Thursday schedule (2026-11-12) to Top Sirloin (Meal ID 13)
        cur.execute("""
            UPDATE scheduled_dinners SET
                meal_id = 13,
                meal_name = 'Sous-Vide Grass-Fed Sirloin & Blistered Tomatoes',
                status = 'scheduled'
            WHERE date = '2026-11-12'
        """)
        conn.commit()
        print("Updated Thursday 2026-11-12 to Sous-Vide Grass-Fed Sirloin & Blistered Tomatoes (ID 13)!")

if __name__ == "__main__":
    run()
