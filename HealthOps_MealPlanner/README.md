# HealthOps — Adaptive Meal Planner & Household Biometrics

A self-hosted FastAPI + SQLite meal planning, grocery aggregation, calendar logistics, and biometric readiness application. Everything runs cleanly on a **single Linux/macOS host** (or Raspberry Pi 5 with optional Hailo-8 NPU / local Ollama SLM), with optional LAN/VPN delegation for remote CUPS printing, BlueBubbles iMessage polls, or an external OpenAI-compatible LLM server.

---

## Features

- **Weekly Adaptive Menu (`scripts/weekly_planner.py`):** Builds multi-day dinner plans honoring dietary restrictions, ingredient exclusions, available cooking appliances, and past ratings.
- **Biometric Recovery Alignment (`scripts/ingest_withings.py`, `scripts/daily_summary.py`):** Ingests Apple Health / Wyze Scale / Withings sleep & body metrics to tune daily calorie/protein readiness targets.
- **Calendar-Aware Prep Windows (`engine/calendar_reader.py`):** Reads iCalendar (`.ics`) feeds to account for household events, school days, and evening time constraints.
- **Smart Grocery Aggregation (`engine/grocery_aggregator.py`, `scripts/aldi_cart.py`):** Consolidates weekly ingredients + manual lunch/pantry items by store and department.
- **Print Booklet Pipeline (`scripts/print_menu.py`):** Renders a duplex PDF booklet with WeasyPrint and spools it via CUPS (local `lp` on `127.0.0.1` by default, or remote SSH/IPP).
- **Nightly SMS/iMessage Rating Poll (`scripts/nightly_rating_poll.py`):** Prompts household members for `1–5` meal scores via BlueBubbles webhooks.

---

## Directory Structure

```text
HealthOps/
├── app/main.py                  # FastAPI web UI, webhooks, & PWA endpoints (:8420)
├── config/
│   ├── config.example.yaml      # Sanitized configuration template (copy to config.yaml)
│   └── meal_rules.yaml          # Dietary rules, tools, stores, & exclusions
├── db/
│   ├── schema.sql               # SQLite schema
│   └── init_db.py               # Initial seed catalog & migrations
├── engine/                      # Calendar reader, grocery aggregator, NPU/LLM helpers, recipe discovery
├── scripts/                     # Cron/systemd runners (weekly planner, nightly poll, printing, cart)
└── systemd/                     # Systemd service & timer templates
```

---

## Quick Start & Customization

### 1. Create Environment & Initialize Database

```bash
python3 -m venv venv
source venv/bin/activate
pip install fastapi uvicorn requests pyyaml weasyprint playwright beautifulsoup4
python3 db/init_db.py
```

### 2. Configure Your Settings (`config/config.yaml`)

Copy the template — `config/config.yaml` is gitignored so your credentials and local addresses stay private:

```bash
cp config/config.example.yaml config/config.yaml
```

Customize `config/config.yaml`:

- **`network`:**
  - `app_host` / `app_port`: Bind host/port for FastAPI (defaults to `127.0.0.1:8420`).
  - `remote_url` & `ios_bundle_prefix`: External/VPN URL and reverse-DNS bundle identifier for the optional iOS/iPadOS `.mobileconfig` PWA profile.
  - `chef_name`: Primary cook name displayed in UI headers and print booklets.
  - `local_llm_url` / `local_llm_model`: Local Ollama / OpenAI-compatible SLM endpoint (default `http://127.0.0.1:11434`).
  - `remote_llm_url` / `remote_llm_model`: Optional remote OpenAI-compatible gateway URL and model name (leave blank for single-host operation).
  - `print_host` / `print_cups_port` / `print_ssh_user` / `printer_queue`: Defaults to local CUPS (`127.0.0.1`); set `print_host` and optional `print_ssh_user` if printing via another host on your LAN/VPN.
  - `bluebubbles_url`, `bluebubbles_password`, `recipient_guid`, `authorized_senders`: Optional BlueBubbles gateway for iMessage polls and webhook replies.
- **`family_recipients`:** List of `{name, contact, guid}` entries for nightly dinner polls and multi-user vote attribution.
- **`calendar`:** Set `feed_url` (and optional `additional_feeds`, `home_address`, `recurring_trips`) for schedule-aware planning.
- **`aldi` & `withings`:** Optional grocery helper and Withings OAuth credentials.

### 3. Customize Diet & Cooking Rules (`config/meal_rules.yaml`)

Edit `config/meal_rules.yaml` directly or via `/config`:

- `diet`: `type` (`low-fodmap`, `balanced`, etc.), `high_protein`, `low_carb`, `dairy_free`, `max_prep_minutes`, `chef`.
- `cooking_tools`: Supported appliances (`stove`, `oven`, `instant_pot`, `sous_vide`, `air_fryer`, `sandwich_press`, etc.).
- `exclusions`: Ingredients banned from generated menus and shopping lists.
- `grocery_stores` & `plan_duration_days`: Target stores and active week length.

### 4. Run Server & Timers

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8420
```

If deploying via systemd, copy the templates from `systemd/` to `/etc/systemd/system/` and replace `your-user` and `/opt/health-ops` with your local user and install path.
