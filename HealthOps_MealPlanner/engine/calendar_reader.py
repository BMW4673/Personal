#!/usr/bin/env python3
"""
Calendar Reader & Weekly Logistics Engine for Health-Ops
Reads Apple Calendar / CalDAV / Webcal / iCal (.ics) feeds and provides:
1. MealPlanner calendar sync ('Eating Out' / 'Restaurant' -> eating_out dinner status)
2. Recurring RRULE + EXDATE expansion in local timezone (America/Chicago)
3. Transportation & time-overlap conflict detection across consecutive physical events
4. Cached geocoding (Nominatim) + driving distance/time (OSRM + Haversine fallback)
5. Weekly mileage & estimated fuel cost reporting
"""

import os
import re
import math
import json
import sqlite3
import datetime
import logging
import urllib.parse
from zoneinfo import ZoneInfo
from typing import List, Dict, Any, Optional, Tuple

import requests
import yaml

try:
    import icalendar
except ImportError:
    icalendar = None

try:
    from dateutil.rrule import rrulestr
except ImportError:
    rrulestr = None

logger = logging.getLogger("CalendarReader")

BASE_DIR = "/opt/health-ops"
CONFIG_PATH = os.environ.get("CONFIG_PATH", os.path.join(BASE_DIR, "config/config.yaml"))
DEFAULT_DB_PATH = os.environ.get("HEALTHOPS_DB_PATH", os.path.join(BASE_DIR, "db/health_ops.db"))
LOCAL_TZ = ZoneInfo("America/Chicago")

VIRTUAL_PATTERNS = (
    "http://", "https://", "zoom.us", "meet.google", "teams.microsoft",
    "microsoft teams", "webex", "gotowebinar", "conference call", "ringcentral",
    "virtual", "online", "teleconference"
)


