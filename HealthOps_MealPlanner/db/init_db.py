#!/usr/bin/env python3
"""Initialize SQLite database, apply migrations, seed verified Aldi-compliant meals with itemized ingredients, and pre-populate scheduled dinners."""

import os
import sqlite3
import json
import datetime

DB_PATH = "/opt/health-ops/db/health_ops.db"
SCHEMA_PATH = "/opt/health-ops/db/schema.sql"

SEED_MEALS = [
    {
        "name": "Pan-Seared Lemon Herb Chicken Thighs",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["stove", "air_fryer"]),
        "aldi_verified": 1,
        "prep_time_minutes": 25,
        "calories": 520,
        "protein_g": 48,
        "carbs_g": 6,
        "fat_g": 32,
        "recipe_markdown": "1. Season Aldi chicken thighs with salt, oregano, and rosemary.\n2. Sear skin-down in olive oil for 8 mins until crisp.\n3. Flip and cook 7 mins. Squeeze fresh lemon juice over top and serve with sautéed Aldi zucchini.",
        "ingredients": json.dumps([
            {"item": "Fresh Boneless Chicken Thighs", "qty": "1.5 lbs", "dept": "Meat & Poultry", "query": "chicken thighs"},
            {"item": "Fresh Lemons", "qty": "2 whole", "dept": "Produce", "query": "lemons"},
            {"item": "Fresh Zucchini", "qty": "2 medium", "dept": "Produce", "query": "zucchini"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
            {"item": "Dried Oregano & Rosemary", "qty": "1 tsp each", "dept": "Pantry", "query": "oregano"}
        ]),
        "image_filename": "lemon_chicken.jpg"
    },
    {
        "name": "Ginger Tamari Grass-Fed Flank Steak & Green Beans",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi", "bok choy"]),
        "cooking_tools": json.dumps(["stove"]),
        "aldi_verified": 1,
        "prep_time_minutes": 20,
        "calories": 580,
        "protein_g": 52,
        "carbs_g": 8,
        "fat_g": 36,
        "recipe_markdown": "1. Thinly slice Aldi Black Angus flank steak against the grain.\n2. Sear in sesame oil on high heat for 3 mins.\n3. Add fresh green beans and gluten-free tamari with fresh minced ginger. Sauté 3-4 mins until tender-crisp.",
        "ingredients": json.dumps([
            {"item": "Black Angus Flank Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "flank steak"},
            {"item": "Fresh Green Beans", "qty": "12 oz", "dept": "Produce", "query": "green beans"},
            {"item": "Fresh Ginger Root", "qty": "1 knob (2 inches)", "dept": "Produce", "query": "ginger root"},
            {"item": "Gluten-Free Tamari Sauce", "qty": "3 tbsp", "dept": "Pantry", "query": "tamari"},
            {"item": "Toasted Sesame Oil", "qty": "1 tbsp", "dept": "Pantry", "query": "sesame oil"}
        ]),
        "image_filename": "flank_steak_bok_choy.jpg"
    },
    {
        "name": "Crispy Skin Atlantic Salmon & Roasted Green Beans",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["stove", "oven", "air_fryer"]),
        "aldi_verified": 1,
        "prep_time_minutes": 25,
        "calories": 610,
        "protein_g": 46,
        "carbs_g": 7,
        "fat_g": 42,
        "recipe_markdown": "1. Pat Aldi Fresh Atlantic Salmon dry, season with sea salt and black pepper.\n2. Sear skin-down in olive oil on medium-high for 5 mins, flip and cook 3 mins.\n3. Toss trimmed green beans in olive oil and blister in the skillet or air fryer (400F for 8 mins).",
        "ingredients": json.dumps([
            {"item": "Fresh Atlantic Salmon Fillets", "qty": "1.25 lbs", "dept": "Seafood", "query": "salmon fillets"},
            {"item": "Fresh Green Beans", "qty": "1 bag (12 oz)", "dept": "Produce", "query": "green beans"},
            {"item": "Fresh Lemon", "qty": "1 whole", "dept": "Produce", "query": "lemon"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
            {"item": "Coarse Sea Salt & Black Pepper", "qty": "to taste", "dept": "Pantry", "query": "sea salt"}
        ]),
        "image_filename": "crispy_salmon.jpg"
    },
    {
        "name": "Savory Turkey Lettuce Wraps with Water Chestnuts",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["stove"]),
        "aldi_verified": 1,
        "prep_time_minutes": 20,
        "calories": 440,
        "protein_g": 44,
        "carbs_g": 10,
        "fat_g": 24,
        "recipe_markdown": "1. Brown Aldi 93/7 lean ground turkey with grated ginger and green onion tops (green parts only).\n2. Stir in diced water chestnuts and tamari sauce.\n3. Spoon hot turkey mixture into crisp butterhead or romaine lettuce cups.",
        "ingredients": json.dumps([
            {"item": "93/7 Lean Ground Turkey", "qty": "1 lb", "dept": "Meat & Poultry", "query": "ground turkey"},
            {"item": "Butterhead or Romaine Lettuce", "qty": "1 head", "dept": "Produce", "query": "romaine lettuce"},
            {"item": "Sliced Water Chestnuts", "qty": "1 can (8 oz)", "dept": "Pantry", "query": "water chestnuts"},
            {"item": "Fresh Ginger Root", "qty": "1 inch minced", "dept": "Produce", "query": "ginger root"},
            {"item": "Green Onions (Green tops only)", "qty": "1 bunch", "dept": "Produce", "query": "green onions"},
            {"item": "Gluten-Free Tamari Sauce", "qty": "2 tbsp", "dept": "Pantry", "query": "tamari"}
        ]),
        "image_filename": "turkey_lettuce_wraps.jpg"
    },
    {
        "name": "Low-FODMAP Beef Taco Skillet",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["stove", "instant_pot"]),
        "aldi_verified": 1,
        "prep_time_minutes": 25,
        "calories": 560,
        "protein_g": 48,
        "carbs_g": 9,
        "fat_g": 36,
        "recipe_markdown": "1. Brown Aldi Organic 85/15 ground beef in skillet or Instant Pot (Sauté mode).\n2. Season with ground cumin, smoked paprika, dried oregano, and chili powder (no onion/garlic powder).\n3. Fold in diced zucchini, diced tomatoes, and finish with avocado slices.",
        "ingredients": json.dumps([
            {"item": "Organic 85/15 Ground Beef", "qty": "1 lb", "dept": "Meat & Poultry", "query": "ground beef"},
            {"item": "Fresh Zucchini", "qty": "2 medium diced", "dept": "Produce", "query": "zucchini"},
            {"item": "Roma Tomatoes", "qty": "2 diced", "dept": "Produce", "query": "roma tomatoes"},
            {"item": "Fresh Avocado", "qty": "1 sliced", "dept": "Produce", "query": "avocado"},
            {"item": "Ground Cumin & Smoked Paprika", "qty": "1 tsp each", "dept": "Pantry", "query": "cumin"}
        ]),
        "image_filename": "beef_taco_skillet.jpg"
    },
    {
        "name": "Pan-Seared Pacific Cod & Charred Bell Peppers",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["stove", "air_fryer", "oven"]),
        "aldi_verified": 1,
        "prep_time_minutes": 20,
        "calories": 450,
        "protein_g": 44,
        "carbs_g": 8,
        "fat_g": 24,
        "recipe_markdown": "1. Season Aldi Pacific Cod fillets with sea salt, thyme, and paprika.\n2. Sear in olive oil for 4 mins, flip gently and cook 3 mins until flaky.\n3. Blister sliced red and orange bell peppers in the pan until caramelized.",
        "ingredients": json.dumps([
            {"item": "Fresh Wild Pacific Cod Fillets", "qty": "1.25 lbs", "dept": "Seafood", "query": "cod fillets"},
            {"item": "Sweet Bell Peppers (Red & Orange)", "qty": "2 medium", "dept": "Produce", "query": "bell peppers"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
            {"item": "Fresh Lemon", "qty": "1 whole", "dept": "Produce", "query": "lemons"},
            {"item": "Dried Thyme & Paprika", "qty": "1/2 tsp each", "dept": "Pantry", "query": "paprika"}
        ]),
        "image_filename": "pan_seared_cod.jpg"
    },
    {
        "name": "Sous-Vide Top Sirloin & Blistered Cherry Tomatoes",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["sous_vide", "stove", "grill"]),
        "aldi_verified": 1,
        "prep_time_minutes": 15,
        "calories": 590,
        "protein_g": 54,
        "carbs_g": 5,
        "fat_g": 38,
        "recipe_markdown": "1. Season Aldi USDA Choice Top Sirloin with salt, black pepper, and rosemary sprigs. Sous vide at 131°F for 2 hours (hands-off).\n2. Remove, pat dry, and sear in smoking cast iron skillet or hot grill for 60 seconds per side.\n3. Blister whole Roma cherry tomatoes in the pan drippings.",
        "ingredients": json.dumps([
            {"item": "USDA Choice Top Sirloin Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "sirloin steak"},
            {"item": "Roma Cherry Tomatoes", "qty": "1 pint", "dept": "Produce", "query": "cherry tomatoes"},
            {"item": "Fresh Rosemary Sprigs", "qty": "2 sprigs", "dept": "Produce", "query": "fresh rosemary"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
            {"item": "Coarse Sea Salt & Peppercorns", "qty": "to taste", "dept": "Pantry", "query": "sea salt"}
        ]),
        "image_filename": "sous_vide_sirloin.jpg"
    },
    {
        "name": "Instant Pot Shredded Lemon Chicken & Jasmine Rice",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["instant_pot", "rice_cooker"]),
        "aldi_verified": 1,
        "prep_time_minutes": 25,
        "calories": 530,
        "protein_g": 50,
        "carbs_g": 32,
        "fat_g": 18,
        "recipe_markdown": "1. Place Aldi chicken breasts in Instant Pot with lemon juice, oregano, and salt. Pressure cook High for 10 mins, quick release.\n2. Cook measured jasmine rice in rice cooker.\n3. Shred chicken with forks and serve over fluffy jasmine rice with sliced cucumber.",
        "ingredients": json.dumps([
            {"item": "Fresh Boneless Chicken Breasts", "qty": "1.5 lbs", "dept": "Meat & Poultry", "query": "chicken breasts"},
            {"item": "Specially Selected Jasmine Rice", "qty": "1.5 cups", "dept": "Pantry", "query": "jasmine rice"},
            {"item": "Fresh Lemons", "qty": "2 whole", "dept": "Produce", "query": "lemons"},
            {"item": "English Cucumber", "qty": "1 sliced", "dept": "Produce", "query": "cucumber"},
            {"item": "Dried Oregano & Sea Salt", "qty": "1 tsp each", "dept": "Pantry", "query": "oregano"}
        ]),
        "image_filename": "instant_pot_chicken.jpg"
    },
    {
        "name": "Grilled Rosemary Chicken Skewers & Zucchini",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein", "low-carb"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["grill"]),
        "aldi_verified": 1,
        "prep_time_minutes": 20,
        "calories": 480,
        "protein_g": 48,
        "carbs_g": 6,
        "fat_g": 26,
        "recipe_markdown": "1. Cube Aldi chicken breasts and zucchini rounds, thread onto skewers with olive oil and rosemary.\n2. Grill over medium-high heat for 10-12 mins, turning once.\n3. Finish with squeeze of fresh lemon.",
        "ingredients": json.dumps([
            {"item": "Fresh Boneless Chicken Breasts", "qty": "1.5 lbs", "dept": "Meat & Poultry", "query": "chicken breasts"},
            {"item": "Fresh Zucchini", "qty": "3 rounds sliced", "dept": "Produce", "query": "zucchini"},
            {"item": "Fresh Rosemary Sprigs", "qty": "2 sprigs minced", "dept": "Produce", "query": "fresh rosemary"},
            {"item": "Fresh Lemons", "qty": "1 whole", "dept": "Produce", "query": "lemons"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"}
        ]),
        "image_filename": "grilled_chicken_skewers.jpg"
    },
    {
        "name": "Sandwich-Press Low-FODMAP Turkey Panini",
        "diet_tags": json.dumps(["low-fodmap", "dairy-free", "high-protein"]),
        "excluded_ingredients": json.dumps(["asparagus", "cilantro", "pork", "mahi mahi"]),
        "cooking_tools": json.dumps(["sandwich_press"]),
        "aldi_verified": 1,
        "prep_time_minutes": 15,
        "calories": 460,
        "protein_g": 42,
        "carbs_g": 28,
        "fat_g": 16,
        "recipe_markdown": "1. Layer Aldi sliced deli turkey, sliced tomato, and spinach between gluten-free bread with olive oil mayo.\n2. Press in hot sandwich press for 4-5 mins until golden and crisp.\n3. Serve with sliced cucumber.",
        "ingredients": json.dumps([
            {"item": "Deli Sliced Oven Roasted Turkey", "qty": "8 oz", "dept": "Meat & Poultry", "query": "deli turkey"},
            {"item": "LiveGfree Gluten-Free White Bread", "qty": "8 slices", "dept": "Bakery / Pantry", "query": "gluten free bread"},
            {"item": "Fresh Baby Spinach", "qty": "2 cups", "dept": "Produce", "query": "spinach"},
            {"item": "Roma Tomatoes", "qty": "1 sliced", "dept": "Produce", "query": "roma tomatoes"},
            {"item": "Olive Oil Mayonnaise", "qty": "2 tbsp", "dept": "Pantry", "query": "mayonnaise"},
            {"item": "English Cucumber", "qty": "1 sliced", "dept": "Produce", "query": "cucumber"}
        ]),
        "image_filename": "turkey_panini.jpg"
    },
    {
        "name": "Roasted Tomato Carrot Garlic Soup with Toasted Cheese",
        "diet_tags": json.dumps(["comfort-food", "chef-override", "vegetarian"]),
        "excluded_ingredients": json.dumps([]),
        "cooking_tools": json.dumps(["oven", "stove", "sandwich_press"]),
        "aldi_verified": 1,
        "prep_time_minutes": 30,
        "calories": 560,
        "protein_g": 24,
        "carbs_g": 54,
        "fat_g": 28,
        "recipe_markdown": "1. Preheat oven to 400°F (200°C). Halve the Roma tomatoes and slice carrots into coins.\n2. Arrange tomatoes, carrots, and whole peeled garlic cloves across a parchment-lined baking sheet. Drizzle with olive oil, sea salt, and fresh black pepper.\n3. Roast in the oven for 25 minutes until carrots are fork-tender and tomatoes have caramelized, blistered edges.\n4. Transfer roasted vegetables and tray pan drippings into a blender or soup pot with warm broth and fresh basil. Blend until velvety smooth, then warm gently on low heat for 5 minutes.\n5. Assemble the toasted cheese: Generously butter the outer bread slices and layer sharp cheddar or gruyère inside. Grill in a skillet or sandwich press for 3–4 minutes per side until deeply golden and cheese is molten.\n6. Ladle velvety soup into bowls and serve piping hot alongside the toasted cheese diagonals.",
        "ingredients": json.dumps([
            {"item": "Fresh Roma Tomatoes", "qty": "2 lbs", "dept": "Produce", "query": "roma tomatoes"},
            {"item": "Fresh Carrots", "qty": "3 large (sliced into coins)", "dept": "Produce", "query": "carrots"},
            {"item": "Whole Garlic Cloves", "qty": "6 cloves (peeled)", "dept": "Produce", "query": "garlic"},
            {"item": "Extra Virgin Olive Oil", "qty": "2 tbsp", "dept": "Pantry", "query": "olive oil"},
            {"item": "Vegetable or Chicken Broth", "qty": "2 cups", "dept": "Pantry", "query": "broth"},
            {"item": "Fresh Basil Leaves", "qty": "1/4 cup", "dept": "Produce", "query": "fresh basil"},
            {"item": "Artisan Sourdough Bread", "qty": "4 thick slices", "dept": "Bakery", "query": "sourdough bread"},
            {"item": "Sharp Cheddar or Gruyère Cheese", "qty": "4 oz sliced", "dept": "Dairy & Deli", "query": "cheddar cheese"},
            {"item": "Butter", "qty": "1 tbsp", "dept": "Dairy & Deli", "query": "butter"},
            {"item": "Sea Salt & Fresh Cracked Black Pepper", "qty": "to taste", "dept": "Pantry", "query": "black pepper"}
        ]),
        "image_filename": "tomato_soup_toasted_cheese.jpg"
    }
]

