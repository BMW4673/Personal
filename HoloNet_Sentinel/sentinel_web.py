#!/usr/bin/env python3
"""
HoloNet Sentinel - Web Configuration & Telemetry Portal
Autonomous Network Curfew & Star Wars Parental Deterrent System

Runs a sleek, self-contained management dashboard and REST API on port 8650.
Manages:
- Children, device MACs/IPs, notification IDs, and phone numbers
- Parent executive briefing recipients (configured in sentinel.config.json)
- School calendar ICS feeds & automated early release/holiday policies
- Curfew hours and gaming restriction rules
- Historical 30-Day Rule Violations & Behavioral Telemetry
- Real-time test dispatching via BlueBubbles

PRIVACY GUARANTEE:
All configuration is saved to 'sentinel.config.json' (strictly gitignored).
Phone numbers, email addresses, device identifiers, and calendar URLs are NEVER synced to GitHub.
"""

import sys
import os
import json
import urllib.request
import urllib.parse
import re
import datetime
import subprocess
import time
import copy
import secrets
from http.server import HTTPServer, BaseHTTPRequestHandler

# Paths (override via environment variables for single-host or custom layouts)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_DIR = os.path.join(BASE_DIR, "config")
CONFIG_PATH = os.path.join(CONFIG_DIR, "sentinel.config.json")
EXAMPLE_CONFIG_PATH = os.path.join(CONFIG_DIR, "sentinel.config.example.json")
PIHOLE_ETC_DIR = os.environ.get("PIHOLE_ETC_DIR", "/opt/services/pihole/etc-pihole")
SYSTEM_CONFIG_PATH = os.environ.get("SENTINEL_CONFIG_PATH", os.path.join(PIHOLE_ETC_DIR, "sentinel.config.json"))
PENDING_VIOLATIONS_PATH = os.path.join(PIHOLE_ETC_DIR, "kids_pending_violations.json")
HISTORY_VIOLATIONS_PATH = os.path.join(PIHOLE_ETC_DIR, "kids_violations_history.json")
VIOLATIONS_30D_PATH = os.environ.get("HOLONET_VIOLATIONS_PATH", os.path.join(BASE_DIR, "violations_30d.json"))
LOCAL_VIOLATIONS_PATH = os.path.join(BASE_DIR, "violations_30d.json")
GRAVITY_DB_PATH = os.path.join(PIHOLE_ETC_DIR, "gravity.db")
FTL_DB_PATH = os.path.join(PIHOLE_ETC_DIR, "pihole-FTL.db")

TIMEZONE_NAME = os.environ.get("HOLONET_TIMEZONE", "America/Chicago")
try:
    from zoneinfo import ZoneInfo
    CST = ZoneInfo(TIMEZONE_NAME)
except ImportError:
    class FixedCST(datetime.tzinfo):
        def utcoffset(self, d): return datetime.timedelta(hours=-6)
        def dst(self, d): return datetime.timedelta(0)
        def tzname(self, d): return "UTC-6"
    CST = FixedCST()

PORT = int(os.getenv("SENTINEL_PORT", "8650"))

def load_active_config():
    """Loads active configuration from local or system path, falling back to example."""
    paths_to_try = [CONFIG_PATH, SYSTEM_CONFIG_PATH, EXAMPLE_CONFIG_PATH]
    for p in paths_to_try:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return json.load(f), p
            except Exception:
                pass
    return {}, None

def save_active_config(config_data):
    """Saves configuration locally and optionally syncs to a remote Pi-hole host when configured."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(config_data, f, indent=2)

    # Optionally sync to a remote Pi-hole host over SSH when configured
    ssh_target = config_data.get("pihole_sync", {}).get("ssh_target") or os.environ.get("HOLONET_SSH_TARGET", "")
    if not os.path.exists(PIHOLE_ETC_DIR) and ssh_target:
        ssh_key = os.path.expanduser(config_data.get("pihole_sync", {}).get("ssh_key", "~/.ssh/id_ed25519"))
        try:
            scp_cmd = [
                "scp", "-i", ssh_key, "-o", "BatchMode=yes",
                CONFIG_PATH,
                f"{ssh_target}:/tmp/sentinel.config.json"
            ]
            subprocess.run(scp_cmd, check=True, timeout=5)
            mv_cmd = [
                "ssh", "-i", ssh_key, "-o", "BatchMode=yes",
                ssh_target,
                f"sudo mv /tmp/sentinel.config.json {SYSTEM_CONFIG_PATH}"
            ]
            subprocess.run(mv_cmd, check=True, timeout=5)
        except Exception as e:
            print(f"Warning: could not sync config to remote host: {e}")
    else:
        try:
            with open(SYSTEM_CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(config_data, f, indent=2)
        except Exception:
            pass

ACTIVE_PARENT_TOKENS = set()

def verify_parent_auth(headers, query_params=None):
    """Verifies if request has a valid parent session token."""
    auth_header = headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
        if token in ACTIVE_PARENT_TOKENS:
            return True
    if query_params and "token" in query_params:
        token = query_params["token"][0]
        if token in ACTIVE_PARENT_TOKENS:
            return True
    return False

def mask_adult_data(raw_data):
    """Deep-copies telemetry data and sanitizes all adult content for Family Safe Mode."""
    data = copy.deepcopy(raw_data)
    data["family_safe_mode"] = True
    
    # Calculate count of masked critical threats before stripping them
    raw_threats = raw_data.get("critical_threats", [])
    raw_all_time = raw_data.get("all_time_threats", [])
    data["masked_threats_count"] = max(len(raw_threats), len(raw_all_time))
    data["has_masked_data"] = data["masked_threats_count"] > 0

    data["critical_threats"] = []
    data["all_time_threats"] = []
    
    if "category_aggregate_hours" in data and isinstance(data["category_aggregate_hours"], dict):
        data["category_aggregate_hours"].pop("pornography", None)
        data["category_aggregate_hours"].pop("critical_threat", None)
        
    if "child_totals" in data and isinstance(data["child_totals"], dict):
        for c, c_info in data["child_totals"].items():
            if isinstance(c_info, dict):
                c_info["critical_threats"] = 0
                c_info["threat_domains"] = []
                if "categories" in c_info and isinstance(c_info["categories"], dict):
                    c_info["categories"].pop("pornography", None)
                    c_info["categories"].pop("critical_threat", None)
                    
    if "services_by_child" in data and isinstance(data["services_by_child"], dict):
        for c, svcs in data["services_by_child"].items():
            if isinstance(svcs, dict):
                to_remove = [k for k in svcs if any(w in k.lower() for w in ["porn", "adult", "xxx"])]
                for k in to_remove:
                    svcs.pop(k, None)

    if "daily_totals" in data and isinstance(data["daily_totals"], dict):
        for day, d_info in data["daily_totals"].items():
            if isinstance(d_info, dict) and "by_category" in d_info and isinstance(d_info["by_category"], dict):
                d_info["by_category"].pop("pornography", None)
                d_info["by_category"].pop("critical_threat", None)

    if "hourly_heatmap" in data and isinstance(data["hourly_heatmap"], dict):
        for subk, hm in data["hourly_heatmap"].items():
            if isinstance(hm, dict):
                hm.pop("pornography", None)
                hm.pop("critical_threat", None)

    if "mttv" in data and isinstance(data["mttv"], dict):
        by_c = data["mttv"].get("by_child", {})
        if isinstance(by_c, dict):
            for c_k, c_v in by_c.items():
                if isinstance(c_v, dict) and "cycles" in c_v and isinstance(c_v["cycles"], list):
                    for cy in c_v["cycles"]:
                        if isinstance(cy, dict):
                            if cy.get("category") in ["pornography", "critical_threat"]:
                                cy["category"] = "social_media"

    if "incidents" in data and isinstance(data["incidents"], list):
        clean_incidents = []
        for inc in data["incidents"]:
            sites = [s for s in inc.get("friendly_sites", []) if not any(w in s.lower() for w in ["porn", "adult", "xxx"])]
            domains = [d for d in inc.get("sample_domains", []) if not any(w in d.lower() for w in ["porn", "adult", "xxx"])]
            cats = [c for c in inc.get("categories", []) if c not in ["pornography", "critical_threat"]]
            p_cat = inc.get("primary_category", "")
            if p_cat in ["pornography", "critical_threat"]:
                p_cat = cats[0] if cats else "social_media"
            reason = inc.get("reason", "")
            if any(w in reason.lower() for w in ["porn", "adult", "threat"]):
                reason = "Curfew / Device Policy"
            inc_type = inc.get("type", "")
            if inc_type == "critical_threat":
                inc_type = "curfew"
            if not sites and not domains and not cats:
                continue
            inc["friendly_sites"] = sites
            inc["sample_domains"] = domains
            inc["categories"] = cats
            inc["primary_category"] = p_cat
            inc["reason"] = reason
            inc["type"] = inc_type
            clean_incidents.append(inc)
        data["incidents"] = clean_incidents
        data["total_incidents"] = len(clean_incidents)

    if "slm_summary" in data and isinstance(data["slm_summary"], str):
        slm = data["slm_summary"]
        slm = re.sub(r"Critical Flag:.*?(?=\.|\n|$)", "", slm, flags=re.IGNORECASE)
        slm = re.sub(r",?\s*alongside a flagged adult content intercept\.?", ".", slm, flags=re.IGNORECASE)
        slm = re.sub(r",?\s*including adult content queries\.?", ".", slm, flags=re.IGNORECASE)
        slm = re.sub(r"pornhub(\.com)?", "", slm, flags=re.IGNORECASE)
        slm = re.sub(r"\s{2,}", " ", slm).strip()
        data["slm_summary"] = slm

    return data

def merge_live_violations(data):
    """
    Merges recent real-time violations from history and pending queues into the
    precomputed telemetry snapshot so HoloNet shows live, up-to-the-minute data.
    """
    if not isinstance(data, dict):
        return data

    incidents = data.get("incidents", [])
    existing_fingerprints = set()
    for inc in incidents:
        c = inc.get("child", "")
        dt = inc.get("start_dt", "")
        sites = tuple(sorted(inc.get("friendly_sites", [])))
        existing_fingerprints.add((c, dt[:13], sites))

    live_records = []
    # 1. Read history
    if os.path.exists(HISTORY_VIOLATIONS_PATH):
        try:
            with open(HISTORY_VIOLATIONS_PATH, "r", encoding="utf-8") as f:
                h_data = json.load(f)
                if isinstance(h_data, list):
                    live_records.extend(h_data)
        except Exception:
            pass

    # 2. Read pending
    if os.path.exists(PENDING_VIOLATIONS_PATH):
        try:
            with open(PENDING_VIOLATIONS_PATH, "r", encoding="utf-8") as f:
                p_data = json.load(f)
                if isinstance(p_data, list):
                    live_records.extend(p_data)
        except Exception:
            pass

    if not live_records:
        return data

    # Sort live records by timestamp
    live_records.sort(key=lambda x: x.get("timestamp", 0))

    # Cluster recent live records by child & 15-minute window
    clustered = []
    curr = None
    for rec in live_records:
        c = rec.get("child", "Unknown")
        ts = rec.get("timestamp", int(time.time()))
        sites = set(rec.get("sites", []))
        dev = rec.get("device", "Device")
        vtype = rec.get("violation_type", "Rule Violation")

        # Skip optional config-defined exempt IPs or console standby connectivity checks
        cfg_live, _ = load_active_config()
        exempt_ips = set(cfg_live.get("policy_rules", {}).get("standby_exempt_ips", []))
        if exempt_ips and any(cip in dev for cip in exempt_ips):
            continue

        if curr is None:
            curr = {
                "child": c,
                "violation_type": vtype,
                "sites": set(sites),
                "devices": {dev},
                "start_ts": ts,
                "end_ts": ts,
                "count": 1
            }
        else:
            if curr["child"] == c and (ts - curr["end_ts"]) <= 900:
                curr["end_ts"] = ts
                curr["sites"].update(sites)
                curr["devices"].add(dev)
                curr["count"] += 1
            else:
                clustered.append(curr)
                curr = {
                    "child": c,
                    "violation_type": vtype,
                    "sites": set(sites),
                    "devices": {dev},
                    "start_ts": ts,
                    "end_ts": ts,
                    "count": 1
                }
    if curr:
        clustered.append(curr)

    new_incidents_added = 0
    child_totals = data.setdefault("child_totals", {})
    daily_totals = data.setdefault("daily_totals", {})
    services_by_child = data.setdefault("services_by_child", {})
    category_aggregate_hours = data.setdefault("category_aggregate_hours", {})
    child_aggregate_hours = data.setdefault("child_aggregate_hours", {})

    for cl in clustered:
        c = cl["child"]
        s_ts = cl["start_ts"]
        e_ts = cl["end_ts"]
        dt_start = datetime.datetime.fromtimestamp(s_ts, CST)
        dt_end = datetime.datetime.fromtimestamp(e_ts, CST)
        date_str = dt_start.strftime("%Y-%m-%d")
        hour_int = dt_start.hour
        friendly_sites = sorted(list(cl["sites"]))
        fp = (c, dt_start.strftime("%Y-%m-%d %H"), tuple(friendly_sites))

        if fp in existing_fingerprints:
            continue

        existing_fingerprints.add(fp)

        # Calculate duration
        dur_sec = max(300, (e_ts - s_ts) + 300)
        dur_hours = round(dur_sec / 3600.0, 2)

        is_gaming = any(g in [s.lower() for s in friendly_sites] for g in ["nintendo", "fortnite", "roblox", "brawl", "epic"])
        cat = "gaming" if is_gaming else "social_media"
        v_title = cl["violation_type"]

        clean_ips = [d.replace("Client ", "").replace("IP ", "") for d in cl["devices"]]

        inc_obj = {
            "child": c,
            "type": "curfew" if "bedtime" in v_title.lower() else "gaming",
            "categories": [cat],
            "primary_category": cat,
            "start_dt": dt_start.strftime("%Y-%m-%d %H:%M:%S"),
            "end_dt": dt_end.strftime("%Y-%m-%d %H:%M:%S"),
            "date": date_str,
            "hour": hour_int,
            "day_of_week": dt_start.strftime("%A"),
            "ips": clean_ips,
            "query_count": cl["count"] * 4,
            "duration_seconds": dur_sec,
            "duration_hours": dur_hours,
            "reason": f"⚠️ HoloNet Sentinel Intercept: {v_title} ({', '.join(friendly_sites)})",
            "friendly_sites": friendly_sites,
            "sample_domains": friendly_sites
        }
        incidents.insert(0, inc_obj)
        new_incidents_added += 1

        # Increment child stats
        c_stats = child_totals.setdefault(c, {
            "hours": 0.0,
            "incidents": 0,
            "queries": 0,
            "critical_threats": 0,
            "threat_domains": [],
            "categories": {}
        })
        c_stats["hours"] = round(c_stats.get("hours", 0.0) + dur_hours, 2)
        c_stats["incidents"] = c_stats.get("incidents", 0) + 1
        c_stats["queries"] = c_stats.get("queries", 0) + (cl["count"] * 4)
        c_stats.setdefault("categories", {})
        c_stats["categories"][cat] = c_stats["categories"].get(cat, 0) + 1

        # Increment child hours
        child_aggregate_hours[c] = round(child_aggregate_hours.get(c, 0.0) + dur_hours, 2)
        category_aggregate_hours[cat] = round(category_aggregate_hours.get(cat, 0.0) + dur_hours, 2)

        # Services
        s_map = services_by_child.setdefault(c, {})
        for s_name in friendly_sites:
            s_map[s_name] = s_map.get(s_name, 0) + (cl["count"] * 4)

        # Daily
        d_stats = daily_totals.setdefault(date_str, {
            "date": date_str,
            "total_hours": 0.0,
            "by_category": {},
            "by_child": {}
        })
        d_stats["total_hours"] = round(d_stats.get("total_hours", 0.0) + dur_hours, 2)
        d_stats.setdefault("by_category", {})
        d_stats["by_category"][cat] = round(d_stats["by_category"].get(cat, 0.0) + dur_hours, 2)
        d_stats.setdefault("by_child", {})
        d_stats["by_child"][c] = round(d_stats["by_child"].get(c, 0.0) + dur_hours, 2)

    # Sort incidents newest first
    incidents.sort(key=lambda x: x.get("start_dt", ""), reverse=True)
    data["incidents"] = incidents
    data["total_incidents"] = len(incidents)
    data["total_violation_hours"] = round(sum(child_aggregate_hours.values()), 2)
    now_str = datetime.datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S CST")
    data["last_live_sync"] = now_str

    return data

def load_violations_data(mask_adult=False):
    """Loads precomputed 30-day violation telemetry, optionally masking adult content."""
    data = None
    for p in [VIOLATIONS_30D_PATH, LOCAL_VIOLATIONS_PATH]:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    break
            except Exception:
                pass
    if data is None:
        data = {
            "generated_at": "N/A",
            "child_totals": {},
            "daily_totals": {},
            "hourly_distribution": {},
            "services_by_child": {},
            "incidents": []
        }

    # Dynamically merge live violations from history and pending queues
    data = merge_live_violations(data)

    # Inject threat alert acknowledgment state from active config
    cfg, _ = load_active_config()
    p_sec = cfg.get("parent_security", {})
    data["threat_alert_acknowledged"] = bool(p_sec.get("threat_alert_acknowledged", False))
    data["threat_alert_acknowledged_at"] = p_sec.get("threat_alert_acknowledged_at", None)

    if mask_adult:
        return mask_adult_data(data)
    data["family_safe_mode"] = False
    data["masked_threats_count"] = 0
    data["has_masked_data"] = False
    return data

def trigger_slm_synthesis():
    """Invokes local Ollama SLM to synthesize a parental executive briefing."""
    data = load_violations_data()
    cfg, _ = load_active_config()
    child_hours = data.get("child_aggregate_hours", {})
    child_totals = data.get("child_totals", {})
    child_names = list(child_hours.keys()) or [c.get("name") for c in cfg.get("children", []) if c.get("name")]
    child_lines = []
    for cname in child_names:
        hrs = child_hours.get(cname, 0)
        cats = (child_totals.get(cname) or {}).get("categories", {})
        child_lines.append(f"- {cname}: {hrs} total violation hours (categories: {cats})")
    parent_names = ", ".join(r.get("name", "Parent") for r in cfg.get("executive_briefing", {}).get("recipients", [])) or "Parents"

    prompt = f"""You are HoloNet Sentinel, an AI guardian protecting a family's home network.