def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def ensure_logistics_tables(db_path: str = DEFAULT_DB_PATH):
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS locations_cache (
                address TEXT PRIMARY KEY,
                lat REAL,
                lon REAL,
                display_name TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS route_cache (
                origin TEXT NOT NULL,
                dest TEXT NOT NULL,
                miles REAL NOT NULL,
                minutes REAL NOT NULL,
                source TEXT DEFAULT 'osrm',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (origin, dest)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS external_calendar_events (
                event_uid TEXT PRIMARY KEY,
                calendar_name TEXT NOT NULL,
                summary TEXT NOT NULL,
                date TEXT NOT NULL,
                start_iso TEXT NOT NULL,
                end_iso TEXT NOT NULL,
                location TEXT DEFAULT '',
                is_all_day INTEGER DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def save_pushed_events(
    events: List[Dict[str, Any]],
    source_calendar: Optional[str] = None,
    db_path: str = DEFAULT_DB_PATH,
) -> int:
    """Stores events pushed from macOS Apple Calendar / Shortcuts / EventKit."""
    ensure_logistics_tables(db_path)
    saved = 0
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        for idx, ev in enumerate(events):
            cal_name = str(ev.get("calendar") or source_calendar or "AppleFamily").strip()
            summary = str(ev.get("summary") or "").strip()
            start_iso = str(ev.get("start_iso") or ev.get("start") or "").strip()
            end_iso = str(ev.get("end_iso") or ev.get("end") or start_iso).strip()
            if not summary or not start_iso:
                continue
            ev_date = str(ev.get("date") or start_iso[:10])
            loc = str(ev.get("location") or "").strip()
            is_all_day = 1 if ev.get("is_all_day") else 0
            uid = str(ev.get("uid") or f"{cal_name}:{ev_date}:{start_iso}:{summary[:40]}:{idx}")
            conn.execute("""
                INSERT INTO external_calendar_events (event_uid, calendar_name, summary, date, start_iso, end_iso, location, is_all_day, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(event_uid) DO UPDATE SET
                    summary = excluded.summary,
                    date = excluded.date,
                    start_iso = excluded.start_iso,
                    end_iso = excluded.end_iso,
                    location = excluded.location,
                    is_all_day = excluded.is_all_day,
                    updated_at = CURRENT_TIMESTAMP
            """, (uid, cal_name, summary, ev_date, start_iso, end_iso, loc, is_all_day))
            saved += 1
        conn.commit()
    return saved


def is_virtual_location(loc: Optional[str]) -> bool:
    if not loc:
        return True
    s = " ".join(loc.split()).strip()
    if not s or len(s) < 4:
        return True
    low = s.lower()
    if any(p in low for p in VIRTUAL_PATTERNS):
        return True
    # Filter dial-in phone numbers like "(571) 616-7941,,498976291"
    if re.match(r'^[\+\d\(\)\-\s,;]+$', s):
        return True
    return False


def _to_local_dt(dt_val: Any) -> Tuple[Optional[datetime.datetime], bool]:
    """Converts icalendar date or datetime into local ZoneInfo('America/Chicago')."""
    if dt_val is None:
        return None, False
    if isinstance(dt_val, datetime.datetime):
        if dt_val.tzinfo is None:
            return dt_val.replace(tzinfo=LOCAL_TZ), False
        return dt_val.astimezone(LOCAL_TZ), False
    if isinstance(dt_val, datetime.date):
        return datetime.datetime.combine(dt_val, datetime.time(0, 0), tzinfo=LOCAL_TZ), True
    return None, False


def _collect_exdates(component) -> set:
    exdates = set()
    raw_ex = component.get("exdate")
    if not raw_ex:
        return exdates
    items = raw_ex if isinstance(raw_ex, list) else [raw_ex]
    for item in items:
        dts = getattr(item, "dts", None) or []
        for entry in dts:
            loc_dt, _ = _to_local_dt(getattr(entry, "dt", entry))
            if loc_dt:
                exdates.add(loc_dt.replace(microsecond=0))
    return exdates


def _expand_event_occurrences(
    component,
    win_start: datetime.datetime,
    win_end: datetime.datetime,
    cal_name: str = "Primary",
) -> List[Dict[str, Any]]:
    dtstart_prop = component.get("dtstart")
    if not dtstart_prop:
        return []
    dt_start, is_all_day = _to_local_dt(dtstart_prop.dt)
    if not dt_start:
        return []

    dtend_prop = component.get("dtend")
    if dtend_prop:
        dt_end, _ = _to_local_dt(dtend_prop.dt)
        duration = (dt_end - dt_start) if dt_end and dt_end >= dt_start else datetime.timedelta(hours=1)
    else:
        duration = datetime.timedelta(days=1 if is_all_day else 0, hours=0 if is_all_day else 1)

    summary = str(component.get("summary", "") or "").strip()
    raw_loc = str(component.get("location", "") or "")
    location = ", ".join(part.strip() for part in raw_loc.splitlines() if part.strip())

    results = []
    rrule_prop = component.get("rrule")
    if rrule_prop and rrulestr is not None:
        try:
            rrule_str = rrule_prop.to_ical().decode("utf-8", errors="ignore")
            # Normalize UNTIL timezone vs naive dtstart to avoid dateutil TypeError
            dt_naive = dt_start.replace(tzinfo=None)
            w_start_naive = (win_start - duration).replace(tzinfo=None)
            w_end_naive = win_end.replace(tzinfo=None)
            # Strip trailing Z on UNTIL if dtstart is naive local so comparison matches
            rrule_clean = re.sub(r'UNTIL=(\d{8}T\d{6})Z', r'UNTIL=\1', rrule_str)
            rule = rrulestr(rrule_clean, dtstart=dt_naive)
            exdates = {d.replace(tzinfo=None) for d in _collect_exdates(component)}
            for occ in rule.between(w_start_naive, w_end_naive, inc=True):
                if occ.replace(microsecond=0) in exdates:
                    continue
                occ_local = occ.replace(tzinfo=LOCAL_TZ)
                occ_end = occ_local + duration
                if occ_end >= win_start and occ_local <= win_end:
                    results.append({
                        "summary": summary,
                        "date": occ_local.strftime("%Y-%m-%d"),
                        "start_iso": occ_local.isoformat(),
                        "end_iso": occ_end.isoformat(),
                        "location": location,
                        "is_all_day": is_all_day,
                        "calendar": cal_name,
                    })
            return results
        except Exception as e:
            logger.debug("RRULE parse skipped for '%s': %s", summary, e)

    dt_end_calc = dt_start + duration
    if dt_end_calc >= win_start and dt_start <= win_end:
        results.append({
            "summary": summary,
            "date": dt_start.strftime("%Y-%m-%d"),
            "start_iso": dt_start.isoformat(),
            "end_iso": dt_end_calc.isoformat(),
            "location": location,
            "is_all_day": is_all_day,
            "calendar": cal_name,
        })
    return results


def fetch_calendar_events(
    feed_url: str,
    days: int = 30,
    cal_name: str = "Primary",
    start_date: Optional[datetime.date] = None,
) -> List[Dict[str, Any]]:
    if not feed_url:
        return []

    url = feed_url.strip()
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]

    base_day = start_date or datetime.datetime.now(LOCAL_TZ).date()
    win_start = datetime.datetime.combine(base_day, datetime.time(0, 0), tzinfo=LOCAL_TZ)
    win_end = win_start + datetime.timedelta(days=days, hours=23, minutes=59, seconds=59)

    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "HealthOps-MealPlanner/1.1"})
        if resp.status_code != 200:
            logger.warning("Calendar feed '%s' returned HTTP %s", cal_name, resp.status_code)
            return []

        ics_text = resp.text
        events: List[Dict[str, Any]] = []
        if icalendar:
            cal = icalendar.Calendar.from_ical(ics_text)
            for component in cal.walk():
                if component.name == "VEVENT":
                    events.extend(_expand_event_occurrences(component, win_start, win_end, cal_name=cal_name))
        else:
            lines = ics_text.splitlines()
            current_event: Dict[str, Any] = {}
            for line in lines:
                if line.startswith("BEGIN:VEVENT"):
                    current_event = {"calendar": cal_name, "location": "", "is_all_day": False}
                elif line.startswith("SUMMARY:"):
                    current_event["summary"] = line[8:].strip()
                elif line.startswith("LOCATION:"):
                    current_event["location"] = line[9:].strip()
                elif line.startswith("DTSTART"):
                    m = re.search(r"(\d{4})(\d{2})(\d{2})", line)
                    if m:
                        current_event["date"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
                        current_event["start_iso"] = f"{current_event['date']}T00:00:00"
                        current_event["end_iso"] = f"{current_event['date']}T01:00:00"
                elif line.startswith("END:VEVENT"):
                    if "summary" in current_event and "date" in current_event:
                        events.append(current_event)
                    current_event = {}

        events.sort(key=lambda e: e.get("start_iso", e.get("date", "")))
        return events
    except Exception as e:
        logger.error("Failed to fetch or parse calendar feed '%s': %s", cal_name, e)
        return []


def fetch_all_configured_events(days: int = 7, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """Fetches events across primary feed_url, additional_feeds, and pushed Apple/Google events."""
    cfg = load_config()
    cal_cfg = cfg.get("calendar", {})
    feeds: List[Tuple[str, str]] = []
    if cal_cfg.get("feed_url"):
        feeds.append(("Primary", cal_cfg["feed_url"]))
    for idx, extra in enumerate(cal_cfg.get("additional_feeds") or []):
        if isinstance(extra, str) and extra.strip():
            feeds.append((f"Calendar_{idx + 2}", extra.strip()))
        elif isinstance(extra, dict) and extra.get("url"):
            feeds.append((extra.get("name", f"Calendar_{idx + 2}"), extra["url"]))

    all_events: List[Dict[str, Any]] = []
    for name, url in feeds:
        all_events.extend(fetch_calendar_events(url, days=days, cal_name=name))

    # Merge any pushed external events (e.g. external calendar webhooks)
    if os.path.exists(db_path):
        try:
            ensure_logistics_tables(db_path)
            today = datetime.datetime.now(LOCAL_TZ).date()
            end_day = today + datetime.timedelta(days=days)
            with sqlite3.connect(db_path, timeout=5.0) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT calendar_name, summary, date, start_iso, end_iso, location, is_all_day "
                    "FROM external_calendar_events WHERE date >= ? AND date <= ?",
                    (today.strftime("%Y-%m-%d"), end_day.strftime("%Y-%m-%d")),
                ).fetchall()
            for r in rows:
                all_events.append({
                    "summary": r["summary"],
                    "date": r["date"],
                    "start_iso": r["start_iso"],
                    "end_iso": r["end_iso"],
                    "location": r["location"],
                    "is_all_day": bool(r["is_all_day"]),
                    "calendar": r["calendar_name"],
                })
        except Exception as e:
            logger.debug("External calendar DB read skipped: %s", e)

    all_events.sort(key=lambda e: e.get("start_iso", ""))
    return all_events


def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r_miles = 3958.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dl / 2) ** 2
    return 2 * r_miles * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def geocode_address(address: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Tuple[float, float, str]]:
    """Geocodes a street/place string via OSM Nominatim with SQLite cache."""
    clean = " ".join(address.split()).strip()
    if not clean:
        return None

    ensure_logistics_tables(db_path)
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        row = conn.execute(
            "SELECT lat, lon, display_name FROM locations_cache WHERE address = ?",
            (clean,),
        ).fetchone()
        if row and row[0] is not None and row[1] is not None:
            return float(row[0]), float(row[1]), str(row[2] or clean)

    # Simplify multi-line venue prefixes like "Public Library, 123 Main St, Springfield, IL 62701, United States"
    candidates = [clean]
    if "," in clean:
        parts = [p.strip() for p in clean.split(",") if p.strip()]
        if len(parts) >= 3:
            candidates.append(", ".join(parts[1:]))

    for query in candidates:
        try:
            resp = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "json", "limit": 1},
                headers={"User-Agent": "HealthOpsCalendarLogistics/1.0"},
                timeout=8,
            )
            if resp.status_code == 200:
                hits = resp.json()
                if hits:
                    lat = float(hits[0]["lat"])
                    lon = float(hits[0]["lon"])
                    disp = hits[0].get("display_name", query)
                    with sqlite3.connect(db_path, timeout=5.0) as conn:
                        conn.execute(
                            "INSERT OR REPLACE INTO locations_cache (address, lat, lon, display_name) VALUES (?, ?, ?, ?)",
                            (clean, lat, lon, disp),
                        )
                        conn.commit()
                    return lat, lon, disp
        except Exception as e:
            logger.debug("Nominatim geocode error for '%s': %s", query, e)
    return None


