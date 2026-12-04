# HoloNet Sentinel — Pi-hole Parental Policy & Curfew Dashboard

HoloNet Sentinel is a self-contained parental DNS monitoring and policy dashboard built for **Pi-hole v6** (`pihole-FTL.db` & `gravity.db`). It runs cleanly on a **single Pi-hole host** (no external servers required), with optional integrations for school `.ics` calendars, BlueBubbles iMessage/SMS alerts, a local Ollama SLM summary engine, and an optional remote Pi-hole sync over SSH.

---

## Features

- **Curfew & School-Schedule Policy Engine:** Integrates public `.ics` school calendars to tune weekday vs. weekend curfews and early-release windows.
- **Per-Child Profile Attribution:** Maps client IPs, MACs, mDNS device hints, and school filter tokens to named child profiles in `sentinel.config.json`.
- **Family Safe Mode (`parent_security`):** Masks sensitive/adult-content logs behind a configurable Parent PIN or password.
- **24-Hour Curfew Heatmap & 30-Day Telemetry:** Displays per-child incident timelines, category breakdowns, and optional local Ollama SLM summaries.

---

## Directory Structure

```text
HoloNet-Sentinel/
├── sentinel_web.py                   # Zero-dependency Python HTTP server & UI (:8650)
├── config/
│   └── sentinel.config.example.json  # Sanitized configuration template (copy to sentinel.config.json)
└── systemd/
    └── holonet-sentinel.service      # Sample systemd service template
```

---

## Setup & Customization

### 1. Create Your Local Config (`config/sentinel.config.json`)

Copy the example config — `config/sentinel.config.json`, `config/parental_lock.json`, and `violations_30d.json` are excluded by `.gitignore`:

```bash
cp config/sentinel.config.example.json config/sentinel.config.json
```

Edit `config/sentinel.config.json`:

- **`general`:**
  - `timezone`: IANA timezone (e.g., `America/Chicago`).
  - `ollama_url` / `ollama_model`: Local or LAN Ollama endpoint (default `http://localhost:11434/api/generate`, model `llama3.2:3b`).
  - `ca_portal_url` *(optional)*: Link to your reverse proxy's Root CA download page if serving over self-signed HTTPS.
- **`bluebubbles` *(optional)*:**
  - `server_url` / `password`: BlueBubbles REST API URL (e.g., `http://127.0.0.1:1234` or your local host) for SMS/iMessage alerts.
- **`executive_briefing`:** `enabled`, `schedule_time`, `silence_when_clean`, and parent `recipients` (`name`, `phone`, `guid`).
- **`school_calendar`:** Public `.ics` school calendar URL, `cache_path`, and dismissal times.
- **`policy_rules`:** `bedtime` windows, `gaming` weekend/weekday flags, `cooldown_seconds`, and optional `standby_exempt_ips`.
- **`parent_security`:** Set a strong `parent_pin` and `parent_password` (replacing `"0000"` / `"CHANGE_ME"`).
- **`pihole_sync` *(optional)*:** Leave `ssh_target` blank on a single-host installation. Set `ssh_target` (`user@host`) and `ssh_key` only if running the UI on a separate workstation from Pi-hole.
- **`children`:** One profile object per child (`name`, `guid`, `ips`, `macs`, `mdns_keywords`, `securly_tokens`).

### 2. Environment Variables (Single-Host / Custom Paths)

`sentinel_web.py` uses Python's standard library (`sqlite3`, `json`, `http.server`) with zero third-party packages required. Override default paths via environment variables:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `SENTINEL_PORT` | `8650` | HTTP listen port |
| `PIHOLE_ETC_DIR` | `/opt/services/pihole/etc-pihole` | Directory containing `pihole-FTL.db` and `gravity.db` (e.g., `/etc/pihole` for native installs) |
| `SENTINEL_CONFIG_PATH` | `$PIHOLE_ETC_DIR/sentinel.config.json` | Fallback system config path |
| `HOLONET_VIOLATIONS_PATH` | `./violations_30d.json` | 30-day aggregated telemetry JSON path |
| `HOLONET_TIMEZONE` | `America/Chicago` | Display & curfew timezone |
| `HOLONET_PARENT_PIN` / `HOLONET_PARENT_PASSWORD` | *(from config)* | Optional env overrides for Parent Safe Mode unlock |

### 3. Run Directly or via Systemd

```bash
export PIHOLE_ETC_DIR=/etc/pihole
export SENTINEL_PORT=8650
python3 sentinel_web.py
```

For systemd deployments, edit `systemd/holonet-sentinel.service` (`User=`, `WorkingDirectory=`, `PIHOLE_ETC_DIR=`), copy it to `/etc/systemd/system/`, and bind behind your reverse proxy (Caddy/Nginx) on `127.0.0.1:8650`.