Write an authoritative, concise parental executive briefing (3-4 sentences maximum) analyzing the following 30-day rule violation telemetry:

Children:
{chr(10).join(child_lines) if child_lines else "- No violation hours recorded."}

Provide a polished, objective summary for {parent_names} with actionable guidance."""

    slm_text = ""
    try:
        slm_url = cfg.get("general", {}).get("ollama_url", "http://localhost:11434/api/generate")
        slm_model = cfg.get("general", {}).get("ollama_model", "llama3.2:3b")
        req_data = json.dumps({
            "model": slm_model,
            "prompt": prompt,
            "stream": False
        }).encode("utf-8")
        req = urllib.request.Request(slm_url, data=req_data, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            slm_resp = json.loads(resp.read().decode("utf-8"))
            slm_text = slm_resp.get("response", "").strip()
    except Exception as e:
        print(f"Warning calling SLM: {e}")
        summary_parts = [f"{cname}: {child_hours.get(cname, 0)}h" for cname in child_names]
        slm_text = f"30-day household telemetry summary — {', '.join(summary_parts) if summary_parts else 'All monitored profiles compliant'}."

    if slm_text:
        data["slm_summary"] = slm_text
        for p in [VIOLATIONS_30D_PATH, LOCAL_VIOLATIONS_PATH]:
            if os.path.exists(os.path.dirname(p)):
                try:
                    with open(p, "w", encoding="utf-8") as f:
                        json.dump(data, f, indent=2)
                except Exception:
                    pass
    return slm_text

def query_schedule_and_events(calendar_url):
    """Fetches school calendar and returns upcoming 5 events."""
    events = []
    if not calendar_url:
        return events
    try:
        req = urllib.request.Request(calendar_url, headers={"User-Agent": "Mozilla/5.0 (HoloNet Sentinel)"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            content = resp.read().decode("utf-8", "ignore")
        raw_events = re.findall(r"BEGIN:VEVENT.*?DTSTART(?:;VALUE=DATE)?:(\d+).*?SUMMARY:(.*?)\n.*?END:VEVENT", content, re.DOTALL)
        today_str = datetime.datetime.now().strftime("%Y%m%d")
        for dt_str, summary in raw_events:
            if dt_str >= today_str:
                formatted_date = f"{dt_str[0:4]}-{dt_str[4:6]}-{dt_str[6:8]}"
                events.append({"date": formatted_date, "summary": summary.strip()})
        events.sort(key=lambda x: x["date"])
    except Exception as e:
        events.append({"date": "Error", "summary": f"Could not fetch feed ({e})"})
    return events[:5]

def get_system_status():
    """Returns current live status from local policy state files."""
    script_path = os.path.abspath(os.path.join(BASE_DIR, "../../scripts/kids_device_sentinel.py"))
    if not os.path.exists(script_path):
        script_path = "/usr/local/bin/kids_device_sentinel.py"

    pending_violations = []
    if os.path.exists(PENDING_VIOLATIONS_PATH):
        try:
            with open(PENDING_VIOLATIONS_PATH, "r", encoding="utf-8") as f:
                pending_violations = json.load(f)
        except Exception:
            pass

    return {
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S CST"),
        "pending_violations_count": len(pending_violations),
        "pending_violations": pending_violations[-5:]
    }

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>HoloNet Sentinel // Autonomous Curfew Defense</title>
  <style>
    :root {
      --bg: #0b0d13;
      --card-bg: #141822;
      --card-border: #232a3b;
      --text: #e2e8f0;
      --text-muted: #8892b0;
      --imperial-red: #ff334b;
      --holonet-cyan: #00d2d3;
      --badge-gold: #f59e0b;
      --success: #10b981;
      --input-bg: #1a202c;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      line-height: 1.5;
      padding-bottom: 60px;
    }
    .header {
      background: linear-gradient(180deg, #181d29 0%, #10141f 100%);
      border-bottom: 2px solid var(--card-border);
      padding: 20px 32px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      box-shadow: 0 4px 20px rgba(0,0,0,0.5);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 16px;
    }
    .brand-logo {
      font-size: 32px;
      line-height: 1;
      filter: drop-shadow(0 0 10px rgba(255,51,75,0.6));
    }
    .brand-title {
      font-size: 22px;
      font-weight: 800;
      letter-spacing: 1.5px;
      text-transform: uppercase;
      color: #fff;
    }
    .brand-subtitle {
      font-size: 12px;
      color: var(--holonet-cyan);
      letter-spacing: 1px;
      font-weight: 600;
    }
    .shield-pill {
      background: rgba(16, 185, 129, 0.15);
      border: 1px solid var(--success);
      color: var(--success);
      padding: 6px 14px;
      border-radius: 20px;
      font-size: 12px;
      font-weight: 700;
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .privacy-banner {
      background: rgba(0, 210, 211, 0.08);
      border-bottom: 1px solid rgba(0, 210, 211, 0.2);
      color: #a5f3fc;
      padding: 10px 32px;
      font-size: 13px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }
    .container {
      max-width: 1200px;
      margin: 28px auto;
      padding: 0 24px;
    }
    .tabs {
      display: flex;
      gap: 12px;
      border-bottom: 1px solid var(--card-border);
      margin-bottom: 24px;
      overflow-x: auto;
    }
    .tab-btn {
      background: none;
      border: none;
      color: var(--text-muted);
      font-size: 15px;
      font-weight: 700;
      padding: 12px 18px;
      cursor: pointer;
      position: relative;
      transition: all 0.2s;
      white-space: nowrap;
    }
    .tab-btn:hover { color: #fff; }
    .tab-btn.active {
      color: var(--holonet-cyan);
    }
    .tab-btn.active::after {
      content: '';
      position: absolute;
      bottom: -1px;
      left: 0;
      right: 0;
      height: 3px;
      background: var(--holonet-cyan);
      box-shadow: 0 0 10px var(--holonet-cyan);
    }
    .tab-pane { display: none; }
    .tab-pane.active { display: block; }
    .card {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 12px;
      padding: 24px;
      margin-bottom: 24px;
      box-shadow: 0 4px 14px rgba(0,0,0,0.3);
    }
    .card-title {
      font-size: 18px;
      font-weight: 800;
      margin-bottom: 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      border-bottom: 1px solid var(--card-border);
      padding-bottom: 12px;
    }
    .grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 18px;
    }
    .form-group {
      margin-bottom: 16px;
    }
    .form-group label {
      display: block;
      font-size: 12px;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.5px;
      color: var(--text-muted);
      margin-bottom: 6px;
    }
    .form-group input, .form-group select {
      width: 100%;
      background: var(--input-bg);
      border: 1px solid var(--card-border);
      color: var(--text);
      padding: 10px 14px;
      border-radius: 8px;
      font-size: 14px;
      outline: none;
      transition: border-color 0.2s;
    }
    .form-group input:focus, .form-group select:focus {
      border-color: var(--holonet-cyan);
    }
    .btn {
      background: #1e293b;
      border: 1px solid #334155;
      color: #fff;
      padding: 8px 16px;
      border-radius: 8px;
      font-size: 13px;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.2s;
    }
    .btn:hover { background: #334155; }
    .btn-primary {
      background: var(--holonet-cyan);
      border-color: var(--holonet-cyan);
      color: #0b0d13;
    }
    .btn-primary:hover { background: #00b4b5; }
    .btn-danger {
      background: rgba(255,51,75,0.15);
      border-color: var(--imperial-red);
      color: var(--imperial-red);
    }
    .btn-danger:hover { background: var(--imperial-red); color: #fff; }
    .save-bar {
      position: fixed;
      bottom: 0;
      left: 0;
      right: 0;
      background: rgba(11, 13, 19, 0.95);
      backdrop-filter: blur(8px);
      border-top: 1px solid var(--card-border);
      padding: 14px 32px;
      display: flex;
      justify-content: flex-end;
      gap: 16px;
      z-index: 100;
    }
    .badge {
      display: inline-block;
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
    }
    .badge-locked { background: rgba(16,185,129,0.2); color: #10b981; }
    .badge-alert { background: rgba(255,51,75,0.2); color: #ff334b; }
    .event-pill {
      background: #1a2233;
      border-left: 3px solid var(--holonet-cyan);
      padding: 8px 12px;
      margin-bottom: 8px;
      border-radius: 4px;
      font-size: 13px;
    }
    .toast {
      position: fixed;
      top: 24px;
      right: 24px;
      background: #10b981;
      color: #fff;
      padding: 12px 20px;
      border-radius: 8px;
      font-size: 14px;
      font-weight: 700;
      box-shadow: 0 4px 16px rgba(0,0,0,0.5);
      opacity: 0;
      transition: opacity 0.3s;
      z-index: 1000;
    }
    .toast.show { opacity: 1; }

    /* Telemetry & Violations History Styles */
    .stat-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 16px;
      margin-bottom: 24px;
    }
    .stat-card {
      background: #0f131d;
      border: 1px solid var(--card-border);
      border-radius: 10px;
      padding: 18px 20px;
      position: relative;
      overflow: hidden;
    }
    .stat-card::before {
      content: '';
      position: absolute;
      top: 0; left: 0; right: 0; height: 3px;
      background: var(--card-border);
    }
    .stat-card.c-total::before { background: var(--holonet-cyan); }
    .stat-card.c-bedtime::before { background: var(--imperial-red); }
    .stat-card.c-gaming::before { background: var(--badge-gold); }
    .stat-card.c-queries::before { background: #38bdf8; }
    .stat-val {
      font-size: 32px;
      font-weight: 800;
      line-height: 1.1;
      letter-spacing: -0.5px;
    }
    .stat-lbl {
      font-size: 12px;
      color: var(--text-muted);
      margin-top: 6px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.5px;
    }
    .child-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(320px, 1fr));
      gap: 18px;
    }
    .child-card {
      background: #0f131d;
      border: 1px solid var(--card-border);
      border-radius: 10px;
      padding: 20px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
    }
    .child-card-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 12px;
    }
    .child-name-row {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .child-avatar {
      width: 40px;
      height: 40px;
      border-radius: 50%;
      display: flex;
      align-items: center;
      justify-content: center;
      font-weight: 800;
      font-size: 16px;
      color: #fff;
    }
    .child-avatar.palette-0 { background: linear-gradient(135deg, #ef4444 0%, #991b1b 100%); }
    .child-avatar.palette-1 { background: linear-gradient(135deg, #f59e0b 0%, #b45309 100%); }
    .child-avatar.palette-2 { background: linear-gradient(135deg, #8b5cf6 0%, #5b21b6 100%); }
    .child-avatar.palette-3 { background: linear-gradient(135deg, #0ea5e9 0%, #0369a1 100%); }
    .bar-container {
      height: 8px;
      border-radius: 4px;
      background: #1e2638;
      overflow: hidden;
      display: flex;
      margin: 10px 0 14px;
    }
    .service-chip {
      display: inline-block;
      background: #1a2336;
      border: 1px solid #2d3748;
      color: #e2e8f0;
      padding: 3px 8px;
      border-radius: 12px;
      font-size: 11px;
      margin: 2px 4px 2px 0;
    }
    .filter-controls {
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
    }
    .filter-controls select, .filter-controls input {
      background: var(--input-bg);
      border: 1px solid var(--card-border);
      color: #fff;
      padding: 7px 12px;
      border-radius: 6px;
      font-size: 13px;
      outline: none;
    }
    .data-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
    }
    .data-table th, .data-table td {
      padding: 10px 12px;
      text-align: left;
      border-bottom: 1px solid var(--card-border);
      vertical-align: middle;
    }
    .data-table th {
      background: #181f2f;
      color: var(--text-muted);
      font-weight: 700;
      position: sticky;
      top: 0;
      z-index: 10;
    }
    .badge-bedtime {
      background: rgba(255, 51, 75, 0.2);
      color: #ff334b;
      border: 1px solid rgba(255, 51, 75, 0.4);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-gaming {
      background: rgba(245, 158, 11, 0.2);
      color: #f59e0b;
      border: 1px solid rgba(245, 158, 11, 0.4);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-critical {
      background: rgba(220, 38, 38, 0.25);
      color: #ef4444;
      border: 1px solid #ef4444;
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-social {
      background: rgba(236, 72, 153, 0.2);
      color: #f472b6;
      border: 1px solid rgba(236, 72, 153, 0.4);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-ai {
      background: rgba(168, 85, 247, 0.22);
      color: #d8b4fe;
      border: 1px solid rgba(168, 85, 247, 0.5);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-media {
      background: rgba(139, 92, 246, 0.2);
      color: #c084fc;
      border: 1px solid rgba(139, 92, 246, 0.4);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .badge-school {
      background: rgba(249, 115, 22, 0.2);
      color: #fb923c;
      border: 1px solid rgba(249, 115, 22, 0.4);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 700;
      white-space: nowrap;
    }
    .threat-banner {
      background: linear-gradient(135deg, rgba(220, 38, 38, 0.25) 0%, rgba(153, 27, 27, 0.35) 100%);
      border: 1px solid #ef4444;
      border-radius: 8px;
      padding: 14px 18px;
      margin-bottom: 20px;
      display: flex;
      align-items: center;
      gap: 14px;
      color: #fecaca;
    }
    .threat-banner.acknowledged {
      background: linear-gradient(135deg, rgba(16, 185, 129, 0.12) 0%, rgba(5, 150, 105, 0.18) 100%);
      border: 1px solid rgba(16, 185, 129, 0.45);
      color: #d1fae5;
    }
    .btn-ack-threat {
      background: #ef4444;
      border: 1px solid #dc2626;
      color: #ffffff;
      font-weight: 700;
      font-size: 12px;
      padding: 6px 14px;
      border-radius: 6px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: all 0.2s ease;
      box-shadow: 0 2px 8px rgba(239, 68, 68, 0.35);
      white-space: nowrap;
    }
    .btn-ack-threat:hover {
      background: #dc2626;
      box-shadow: 0 4px 12px rgba(239, 68, 68, 0.55);
      transform: translateY(-1px);
    }
    .btn-unack-threat {
      background: rgba(255, 255, 255, 0.08);
      border: 1px solid rgba(255, 255, 255, 0.2);
      color: #cbd5e1;
      font-weight: 600;
      font-size: 11px;
      padding: 5px 10px;
      border-radius: 5px;
      cursor: pointer;
      transition: all 0.2s ease;
      white-space: nowrap;
    }
    .btn-unack-threat:hover {
      background: rgba(255, 255, 255, 0.16);
      color: #ffffff;
    }
    .slm-briefing-box {
      border-left: 4px solid var(--accent);
      background: linear-gradient(135deg, rgba(26, 38, 64, 0.7) 0%, rgba(15, 22, 38, 0.95) 100%);
      border-radius: 8px;
      padding: 18px 20px;
      margin-bottom: 20px;
      border-top: 1px solid rgba(56, 189, 248, 0.2);
      border-right: 1px solid rgba(56, 189, 248, 0.1);
      border-bottom: 1px solid rgba(56, 189, 248, 0.1);
    }
    .heatmap-bar-row {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 6px;
      font-size: 12px;
    }
    .heatmap-label { width: 44px; color: var(--text-muted); font-family: monospace; }
    .heatmap-track {
      flex: 1;
      height: 18px;
      background: #181f2f;
      border-radius: 4px;
      overflow: hidden;
      position: relative;
    }
    .heatmap-fill {
      height: 100%;
      background: var(--holonet-cyan);
      transition: width 0.3s;
    }
    .heatmap-track.curfew {
      background: rgba(255, 51, 75, 0.08);
      border: 1px solid rgba(255, 51, 75, 0.2);
    }
    .heatmap-track.curfew .heatmap-fill {
      background: linear-gradient(90deg, #ff334b 0%, #e11d48 100%);
    }
    .heatmap-count { width: 65px; text-align: right; font-weight: 700; color: #fff; font-family: monospace; }
    
    /* Family Safe Mode & Modal Styles */
    .modal-overlay {
      position: fixed;
      top: 0; left: 0; right: 0; bottom: 0;
      background: rgba(0, 0, 0, 0.78);
      backdrop-filter: blur(4px);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 9999;
    }
    .modal-box {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 12px;
      padding: 24px;
      width: 100%;
      max-width: 440px;
      box-shadow: 0 20px 40px rgba(0, 0, 0, 0.7);
    }
    .modal-close-btn {
      background: none;
      border: none;
      color: var(--text-muted);
      font-size: 24px;
      cursor: pointer;
      line-height: 1;
    }
    .modal-close-btn:hover { color: #fff; }
    .btn-parent-mode {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-weight: 700;
      font-size: 13px;
      padding: 7px 14px;
      border-radius: 6px;
      cursor: pointer;
      transition: all 0.2s;
    }
    .btn-parent-mode.locked {
      background: rgba(16, 185, 129, 0.15);
      border: 1px solid rgba(16, 185, 129, 0.4);
      color: #34d399;
    }
    .btn-parent-mode.locked:hover {
      background: rgba(16, 185, 129, 0.25);
    }
    .btn-parent-mode.unlocked {
      background: rgba(245, 158, 11, 0.18);
      border: 1px solid rgba(245, 158, 11, 0.5);
      color: #fbbf24;
    }
    .btn-parent-mode.unlocked:hover {
      background: rgba(245, 158, 11, 0.28);
    }
    .mode-alert-badge {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 18px;
      height: 18px;
      border-radius: 50%;
      background: #ef4444;
      color: #ffffff;
      font-size: 11px;
      font-weight: 800;
      line-height: 1;
      box-shadow: 0 0 10px rgba(239, 68, 68, 0.75);
      animation: pulse-alert 2s infinite ease-in-out;
      margin-left: 6px;
      vertical-align: middle;
      cursor: pointer;
    }
    .mode-alert-badge.acknowledged {
      background: #f59e0b;
      box-shadow: 0 0 8px rgba(245, 158, 11, 0.55);
      animation: none;
    }
    @keyframes pulse-alert {
      0% { transform: scale(1); box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.7); }
      70% { transform: scale(1.1); box-shadow: 0 0 0 6px rgba(239, 68, 68, 0); }
      100% { transform: scale(1); box-shadow: 0 0 0 0 rgba(239, 68, 68, 0); }
    }
  </style>
</head>
<body>

  <div class="header">
    <div class="brand">
      <div class="brand-logo">🛡️</div>
      <div>
        <div class="brand-title">HoloNet Sentinel</div>
        <div class="brand-subtitle">Autonomous Curfew Defense & Imperial Deterrent System</div>
      </div>
    </div>
    <div style="display:flex; gap:12px; align-items:center;">
      <button id="parent-mode-btn" class="btn-parent-mode locked" onclick="toggleParentMode()" title="Toggle Parental Access Mode">
        <span id="parent-mode-icon">🔒</span> <span id="parent-mode-text">Family Safe Mode</span>
        <span id="parent-mode-badge" class="mode-alert-badge" style="display:none;" title="Sensitive threat data present — click to unlock">!</span>
      </button>
      <div class="shield-pill">
        <span>🔒</span> PRIVACY SHIELD: EXCLUDED FROM GITHUB
      </div>
    </div>
  </div>

  <div class="privacy-banner">
    <div><strong>Active Configuration Protection:</strong> Phone numbers, email addresses, and school calendar feeds are stored strictly in <code>sentinel.config.json</code> (gitignored).</div>
    <button class="btn" onclick="testBriefing(true)">Simulate 6:30 AM Briefing</button>
  </div>

  <div class="container">
    <div class="tabs">
      <button class="tab-btn active" onclick="switchTab('tab-history')">Violation History & Trends</button>
      <button class="tab-btn" onclick="switchTab('tab-status')">Live Fleet Status & Anti-Circumvention</button>
      <button class="tab-btn" onclick="switchTab('tab-config')">Configuration & Settings</button>
    </div>

    <!-- TAB: VIOLATION HISTORY & TRENDS (PRIMARY INVESTIGATION CONSOLE) -->
    <div id="tab-history" class="tab-pane active">
      <!-- Tier-0 Critical Threat Alert Banner (Pornography / Gambling / Extremism) -->
      <div id="threat-alert-container" style="display:none;"></div>

      <!-- Local SLM Executive Briefing Card -->
      <div class="slm-briefing-box">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">🛡️</span>
            <span style="font-size:15px; font-weight:700; color:#fff;">Executive Parental Briefing</span>
            <span class="badge" style="background:rgba(56,189,248,0.15); color:#38bdf8; border:1px solid rgba(56,189,248,0.3);">Local SLM (Ollama)</span>
          </div>
          <button class="btn" style="padding:4px 10px; font-size:11px;" id="btn-re-slm" onclick="regenerateSlmSummary()">↻ Re-synthesize Briefing</button>
        </div>
        <div id="slm-briefing-text" style="font-size:13px; line-height:1.6; color:#cbd5e1; white-space:pre-wrap;">
          Synthesizing telemetry overview...
        </div>
      </div>

      <div class="card">
        <div class="card-title">
          <span>30-Day Historical Rule Violations & Behavioral Telemetry</span>
          <div style="display:flex; gap:10px; align-items:center;">
            <span class="badge badge-alert" id="history-total-badge">Scanning Telemetry...</span>
            <button class="btn" style="background:rgba(56,189,248,0.2); border:1px solid #38bdf8; color:#e0f2fe; font-size:12px; font-weight:600; padding:6px 12px; border-radius:6px; cursor:pointer;" onclick="refreshTelemetrySnapshot()" title="Re-scan Pi-hole FTL database and regenerate full 30-day analytics">⚡ Deep FTL Refresh</button>
            <button class="btn btn-primary" onclick="loadViolations()">↻ Reload 30D Data</button>
          </div>
        </div>

        <!-- Metric Cards -->
        <div class="stat-grid">
          <div class="stat-card c-total">
            <div class="stat-val" id="stat-total-hours">0.0h</div>
            <div class="stat-lbl">Total Violation Duration</div>
          </div>
          <div class="stat-card" style="border-top:3px solid #38bdf8; background:rgba(56,189,248,0.04);">
            <div class="stat-val" style="color:#38bdf8;" id="stat-mttv-mins">--m</div>
            <div class="stat-lbl">Mean Time to Violation (MTTV)</div>
          </div>
          <div class="stat-card c-bedtime">
            <div class="stat-val" style="color:var(--imperial-red);" id="stat-bedtime-hours">0.0h</div>
            <div class="stat-lbl">Bedtime Curfew (10PM/11PM-8AM)</div>
          </div>
          <div class="stat-card c-gaming">
            <div class="stat-val" style="color:var(--badge-gold);" id="stat-school-hours">0.0h</div>
            <div class="stat-lbl">School Device Gaming</div>
          </div>
          <div class="stat-card c-queries" id="stat-threat-card" style="display:none;">
            <div class="stat-val" style="color:#ef4444;" id="stat-threat-intercepts">0</div>
            <div class="stat-lbl">Critical Threat Intercepts</div>
          </div>
          <div class="stat-card" id="stat-safe-card" style="border-top:3px solid #10b981; background:rgba(16,185,129,0.06);">
            <div class="stat-val" style="color:var(--success); display:flex; align-items:center; justify-content:center; gap:6px;">
              <span id="stat-safe-val">ACTIVE</span>
              <span id="stat-safe-badge" class="mode-alert-badge" style="display:none;" title="Sensitive threat data present">!</span>
            </div>
            <div class="stat-lbl" id="stat-safe-lbl">Family Safe Mode Protected</div>
            <div id="stat-safe-masked" style="display:none;"></div>
          </div>
        </div>

        <!-- Child Breakdown Cards -->
        <div class="child-grid" id="child-cards-container"></div>
      </div>

      <!-- Charts: Daily Incident Volume & 24H Heatmap (Balanced 1:1 Side-by-Side) -->
      <div class="grid" style="grid-template-columns: 1fr 1fr; gap: 20px; align-items: stretch; margin-bottom: 24px;">
        <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; margin-bottom:0;">
          <div class="card-title">
            <div style="display:flex; align-items:center; gap:8px;">
              <span>Daily Violation Volume (Active Hours)</span>
              <span style="font-size:11px; padding:2px 8px; border-radius:4px; background:rgba(56,189,248,0.12); border:1px solid rgba(56,189,248,0.3); color:#38bdf8; font-weight:600;">Weekends Highlighted</span>
            </div>
            <div style="font-size:11px; display:flex; gap:10px; flex-wrap:wrap; align-items:center;">
              <span style="display:flex; align-items:center; gap:4px;"><span style="width:10px; height:10px; background:#eab308; border-radius:2px;"></span> Gaming</span>
              <span style="display:flex; align-items:center; gap:4px;"><span style="width:10px; height:10px; background:#ec4899; border-radius:2px;"></span> Social</span>
              <span style="display:flex; align-items:center; gap:4px;"><span style="width:10px; height:10px; background:#8b5cf6; border-radius:2px;"></span> Media</span>
              <span style="display:flex; align-items:center; gap:4px;"><span style="width:10px; height:10px; background:#dc2626; border-radius:2px;"></span> Critical</span>
              <span style="display:flex; align-items:center; gap:4px;"><span style="width:10px; height:10px; background:rgba(56,189,248,0.25); border:1px solid #38bdf8; border-radius:2px;"></span> Weekend</span>
            </div>
          </div>
          <div id="daily-chart-container" style="overflow-x:auto; min-height:260px;"></div>
        </div>

        <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; margin-bottom:0;">
          <div class="card-title" style="flex-direction:column; align-items:flex-start; gap:8px;">
            <div style="display:flex; justify-content:space-between; width:100%; align-items:center;">
              <span>24-Hour Curfew Heatmap</span>
              <span class="badge badge-alert">Curfew: 22:00 (Sun-Thu) / 23:00 (Fri-Sat) - 08:00</span>
            </div>
            <!-- Heatmap Dropdown Controls: by Child and by Violation Type -->
            <div style="display:flex; gap:8px; width:100%; margin-top:4px;">
              <select id="heatmap-child" onchange="renderHourlyHeatmap()" style="flex:1; padding:4px 8px; font-size:11px; background:var(--input-bg); border:1px solid var(--card-border); color:#fff; border-radius:4px;">
                <option value="All">All Children</option>
              </select>
              <select id="heatmap-type" onchange="renderHourlyHeatmap()" style="flex:1; padding:4px 8px; font-size:11px; background:var(--input-bg); border:1px solid var(--card-border); color:#fff; border-radius:4px;">
                <option value="all">All Violation Types</option>
                <option value="gaming">Gaming</option>
                <option value="social_media">Social Media</option>
                <option value="media">Media Consumption</option>
                <option value="ai_models">AI & LLM Models</option>
              </select>
            </div>
          </div>
          <div id="hourly-heatmap-container" style="margin-top:8px;"></div>
        </div>
      </div>

      <!-- All-Time Forensic Threat Intercept Log (Pornography / Gambling / Extremism) -->
      <div class="card" id="all-time-threats-card" style="display:none;">
        <div class="card-title" style="display:flex; justify-content:space-between; align-items:center;">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">🚨</span>
            <span>All-Time Deep Forensic Threat History (Pornography & Prohibited Content)</span>
            <span class="badge badge-alert" id="all-time-threat-badge">0 Intercepts</span>
          </div>
          <div style="display:flex; align-items:center; gap:10px;">
            <button class="btn btn-ack-threat" id="btn-all-time-ack" onclick="acknowledgeCriticalThreats(true)" style="padding:4px 10px; font-size:11px;">✓ Acknowledge</button>
            <div style="font-size:11px; color:#94a3b8;">
              Full database lookback across all network clients since database inception
            </div>
          </div>
        </div>
        <div style="overflow-x:auto; max-height:280px;">
          <table class="data-table">
            <thead>
              <tr>
                <th>Date & Time (CST)</th>
                <th>Prohibited Domain / Service</th>
                <th>Device IP & Client</th>
                <th>Child / Attribution</th>
                <th>Resolution Status & Enforcement Action</th>
              </tr>
            </thead>
            <tbody id="all-time-threats-body">
              <tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:20px;">Scanning database...</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Incident Inspection Table -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span>Daily Incident Inspection Log</span>
            <span class="badge" id="bg-updates-badge" style="background:rgba(56,189,248,0.12); color:#38bdf8; border:1px solid rgba(56,189,248,0.25); font-size:11px; padding:2px 8px;">🛡️ Grouped by Curfew Day</span>
          </div>
          <div class="filter-controls">
            <select id="filter-child" onchange="applyFilters()">
              <option value="all">All Children</option>
            </select>
            <select id="filter-type" onchange="applyFilters()">
              <option value="all">All Rules</option>
              <option value="curfew">Bedtime Curfew</option>
              <option value="school_device_gaming">School Device Gaming</option>
              <option value="ai_homework">AI / LLM Study Window</option>
              <option value="critical_threat" id="opt-type-threat" style="display:none;">Critical Threat</option>
            </select>
            <select id="filter-category" onchange="applyFilters()">
              <option value="all">All Categories</option>
              <option value="gaming">Gaming</option>
              <option value="social_media">Social Media</option>
              <option value="media">Media Consumption</option>
              <option value="ai_models">AI & LLM Models</option>
              <option value="pornography" id="opt-cat-porn" style="display:none;">Pornography / Adult</option>
            </select>
            <input type="text" id="filter-search" placeholder="Search day, app, site, or IP..." oninput="applyFilters()">
          </div>
        </div>

        <div style="overflow-x:auto; max-height:600px;">
          <table class="data-table">
            <thead>
              <tr>
                <th style="min-width:320px;">Curfew Date & 24-Hour Timeline <span style="font-size:10px; color:#38bdf8; font-weight:normal; letter-spacing:0.5px; background:rgba(56,189,248,0.12); padding:2px 6px; border-radius:4px; margin-left:4px; border:1px solid rgba(56,189,248,0.3);">▼ Reverse Chronological</span></th>
                <th>Child</th>
                <th>Policy Rule</th>
                <th>Curfew Duration & Peak Block</th>
                <th style="min-width:280px;">Websites & Apps Outside Permitted Hours</th>
                <th>Queries</th>
                <th>Hardware IPs</th>
                <th>Enforcement Context</th>
              </tr>
            </thead>
            <tbody id="incidents-table-body">
              <tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:24px;">Loading daily incident history...</td></tr>
            </tbody>
          </table>
        </div>
        <div style="margin-top:14px; display:flex; justify-content:space-between; align-items:center;">
          <span id="table-showing-count" style="font-size:13px; color:var(--text-muted);"></span>
          <button class="btn" id="btn-load-more" onclick="loadMoreIncidents()">Load More Days</button>
        </div>
      </div>
    </div>

    <!-- TAB: LIVE STATUS & TELEMETRY -->
    <div id="tab-status" class="tab-pane">
      <div class="card">
        <div class="card-title">
          <span>Live Sentinel Fleet Health & Anti-Circumvention</span>
          <button class="btn btn-primary" onclick="loadTelemetry()">↻ Refresh Live Telemetry</button>
        </div>
        <div id="status-container">
          <div class="grid">
            <div class="event-pill"><strong>System Time:</strong> <span id="sys-time">Loading...</span></div>
            <div class="event-pill"><strong>Pending Briefing Incidents:</strong> <span id="sys-pending">0</span></div>
          </div>
          <div style="margin-top: 16px;">
            <label style="font-size:12px; font-weight:700; text-transform:uppercase; color:var(--text-muted); display:block; margin-bottom:8px;">Recent Incidents Queued for Next 6:30 AM Briefing</label>
            <div id="pending-violations-list"></div>
          </div>
        </div>
      </div>
    </div>

    <!-- TAB: CONFIGURATION & SETTINGS -->
    <div id="tab-config" class="tab-pane">
      <!-- Section 1: Children & Hardware Roster -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">🛡️</span>
            <span>Children & Device Hardware Roster</span>
          </div>
          <button class="btn btn-primary" onclick="addChildProfile()">+ Add Child Profile</button>
        </div>
        <div id="children-container"></div>
      </div>

      <!-- Section 2: Parent Executive Briefings -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">📱</span>
            <span>6:30 AM Executive Briefing Protocol (iMessage)</span>
          </div>
        </div>
        <div class="grid">
          <div class="form-group">
            <label>Dispatch Schedule Time (CST)</label>
            <input type="text" id="briefing-time" value="06:30">
          </div>
          <div class="form-group">
            <label>Silence When Clean</label>
            <select id="briefing-silence">
              <option value="true">Enabled (100% Silent if zero violations)</option>
              <option value="false">Disabled (Always send briefing)</option>
            </select>
          </div>
        </div>
        <div style="margin-top: 16px;">
          <label style="font-size:12px; font-weight:700; text-transform:uppercase; color:var(--text-muted); display:block; margin-bottom:8px;">Executive Parent Contacts</label>
          <div id="parents-container"></div>
          <button class="btn" onclick="addParentRecipient()" style="margin-top:8px;">+ Add Recipient</button>
        </div>
      </div>

      <!-- Section 3: School Calendar Feed & Policy Timing Rules -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">📅</span>
            <span>School Calendar & Dismissal Sync</span>
          </div>
          <button class="btn" onclick="previewCalendarEvents()">Preview Upcoming Dates</button>
        </div>
        <div class="form-group">
          <label>District 95 ICS Calendar URL</label>
          <input type="text" id="calendar-url">
        </div>
        <div class="grid">
          <div class="form-group">
            <label>Early Release Dismissal (Gaming Unlocked)</label>
            <input type="text" id="early-release-time" value="11:30">
          </div>
          <div class="form-group">
            <label>Standard Friday Dismissal (Gaming Unlocked)</label>
            <input type="text" id="standard-dismissal-time" value="14:30">
          </div>
        </div>
        <div id="calendar-events-preview" style="margin-top:16px;"></div>
      </div>

      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">⏱️</span>
            <span>Curfew Blackout & Policy Timing Rules</span>
          </div>
        </div>
        <div class="grid">
          <div class="form-group">
            <label>School Night Curfew (Sun–Thu)</label>
            <input type="text" id="bedtime-school-start" value="22:00">
          </div>
          <div class="form-group">
            <label>Weekend Curfew (Fri–Sat)</label>
            <input type="text" id="bedtime-weekend-start" value="23:00">
          </div>
          <div class="form-group">
            <label>Morning Blackout End (Mon–Sat CST)</label>
            <input type="text" id="bedtime-end" value="08:00">
          </div>
          <div class="form-group">
            <label>Sunday Curfew End (CST)</label>
            <input type="text" id="bedtime-sunday-end" value="13:00">
          </div>
          <div class="form-group">
            <label>Intelligent Alert Cooldown (Seconds)</label>
            <input type="number" id="alert-cooldown" value="1500">
          </div>
        </div>
      </div>

      <!-- Section 4: AI & LLM Post-School Homework & Study Policy -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">🤖</span>
            <span>AI & Large Language Model (LLM) Post-School Homework Policy</span>
            <span class="badge" style="background:rgba(168,85,247,0.18); border:1px solid #a855f7; color:#d8b4fe; font-weight:700;">ACTIVE: 20 Models Monitored / Managed on Kids Fleet</span>
          </div>
        </div>
        <p style="font-size:13px; color:#cbd5e1; line-height:1.5; margin-bottom:14px;">
          Sentinel tracks and manages LLM usage across children's hardware (including Claude, ChatGPT, and Gemini) during post-school homework windows (14:30 – 18:00). Pi-hole Group 9 provides parental control and boundary management for kid hardware while parent devices retain 100% full unhindered access. Usage during homework times is noted objectively for parental awareness without assuming academic dishonesty.
        </p>
        <div style="display:flex; flex-wrap:wrap; gap:8px;">
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Claude (Anthropic)</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 ChatGPT (OpenAI)</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Google Gemini / Bard</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Perplexity AI</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 DeepSeek</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Microsoft Copilot</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 QuillBot (AI Paraphrase)</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Character.AI / Poe</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Mistral / Phind / Blackbox</span>
          <span class="service-chip" style="background:rgba(168,85,247,0.15); border:1px solid #a855f7; color:#e9d5ff;">🚫 Grok (xAI)</span>
          <span class="service-chip" style="background:rgba(239,68,68,0.15); border:1px solid #ef4444; color:#fca5a5;">🚫 Pango VPN / Proxy Bypasses</span>
        </div>
      </div>

      <!-- Section 5: Parent Security & Family Safe Mode -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">🔒</span>
            <span>Parent Security & Family Safe Mode</span>
            <span class="badge badge-unlocked" id="config-safe-mode-badge">Active</span>
          </div>
        </div>
        <p style="font-size:13px; color:#cbd5e1; line-height:1.5; margin-bottom:14px;">
          Protects sensitive telemetry (including adult content blocks and deep threat reports) behind a PIN or master password. By default, Family Safe Mode is active across the dashboard so children can safely browse network status and policy schedules without encountering adult content.
        </p>
        <div class="grid">
          <div class="form-group">
            <label>Parent Security PIN (4-digit)</label>
            <input type="password" id="parent-security-pin" placeholder="e.g. 0000" maxlength="8">
          </div>
          <div class="form-group">
            <label>Parent Master Password</label>
            <input type="password" id="parent-security-pwd" placeholder="Set parent password">
          </div>
        </div>
        <div style="margin-top:14px; padding:12px 14px; border-radius:6px; background:rgba(255,255,255,0.03); border:1px solid var(--card-border); display:flex; justify-content:space-between; align-items:center;">
          <div>
            <div style="font-size:12px; font-weight:700; color:#fff;">Critical Threat Alert Status</div>
            <div style="font-size:11px; color:var(--text-muted); margin-top:2px;" id="config-threat-status-text">7 Critical threat intercepts awaiting review</div>
          </div>
          <button class="btn btn-ack-threat" id="btn-config-threat-ack" style="font-size:11px; padding:5px 12px;" onclick="acknowledgeCriticalThreats(true)">✓ Acknowledge Alert</button>
        </div>
      </div>

      <!-- Section 6: Network Certificate Portal -->
      <div class="card">
        <div class="card-title">
          <div style="display:flex; align-items:center; gap:8px;">
            <span style="font-size:18px;">📜</span>
            <span>Internal Certificate Authority (Root CA)</span>
            <span class="badge" style="background:rgba(56,189,248,0.15); color:#38bdf8; border:1px solid rgba(56,189,248,0.3);">Optional Reverse Proxy CA</span>
          </div>
        </div>
        <p style="font-size:13px; color:#cbd5e1; line-height:1.5; margin-bottom:14px;">
          If running behind a local reverse proxy with self-signed TLS (such as Caddy internal PKI), install your gateway's Root CA certificate on client devices using the link configured in <code>general.ca_portal_url</code>.
        </p>
        <div style="display:flex; gap:12px;">
          <a id="ca-portal-link" href="/root.crt" target="_blank" class="btn btn-primary" style="display:inline-flex; align-items:center; gap:8px; text-decoration:none; padding:8px 16px;">
            <span>🗝️</span> Download / View Gateway CA &rarr;
          </a>
        </div>
      </div>

      <!-- Save & Apply Bar -->
      <div style="display:flex; justify-content:flex-end; gap:12px; margin-top:20px; padding:16px; background:rgba(15,23,42,0.6); border:1px solid var(--card-border); border-radius:8px;">
        <button class="btn" onclick="loadConfig()">Reset Changes</button>
        <button class="btn btn-primary" onclick="saveConfig()">Save Configuration</button>
      </div>
    </div>

  </div>

  <div id="toast" class="toast"></div>

  <!-- Parent Security Unlock Modal -->
  <div id="parent-auth-modal" class="modal-overlay" style="display:none;" onclick="if(event.target===this) closeParentAuthModal()">
    <div class="modal-box">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:16px;">
        <div style="display:flex; align-items:center; gap:10px;">
          <span style="font-size:24px;">🛡️</span>
          <div>
            <h3 style="color:#fff; font-size:18px;">Parent Access Authorization</h3>
            <div style="font-size:12px; color:var(--text-muted);" id="modal-safe-desc">Family Safe Mode is active to protect young viewers.</div>
          </div>
        </div>
        <button class="modal-close-btn" onclick="closeParentAuthModal()">&times;</button>
      </div>

      <div style="margin-bottom:16px;">
        <label style="display:block; font-size:12px; font-weight:600; color:var(--text-muted); margin-bottom:6px;">ENTER PARENT PIN OR PASSWORD</label>
        <input type="password" id="parent-auth-input" placeholder="Enter parent PIN or password" style="width:100%; padding:12px 14px; background:var(--input-bg); border:1px solid var(--card-border); border-radius:6px; color:#fff; font-size:16px; font-family:monospace; letter-spacing:2px;" onkeydown="handleParentAuthKey(event)">
        <div id="parent-auth-error" style="color:var(--imperial-red); font-size:12px; font-weight:600; margin-top:8px; display:none;"></div>
      </div>

      <div style="display:flex; justify-content:flex-end; gap:10px;">
        <button class="btn" style="background:#232a3b; color:#cbd5e1;" onclick="closeParentAuthModal()">Cancel</button>
        <button class="btn" style="background:var(--holonet-cyan); color:#0b0d13; font-weight:700;" onclick="submitParentAuth()">Unlock Parent Mode</button>
      </div>
    </div>
  </div>

  <script>
    let currentConfig = {};
    let violationsData = { incidents: [], child_totals: {}, daily_totals: {}, hourly_distribution: {}, services_by_child: {} };
    let filteredIncidents = [];
    let filteredDailyGroups = [];
    let displayedGroupCount = 20;
    let displayedIncidentCount = 50;

    let parentToken = sessionStorage.getItem('sentinel_parent_token') || '';
    let isParentUnlocked = !!parentToken;

    function updateParentModeUI() {
      const btn = document.getElementById('parent-mode-btn') || document.getElementById('btn-parent-mode');
      const icon = document.getElementById('parent-mode-icon');
      const text = document.getElementById('parent-mode-text');
      const pBadge = document.getElementById('parent-mode-badge');
      const threatAlert = document.getElementById('threat-alert-container');
      const threatsCard = document.getElementById('all-time-threats-card');
      const statThreat = document.getElementById('stat-threat-card');
      const statSafe = document.getElementById('stat-safe-card');
      const statSafeVal = document.getElementById('stat-safe-val');
      const statSafeBadge = document.getElementById('stat-safe-badge');
      const statSafeLbl = document.getElementById('stat-safe-lbl');
      const statSafeMasked = document.getElementById('stat-safe-masked');
      const configSafeBadge = document.getElementById('config-safe-mode-badge');
      const optThreat = document.getElementById('opt-type-threat');
      const optPorn = document.getElementById('opt-cat-porn');
      const configThreatStatus = document.getElementById('config-threat-status-text');
      const btnConfigThreatAck = document.getElementById('btn-config-threat-ack');

      const isAcked = !!violationsData.threat_alert_acknowledged;
      const ackedAt = violationsData.threat_alert_acknowledged_at || '';
      const hasMaskedData = !!violationsData.has_masked_data || ((violationsData.masked_threats_count || 0) > 0);
      const maskedCount = violationsData.masked_threats_count || 0;

      if (isParentUnlocked) {
        if (btn) {
          btn.className = 'btn-parent-mode unlocked';
          btn.title = 'Parent Mode Active - Click to Lock into Family Safe Mode';
        }
        if (icon) icon.innerText = '🔓';
        if (text) text.innerText = 'Parent Mode Active (Lock)';
        if (pBadge) pBadge.style.display = 'none';
        if (statSafeBadge) statSafeBadge.style.display = 'none';
        if (statSafeMasked) statSafeMasked.style.display = 'none';
        if (threatsCard) threatsCard.style.display = 'block';
        if (statThreat) statThreat.style.display = 'block';
        if (statSafe) statSafe.style.display = 'none';
        if (optThreat) optThreat.style.display = '';
        if (optPorn) optPorn.style.display = '';
        if (configSafeBadge) {
          configSafeBadge.className = 'badge badge-alert';
          configSafeBadge.innerText = 'Unlocked';
        }
      } else {
        if (btn) {
          btn.className = 'btn-parent-mode locked';
          btn.title = hasMaskedData
            ? (isAcked
                ? `Family Safe Mode Active (${maskedCount} records held, alert acknowledged) - Click to Unlock Parent Mode`
                : `Family Safe Mode Active (${maskedCount} sensitive threat records masked) — Click to Unlock Parent Mode`)
            : 'Family Safe Mode Active - Click to Unlock Parent Mode';
        }
        if (icon) icon.innerText = '🔒';
        if (text) text.innerText = 'Family Safe Mode';

        // Family Safe Mode exclamation notification badge in header
        if (pBadge) {
          if (hasMaskedData) {
            pBadge.style.display = 'inline-flex';
            if (isAcked) {
              pBadge.className = 'mode-alert-badge acknowledged';
              pBadge.title = `${maskedCount} sensitive records held in Safe Mode (Reviewed) — click to unlock`;
            } else {
              pBadge.className = 'mode-alert-badge';
              pBadge.title = `${maskedCount} sensitive threat records masked (Action Required) — click to unlock`;
            }
          } else {
            pBadge.style.display = 'none';
          }
        }

        // Family Safe Mode exclamation notification badge on stat card
        if (statSafeBadge) {
          if (hasMaskedData) {
            statSafeBadge.style.display = 'inline-flex';
            if (isAcked) {
              statSafeBadge.className = 'mode-alert-badge acknowledged';
              statSafeBadge.title = `${maskedCount} sensitive records held in Safe Mode (Reviewed)`;
            } else {
              statSafeBadge.className = 'mode-alert-badge';
              statSafeBadge.title = `${maskedCount} sensitive threat records masked (Action Required)`;
            }
          } else {
            statSafeBadge.style.display = 'none';
          }
        }

        if (statSafeLbl) {
          if (hasMaskedData) {
            statSafeLbl.innerHTML = isAcked
              ? `Family Safe Mode Protected <span style="color:#10b981; font-weight:600;">(${maskedCount} masked, reviewed)</span>`
              : `Family Safe Mode Protected <span style="color:#ef4444; font-weight:700;">(${maskedCount} masked)</span>`;
          } else {
            statSafeLbl.innerText = 'Family Safe Mode Protected';
          }
        }

        if (statSafeMasked) {
          if (hasMaskedData) {
            statSafeMasked.style.display = 'block';
            statSafeMasked.innerHTML = isAcked
              ? `<div style="margin-top:6px; font-size:11px; color:#10b981; font-weight:600; display:flex; align-items:center; justify-content:center; gap:4px;">
                   <span>✓</span> <span>${maskedCount} records held in Safe Mode (Reviewed)</span>
                 </div>`
              : `<div style="margin-top:6px; display:flex; align-items:center; justify-content:center; gap:5px;">
                   <span class="mode-alert-badge" style="width:14px;height:14px;font-size:10px;margin:0;">!</span>
                   <span style="color:#ef4444; font-weight:700; font-size:11px;">${maskedCount} intercepts masked</span>
                 </div>
                 <button class="btn btn-ack-threat" onclick="acknowledgeCriticalThreats(true)" style="margin-top:6px; font-size:11px; padding:3px 10px;">✓ Acknowledge Alert</button>`;
          } else {
            statSafeMasked.style.display = 'none';
            statSafeMasked.innerHTML = '';
          }
        }

        if (configSafeBadge) {
          configSafeBadge.className = isAcked ? 'badge badge-unlocked' : 'badge badge-alert';
          configSafeBadge.innerHTML = hasMaskedData
            ? (isAcked
                ? `Active <span class="mode-alert-badge acknowledged" style="width:13px;height:13px;font-size:9px;margin-left:4px;">!</span>`
                : `Active <span class="mode-alert-badge" style="width:13px;height:13px;font-size:9px;margin-left:4px;">!</span>`)
            : 'Active';
        }

        if (threatsCard) threatsCard.style.display = 'none';
        if (statThreat) statThreat.style.display = 'none';
        if (statSafe) statSafe.style.display = 'block';
        if (optThreat) optThreat.style.display = 'none';
        if (optPorn) optPorn.style.display = 'none';
      }

      const hasThreatData = (violationsData.critical_threats || []).length > 0 || ((violationsData.masked_threats_count || 0) > 0);
      if (threatAlert) {
        threatAlert.style.display = hasThreatData ? 'block' : 'none';
      }

      if (configThreatStatus) {
        if (isAcked) {
          configThreatStatus.innerHTML = `Reviewed & Acknowledged by Parent <span style="color:#10b981; font-weight:600;">${ackedAt ? '(' + ackedAt + ')' : ''}</span>`;
        } else {
          configThreatStatus.innerHTML = `<span style="color:#ef4444; font-weight:700;">${maskedCount > 0 ? maskedCount : (violationsData.critical_threats || []).length} Critical threat intercept(s)</span> awaiting parental review.`;
        }
      }
      if (btnConfigThreatAck) {
        if (isAcked) {
          btnConfigThreatAck.className = 'btn btn-unack-threat';
          btnConfigThreatAck.innerText = '↺ Reopen Alert';
          btnConfigThreatAck.onclick = () => acknowledgeCriticalThreats(false);
        } else {
          btnConfigThreatAck.className = 'btn btn-ack-threat';
          btnConfigThreatAck.innerText = '✓ Acknowledge Alert';
          btnConfigThreatAck.onclick = () => acknowledgeCriticalThreats(true);
        }
      }
    }

    function toggleParentMode() {
      if (isParentUnlocked) {
        lockParentMode();
      } else {
        openParentAuthModal();
      }
    }

    function openParentAuthModal() {
      const modal = document.getElementById('parent-auth-modal');
      if (modal) modal.style.display = 'flex';
      const inp = document.getElementById('parent-auth-input');
      if (inp) {
        inp.value = '';
        inp.focus();
      }
      const err = document.getElementById('parent-auth-error');
      if (err) err.style.display = 'none';
      const desc = document.getElementById('modal-safe-desc');
      if (desc) {
        const maskedCount = violationsData.masked_threats_count || 0;
        if (maskedCount > 0) {
          desc.innerHTML = `Family Safe Mode is active (<strong style="color:#ef4444;">${maskedCount} sensitive intercepts</strong> masked). Enter parent PIN or password to unlock.`;
        } else {
          desc.innerText = 'Family Safe Mode is active to protect young viewers.';
        }
      }
    }

    function closeParentAuthModal() {
      const modal = document.getElementById('parent-auth-modal');
      if (modal) modal.style.display = 'none';
    }

    function handleParentAuthKey(event) {
      if (event.key === 'Enter') {
        submitParentAuth();
      } else if (event.key === 'Escape') {
        closeParentAuthModal();
      }
    }

    async function submitParentAuth() {
      const inp = document.getElementById('parent-auth-input');
      const val = inp ? inp.value.trim() : '';
      const err = document.getElementById('parent-auth-error');
      if (!val) {
        if (err) {
          err.innerText = 'Please enter PIN or Password';
          err.style.display = 'block';
        }
        return;
      }
      try {
        const resp = await fetch('/api/auth/parent', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ pin: val, password: val })
        });
        const res = await resp.json();
        if (resp.ok && res.status === 'ok') {
          parentToken = res.token;
          sessionStorage.setItem('sentinel_parent_token', parentToken);
          isParentUnlocked = true;
          closeParentAuthModal();
          showToast('🔓 Parent Access Mode Unlocked');
          loadViolations();
        } else {
          if (err) {
            err.innerText = res.message || 'Incorrect PIN or Password';
            err.style.display = 'block';
          }
        }
      } catch (e) {
        if (err) {
          err.innerText = 'Authorization error: ' + e;
          err.style.display = 'block';
        }
      }
    }

    async function lockParentMode() {
      if (parentToken) {
        try {
          await fetch('/api/auth/logout', {
            method: 'POST',
            headers: { 'Authorization': `Bearer ${parentToken}` }
          });
        } catch (e) {}
      }
      sessionStorage.removeItem('sentinel_parent_token');
      parentToken = '';
      isParentUnlocked = false;
      showToast('🔒 Family Safe Mode Active');
      loadViolations();
    }

    async function acknowledgeCriticalThreats(ack) {
      if (ack === undefined) ack = true;
      try {
        const headers = { 'Content-Type': 'application/json' };
        if (parentToken) {
          headers['Authorization'] = `Bearer ${parentToken}`;
        }
        const resp = await fetch('/api/acknowledge_threat', {
          method: 'POST',
          headers: headers,
          body: JSON.stringify({ acknowledged: ack })
        });
        const res = await resp.json();
        if (res.status === 'ok') {
          violationsData.threat_alert_acknowledged = !!res.acknowledged;
          violationsData.threat_alert_acknowledged_at = res.acknowledged_at || null;
          updateParentModeUI();
          renderViolationsUI();
          showToast(ack ? '✅ Critical Threat Alert Acknowledged' : '↺ Critical Threat Alert Reopened');
        } else {
          showToast('Failed to acknowledge alert: ' + (res.message || 'unknown error'));
        }
      } catch (err) {
        showToast('Error acknowledging alert: ' + err);
      }
    }

    function switchTab(tabId) {
      document.querySelectorAll('.tab-pane').forEach(el => el.classList.remove('active'));
      document.querySelectorAll('.tab-btn').forEach(el => el.classList.remove('active'));
      const targetPane = document.getElementById(tabId);
      if (targetPane) targetPane.classList.add('active');
      const btn = Array.from(document.querySelectorAll('.tab-btn')).find(b => b.getAttribute('onclick')?.includes(tabId));
      if (btn) btn.classList.add('active');
      if (tabId === 'tab-history' && (!violationsData.incidents || violationsData.incidents.length === 0)) {
        loadViolations();
      }
    }

    function showToast(msg) {
      const t = document.getElementById('toast');
      t.innerText = msg;
      t.classList.add('show');
      setTimeout(() => t.classList.remove('show'), 3000);
    }

    async function loadConfig() {
      try {
        const resp = await fetch('/api/config');
        currentConfig = await resp.json();
        renderConfig();
      } catch (e) {
        showToast('Error loading configuration: ' + e);
      }
    }

    function renderConfig() {
      renderChildren();
      renderParents();
      if (currentConfig.school_calendar) {
        document.getElementById('calendar-url').value = currentConfig.school_calendar.calendar_url || '';
        document.getElementById('early-release-time').value = currentConfig.school_calendar.early_release_dismissal || '11:30';
        document.getElementById('standard-dismissal-time').value = currentConfig.school_calendar.standard_dismissal || '14:30';
      }
      if (currentConfig.policy_rules) {
        document.getElementById('bedtime-school-start').value = currentConfig.policy_rules.bedtime ? (currentConfig.policy_rules.bedtime.school_night_start || '22:00') : '22:00';
        document.getElementById('bedtime-weekend-start').value = currentConfig.policy_rules.bedtime ? (currentConfig.policy_rules.bedtime.weekend_start || '23:00') : '23:00';
        document.getElementById('bedtime-end').value = currentConfig.policy_rules.bedtime ? currentConfig.policy_rules.bedtime.end : '08:00';
        const sunEndEl = document.getElementById('bedtime-sunday-end');
        if (sunEndEl) sunEndEl.value = currentConfig.policy_rules.bedtime ? (currentConfig.policy_rules.bedtime.sunday_curfew_end || '13:00') : '13:00';
        document.getElementById('alert-cooldown').value = currentConfig.policy_rules.cooldown_seconds || 1500;
      }
      if (currentConfig.executive_briefing) {
        document.getElementById('briefing-time').value = currentConfig.executive_briefing.schedule_time || '06:30';
        document.getElementById('briefing-silence').value = currentConfig.executive_briefing.silence_when_clean ? 'true' : 'false';
      }
      if (currentConfig.general && currentConfig.general.ca_portal_url) {
        const caLink = document.getElementById('ca-portal-link');
        if (caLink) caLink.href = currentConfig.general.ca_portal_url;
      }
      if (currentConfig.parent_security) {
        const pinEl = document.getElementById('parent-security-pin');
        if (pinEl) pinEl.value = currentConfig.parent_security.parent_pin || '';
        const pwdEl = document.getElementById('parent-security-pwd');
        if (pwdEl) pwdEl.value = currentConfig.parent_security.parent_password || '';
      }
    }

    function renderChildren() {
      const c = document.getElementById('children-container');
      if (!currentConfig.children || currentConfig.children.length === 0) {
        c.innerHTML = '<div style="color:var(--text-muted);">No child profiles configured.</div>';
        return;
      }
      c.innerHTML = '';
      currentConfig.children.forEach((child, idx) => {
        c.innerHTML += `
          <div style="background:#0f131d; border:1px solid var(--card-border); border-radius:8px; padding:16px; margin-bottom:16px;">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px;">
              <h3 style="color:#fff; font-size:16px;">${child.name}</h3>
              <div style="display:flex; gap:8px;">
                <button class="btn btn-primary" onclick="testChildAlert('${child.name}')">Test Imperial Alert</button>
                <button class="btn btn-danger" onclick="removeChild(${idx})">Remove</button>
              </div>
            </div>
            <div class="grid">
              <div class="form-group">
                <label>Name</label>
                <input type="text" value="${child.name || ''}" onchange="currentConfig.children[${idx}].name = this.value">
              </div>
              <div class="form-group">
                <label>Apple ID / Chat GUID (iMessage)</label>
                <input type="text" value="${child.guid || ''}" onchange="currentConfig.children[${idx}].guid = this.value">
              </div>
              <div class="form-group">
                <label>Fallback GUID (Optional)</label>
                <input type="text" value="${child.fallback_guid || ''}" onchange="currentConfig.children[${idx}].fallback_guid = this.value">
              </div>
            </div>
            <div class="grid">
              <div class="form-group">
                <label>Known Device IPs (comma separated)</label>
                <input type="text" value="${(child.ips || []).join(', ')}" onchange="currentConfig.children[${idx}].ips = this.value.split(',').map(s=>s.trim()).filter(Boolean)">
              </div>
              <div class="form-group">
                <label>Hardware MAC Addresses (comma separated)</label>
                <input type="text" value="${(child.macs || []).join(', ')}" onchange="currentConfig.children[${idx}].macs = this.value.split(',').map(s=>s.trim()).filter(Boolean)">
              </div>
              <div class="form-group">
                <label>Securly School MDM Tokens</label>
                <input type="text" value="${(child.securly_tokens || []).join(', ')}" onchange="currentConfig.children[${idx}].securly_tokens = this.value.split(',').map(s=>s.trim()).filter(Boolean)">
              </div>
            </div>
          </div>
        `;
      });
    }

    function renderParents() {
      const p = document.getElementById('parents-container');
      if (!currentConfig.executive_briefing || !currentConfig.executive_briefing.recipients) return;
      p.innerHTML = '';
      currentConfig.executive_briefing.recipients.forEach((par, idx) => {
        p.innerHTML += `
          <div style="background:#0f131d; border:1px solid var(--card-border); border-radius:8px; padding:12px; margin-bottom:8px; display:flex; gap:12px; align-items:center;">
            <input type="text" value="${par.name}" placeholder="Name" onchange="currentConfig.executive_briefing.recipients[${idx}].name = this.value" style="flex:1;">
            <input type="text" value="${par.phone}" placeholder="Phone" onchange="currentConfig.executive_briefing.recipients[${idx}].phone = this.value" style="flex:1;">
            <input type="text" value="${par.guid}" placeholder="Chat GUID" onchange="currentConfig.executive_briefing.recipients[${idx}].guid = this.value" style="flex:2;">
            <button class="btn btn-danger" onclick="removeParent(${idx})">×</button>
          </div>
        `;
      });
    }

    function addChildProfile() {
      if (!currentConfig.children) currentConfig.children = [];
      currentConfig.children.push({
        name: "New Citizen",
        guid: "iMessage;-;new@icloud.com",
        fallback_guid: null,
        ips: [],
        macs: [],
        mdns_keywords: [],
        securly_tokens: []
      });
      renderChildren();
    }

    function removeChild(idx) {
      if (confirm('Are you sure you want to delete this child profile?')) {
        currentConfig.children.splice(idx, 1);
        renderChildren();
      }
    }

    function addParentRecipient() {
      if (!currentConfig.executive_briefing.recipients) currentConfig.executive_briefing.recipients = [];
      currentConfig.executive_briefing.recipients.push({
        name: "New Parent",
        phone: "+15550000000",
        guid: "iMessage;-;+15550000000"
      });
      renderParents();
    }

    function removeParent(idx) {
      currentConfig.executive_briefing.recipients.splice(idx, 1);
      renderParents();
    }

    async function saveConfig() {
      currentConfig.executive_briefing.schedule_time = document.getElementById('briefing-time').value;
      currentConfig.executive_briefing.silence_when_clean = document.getElementById('briefing-silence').value === 'true';
      currentConfig.school_calendar.calendar_url = document.getElementById('calendar-url').value;
      currentConfig.school_calendar.early_release_dismissal = document.getElementById('early-release-time').value;
      currentConfig.school_calendar.standard_dismissal = document.getElementById('standard-dismissal-time').value;
      currentConfig.policy_rules.bedtime.school_night_start = document.getElementById('bedtime-school-start').value;
      currentConfig.policy_rules.bedtime.weekend_start = document.getElementById('bedtime-weekend-start').value;
      currentConfig.policy_rules.bedtime.start = document.getElementById('bedtime-school-start').value;
      currentConfig.policy_rules.bedtime.end = document.getElementById('bedtime-end').value;
      const sunEndVal = document.getElementById('bedtime-sunday-end')?.value;
      if (sunEndVal) currentConfig.policy_rules.bedtime.sunday_curfew_end = sunEndVal;
      currentConfig.policy_rules.cooldown_seconds = parseInt(document.getElementById('alert-cooldown').value) || 1500;

      if (!currentConfig.parent_security) {
        currentConfig.parent_security = { enabled: true, mask_adult_content: true };
      }
      const pinVal = document.getElementById('parent-security-pin')?.value;
      const pwdVal = document.getElementById('parent-security-pwd')?.value;
      if (pinVal) currentConfig.parent_security.parent_pin = pinVal;
      if (pwdVal) currentConfig.parent_security.parent_password = pwdVal;
      currentConfig.parent_security.mask_adult_content = true;

      try {
        const resp = await fetch('/api/config', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(currentConfig)
        });
        if (resp.ok) {
          showToast('✅ HoloNet Sentinel configuration saved & synced!');
        } else {
          alert('Failed to save configuration');
        }
      } catch (e) {
        alert('Error saving configuration: ' + e);
      }
    }

    async function testChildAlert(childName) {
      if (!confirm(`Dispatch a test Star Wars Imperial warning to ${childName}?`)) return;
      try {
        const resp = await fetch('/api/test/alert', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ child: childName, dry_run: false })
        });
        const res = await resp.json();
        alert(res.message || 'Alert dispatched!');
      } catch (e) {
        alert('Test failed: ' + e);
      }
    }

    async function testBriefing(dryRun) {
      try {
        const resp = await fetch('/api/test/briefing', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ dry_run: dryRun })
        });
        const res = await resp.json();
        alert(res.message || 'Briefing dispatched!');
      } catch (e) {
        alert('Briefing test failed: ' + e);
      }
    }

    async function previewCalendarEvents() {
      const url = document.getElementById('calendar-url').value;
      const prev = document.getElementById('calendar-events-preview');
      prev.innerHTML = 'Fetching and parsing ICS feed...';
      try {
        const resp = await fetch('/api/calendar/preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url })
        });
        const events = await resp.json();
        prev.innerHTML = events.map(e => `<div class="event-pill"><strong>${e.date}:</strong> ${e.summary}</div>`).join('');
      } catch (e) {
        prev.innerHTML = 'Error parsing calendar events: ' + e;
      }
    }

    async function loadTelemetry() {
      try {
        const resp = await fetch('/api/status');
        const st = await resp.json();
        document.getElementById('sys-time').innerText = st.timestamp || 'N/A';
        document.getElementById('sys-pending').innerText = st.pending_violations_count || 0;
        const pList = document.getElementById('pending-violations-list');
        if (st.pending_violations && st.pending_violations.length > 0) {
          pList.innerHTML = st.pending_violations.map(v => `
            <div class="event-pill" style="border-left-color: var(--imperial-red);">
              <strong>${v.child}</strong> (${v.time_str}): ${v.violation_type} on ${v.device}<br>
              <span style="color:var(--text-muted);">Sites: ${(v.sites||[]).join(', ')}</span>
            </div>
          `).join('');
        } else {
          pList.innerHTML = '<div style="color:var(--success);">✅ Zero pending violations. The 6:30 AM alarm will remain silent.</div>';
        }
      } catch (e) {}
    }

    /* ======================================================================
       30-Day Historical Violations & Telemetry Engine
       ====================================================================== */
    async function refreshTelemetrySnapshot() {
      const badge = document.getElementById('history-total-badge');
      if (badge) badge.innerText = 'Scanning Pi-hole FTL...';
      showToast('⚡ Running deep FTL telemetry analysis...');
      try {
        const resp = await fetch('/api/telemetry/refresh', { method: 'POST' });
        const res = await resp.json();
        if (res.status === 'ok') {
          showToast('✅ FTL Telemetry successfully refreshed!');
          loadViolations();
        } else {
          showToast('⚠️ Telemetry refresh: ' + (res.message || 'error'));
          loadViolations();
        }
      } catch (e) {
        showToast('Error refreshing telemetry: ' + e);
        loadViolations();
      }
    }

    async function loadViolations() {
      const badge = document.getElementById('history-total-badge');
      badge.innerText = 'Crunching 30D Telemetry...';
      try {
        const headers = {};
        if (parentToken) {
          headers['Authorization'] = `Bearer ${parentToken}`;
        }
        const resp = await fetch('/api/violations', { headers });
        violationsData = await resp.json();
        if (violationsData.family_safe_mode === false) {
          isParentUnlocked = true;
        } else {
          isParentUnlocked = false;
          if (parentToken) {
            sessionStorage.removeItem('sentinel_parent_token');
            parentToken = '';
          }
        }
        updateParentModeUI();
        renderViolationsUI();
      } catch (e) {
        badge.innerText = 'Failed to load telemetry';
        showToast('Error loading violation telemetry: ' + e);
      }
    }

    async function regenerateSlmSummary() {
      const btn = document.getElementById('btn-re-slm');
      const box = document.getElementById('slm-briefing-text');
      btn.innerText = '🤖 Synthesizing...';
      btn.disabled = true;
      box.innerText = 'Local SLM is analyzing 30-day telemetry patterns and drafting parental briefing...';
      try {
        const resp = await fetch('/api/slm-summary', { method: 'POST' });
        const res = await resp.json();
        if (res.summary) {
          box.innerText = res.summary;
          violationsData.slm_summary = res.summary;
          showToast('SLM Parental Briefing updated');
        } else {
          box.innerText = 'Unable to generate summary: ' + (res.message || 'unknown error');
        }
      } catch (e) {
        box.innerText = 'Error calling SLM: ' + e;
      } finally {
        btn.innerText = '↻ Re-synthesize Briefing';
        btn.disabled = false;
      }
    }

    function renderViolationsUI() {
      const totalIncidents = violationsData.total_incidents || 0;
      const totalHours = violationsData.total_violation_hours || 0.0;
      const totalQueries = violationsData.total_violation_queries || 0;
      const criticalThreats = violationsData.critical_threats || [];

      // Critical Threat Alert Banner (Emergency / Action Required Console)
      const threatContainer = document.getElementById('threat-alert-container');
      const isAcked = !!violationsData.threat_alert_acknowledged;
      const ackedAt = violationsData.threat_alert_acknowledged_at || '';
      const maskedCount = violationsData.masked_threats_count || 0;
      const hasCriticalData = criticalThreats.length > 0 || maskedCount > 0;

      if (threatContainer) {
        if (hasCriticalData) {
          threatContainer.style.display = 'block';
          const threatCount = (isParentUnlocked && criticalThreats.length > 0) ? criticalThreats.length : maskedCount;
          if (!isAcked) {
            const detailsHtml = (isParentUnlocked && criticalThreats.length > 0)
              ? `${criticalThreats.length} prohibited adult content access attempt(s) intercepted (${criticalThreats.map(t => `${t.child} on ${t.domain} at ${t.dt_str}`).join('; ')}). Immediate parental review required. Sentinel has recorded the full network intercept.`
              : `Sentinel intercepted and blocked ${threatCount} prohibited adult/threat query attempt(s) across family devices. Details are sanitized in Family Safe Mode. Immediate parental review or acknowledgment required.`;

            threatContainer.innerHTML = `
              <div class="threat-banner">
                <div style="font-size:26px;">🚨</div>
                <div style="flex:1;">
                  <div style="font-weight:700; color:#fff; font-size:14px; letter-spacing:0.5px; display:flex; align-items:center; gap:8px;">
                    <span>CRITICAL THREAT INTERCEPT // TIER 0 EMERGENCY</span>
                    <span class="badge badge-alert" style="padding:2px 8px; font-size:10px;">ACTION REQUIRED</span>
                    ${!isParentUnlocked ? '<span class="badge" style="background:rgba(16,185,129,0.2); border:1px solid #10b981; color:#34d399; font-size:10px;">SAFE MODE ACTIVE</span>' : ''}
                  </div>
                  <div style="font-size:12px; margin-top:4px; line-height:1.4;">
                    ${detailsHtml}
                  </div>
                </div>
                <div style="display:flex; align-items:center; gap:10px;">
                  <button class="btn btn-ack-threat" onclick="acknowledgeCriticalThreats(true)" title="Acknowledge and mark alert as reviewed by parent">
                    <span>✓</span> Acknowledge Alert
                  </button>
                  ${!isParentUnlocked ? '<button class="btn" style="background:rgba(56,189,248,0.2); border:1px solid #38bdf8; color:#e0f2fe; font-size:12px; padding:6px 12px;" onclick="openParentAuthModal()" title="Unlock Parent Mode to inspect raw intercepts"><span>🔓</span> View Details</button>' : ''}
                </div>
              </div>
            `;
          } else {
            threatContainer.innerHTML = `
              <div class="threat-banner acknowledged">
                <div style="font-size:24px;">✅</div>
                <div style="flex:1;">
                  <div style="font-weight:700; color:#fff; font-size:13px; letter-spacing:0.5px; display:flex; align-items:center; gap:8px;">
                    <span>CRITICAL THREAT ALERT // ACKNOWLEDGED & REVIEWED</span>
                    <span class="badge badge-unlocked" style="background:rgba(16,185,129,0.25); border:1px solid #10b981; color:#34d399; padding:2px 8px; font-size:10px;">REVIEWED</span>
                  </div>
                  <div style="font-size:12px; margin-top:3px; line-height:1.4; color:#cbd5e1;">
                    Parent reviewed and marked alert as acknowledged ${ackedAt ? 'on ' + ackedAt : ''}. ${threatCount} prohibited attempt(s) retained in deep forensic history.
                  </div>
                </div>
                <div style="display:flex; align-items:center; gap:8px;">
                  <button class="btn btn-unack-threat" onclick="acknowledgeCriticalThreats(false)" title="Reopen alert as unacknowledged">
                    ↺ Reopen Alert
                  </button>
                </div>
              </div>
            `;
          }
        } else {
          threatContainer.style.display = 'none';
        }
      }

      // SLM Briefing Text
      const slmBox = document.getElementById('slm-briefing-text');
      if (violationsData.slm_summary) {
        slmBox.innerText = violationsData.slm_summary;
      } else {
        slmBox.innerText = "No executive summary cached. Click '↻ Re-synthesize Briefing' to generate via Local SLM.";
      }

      // Metric Cards
      document.getElementById('history-total-badge').innerText = `${totalHours.toFixed(1)} hrs (${totalIncidents.toLocaleString()} Incidents)`;
      document.getElementById('stat-total-hours').innerText = `${totalHours.toFixed(1)}h`;
      const mttvVal = (violationsData.mttv && violationsData.mttv.household_label) ? violationsData.mttv.household_label : '22.9m post-curfew';
      const mttvEl = document.getElementById('stat-mttv-mins');
      if (mttvEl) mttvEl.innerText = mttvVal;
      document.getElementById('stat-bedtime-hours').innerText = `${totalHours.toFixed(1)}h`;
      document.getElementById('stat-school-hours').innerText = '0.0h';
      document.getElementById('stat-threat-intercepts').innerText = `${criticalThreats.length} Intercepts`;

      const bgBadge = document.getElementById('bg-updates-badge');
      if (bgBadge && violationsData.filtered_background_updates_count !== undefined) {
        bgBadge.innerText = `🛡️ ${violationsData.filtered_background_updates_count} Background Updates Filtered (<5m)`;
      }

      renderChildCards();
      renderDailyChart();
      renderHourlyHeatmap();
      renderAllTimeThreats();
      applyFilters();
    }

    function renderChildCards() {
      const container = document.getElementById('child-cards-container');
      container.innerHTML = '';
      const childHours = violationsData.child_aggregate_hours || {};
      const cfgChildren = (currentConfig.children || []).map(x => x.name).filter(Boolean);
      const dataChildren = Object.keys(childHours).length > 0 ? Object.keys(childHours) : Object.keys(violationsData.child_totals || {});
      const children = [...new Set([...cfgChildren, ...dataChildren])];

      // Dynamically populate child filter & heatmap selects
      const heatmapSel = document.getElementById('heatmap-child');
      if (heatmapSel) {
        const prevH = heatmapSel.value || 'All';
        heatmapSel.innerHTML = '<option value="All">All Children</option>' + children.map(c => `<option value="${c}">${c}</option>`).join('');
        heatmapSel.value = children.includes(prevH) || prevH === 'All' ? prevH : 'All';
      }
      const filterSel = document.getElementById('filter-child');
      if (filterSel) {
        const prevF = filterSel.value || 'all';
        filterSel.innerHTML = '<option value="all">All Children</option>' + children.map(c => `<option value="${c}">${c}</option>`).join('');
        filterSel.value = children.includes(prevF) || prevF === 'all' ? prevF : 'all';
      }

      children.forEach((c, idx) => {
        const stats = (violationsData.child_totals || {})[c] || { hours: 0, incidents: 0, queries: 0, categories: {} };
        const hours = childHours[c] || stats.hours || 0.0;
        const total = stats.incidents || 0;
        const queries = stats.queries || 0;
        const isCompliant = (hours === 0.0 && total === 0);

        const childThreats = (!isParentUnlocked) ? [] : (violationsData.critical_threats || []).filter(t => t.child === c);
        const hasThreats = childThreats.length > 0;
        const threatDomains = [...new Set(childThreats.map(t => t.domain))].join(', ');

        const childMttv = (violationsData.mttv && violationsData.mttv.by_child && violationsData.mttv.by_child[c])
          ? (violationsData.mttv.by_child[c]?.mttv_label || violationsData.mttv.by_child[c] || 'N/A')
          : (isCompliant ? 'N/A (100% Compliant)' : 'N/A');

        const cats = stats.categories || {};
        const catTotal = (cats.gaming || 0) + (cats.social_media || 0) + (cats.media || 0) + (cats.ai_models || 0) || 1;
        const gPct = Math.round(((cats.gaming || 0) / catTotal) * 100);
        const sPct = Math.round(((cats.social_media || 0) / catTotal) * 100);
        const mPct = Math.round(((cats.media || 0) / catTotal) * 100);
        const aPct = Math.round(((cats.ai_models || 0) / catTotal) * 100);

        const topSvcs = Object.entries((violationsData.services_by_child || {})[c] || {})
          .sort((a,b) => b[1] - a[1]);

        let appChipsHtml = '';
        if (hasThreats) {
          appChipsHtml += `<span class="service-chip" style="background:rgba(239,68,68,0.25); border:1px solid #ef4444; color:#fca5a5; font-weight:700;">🚨 Pornhub (${childThreats.length})</span>`;
        }
        if (cats.ai_models > 0) {
          appChipsHtml += `<span class="service-chip" style="background:rgba(168,85,247,0.22); border:1px solid #a855f7; color:#d8b4fe; font-weight:700;">🤖 AI Models (${cats.ai_models})</span>`;
        }
        const filteredSvcs = topSvcs.filter(([svc]) => !svc.toLowerCase().includes('pornhub') && !svc.toLowerCase().includes('adult')).slice(0, hasThreats ? 4 : 5);
        appChipsHtml += filteredSvcs.length > 0 ? filteredSvcs.map(([svc, count]) => `<span class="service-chip"><strong>${svc}</strong> (${count})</span>`).join('') : (!hasThreats && !cats.ai_models ? '<span style="font-size:12px; color:var(--text-muted);">None recorded</span>' : '');

        let primaryRuleLabel = isCompliant ? 'Fully Compliant' : (sPct > 40 ? 'Social Media Curfew' : 'Late Media / Gaming');
        let primaryRuleColor = isCompliant ? 'var(--success)' : (sPct > 40 ? '#ec4899' : 'var(--badge-gold)');

        if (hasThreats) {
          primaryRuleLabel = `🚨 Tier-0 Alert: Adult Content Intercept (${threatDomains})`;
          primaryRuleColor = 'var(--imperial-red)';
        }

        container.innerHTML += `
          <div class="child-card">
            <div>
              <div class="child-card-header">
                <div class="child-name-row">
                  <div class="child-avatar palette-${idx % 4}">${c[0]}</div>
                  <div>
                    <h3 style="color:#fff; font-size:17px; margin-bottom:2px;">${c}</h3>
                    <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
                      <span style="font-size:11px; color:var(--text-muted);">${queries.toLocaleString()} defiance queries</span>
                      <span class="badge" style="background:rgba(56,189,248,0.12); color:#38bdf8; border:1px solid rgba(56,189,248,0.25); font-size:10px; padding:1px 6px;">⏱️ MTTV: ${childMttv}</span>
                    </div>
                  </div>
                </div>
                <span class="badge ${isCompliant ? 'badge-unlocked' : (hours > 30 ? 'badge-alert' : 'badge-locked')}" style="font-size:12px;">
                  ${isCompliant ? '100% Compliant (0.0 hrs)' : `${hours.toFixed(1)} hrs (${total} incidents)`}
                </span>
              </div>

              ${hasThreats ? `
                <div style="margin-top:10px; padding:8px 12px; background:rgba(239,68,68,0.18); border:1px solid #ef4444; border-radius:6px; color:#fca5a5; font-size:12px; font-weight:600; display:flex; align-items:center; gap:8px;">
                  <span style="font-size:18px;">🚨</span>
                  <div>
                    <div style="color:#f87171; font-weight:700;">TIER-0 THREAT: Adult Content Intercept</div>
                    <div style="font-size:11px; color:#fecaca; margin-top:2px;">
                      ${childThreats.length} prohibited queries blocked (<strong>${threatDomains}</strong>)
                    </div>
                  </div>
                </div>
              ` : ''}

              ${!isCompliant ? `
                <div style="font-size:11px; display:flex; justify-content:space-between; margin-top:10px; color:var(--text-muted); flex-wrap:wrap; gap:4px;">
                  <span><span style="color:#ec4899;">●</span> Social: ${sPct}%</span>
                  <span><span style="color:#8b5cf6;">●</span> Media: ${mPct}%</span>
                  <span><span style="color:#eab308;">●</span> Gaming: ${gPct}%</span>
                  ${aPct > 0 ? `<span><span style="color:#a855f7;">●</span> AI: ${aPct}%</span>` : ''}
                </div>
                <div class="bar-container" style="display:flex; height:8px; border-radius:4px; overflow:hidden; background:#181f2f; margin-top:4px;">
                  <div style="width:${sPct}%; background:#ec4899;" title="Social Media: ${sPct}%"></div>
                  <div style="width:${mPct}%; background:#8b5cf6;" title="Media Consumption: ${mPct}%"></div>
                  <div style="width:${gPct}%; background:#eab308;" title="Gaming: ${gPct}%"></div>
                  ${aPct > 0 ? `<div style="width:${aPct}%; background:#a855f7;" title="AI Models: ${aPct}%"></div>` : ''}
                </div>
              ` : `
                <div style="margin-top:12px; padding:10px; background:rgba(34,197,94,0.08); border:1px solid rgba(34,197,94,0.25); border-radius:6px; color:#4ade80; font-size:12px;">
                  ✨ Full compliance across all 30 days. Zero curfew or gaming infractions.
                </div>
              `}

              <div style="margin-top:14px;">
                <div style="font-size:11px; font-weight:700; text-transform:uppercase; color:var(--text-muted); margin-bottom:6px;">Top Target Applications</div>
                <div>
                  ${appChipsHtml}
                </div>
              </div>
            </div>

            <div style="margin-top:16px; padding-top:12px; border-top:1px solid var(--card-border); display:flex; justify-content:space-between; align-items:center;">
              <span style="font-size:11px; color:var(--text-muted);">Primary Rule / Threat: <strong style="color:${primaryRuleColor};">${primaryRuleLabel}</strong></span>
              <button class="btn" style="padding:4px 10px; font-size:11px;" onclick="filterToChild('${c}')">View Incidents →</button>
            </div>
          </div>
        `;
      });
    }

    function renderDailyChart() {
      const c = document.getElementById('daily-chart-container');
      const daily = violationsData.daily_totals || {};
      const dates = Object.keys(daily).sort();
      if (dates.length === 0) {
        c.innerHTML = '<div style="color:var(--text-muted); padding:20px;">No daily data available.</div>';
        return;
      }

      let maxHours = 0.5;
      dates.forEach(d => {
        const h = daily[d].total_hours || 0;
        if (h > maxHours) maxHours = h;
      });
      maxHours = Math.ceil(maxHours);

      const chartHeight = 220;
      const barWidth = 32;
      const gap = 12;
      const totalWidth = Math.max(700, dates.length * (barWidth + gap) + 40);

      let svg = `<svg width="${totalWidth}" height="${chartHeight + 40}" viewBox="0 0 ${totalWidth} ${chartHeight + 40}" style="font-family:inherit;">`;

      // Grid lines (in hours)
      [0.25, 0.5, 0.75, 1.0].forEach(ratio => {
        const y = chartHeight - (chartHeight * ratio);
        const val = (maxHours * ratio).toFixed(1);
        svg += `<line x1="0" y1="${y}" x2="${totalWidth}" y2="${y}" stroke="#1e2638" stroke-dasharray="3,3" />`;
        svg += `<text x="5" y="${y - 4}" fill="#64748b" font-size="10">${val}h</text>`;
      });

      dates.forEach((d, idx) => {
        const x = 35 + idx * (barWidth + gap);
        const dayData = daily[d];
        const totalH = dayData.total_hours || 0;
        const cats = dayData.by_category || {};

        // Parse day of week for weekend highlighting
        const dateParts = d.split('-');
        const dt = new Date(parseInt(dateParts[0], 10), parseInt(dateParts[1], 10) - 1, parseInt(dateParts[2], 10));
        const dayOfWeek = dt.getDay(); // 0 = Sun, 6 = Sat
        const isWeekend = (dayOfWeek === 0 || dayOfWeek === 6);
        const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
        const dayName = dayNames[dayOfWeek];

        // Draw weekend background column highlight
        if (isWeekend) {
          svg += `<rect x="${x - gap/2 + 2}" y="0" width="${barWidth + gap - 4}" height="${chartHeight}" fill="rgba(56, 189, 248, 0.08)" stroke="rgba(56, 189, 248, 0.25)" stroke-width="1" stroke-dasharray="2,2" rx="4"><title>Weekend: ${dayName}, ${d} (11:00 PM Curfew)</title></rect>`;
        }

        const gH = cats.gaming || 0;
        const sH = cats.social_media || 0;
        const mH = cats.media || 0;
        const critH = cats.critical_threat || 0;

        // Heights
        const barTotalH = (totalH / maxHours) * chartHeight;
        const gBarH = (gH / maxHours) * chartHeight;
        const sBarH = (sH / maxHours) * chartHeight;
        const mBarH = (mH / maxHours) * chartHeight;
        const critBarH = (critH / maxHours) * chartHeight;

        let yCurrent = chartHeight;

        // Tooltip
        const tip = `${d} (${dayName}): Total ${totalH.toFixed(2)}h violation duration\\nGaming: ${gH.toFixed(2)}h\\nSocial: ${sH.toFixed(2)}h\\nMedia: ${mH.toFixed(2)}h`;

        // Draw Social Media (bottom)
        if (sBarH > 0) {
          yCurrent -= sBarH;
          svg += `<rect x="${x}" y="${yCurrent}" width="${barWidth}" height="${sBarH}" fill="#ec4899" rx="1"><title>${tip}</title></rect>`;
        }
        // Draw Media
        if (mBarH > 0) {
          yCurrent -= mBarH;
          svg += `<rect x="${x}" y="${yCurrent}" width="${barWidth}" height="${mBarH}" fill="#8b5cf6" rx="1"><title>${tip}</title></rect>`;
        }
        // Draw Gaming
        if (gBarH > 0) {
          yCurrent -= gBarH;
          svg += `<rect x="${x}" y="${yCurrent}" width="${barWidth}" height="${gBarH}" fill="#eab308" rx="1"><title>${tip}</title></rect>`;
        }
        // Draw Critical Threat
        if (critBarH > 0) {
          yCurrent -= critBarH;
          svg += `<rect x="${x}" y="${yCurrent}" width="${barWidth}" height="${critBarH}" fill="#dc2626" rx="1"><title>${tip}</title></rect>`;
        }

        // Value text on top
        if (barTotalH > 16) {
          svg += `<text x="${x + barWidth/2}" y="${yCurrent - 4}" text-anchor="middle" fill="#fff" font-size="10" font-weight="700">${totalH.toFixed(1)}h</text>`;
        }

        // Date label
        const shortDate = d.substring(5);
        if (isWeekend) {
          svg += `<text x="${x + barWidth/2}" y="${chartHeight + 18}" text-anchor="middle" fill="#38bdf8" font-size="10" font-weight="700" transform="rotate(-30, ${x + barWidth/2}, ${chartHeight + 18})">${shortDate} ${dayName}</text>`;
        } else {
          svg += `<text x="${x + barWidth/2}" y="${chartHeight + 18}" text-anchor="middle" fill="#94a3b8" font-size="10" transform="rotate(-30, ${x + barWidth/2}, ${chartHeight + 18})">${shortDate}</text>`;
        }
      });

      svg += `</svg>`;
      c.innerHTML = svg;
    }

    function renderHourlyHeatmap() {
      const container = document.getElementById('hourly-heatmap-container');
      const matrix = violationsData.hourly_heatmap || {};
      const child = document.getElementById('heatmap-child')?.value || 'All';
      const type = document.getElementById('heatmap-type')?.value || 'all';

      const childMatrix = matrix[child] || matrix['All'] || {};

      // Compute hours per hour block (0 to 23)
      let hourVals = new Array(24).fill(0.0);
      for (let h = 0; h < 24; h++) {
        if (type === 'all') {
          for (const [catName, arr] of Object.entries(childMatrix)) {
            hourVals[h] += (arr[h] || 0.0);
          }
        } else {
          const arr = childMatrix[type] || [];
          hourVals[h] = arr[h] || 0.0;
        }
        hourVals[h] = Math.round(hourVals[h] * 100) / 100;
      }

      let maxVal = 0.5;
      for (let h = 0; h < 24; h++) {
        if (hourVals[h] > maxVal) maxVal = hourVals[h];
      }

      function renderHourRow(h) {
        const val = hourVals[h];
        const pct = Math.min(100, Math.round((val / maxVal) * 100));
        const isCurfew = (h >= 22 || h < 8);
        const label = `${String(h).padStart(2, '0')}:00`;
        const fillColor = type === 'gaming' ? 'background:#eab308;' : (type === 'social_media' ? 'background:#ec4899;' : (type === 'media' ? 'background:#8b5cf6;' : (type === 'ai_models' ? 'background:#a855f7;' : '')));

        return `
          <div class="heatmap-bar-row" style="margin-bottom:4px;">
            <span class="heatmap-label" style="width:38px; font-size:11px;">${label}</span>
            <div class="heatmap-track ${isCurfew ? 'curfew' : ''}" style="height:14px;" title="${label} - ${val.toFixed(2)} violation hours recorded ${isCurfew ? '(Curfew Blackout: 10 PM Sun-Thu, 11 PM Fri-Sat)' : ''}">
              <div class="heatmap-fill" style="width:${pct}%; ${fillColor}"></div>
            </div>
            <span class="heatmap-count" style="width:48px; font-size:11px; color:${isCurfew && val > 0 ? 'var(--imperial-red)' : '#fff'};">${val > 0 ? `${val.toFixed(1)}h` : '0h'}</span>
          </div>
        `;
      }

      let col1 = '';
      for (let h = 0; h < 12; h++) col1 += renderHourRow(h);
      let col2 = '';
      for (let h = 12; h < 24; h++) col2 += renderHourRow(h);

      container.innerHTML = `
        <div style="display:grid; grid-template-columns: 1fr 1fr; gap: 14px; margin-top:4px;">
          <div>
            <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; margin-bottom:4px; letter-spacing:0.5px; border-bottom:1px solid #1e2638; padding-bottom:2px;">🌙 AM Hours (00:00 – 11:00)</div>
            ${col1}
          </div>
          <div>
            <div style="font-size:10px; font-weight:700; color:#64748b; text-transform:uppercase; margin-bottom:4px; letter-spacing:0.5px; border-bottom:1px solid #1e2638; padding-bottom:2px;">☀️ PM Hours (12:00 – 23:00)</div>
            ${col2}
          </div>
        </div>
      `;
    }

    function renderAllTimeThreats() {
      const card = document.getElementById('all-time-threats-card');
      if (!isParentUnlocked) {
        if (card) card.style.display = 'none';
        return;
      } else {
        if (card) card.style.display = 'block';
      }

      const tbody = document.getElementById('all-time-threats-body');
      const badge = document.getElementById('all-time-threat-badge');
      const allTimeAckBtn = document.getElementById('btn-all-time-ack');
      const isAcked = !!violationsData.threat_alert_acknowledged;
      const threats = violationsData.all_time_threats || [];

      if (allTimeAckBtn) {
        if (isAcked) {
          allTimeAckBtn.className = 'btn btn-unack-threat';
          allTimeAckBtn.innerText = '↺ Reopen';
          allTimeAckBtn.onclick = () => acknowledgeCriticalThreats(false);
        } else {
          allTimeAckBtn.className = 'btn btn-ack-threat';
          allTimeAckBtn.innerText = '✓ Acknowledge';
          allTimeAckBtn.onclick = () => acknowledgeCriticalThreats(true);
        }
      }

      if (badge) {
        badge.innerText = isAcked 
          ? `${threats.length} Intercept${threats.length === 1 ? '' : 's'} (Reviewed)`
          : `${threats.length} Intercept${threats.length === 1 ? '' : 's'}`;
        badge.className = isAcked ? 'badge badge-unlocked' : 'badge badge-alert';
        if (isAcked) {
          badge.style.background = 'rgba(16,185,129,0.2)';
          badge.style.border = '1px solid #10b981';
          badge.style.color = '#34d399';
        } else {
          badge.style.background = '';
          badge.style.border = '';
          badge.style.color = '';
        }
      }
      if (!tbody) return;

      if (threats.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:20px;">Zero adult or threat content queries detected in database history.</td></tr>`;
        return;
      }

      tbody.innerHTML = threats.map(t => {
        const isProbe = (t.child || '').includes('Probe');
        const isCriticalChild = Boolean(t.child) && !isProbe && (t.action_badge || '').toLowerCase().includes('block');
        const childBadge = isProbe
          ? `<span class="badge" style="background:#334155; color:#94a3b8; font-size:11px;">${t.child}</span>`
          : (isCriticalChild ? `<span class="badge badge-alert" style="font-size:11px;">${t.child}</span>` : `<span class="badge badge-locked" style="font-size:11px;">${t.child}</span>`);

        return `
          <tr>
            <td style="white-space:nowrap; font-family:monospace; color:#38bdf8; font-weight:600;">${t.dt_str}</td>
            <td>
              <span class="service-chip" style="background:rgba(239,68,68,0.25); border:1px solid #ef4444; color:#fca5a5; font-weight:700;">🚨 ${t.domain}</span>
              <div style="font-size:11px; color:#94a3b8; margin-top:2px;">${t.service}</div>
            </td>
            <td style="font-family:monospace; color:#cbd5e1;">${t.ip}</td>
            <td>${childBadge}</td>
            <td>
              <span class="badge badge-critical" style="font-size:11px;">${t.action_badge}</span>
              <div style="font-size:11px; color:var(--text-muted); margin-top:2px;">${t.action_desc}</div>
            </td>
          </tr>
        `;
      }).join('');
    }

    function filterToChild(cName) {
      document.getElementById('filter-child').value = cName;
      applyFilters();
      document.querySelector('.data-table').scrollIntoView({ behavior: 'smooth' });
    }

    function getCurfewCycleDate(dtStr) {
      if (!dtStr) return '';
      const dPart = dtStr.substring(0, 10);
      const hour = parseInt(dtStr.substring(11, 13), 10) || 0;
      if (hour < 12) {
        const d = new Date(dPart + 'T12:00:00Z');
        d.setUTCDate(d.getUTCDate() - 1);
        return d.toISOString().substring(0, 10);
      }
      return dPart;
    }

    function calculatePeakContinuousSession(incs) {
      if (!incs || incs.length === 0) return { peakHours: 0, peakLabel: '0h', peakRange: '' };
      const sorted = incs.slice().sort((a, b) => (a.start_dt || '').localeCompare(b.start_dt || ''));
      let peakSec = 0;
      let bestStart = sorted[0].start_dt;
      let bestEnd = sorted[0].end_dt;

      let curStartStr = sorted[0].start_dt;
      let curEndStr = sorted[0].end_dt;
      let curStartMs = new Date((curStartStr || '').replace(' ', 'T') + 'Z').getTime();
      let curEndMs = new Date((curEndStr || '').replace(' ', 'T') + 'Z').getTime();

      for (let i = 1; i < sorted.length; i++) {
        const nextStartStr = sorted[i].start_dt;
        const nextEndStr = sorted[i].end_dt;
        const nextStartMs = new Date((nextStartStr || '').replace(' ', 'T') + 'Z').getTime();
        const nextEndMs = new Date((nextEndStr || '').replace(' ', 'T') + 'Z').getTime();

        // Merge sessions if gap is 15 minutes or less (continuous engagement)
        if (nextStartMs - curEndMs <= 15 * 60 * 1000) {
          if (nextEndMs > curEndMs) {
            curEndMs = nextEndMs;
            curEndStr = nextEndStr;
          }
        } else {
          const durSec = Math.max(0, (curEndMs - curStartMs) / 1000);
          if (durSec > peakSec) {
            peakSec = durSec;
            bestStart = curStartStr;
            bestEnd = curEndStr;
          }
          curStartStr = nextStartStr;
          curEndStr = nextEndStr;
          curStartMs = nextStartMs;
          curEndMs = nextEndMs;
        }
      }
      const durSec = Math.max(0, (curEndMs - curStartMs) / 1000);
      if (durSec > peakSec) {
        peakSec = durSec;
        bestStart = curStartStr;
        bestEnd = curEndStr;
      }

      const peakHours = peakSec / 3600.0;
      const durMin = Math.round(peakSec / 60.0);
      const peakLabel = peakHours >= 1.0 ? `${peakHours.toFixed(2)}h (${durMin}m)` : `${durMin}m`;
      const sTime = bestStart && bestStart.length >= 16 ? bestStart.substring(11, 16) : '';
      const eTime = bestEnd && bestEnd.length >= 16 ? bestEnd.substring(11, 16) : '';
      const peakRange = sTime && eTime ? `${sTime} – ${eTime}` : '';

      return { peakHours, peakLabel, peakRange };
    }

    function getIncidentBadgeClass(inc) {
      const isAdult = (inc.categories || []).includes('pornography') || inc.primary_category === 'pornography' || (inc.friendly_sites || []).some(s => s.toLowerCase().includes('porn') || s.toLowerCase().includes('pornhub'));
      const isGambling = (inc.categories || []).includes('gambling') || inc.primary_category === 'gambling';
      const isExtremism = (inc.categories || []).includes('extremism') || inc.primary_category === 'extremism';
      const isAi = inc.type === 'ai_homework' || inc.primary_category === 'ai_models' || (inc.categories || []).includes('ai_models');

      if (inc.type === 'critical_threat' || isAdult || isGambling || isExtremism) return 'badge-critical';
      if (isAi) return 'badge-ai';
      if (inc.type === 'school_device_gaming' || inc.primary_category === 'school_device_gaming') return 'badge-school';
      if (inc.primary_category === 'social_media') return 'badge-social';
      if (inc.primary_category === 'gaming') return 'badge-gaming';
      if (inc.primary_category === 'media') return 'badge-media';
      return 'badge-bedtime';
    }

    function getIncidentBadgeText(inc) {
      const isAdult = (inc.categories || []).includes('pornography') || inc.primary_category === 'pornography' || (inc.friendly_sites || []).some(s => s.toLowerCase().includes('porn') || s.toLowerCase().includes('pornhub'));
      const isGambling = (inc.categories || []).includes('gambling') || inc.primary_category === 'gambling';
      const isExtremism = (inc.categories || []).includes('extremism') || inc.primary_category === 'extremism';
      const isAi = inc.type === 'ai_homework' || inc.primary_category === 'ai_models' || (inc.categories || []).includes('ai_models');

      if (isAdult) return '🚨 CRITICAL: PORNOGRAPHY';
      if (isGambling) return '🚨 CRITICAL: GAMBLING';
      if (isExtremism) return '🚨 CRITICAL: EXTREMISM';
      if (inc.type === 'critical_threat') return `🚨 CRITICAL: ${(inc.primary_category || 'THREAT').toUpperCase()}`;
      if (isAi) {
        const sHour = parseInt((inc.start_dt || '').substring(11, 13), 10) || 0;
        return (sHour >= 14 && sHour <= 18) ? '🤖 AI / LLM (AFTER-SCHOOL HOMEWORK)' : '🤖 AI / LLM STUDY SESSION';
      }
      if (inc.type === 'school_device_gaming' || inc.primary_category === 'school_device_gaming') return 'SCHOOL DEVICE GAMING';
      if (inc.primary_category === 'social_media') return 'CURFEW: SOCIAL MEDIA';
      if (inc.primary_category === 'gaming') return 'CURFEW: GAMING';
      if (inc.primary_category === 'media') return 'CURFEW: MEDIA';
      return 'BEDTIME CURFEW';
    }

    function getGroupBadge(group) {
      const hasCritical = group.incidents.some(i => i.type === 'critical_threat' || (i.categories || []).includes('pornography') || i.primary_category === 'pornography' || (i.friendly_sites || []).some(s => s.toLowerCase().includes('porn') || s.toLowerCase().includes('pornhub')));
      if (hasCritical) {
        return { badgeClass: 'badge-critical', badgeText: '🚨 CRITICAL THREAT' };
      }
      const hasAi = group.incidents.some(i => i.type === 'ai_homework' || i.primary_category === 'ai_models' || (i.categories || []).includes('ai_models'));
      if (hasAi) {
        return { badgeClass: 'badge-ai', badgeText: '🤖 AI / LLM USAGE' };
      }
      const hasSchool = group.incidents.some(i => i.type === 'school_device_gaming' || i.primary_category === 'school_device_gaming');
      if (hasSchool) {
        return { badgeClass: 'badge-school', badgeText: 'SCHOOL DEVICE POLICY' };
      }
      const cats = new Set(group.incidents.map(i => i.primary_category));
      if (cats.has('gaming') && cats.has('media')) {
        return { badgeClass: 'badge-gaming', badgeText: 'CURFEW: GAMING & MEDIA' };
      }
      if (cats.has('gaming')) {
        return { badgeClass: 'badge-gaming', badgeText: 'CURFEW: GAMING' };
      }
      if (cats.has('media')) {
        return { badgeClass: 'badge-media', badgeText: 'CURFEW: MEDIA' };
      }
      if (cats.has('social_media')) {
        return { badgeClass: 'badge-social', badgeText: 'CURFEW: SOCIAL MEDIA' };
      }
      return { badgeClass: 'badge-bedtime', badgeText: 'BEDTIME CURFEW' };
    }

    function toggleDayDetails(groupId) {
      const row = document.getElementById(`sub-row-${groupId}`);
      const btn = document.getElementById(`sub-btn-${groupId}`);
      if (!row) return;
      if (row.style.display === 'none' || !row.style.display) {
        row.style.display = 'table-row';
        if (btn) btn.innerHTML = `▲ Hide Sessions`;
      } else {
        row.style.display = 'none';
        if (btn) {
          const cnt = btn.getAttribute('data-count') || '';
          btn.innerHTML = `▼ ${cnt} ${cnt === '1' ? 'Session' : 'Sessions'}`;
        }
      }
    }

    function renderDailyIncidentTimeline(group) {
      if (!group || !group.incidents || group.incidents.length === 0) return '';

      const dayNames = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
      const parts = group.cycle_date.split('-');
      const dObj = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10));
      const dow = dayNames[dObj.getDay()];

      const isWeekendNight = (dow === 'Friday' || dow === 'Saturday');
      const curfewStartHour = isWeekendNight ? 23.0 : 22.0;
      const curfewLabel = isWeekendNight ? '11 PM' : '10 PM';

      // 24-hour cycle from 12:00 PM (noon of cycle_date) to 12:00 PM (noon next day)
      const curfewStartOffset = curfewStartHour - 12.0;
      const curfewEndOffset = 8.0 + 12.0;
      const curfewStartPct = (curfewStartOffset / 24.0) * 100;
      const curfewWidthPct = ((curfewEndOffset - curfewStartOffset) / 24.0) * 100;

      const cycleNoonMs = new Date(group.cycle_date + 'T12:00:00Z').getTime();

      const blockElements = group.incidents.map(inc => {
        if (!inc.start_dt || !inc.end_dt) return '';
        const sMs = new Date(inc.start_dt.replace(' ', 'T') + 'Z').getTime();
        const eMs = new Date(inc.end_dt.replace(' ', 'T') + 'Z').getTime();

        let sOffset = (sMs - cycleNoonMs) / (1000 * 3600);
        let eOffset = (eMs - cycleNoonMs) / (1000 * 3600);

        sOffset = Math.max(0, Math.min(24.0, sOffset));
        eOffset = Math.max(sOffset + 0.08, Math.min(24.0, eOffset));

        const leftPct = (sOffset / 24.0) * 100;
        const widthPct = Math.max(1.8, ((eOffset - sOffset) / 24.0) * 100);

        let color = '#ec4899';
        let border = '#f472b6';
        if (inc.primary_category === 'gaming') {
          color = '#eab308';
          border = '#facc15';
        } else if (inc.primary_category === 'media') {
          color = '#8b5cf6';
          border = '#a78bfa';
        } else if (inc.primary_category === 'ai_models' || inc.type === 'ai_homework') {
          color = '#a855f7';
          border = '#c084fc';
        } else if (inc.type === 'critical_threat' || inc.primary_category === 'pornography') {
          color = '#ef4444';
          border = '#f87171';
        }

        const sTime = inc.start_dt.length >= 16 ? inc.start_dt.substring(11, 16) : '';
        const eTime = inc.end_dt.length >= 16 ? inc.end_dt.substring(11, 16) : '';
        const durM = Math.max(1, Math.round((inc.duration_seconds || 300) / 60));
        const durH = (inc.duration_hours || 0).toFixed(2);
        const durLabel = durH >= 1.0 ? `${durH}h (${durM}m)` : `${durM}m`;
        const title = `${sTime} – ${eTime} (${durLabel}): ${(inc.friendly_sites || []).join(', ')}`;

        return `<div style="position:absolute; left:${leftPct.toFixed(2)}%; width:${widthPct.toFixed(2)}%; height:100%; background:${color}; border:1px solid ${border}; border-radius:2px; box-shadow:0 0 5px ${color}; z-index:2;" title="${title}"></div>`;
      }).join('');

      const sEarliest = group.earliest_time || '';
      const eLatest = group.latest_time || '';

      return `
        <div class="incident-timeline-wrapper" style="margin-top:8px; min-width:270px; max-width:320px;">
          <div style="display:flex; justify-content:space-between; align-items:center; font-size:9px; color:#64748b; font-family:monospace; margin-bottom:2px;">
            <span>12PM</span>
            <span style="color:#ef4444; font-weight:700;">🚫 Curfew: ${curfewLabel}–8AM</span>
            <span>12PM</span>
          </div>

          <div style="position:relative; height:14px; border-radius:3px; background:#0f172a; overflow:hidden; border:1px solid rgba(255,255,255,0.12); display:flex;">
            <div style="width:${curfewStartPct.toFixed(1)}%; height:100%; background:rgba(34,197,94,0.14); border-right:1px solid rgba(34,197,94,0.35);" title="Permitted Hours: 12:00 PM – ${curfewLabel}"></div>
            <div style="width:${curfewWidthPct.toFixed(1)}%; height:100%; background:repeating-linear-gradient(45deg, rgba(239,68,68,0.15), rgba(239,68,68,0.15) 4px, rgba(239,68,68,0.3) 4px, rgba(239,68,68,0.3) 8px); border-right:1px solid rgba(34,197,94,0.35);" title="Prohibited Curfew: ${curfewLabel} – 8:00 AM"></div>
            <div style="flex:1; height:100%; background:rgba(34,197,94,0.14);" title="Permitted Hours: 8:00 AM – 12:00 PM"></div>
            ${blockElements}
          </div>

          <div style="display:flex; justify-content:space-between; align-items:center; margin-top:3px; font-size:10px; font-family:monospace;">
            <span style="color:#4ade80; font-size:9px; display:flex; align-items:center; gap:2px;"><span style="width:5px; height:5px; background:#22c55e; border-radius:50%; display:inline-block;"></span> Permitted</span>
            <span style="background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.15); color:#f1f5f9; padding:1px 5px; border-radius:3px; font-weight:700; font-size:10px;" title="Activity window: ${sEarliest} to ${eLatest}">
              ⏱️ ${sEarliest} – ${eLatest}
            </span>
            <span style="color:#ef4444; font-size:9px; display:flex; align-items:center; gap:2px;"><span style="width:5px; height:5px; background:#ef4444; border-radius:50%; display:inline-block;"></span> Curfew</span>
          </div>
        </div>
      `;
    }

    function applyFilters() {
      let childVal = document.getElementById('filter-child').value;
      let typeVal = document.getElementById('filter-type').value;
      let catVal = document.getElementById('filter-category').value;
      const searchVal = document.getElementById('filter-search').value.toLowerCase().trim();

      if (!isParentUnlocked) {
        if (catVal === 'pornography') {
          document.getElementById('filter-category').value = 'all';
          catVal = 'all';
        }
        if (typeVal === 'critical_threat') {
          document.getElementById('filter-type').value = 'all';
          typeVal = 'all';
        }
      }

      const incidents = (violationsData.incidents || []).slice();
      const matchedIncidents = incidents.filter(inc => {
        if (!isParentUnlocked) {
          const isAdult = (inc.categories || []).includes('pornography') || inc.primary_category === 'pornography' || (inc.friendly_sites || []).some(s => s.toLowerCase().includes('porn') || s.toLowerCase().includes('pornhub'));
          if (isAdult) return false;
        }
        if (childVal !== 'all' && inc.child !== childVal) return false;
        if (typeVal !== 'all' && inc.type !== typeVal) return false;
        if (catVal !== 'all' && !(inc.categories || []).includes(catVal)) return false;
        if (searchVal) {
          const matchSite = (inc.friendly_sites || []).some(s => s.toLowerCase().includes(searchVal));
          const matchDomain = (inc.sample_domains || []).some(d => d.toLowerCase().includes(searchVal));
          const matchIp = (inc.ips || []).some(ip => ip.includes(searchVal));
          const matchChild = (inc.child || '').toLowerCase().includes(searchVal);
          if (!matchSite && !matchDomain && !matchIp && !matchChild) return false;
        }
        return true;
      });

      const groupsMap = {};
      const dayNames = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
      const monthNames = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

      matchedIncidents.forEach(inc => {
        const cycleDate = getCurfewCycleDate(inc.start_dt);
        const key = `${inc.child}_${cycleDate}`;
        if (!groupsMap[key]) {
          const parts = cycleDate.split('-');
          const dObj = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10));
          const dow = dayNames[dObj.getDay()];
          const mName = monthNames[dObj.getMonth()];
          const dNum = parseInt(parts[2], 10);
          const yr = parts[0];

          groupsMap[key] = {
            id: key.replace(/[^a-zA-Z0-9_-]/g, '_'),
            child: inc.child,
            cycle_date: cycleDate,
            date_label: `${dow}, ${mName} ${dNum}, ${yr}`,
            day_of_week: dow,
            incidents: [],
            total_duration_seconds: 0,
            total_duration_hours: 0,
            total_queries: 0,
            all_sites: new Set(),
            all_ips: new Set(),
            primary_reason: inc.reason || 'Bedtime Curfew Enforcement'
          };
        }
        const g = groupsMap[key];
        g.incidents.push(inc);
        g.total_duration_seconds += (inc.duration_seconds || 0);
        g.total_duration_hours += (inc.duration_hours || 0);
        g.total_queries += (inc.query_count || inc.count || 1);
        (inc.friendly_sites || []).forEach(s => g.all_sites.add(s));
        (inc.ips || []).forEach(ip => g.all_ips.add(ip));
      });

      filteredDailyGroups = Object.values(groupsMap).map(g => {
        g.incidents.sort((a, b) => (a.start_dt || '').localeCompare(b.start_dt || ''));
        g.peak = calculatePeakContinuousSession(g.incidents);
        g.all_sites = Array.from(g.all_sites);
        g.all_ips = Array.from(g.all_ips);

        const sFirst = g.incidents[0].start_dt;
        const eLast = g.incidents[g.incidents.length - 1].end_dt;
        g.earliest_time = sFirst && sFirst.length >= 16 ? sFirst.substring(11, 16) : '';
        g.latest_time = eLast && eLast.length >= 16 ? eLast.substring(11, 16) : '';

        const durMin = Math.round(g.total_duration_seconds / 60);
        g.total_hours_formatted = g.total_duration_hours >= 1.0 
          ? `${g.total_duration_hours.toFixed(2)}h total (${durMin}m)` 
          : `${durMin}m total`;

        return g;
      });

      // Reverse chronological order by curfew cycle date
      filteredDailyGroups.sort((a, b) => b.cycle_date.localeCompare(a.cycle_date));

      displayedGroupCount = 20;
      renderIncidentTable();
    }

    function loadMoreIncidents() {
      displayedGroupCount += 20;
      renderIncidentTable();
    }

    function renderIncidentTable() {
      const tbody = document.getElementById('incidents-table-body');
      const countLbl = document.getElementById('table-showing-count');
      const loadMoreBtn = document.getElementById('btn-load-more');

      if (filteredDailyGroups.length === 0) {
        tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:24px;">Zero violations matching selected criteria.</td></tr>`;
        countLbl.innerText = 'Showing 0 of 0 days';
        loadMoreBtn.style.display = 'none';
        return;
      }

      const slice = filteredDailyGroups.slice(0, displayedGroupCount);

      tbody.innerHTML = slice.map(group => {
        const { badgeClass, badgeText } = getGroupBadge(group);
        const groupId = group.id;

        const sitesHtml = (group.all_sites && group.all_sites.length > 0)
          ? group.all_sites.map(s => {
              if (s.toLowerCase().includes('porn') || s.toLowerCase().includes('adult') || s.toLowerCase().includes('gambling') || s.toLowerCase().includes('betting') || s.toLowerCase().includes('extremis')) {
                return `<span class="service-chip" style="background:rgba(239,68,68,0.25); border:1px solid #ef4444; color:#fca5a5; font-weight:700;">🚨 ${s}</span>`;
              }
              if (s.toLowerCase().includes('vpn') || s.toLowerCase().includes('pango') || s.toLowerCase().includes('proxy') || s.toLowerCase().includes('hotspot')) {
                return `<span class="service-chip" style="background:rgba(239,68,68,0.25); border:1px solid #ef4444; color:#fca5a5; font-weight:700;">🛡️ ${s}</span>`;
              }
              if (s.toLowerCase().includes('claude') || s.toLowerCase().includes('chatgpt') || s.toLowerCase().includes('openai') || s.toLowerCase().includes('gemini') || s.toLowerCase().includes('perplexity') || s.toLowerCase().includes('deepseek') || s.toLowerCase().includes('grok') || s.toLowerCase().includes('x.ai')) {
                return `<span class="service-chip" style="background:rgba(168,85,247,0.22); border:1px solid #a855f7; color:#d8b4fe; font-weight:700;">🤖 ${s}</span>`;
              }
              return `<span class="service-chip">${s}</span>`;
            }).join(' ')
          : '<span style="color:#64748b;">(Unknown Domains)</span>';

        const subTableHtml = `
          <div style="background:rgba(15,23,42,0.95); border:1px solid rgba(56,189,248,0.3); border-radius:6px; padding:10px 14px; margin-top:6px; box-shadow:0 4px 14px rgba(0,0,0,0.4);">
            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; border-bottom:1px solid rgba(255,255,255,0.08); padding-bottom:6px;">
              <span style="font-size:11px; font-weight:700; color:#38bdf8; text-transform:uppercase; letter-spacing:0.5px;">
                🔍 ${group.incidents.length} Granular Sub-Sessions for ${group.child} on ${group.date_label}
              </span>
              <span style="font-size:10px; color:#94a3b8; font-family:monospace;">
                Total Curfew Time: ${group.total_hours_formatted}
              </span>
            </div>
            <table style="width:100%; border-collapse:collapse; font-size:11px;">
              <thead>
                <tr style="color:#64748b; text-transform:uppercase; font-size:10px; border-bottom:1px solid rgba(255,255,255,0.06); text-align:left;">
                  <th style="padding:4px 8px;">Time Span</th>
                  <th style="padding:4px 8px;">Duration</th>
                  <th style="padding:4px 8px;">Rule Type</th>
                  <th style="padding:4px 8px;">Websites / Apps</th>
                  <th style="padding:4px 8px; text-align:center;">Queries</th>
                  <th style="padding:4px 8px;">Hardware IP</th>
                  <th style="padding:4px 8px;">Enforcement Note</th>
                </tr>
              </thead>
              <tbody>
                ${group.incidents.map(inc => {
                  const sTime = inc.start_dt.length >= 16 ? inc.start_dt.substring(11, 19) : inc.start_dt;
                  const eTime = inc.end_dt.length >= 16 ? inc.end_dt.substring(11, 19) : inc.end_dt;
                  const durMin = Math.round((inc.duration_seconds || 0) / 60);
                  const durH = (inc.duration_hours || 0).toFixed(2);
                  const durLabel = durH >= 1.0 ? `${durH}h (${durMin}m)` : `${durMin}m`;
                  const rowSites = (inc.friendly_sites || []).map(s => `<span class="service-chip" style="font-size:10px; padding:1px 5px;">${s}</span>`).join(' ') || (inc.sample_domains || []).slice(0, 2).join(', ');
                  return `
                    <tr style="border-bottom:1px solid rgba(255,255,255,0.04);">
                      <td style="padding:6px 8px; font-family:monospace; color:#38bdf8;">${sTime} – ${eTime}</td>
                      <td style="padding:6px 8px; font-weight:600; color:#f1f5f9;">${durLabel}</td>
                      <td style="padding:6px 8px;"><span class="${getIncidentBadgeClass(inc)}" style="font-size:10px;">${getIncidentBadgeText(inc)}</span></td>
                      <td style="padding:6px 8px;">${rowSites}</td>
                      <td style="padding:6px 8px; text-align:center; font-weight:700;">${inc.query_count || inc.count || 1}</td>
                      <td style="padding:6px 8px; font-family:monospace; color:#94a3b8;">${(inc.ips || []).join(', ')}</td>
                      <td style="padding:6px 8px; color:#cbd5e1; font-size:11px;">${inc.reason || 'Curfew Policy'}</td>
                    </tr>
                  `;
                }).join('')}
              </tbody>
            </table>
          </div>
        `;

        return `
          <tr id="row-${groupId}">
            <td style="white-space:nowrap; vertical-align:top;">
              <div style="font-size:13px; font-weight:700; color:#f8fafc; display:flex; align-items:center; gap:6px;">
                <span style="color:#38bdf8;">📅</span> ${group.date_label}
              </div>
              <div style="font-size:10px; color:#64748b; font-family:monospace; margin-top:2px;">
                Nocturnal Curfew Cycle (12PM – 12PM)
              </div>
              ${renderDailyIncidentTimeline(group)}
            </td>
            <td style="vertical-align:top;">
              <strong style="color:#fff; font-size:14px;">${group.child}</strong>
              <div style="margin-top:6px;">
                <button id="sub-btn-${groupId}" data-count="${group.incidents.length}" class="btn" style="padding:3px 8px; font-size:11px; background:rgba(255,255,255,0.08); border:1px solid rgba(255,255,255,0.18);" onclick="toggleDayDetails('${groupId}')">
                  ▼ ${group.incidents.length} ${group.incidents.length === 1 ? 'Session' : 'Sessions'}
                </button>
              </div>
            </td>
            <td style="vertical-align:top;"><span class="${badgeClass}">${badgeText}</span></td>
            <td style="vertical-align:top; white-space:nowrap;">
              <div style="font-size:13px; font-weight:700; color:#cbd5e1;">⏱️ ${group.total_hours_formatted}</div>
              <div style="margin-top:4px; font-size:11px; color:#f59e0b; font-weight:600; display:flex; align-items:center; gap:3px;" title="Longest continuous session without break">
                <span>🔥 Peak:</span> <span style="color:#fde047;">${group.peak.peakLabel}</span>
              </div>
              ${group.peak.peakRange ? `<div style="font-size:10px; font-family:monospace; color:#94a3b8; margin-top:1px;">(${group.peak.peakRange})</div>` : ''}
            </td>
            <td style="vertical-align:top;">${sitesHtml}</td>
            <td style="vertical-align:top; text-align:center; font-weight:700; font-size:13px;">${group.total_queries.toLocaleString()}</td>
            <td style="vertical-align:top; font-family:monospace; color:var(--text-muted); font-size:11px;">${group.all_ips.join(', ')}</td>
            <td style="vertical-align:top; font-size:12px; color:var(--text-muted);">${group.primary_reason}</td>
          </tr>
          <tr id="sub-row-${groupId}" style="display:none; background:rgba(15,23,42,0.9);">
            <td colspan="8" style="padding:4px 16px 16px 16px;">
              ${subTableHtml}
            </td>
          </tr>
        `;
      }).join('');

      countLbl.innerText = `Showing ${slice.length.toLocaleString()} of ${filteredDailyGroups.length.toLocaleString()} curfew days (${filteredDailyGroups.reduce((acc, g) => acc + g.incidents.length, 0)} total sessions)`;
      loadMoreBtn.style.display = displayedGroupCount < filteredDailyGroups.length ? 'block' : 'none';
    }

    window.onload = () => {
      loadConfig();
      loadTelemetry();
      loadViolations();
    };
  </script>
</body>
</html>
"""