def estimate_drive(origin: str, dest: str, db_path: str = DEFAULT_DB_PATH) -> Dict[str, Any]:
    """Estimates driving distance (miles) and duration (minutes) with route cache & OSRM."""
    orig = " ".join(origin.split()).strip()
    dst = " ".join(dest.split()).strip()
    if orig.lower() == dst.lower():
        return {"miles": 0.0, "minutes": 0.0, "source": "same_location"}

    ensure_logistics_tables(db_path)
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        row = conn.execute(
            "SELECT miles, minutes, source FROM route_cache WHERE origin = ? AND dest = ?",
            (orig, dst),
        ).fetchone()
        if row:
            return {"miles": round(float(row[0]), 2), "minutes": round(float(row[1]), 1), "source": row[2]}

    g1 = geocode_address(orig, db_path=db_path)
    g2 = geocode_address(dst, db_path=db_path)
    if not g1 or not g2:
        return {"miles": None, "minutes": None, "source": "ungeocodable"}

    miles = None
    minutes = None
    source = "haversine_est"
    try:
        osrm_url = f"https://router.project-osrm.org/route/v1/driving/{g1[1]},{g1[0]};{g2[1]},{g2[0]}?overview=false"
        resp = requests.get(osrm_url, timeout=8, headers={"User-Agent": "HealthOpsCalendarLogistics/1.0"})
        if resp.status_code == 200:
            data = resp.json()
            routes = data.get("routes") or []
            if routes:
                miles = float(routes[0]["distance"]) / 1609.344
                minutes = float(routes[0]["duration"]) / 60.0
                source = "osrm"
    except Exception as e:
        logger.debug("OSRM routing failed (%s -> %s): %s", orig, dst, e)

    if miles is None:
        straight = _haversine_miles(g1[0], g1[1], g2[0], g2[1])
        miles = straight * 1.28
        minutes = (miles / 32.0) * 60.0

    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO route_cache (origin, dest, miles, minutes, source) VALUES (?, ?, ?, ?, ?)",
            (orig, dst, miles, minutes, source),
        )
        conn.commit()
    return {"miles": round(miles, 2), "minutes": round(minutes, 1), "source": source}


