# Personal Homelab & Automation Tools

A collection of self-hosted utilities for local AI document organization, network/DNS threat telemetry, parental DNS policy enforcement, and household meal/biometric planning.

## Projects

| Project | Summary | Default Bind / Port | Stack |
| :--- | :--- | :--- | :--- |
| **[FileBugLM](./FileBugLM/)** | Local LLM-powered macOS document tagger, SHA-256 deduplicator, version archiver, and Finder Smart Folder generator. | `127.0.0.1:8000` | Python, FastAPI, SQLite, Ollama |
| **[HoloNet_Sentinel](./HoloNet_Sentinel/)** | Zero-dependency parental DNS monitoring, curfew policy engine, and school-schedule dashboard for Pi-hole v6. | `0.0.0.0:8650` *(via `SENTINEL_PORT`)* | Python stdlib, SQLite (Pi-hole v6), Optional Ollama / BlueBubbles |
| **[Hailo_DNS_Threat_Sentinel](./Hailo_DNS_Threat_Sentinel/)** | Single-host Prometheus exporter and HTTP API analyzing Pi-hole v6 DNS queries for high-entropy DGA / tunneling activity, with optional Hailo-8 NPU acceleration. | `127.0.0.1:9129` | Python, SQLite (Pi-hole v6), Prometheus, Optional HailoRT |
| **[HealthOps_MealPlanner](./HealthOps_MealPlanner/)** | Adaptive weekly meal planner, grocery aggregator, iCalendar prep-window reader, CUPS menu booklet printer, and biometric recovery tracker. | `127.0.0.1:8420` | Python, FastAPI, SQLite, WeasyPrint, Optional Ollama / Hailo-8 |

## Getting Started

Each project is self-contained with its own `README.md`, `.gitignore`, and configuration template (`.env.example`, `config.example.yaml`, `sentinel.config.example.json`, or `whitelist.txt.example`).

1. Enter the desired project directory.
2. Copy the project's example configuration file(s) and customize local paths/credentials.
3. Follow the setup and run instructions in that project's `README.md`.