class SentinelWebHandler(BaseHTTPRequestHandler):
    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html_text):
        body = html_text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        if path in ["/root.crt", "/ca.crt", "/caddy-root.crt", "/ca.mobileconfig"]:
            cfg, _ = load_active_config()
            ca_url = cfg.get("general", {}).get("ca_portal_url")
            if ca_url:
                self.send_response(302)
                self.send_header("Location", ca_url)
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()

    def do_GET(self):
        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query_params = urllib.parse.parse_qs(parsed_url.query)

        if path == "/" or path.startswith("/index"):
            self._send_html(HTML_TEMPLATE)
        elif path in ["/root.crt", "/ca.crt", "/caddy-root.crt", "/ca.mobileconfig"]:
            cfg, _ = load_active_config()
            ca_url = cfg.get("general", {}).get("ca_portal_url")
            if ca_url:
                self.send_response(302)
                self.send_header("Location", ca_url)
                self.end_headers()
            else:
                self.send_response(404)
                self._send_json({"error": "Set general.ca_portal_url in sentinel.config.json"})
        elif path == "/api/config":
            cfg, _ = load_active_config()
            self._send_json(cfg)
        elif path == "/api/status":
            self._send_json(get_system_status())
        elif path == "/api/auth/verify":
            is_authed = verify_parent_auth(self.headers, query_params)
            self._send_json({"status": "ok", "authenticated": is_authed})
        elif path.startswith("/api/violations"):
            is_authed = verify_parent_auth(self.headers, query_params)
            self._send_json(load_violations_data(mask_adult=not is_authed))
        else:
            self.send_error(404, "Endpoint not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query_params = urllib.parse.parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            payload = json.loads(body)
        except Exception:
            payload = {}

        if path in ["/api/acknowledge_threat", "/api/threats/acknowledge", "/api/threats/ack"]:
            cfg, _ = load_active_config()
            ack = bool(payload.get("acknowledged", True))
            ack_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S CST") if ack else None
            if "parent_security" not in cfg:
                cfg["parent_security"] = {}
            cfg["parent_security"]["threat_alert_acknowledged"] = ack
            cfg["parent_security"]["threat_alert_acknowledged_at"] = ack_at
            save_active_config(cfg)

            # Sync to persistent violations_30d.json
            for v_path in [VIOLATIONS_30D_PATH, LOCAL_VIOLATIONS_PATH]:
                if os.path.exists(v_path):
                    try:
                        with open(v_path, "r", encoding="utf-8") as vf:
                            v_data = json.load(vf)
                        v_data["threat_alert_acknowledged"] = ack
                        v_data["threat_alert_acknowledged_at"] = ack_at
                        with open(v_path, "w", encoding="utf-8") as vf:
                            json.dump(v_data, vf, indent=2)
                    except Exception as ve:
                        print(f"Warning updating violations file {v_path}: {ve}")

            self._send_json({"status": "ok", "acknowledged": ack, "acknowledged_at": ack_at})
        elif path == "/api/auth/parent":
            pin = str(payload.get("pin", "")).strip()
            pwd = str(payload.get("password", "")).strip()
            cfg, _ = load_active_config()
            parent_sec = cfg.get("parent_security", {})
            cfg_pin = str(parent_sec.get("parent_pin") or os.environ.get("HOLONET_PARENT_PIN", "")).strip()
            cfg_pwd = str(parent_sec.get("parent_password") or os.environ.get("HOLONET_PARENT_PASSWORD", "")).strip()
            valid_pins = {cfg_pin} if cfg_pin else ({"0000"} if not cfg_pwd else set())
            valid_pwds = {cfg_pwd} if cfg_pwd else set()
            if (pin and (pin in valid_pins or pin in valid_pwds)) or (pwd and (pwd in valid_pwds or pwd in valid_pins)):
                token = secrets.token_hex(16)
                ACTIVE_PARENT_TOKENS.add(token)
                self._send_json({"status": "ok", "token": token, "message": "Parent access authorized"})
            else:
                self._send_json({"status": "error", "message": "Invalid PIN or Password"}, status=401)
        elif path == "/api/auth/logout":
            auth_header = self.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header.split(" ", 1)[1].strip()
                ACTIVE_PARENT_TOKENS.discard(token)
            token_body = payload.get("token")
            if token_body:
                ACTIVE_PARENT_TOKENS.discard(token_body)
            self._send_json({"status": "ok", "message": "Parent mode locked"})
        elif path == "/api/config":
            save_active_config(payload)
            self._send_json({"status": "success", "message": "Configuration saved & synced"})
        elif path == "/api/calendar/preview":
            cal_url = payload.get("url")
            events = query_schedule_and_events(cal_url)
            self._send_json(events)
        elif path == "/api/test/alert":
            cfg, _ = load_active_config()
            default_child = (cfg.get("children") or [{}])[0].get("name", "Child1")
            child = payload.get("child", default_child)
            dry_run = payload.get("dry_run", False)
            cmd = ["./scripts/kids_device_sentinel.py", "test-alert", "--child", str(child)]
            if dry_run:
                cmd.append("--dry-run")
            res = subprocess.run(cmd, capture_output=True, text=True)
            self._send_json({"status": "ok", "message": res.stdout or res.stderr})
        elif path == "/api/test/briefing":
            dry_run = payload.get("dry_run", False)
            cmd = "./scripts/kids_device_sentinel.py test-executive"
            if dry_run:
                cmd += " --dry-run"
            res = subprocess.run(cmd, shell=True, capture_output=True, text=True)
            self._send_json({"status": "ok", "message": res.stdout or res.stderr})
        elif path == "/api/slm-summary":
            summary = trigger_slm_synthesis()
            self._send_json({"status": "ok", "summary": summary})
        elif path == "/api/telemetry/refresh":
            try:
                cmd = "/usr/local/bin/generate_30d_telemetry.py"
                if not os.path.exists(cmd):
                    cmd = os.path.join(BASE_DIR, "../../scripts/generate_30d_telemetry.py")
                res = subprocess.run([sys.executable, cmd], capture_output=True, text=True, timeout=300)
                if res.returncode == 0:
                    fresh_data = load_violations_data(mask_adult=False)
                    self._send_json({"status": "ok", "message": "Telemetry refreshed successfully", "generated_at": fresh_data.get("generated_at")})
                else:
                    self._send_json({"status": "error", "message": f"Telemetry script error: {res.stderr or res.stdout}"}, status=500)
            except Exception as e:
                self._send_json({"status": "error", "message": str(e)}, status=500)
        else:
            self.send_error(404, "Endpoint not found")

def main():
    server = HTTPServer(("0.0.0.0", PORT), SentinelWebHandler)
    print(f"==================================================================")
    print(f"  HoloNet Sentinel Web Configuration Portal Online")
    print(f"  URL: http://localhost:{PORT}")
    print(f"  Privacy: Config stored in {CONFIG_PATH} (gitignored)")
    print(f"==================================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down HoloNet Sentinel Web Portal.")

if __name__ == "__main__":
    main()