def _is_tripit_or_flight(ev: Dict[str, Any]) -> bool:
    cal = (ev.get("calendar") or "").lower()
    if "tripit" in cal:
        return True
    s = (ev.get("summary") or "").lower()
    if re.search(r"\b[a-z]{2}\d{3,4}\b.*\bto\b", s) or "airport" in (ev.get("location") or "").lower():
        return True
    return False


def _expand_recurring_trips(
    cal_cfg: dict,
    days: int,
    school_off_dates: set,
    out_of_town_dates: Dict[str, List[str]],
) -> List[Dict[str, Any]]:
    """Builds concrete daily trip entries from config.yaml calendar.recurring_trips."""
    rules = cal_cfg.get("recurring_trips") or []
    if not rules:
        return []
    today = datetime.datetime.now(LOCAL_TZ).date()
    entries: List[Dict[str, Any]] = []
    for offset in range(days):
        d = today + datetime.timedelta(days=offset)
        d_str = d.strftime("%Y-%m-%d")
        wd = d.weekday()
        for rule in rules:
            allowed_days = rule.get("days")
            if allowed_days is not None and wd not in allowed_days:
                continue
            if rule.get("requires_school_day") and (wd >= 5 or d_str in school_off_dates):
                continue
            if rule.get("skip_when_out_of_town") and d_str in out_of_town_dates:
                continue
            dest = (rule.get("location") or "").strip()
            if not dest:
                continue
            entries.append({
                "date": d_str,
                "name": rule.get("name") or dest,
                "driver": rule.get("driver") or "Household",
                "vehicle": rule.get("vehicle") or "enclave",
                "location": dest,
                "round_trips": int(rule.get("round_trips") or 1),
                "start_time": rule.get("start_time"),
                "end_time": rule.get("end_time"),
            })
    return entries