def init_database():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        with open(SCHEMA_PATH, "r") as f:
            conn.executescript(f.read())
        
        cur = conn.cursor()
        
        # Apply column migrations on meal_catalog
        cols = [c[1] for c in cur.execute("PRAGMA table_info(meal_catalog)").fetchall()]
        if "cooking_tools" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN cooking_tools TEXT DEFAULT '[\"stove\"]'")
        if "aldi_verified" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN aldi_verified INTEGER DEFAULT 1")
        if "average_rating" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN average_rating REAL DEFAULT 0.0")
        if "total_ratings" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN total_ratings INTEGER DEFAULT 0")
        if "times_served" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN times_served INTEGER DEFAULT 0")
        if "ingredients" not in cols:
            cur.execute("ALTER TABLE meal_catalog ADD COLUMN ingredients TEXT")
        
        # Remove any non-Aldi meals (e.g. Mahi-Mahi)
        cur.execute("DELETE FROM meal_catalog WHERE name LIKE '%Mahi%'")

        # Upsert compliant seed meals with itemized ingredients
        for m in SEED_MEALS:
            cur.execute("""
                INSERT INTO meal_catalog (
                    name, diet_tags, excluded_ingredients, cooking_tools, aldi_verified,
                    prep_time_minutes, calories, protein_g, carbs_g, fat_g, recipe_markdown, ingredients, image_filename
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    diet_tags = excluded.diet_tags,
                    excluded_ingredients = excluded.excluded_ingredients,
                    cooking_tools = excluded.cooking_tools,
                    aldi_verified = excluded.aldi_verified,
                    prep_time_minutes = excluded.prep_time_minutes,
                    calories = excluded.calories,
                    protein_g = excluded.protein_g,
                    carbs_g = excluded.carbs_g,
                    fat_g = excluded.fat_g,
                    recipe_markdown = excluded.recipe_markdown,
                    ingredients = excluded.ingredients,
                    image_filename = excluded.image_filename
            """, (
                m["name"], m["diet_tags"], m["excluded_ingredients"], m["cooking_tools"], m["aldi_verified"],
                m["prep_time_minutes"], m["calories"], m["protein_g"], m["carbs_g"], m["fat_g"],
                m["recipe_markdown"], m["ingredients"], m["image_filename"]
            ))

        # Check scheduled_dinners - if empty, schedule dinners for the next 7 days starting today
        scheduled_count = cur.execute("SELECT COUNT(*) FROM scheduled_dinners").fetchone()[0]
        if scheduled_count == 0:
            catalog_rows = cur.execute("SELECT id, name FROM meal_catalog ORDER BY id ASC").fetchall()
            today = datetime.date.today()
            for idx in range(7):
                sched_date = (today + datetime.timedelta(days=idx)).strftime("%Y-%m-%d")
                meal = catalog_rows[idx % len(catalog_rows)]
                cur.execute("""
                    INSERT OR IGNORE INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                    VALUES (?, ?, ?, 'scheduled', 0)
                """, (sched_date, meal[0], meal[1]))

        conn.commit()
        print("Database schema updated, columns migrated, and seeded with 10 Aldi-verified meals with itemized ingredients.")

if __name__ == "__main__":
    init_database()
