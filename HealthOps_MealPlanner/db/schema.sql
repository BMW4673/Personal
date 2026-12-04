PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

-- Daily Biometrics Aggregation
CREATE TABLE IF NOT EXISTS biometrics_daily (
    date TEXT PRIMARY KEY, -- YYYY-MM-DD
    source TEXT NOT NULL,  -- 'apple_health', 'withings', 'wyze'
    weight_lbs REAL,
    body_fat_pct REAL,
    muscle_mass_lbs REAL,
    bmr_kcal REAL,
    water_pct REAL,
    protein_pct REAL,
    sleep_score INTEGER,
    sleep_duration_sec INTEGER,
    deep_sleep_sec INTEGER,
    rem_sleep_sec INTEGER,
    resting_hr INTEGER,
    hrv_rmssd REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Fitbod & Workout Sessions
CREATE TABLE IF NOT EXISTS workouts (
    id TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    exercise_name TEXT,
    muscle_groups TEXT,   -- JSON array: ["Chest", "Triceps"]
    total_volume_lbs REAL,
    duration_minutes INTEGER,
    active_calories REAL,
    strain_score REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Master Recipe & Meal Catalog
CREATE TABLE IF NOT EXISTS meal_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    diet_tags TEXT NOT NULL,       -- JSON array: ["low-fodmap", "dairy-free", "high-protein"]
    excluded_ingredients TEXT,     -- JSON array: ["asparagus", "cilantro", "pork"]
    cooking_tools TEXT DEFAULT '["stove"]', -- JSON array: ["stove", "sous_vide", "grill", "instant_pot"]
    aldi_verified INTEGER DEFAULT 1,
    prep_time_minutes INTEGER DEFAULT 30,
    calories INTEGER,
    protein_g INTEGER,
    carbs_g INTEGER,
    fat_g INTEGER,
    recipe_markdown TEXT,
    ingredients TEXT,              -- JSON array: [{"item": "...", "qty": "...", "dept": "...", "query": "..."}]
    image_filename TEXT,
    average_rating REAL DEFAULT 0.0,
    total_ratings INTEGER DEFAULT 0,
    times_served INTEGER DEFAULT 0,
    last_served_date TEXT
);

-- Nightly Meal Feedback & Ratings from Kids/Parents (1 to 5)
CREATE TABLE IF NOT EXISTS meal_ratings (
    rating_id INTEGER PRIMARY KEY AUTOINCREMENT,
    meal_id INTEGER,
    meal_name TEXT NOT NULL,
    rater_name TEXT,
    phone_or_handle TEXT,
    rating INTEGER CHECK(rating >= 1 AND rating <= 5),
    feedback_text TEXT,
    rated_date TEXT DEFAULT (date('now', 'localtime')),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(meal_id) REFERENCES meal_catalog(id)
);

-- Active Scheduled Daily Dinners
CREATE TABLE IF NOT EXISTS scheduled_dinners (
    date TEXT PRIMARY KEY, -- YYYY-MM-DD
    meal_id INTEGER,
    meal_name TEXT NOT NULL,
    status TEXT DEFAULT 'scheduled', -- 'scheduled', 'served', 'completed'
    poll_sent INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(meal_id) REFERENCES meal_catalog(id)
);

-- Weekly Planning Cycles
CREATE TABLE IF NOT EXISTS weekly_plans (
    plan_id INTEGER PRIMARY KEY AUTOINCREMENT,
    week_start_date TEXT NOT NULL,
    status TEXT DEFAULT 'pending_vote', -- 'pending_vote', 'finalized', 'printed', 'ordered'
    macro_targets JSON,
    candidate_meals JSON,
    selected_meals JSON,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Interactive Votes from Family Members via BlueBubbles
CREATE TABLE IF NOT EXISTS meal_votes (
    vote_id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER,
    voter_name TEXT,
    phone_number TEXT,
    meal_rankings JSON,
    raw_message TEXT,
    voted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(plan_id) REFERENCES weekly_plans(plan_id)
);