def analyze_weekly_logistics(
    db_path: str = DEFAULT_DB_PATH,
    days: int = 7,
    buffer_minutes: int = 10,
    mpg: Optional[float] = None,
    gas_price: Optional[float] = None,
    home_address: Optional[str] = None,
    use_llm: bool = False,
) -> Dict[str, Any]:
    """
    Analyzes the next `days` days of calendar events + recurring household routes for:
    - Direct time overlaps & transportation turnaround conflicts
    - TripIt out-of-town / flight windows & driver unavailability alerts
    - School days off (District 95 / District 75)
    - Daily driving segments, per-vehicle mileage, drive time, and fuel cost estimate
    """
    cfg = load_config()
    cal_cfg = cfg.get("calendar", {})
    veh_cfg = cfg.get("vehicle", {})
    vehicles_cfg = cfg.get("vehicles") or {}

    resolved_home = (home_address or cal_cfg.get("home_address") or "").strip()
    default_mpg = float(mpg or veh_cfg.get("mpg") or 20.5)
    default_gas = float(gas_price or veh_cfg.get("gas_price_per_gallon") or 3.45)

    def get_vehicle_spec(v_key: str) -> Tuple[str, float, float]:
        v_obj = vehicles_cfg.get(v_key) or {}
        v_name = str(v_obj.get("name") or v_key or "Primary Vehicle")
        v_mpg = float(mpg or v_obj.get("mpg") or default_mpg)
        v_gas = float(gas_price or v_obj.get("gas_price_per_gallon") or default_gas)
        return v_name, v_mpg, v_gas

    events = fetch_all_configured_events(days=days, db_path=db_path)
    travel_events = [e for e in events if _is_tripit_or_flight(e)]
    out_of_town_dates: Dict[str, List[str]] = {}
    for tev in travel_events:
        d = tev.get("date")
        if d:
            out_of_town_dates.setdefault(d, []).append(f"{tev.get('summary')} ({tev.get('location') or 'Travel'})")

    school_days_off = [
        {"date": e["date"], "summary": e["summary"], "calendar": e.get("calendar")}
        for e in events
        if "district" in (e.get("calendar") or "").lower()
        and any(k in (e.get("summary") or "").lower() for k in ("no student", "no school", "break", "holiday", "institute"))
    ]
    school_off_dates = {s["date"] for s in school_days_off if s.get("date")}

    recurring = _expand_recurring_trips(cal_cfg, days, school_off_dates, out_of_town_dates)

    local_timed_events = [
        e for e in events
        if not e.get("is_all_day") and not _is_tripit_or_flight(e)
    ]
    # Include timed recurring events (e.g. Sunday Heritage Church) in overlap checks
    for rt in recurring:
        if rt.get("start_time") and rt.get("end_time"):
            local_timed_events.append({
                "summary": rt["name"],
                "date": rt["date"],
                "start_iso": f"{rt['date']}T{rt['start_time']}:00-06:00",
                "end_iso": f"{rt['date']}T{rt['end_time']}:00-06:00",
                "location": rt["location"],
                "is_all_day": False,
                "calendar": f"Recurring ({rt['driver']})",
                "vehicle": rt["vehicle"],
                "_is_recurring": True,
            })

    conflicts: List[Dict[str, Any]] = []
    trips: List[Dict[str, Any]] = []
    vehicle_totals: Dict[str, Dict[str, Any]] = {}

    def add_trip_record(day_str: str, label: str, orig: str, dst: str, drv: Dict[str, Any], veh_key: str):
        v_name, v_mpg, v_gas = get_vehicle_spec(veh_key)
        bucket = vehicle_totals.setdefault(v_name, {
            "vehicle_key": veh_key,
            "mpg": v_mpg,
            "gas_price_per_gallon": v_gas,
            "miles": 0.0,
            "drive_minutes": 0.0,
            "trips_count": 0,
        })
        if drv["miles"] is not None:
            bucket["miles"] += drv["miles"]
            bucket["drive_minutes"] += drv["minutes"]
        bucket["trips_count"] += 1
        trips.append({
            "date": day_str,
            "vehicle": v_name,
            "label": label,
            "origin": orig,
            "destination": dst,
            "miles": drv["miles"],
            "minutes": drv["minutes"],
            "source": drv["source"],
        })

    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for ev in local_timed_events:
        by_day.setdefault(ev["date"], []).append(ev)

    for day_str, day_evs in sorted(by_day.items()):
        day_evs.sort(key=lambda x: x["start_iso"])

        if day_str in out_of_town_dates:
            for ev in day_evs:
                if not is_virtual_location(ev.get("location")):
                    conflicts.append({
                        "date": day_str,
                        "severity": "DRIVER_OUT_OF_TOWN",
                        "event_a": ev["summary"],
                        "location_a": ev.get("location"),
                        "event_b": "; ".join(out_of_town_dates[day_str]),
                        "location_b": "Travel / TripIt",
                        "detail": (
                            f"'{ev['summary']}' ({ev.get('calendar')}) requires local transport on {day_str}, "
                            f"while TripIt shows travel: {'; '.join(out_of_town_dates[day_str])}."
                        ),
                    })

        # 1. Time & transit conflict detection across timed local events
        for i in range(len(day_evs) - 1):
            a = day_evs[i]
            b = day_evs[i + 1]
            a_start = datetime.datetime.fromisoformat(a["start_iso"])
            a_end = datetime.datetime.fromisoformat(a["end_iso"])
            b_start = datetime.datetime.fromisoformat(b["start_iso"])
            gap_min = (b_start - a_end).total_seconds() / 60.0

            a_phys = not is_virtual_location(a.get("location"))
            b_phys = not is_virtual_location(b.get("location"))

            if a_end > b_start:
                overlap_min = round((a_end - b_start).total_seconds() / 60.0, 1)
                diff_loc = a_phys and b_phys and (a["location"].lower() != b["location"].lower())
                conflicts.append({
                    "date": day_str,
                    "severity": "CRITICAL_TRANSPORT_CONFLICT" if diff_loc else "TIME_OVERLAP",
                    "event_a": a["summary"],
                    "location_a": a.get("location") or "Unspecified",
                    "event_b": b["summary"],
                    "location_b": b.get("location") or "Unspecified",
                    "overlap_minutes": overlap_min,
                    "drive_minutes": None,
                    "detail": (
                        f"'{a['summary']}' ({a_start.strftime('%H:%M')}–{a_end.strftime('%H:%M')}) overlaps "
                        f"'{b['summary']}' ({b_start.strftime('%H:%M')}) by {overlap_min:.0f}m"
                        + (" at two different physical locations (2 drivers needed)." if diff_loc else ".")
                    ),
                })
            elif a_phys and b_phys and a["location"].lower() != b["location"].lower():
                drv = estimate_drive(a["location"], b["location"], db_path=db_path)
                drv_min = drv.get("minutes")
                if drv_min is not None and (drv_min + buffer_minutes) > gap_min:
                    shortfall = round((drv_min + buffer_minutes) - gap_min, 1)
                    conflicts.append({
                        "date": day_str,
                        "severity": "TRANSIT_BUFFER_SHORTFALL",
                        "event_a": a["summary"],
                        "location_a": a["location"],
                        "event_b": b["summary"],
                        "location_b": b["location"],
                        "gap_minutes": round(gap_min, 1),
                        "drive_minutes": drv_min,
                        "shortfall_minutes": shortfall,
                        "detail": (
                            f"Only {gap_min:.0f}m between '{a['summary']}' and '{b['summary']}', "
                            f"but drive is ~{drv_min:.0f}m (+{buffer_minutes}m buffer = {shortfall:.0f}m short)."
                        ),
                    })

        # 2. Calendar-based physical driving legs (excluding synthetic recurring entries handled below)
        cal_phys_evs = [
            ev for ev in day_evs
            if not ev.get("_is_recurring") and not is_virtual_location(ev.get("location"))
        ]
        if cal_phys_evs:
            default_cal_veh = veh_cfg.get("default_vehicle") or ("enclave" if "enclave" in vehicles_cfg else "primary")
            legs: List[Tuple[str, str, str]] = []
            if resolved_home:
                legs.append((resolved_home, cal_phys_evs[0]["location"], f"Home -> {cal_phys_evs[0]['summary']}"))
                for idx in range(len(cal_phys_evs) - 1):
                    legs.append((
                        cal_phys_evs[idx]["location"],
                        cal_phys_evs[idx + 1]["location"],
                        f"{cal_phys_evs[idx]['summary']} -> {cal_phys_evs[idx + 1]['summary']}",
                    ))
                legs.append((cal_phys_evs[-1]["location"], resolved_home, f"{cal_phys_evs[-1]['summary']} -> Home"))
            else:
                for idx in range(len(cal_phys_evs) - 1):
                    legs.append((
                        cal_phys_evs[idx]["location"],
                        cal_phys_evs[idx + 1]["location"],
                        f"{cal_phys_evs[idx]['summary']} -> {cal_phys_evs[idx + 1]['summary']}",
                    ))
            for orig, dst, label in legs:
                drv = estimate_drive(orig, dst, db_path=db_path)
                add_trip_record(day_str, label, orig, dst, drv, default_cal_veh)

    # 3. Recurring household round-trips (School, Gym, CrossFit, Church)
    if resolved_home and recurring:
        for rt in recurring:
            out_drv = estimate_drive(resolved_home, rt["location"], db_path=db_path)
            back_drv = estimate_drive(rt["location"], resolved_home, db_path=db_path)
            for trip_n in range(rt["round_trips"]):
                suffix = f" #{trip_n + 1}" if rt["round_trips"] > 1 else ""
                add_trip_record(rt["date"], f"Home -> {rt['name']}{suffix}", resolved_home, rt["location"], out_drv, rt["vehicle"])
                add_trip_record(rt["date"], f"{rt['name']} -> Home{suffix}", rt["location"], resolved_home, back_drv, rt["vehicle"])

    total_miles = 0.0
    total_drive_min = 0.0
    total_gallons = 0.0
    total_fuel_cost = 0.0
    by_vehicle_out: Dict[str, Any] = {}
    for v_name, b in vehicle_totals.items():
        v_miles = round(b["miles"], 1)
        v_min = round(b["drive_minutes"], 1)
        v_gal = round(v_miles / b["mpg"], 2) if b["mpg"] > 0 else 0.0
        v_cost = round(v_gal * b["gas_price_per_gallon"], 2)
        total_miles += b["miles"]
        total_drive_min += b["drive_minutes"]
        total_gallons += v_gal
        total_fuel_cost += v_cost
        by_vehicle_out[v_name] = {
            "mpg": b["mpg"],
            "gas_price_per_gallon": b["gas_price_per_gallon"],
            "miles": v_miles,
            "drive_minutes": v_min,
            "gallons": v_gal,
            "fuel_cost_usd": v_cost,
            "legs": b["trips_count"],
        }

    calendars_seen = sorted({e.get("calendar") or "Primary" for e in events})
    result = {
        "window_days": days,
        "calendars_active": calendars_seen,
        "events_analyzed": len(events),
        "physical_events": sum(1 for e in local_timed_events if not is_virtual_location(e.get("location"))),
        "recurring_trips_count": len(recurring),
        "travel_events": [{"date": e["date"], "summary": e["summary"], "location": e.get("location")} for e in travel_events],
        "school_days_off": school_days_off,
        "home_address_configured": bool(resolved_home),
        "home_address": resolved_home or None,
        "by_vehicle": by_vehicle_out,
        "conflicts_count": len(conflicts),
        "conflicts": conflicts,
        "trips_count": len(trips),
        "trips": trips,
        "estimated_miles": round(total_miles, 1),
        "estimated_drive_minutes": round(total_drive_min, 1),
        "estimated_gallons": round(total_gallons, 2),
        "estimated_fuel_cost_usd": round(total_fuel_cost, 2),
        "notes": [] if resolved_home else ["calendar.home_address not set in config.yaml; Home round-trip legs omitted."],
    }

    if use_llm:
        result["executive_summary"] = _summarize_logistics_llm(result)
    return result


def _summarize_logistics_llm(report: Dict[str, Any]) -> str:
    try:
        from engine.llm_client import LocalLLMClient
        client = LocalLLMClient(timeout=25)
        prompt = (
            "Summarize this weekly household calendar logistics report in 2-3 concise sentences "
            "highlighting any transportation conflicts and estimated mileage/fuel cost:\n"
            + json.dumps({k: v for k, v in report.items() if k != "trips"}, indent=2)
        )
        ans = client.generate(prompt, system_prompt="Be concise, accurate, and plain text only.")
        if ans:
            return ans
    except Exception as e:
        logger.debug("Logistics LLM summary skipped: %s", e)

    return (
        f"Next {report['window_days']}d: {report['events_analyzed']} events "
        f"({report['physical_events']} physical locations), {report['conflicts_count']} conflicts, "
        f"~{report['estimated_miles']} mi (${report['estimated_fuel_cost_usd']:.2f} est. fuel)."
    )


def sync_calendar_rules(db_path: str = None, feed_url: str = None) -> Dict[str, Any]:
    db_path = db_path or DEFAULT_DB_PATH
    cfg = load_config()
    cal_cfg = cfg.get("calendar", {})
    feed_url = feed_url or cal_cfg.get("feed_url", "")

    if not feed_url:
        return {"status": "no_feed_configured", "synced_events": 0, "updated_dinners": []}

    events = fetch_calendar_events(feed_url, days=14)
    eat_out_keywords = ["eat out", "eating out", "dinner out", "restaurant", "date night", "dining out"]

    today = datetime.datetime.now(LOCAL_TZ).date()
    date_strs = {(today + datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(8)}
    updated_dinners = []

    with sqlite3.connect(db_path, timeout=5.0) as conn:
        cur = conn.cursor()
        for ev in events:
            ev_date = ev.get("date")
            if ev_date in date_strs:
                summary_lower = ev.get("summary", "").lower()
                if any(kw in summary_lower for kw in eat_out_keywords):
                    meal_name = f"🍽️ Eating Out ({ev.get('summary')})"
                    cur.execute("""
                        INSERT INTO scheduled_dinners (date, meal_id, meal_name, status, poll_sent)
                        VALUES (?, NULL, ?, 'eating_out', 0)
                        ON CONFLICT(date) DO UPDATE SET
                            meal_id = NULL,
                            meal_name = excluded.meal_name,
                            status = 'eating_out',
                            poll_sent = 0
                    """, (ev_date, meal_name))
                    updated_dinners.append({"date": ev_date, "event": ev.get("summary")})
        conn.commit()

    return {"status": "synced", "synced_events": len(events), "updated_dinners": updated_dinners}


if __name__ == "__main__":
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    parser = argparse.ArgumentParser(description="Health-Ops Calendar Sync & Weekly Logistics Analyzer")
    parser.add_argument("--analyze", action="store_true", help="Analyze upcoming calendar conflicts, mileage, and fuel cost")
    parser.add_argument("--days", type=int, default=7, help="Lookahead window in days")
    parser.add_argument("--llm", action="store_true", help="Include AI summary via LocalLLMClient")
    args = parser.parse_args()

    if args.analyze:
        print(json.dumps(analyze_weekly_logistics(days=args.days, use_llm=args.llm), indent=2))
    else:
        print(json.dumps(sync_calendar_rules(), indent=2))
