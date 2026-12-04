#!/usr/bin/env python3
"""
Smart Autonomous Aldi Cart Shopper via Playwright + Local LLM
Automates grocery cart population for upcoming scheduled dinners on aldi.us:
1. Consolidates weekly ingredients via engine.grocery_aggregator (+ unpurchased manual items)
2. Filters out staples marked in stock in SQLite `pantry_inventory`
3. Scrapes top candidate product cards per query and blocks banned/excluded ingredients
4. Uses LocalLLMClient (local/remote SLM (qwen2.5:3b)) with deterministic fallback to pick the
   best SKU & pack count matching recipe quantity
5. Detects login expiration or anti-bot/CAPTCHA challenges cleanly without bypassing them
6. Logs matched item prices & cart totals to SQLite `grocery_spend_log`
"""

import os
import re
import sys
import uuid
import json
import sqlite3
import datetime
import logging
import asyncio
import argparse
import urllib.parse
from typing import List, Dict, Any, Optional, Tuple

import requests
import yaml

BASE_DIR = os.environ.get("HEALTHOPS_BASE_DIR", "/opt/health-ops")
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

CONFIG_PATH = os.environ.get("CONFIG_PATH", os.path.join(BASE_DIR, "config/config.yaml"))
RULES_PATH = os.environ.get("RULES_PATH", os.path.join(BASE_DIR, "config/meal_rules.yaml"))
DB_PATH = os.environ.get("HEALTHOPS_DB_PATH", os.path.join(BASE_DIR, "db/health_ops.db"))
PROFILE_DIR = os.path.join(BASE_DIR, ".browser_profile")

logging.basicConfig(level=logging.INFO, format="%(asctime)s [AldiShopper] %(message)s")
logger = logging.getLogger("AldiShopper")

DEFAULT_HARD_EXCLUSIONS = [
    "milk", "cheese", "cheddar", "mozzarella", "parmesan", "gruyere", "butter",
    "cream", "sour cream", "yogurt", "whey", "casein", "bok choy",
]


def load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def load_hard_exclusions() -> List[str]:
    terms = set(DEFAULT_HARD_EXCLUSIONS)
    if os.path.exists(RULES_PATH):
        try:
            with open(RULES_PATH, "r", encoding="utf-8") as f:
                rules = yaml.safe_load(f) or {}
            diet = rules.get("diet") or {}
            for key in ("hard_exclusions", "excluded_ingredients", "banned_ingredients"):
                for t in diet.get(key) or rules.get(key) or []:
                    if isinstance(t, str) and t.strip():
                        terms.add(t.strip().lower())
        except Exception as e:
            logger.debug("Could not parse rules file %s: %s", RULES_PATH, e)
    return sorted(terms)


def ensure_shopper_tables(db_path: str = DB_PATH):
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pantry_inventory (
                item_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                in_stock INTEGER DEFAULT 1,
                notes TEXT DEFAULT '',
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS grocery_spend_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_date TEXT NOT NULL,
                store TEXT DEFAULT 'aldi',
                item_count INTEGER DEFAULT 0,
                estimated_total REAL DEFAULT 0.0,
                cart_total_text TEXT DEFAULT '',
                items_json TEXT DEFAULT '[]',
                status TEXT DEFAULT 'completed',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()


def set_pantry_item(item_name: str, in_stock: int = 1, notes: str = "", db_path: str = DB_PATH) -> Dict[str, Any]:
    ensure_shopper_tables(db_path)
    key = re.sub(r"\s+", " ", item_name.strip().lower())
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.execute("""
            INSERT INTO pantry_inventory (item_key, display_name, in_stock, notes, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(item_key) DO UPDATE SET
                display_name = excluded.display_name,
                in_stock = excluded.in_stock,
                notes = excluded.notes,
                updated_at = CURRENT_TIMESTAMP
        """, (key, item_name.strip(), 1 if in_stock else 0, notes))
        conn.commit()
    return {"item_key": key, "display_name": item_name.strip(), "in_stock": 1 if in_stock else 0}


def list_pantry(db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    ensure_shopper_tables(db_path)
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT item_key, display_name, in_stock, notes, updated_at FROM pantry_inventory ORDER BY item_key ASC"
        ).fetchall()
    return [dict(r) for r in rows]


def _is_in_pantry(item: Dict[str, Any], pantry_keys: set) -> bool:
    if not pantry_keys:
        return False
    haystacks = [
        (item.get("raw_item") or "").lower(),
        (item.get("name") or "").lower(),
        (item.get("query") or "").lower(),
    ]
    for pk in pantry_keys:
        if any(pk in h for h in haystacks if h):
            return True
    return False


def get_grocery_items(db_path: str = DB_PATH) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Extracts upcoming scheduled dinner groceries + manual grocery items,
    returning `(items_to_buy, skipped_pantry_items)`.
    """
    ensure_shopper_tables(db_path)
    from engine.grocery_aggregator import consolidate_grocery_list

    today_str = datetime.date.today().strftime("%Y-%m-%d")
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        dinners = cur.execute("""
            SELECT s.date, s.meal_id, m.name, m.ingredients, m.recipe_markdown
            FROM scheduled_dinners s
            JOIN meal_catalog m ON s.meal_id = m.id
            WHERE s.date >= ? AND s.status NOT IN ('skipped', 'eating_out')
            ORDER BY s.date ASC LIMIT 7
        """, (today_str,)).fetchall()

        if not dinners:
            dinners = cur.execute(
                "SELECT id as meal_id, name, ingredients, recipe_markdown FROM meal_catalog LIMIT 4"
            ).fetchall()

        meals = [dict(d) for d in dinners]
        consolidated = consolidate_grocery_list(meals, active_stores=["aldi"])

        manual_rows = []
        try:
            manual_rows = cur.execute(
                "SELECT item, dept, store FROM manual_grocery_items WHERE COALESCE(checked, 0) = 0"
            ).fetchall()
        except Exception:
            pass

        pantry_rows = cur.execute(
            "SELECT item_key FROM pantry_inventory WHERE in_stock = 1"
        ).fetchall()
        pantry_keys = {r["item_key"] for r in pantry_rows}

    raw_items = []
    for it in consolidated["items"]:
        raw_items.append({
            "name": it["name"],
            "raw_item": it.get("raw_item") or it["name"],
            "qty": it["qty"],
            "dept": it["dept"],
            "query": it["query"],
            "meal": ", ".join(it["meals"]),
        })

    for mr in manual_rows:
        st = (mr["store"] or "aldi").lower()
        if "aldi" in st:
            raw_items.append({
                "name": mr["item"],
                "raw_item": mr["item"],
                "qty": "1",
                "dept": mr["dept"] or "Manual",
                "query": mr["item"],
                "meal": "Manual Request",
            })

    if not raw_items:
        raw_items = [
            {"name": "Fresh Boneless Chicken Thighs", "raw_item": "Chicken Thighs", "qty": "1.5 lbs", "dept": "Meat & Poultry", "query": "chicken thighs", "meal": "Dinner"},
            {"name": "Black Angus Flank Steak", "raw_item": "Flank Steak", "qty": "1.25 lbs", "dept": "Meat & Poultry", "query": "flank steak", "meal": "Dinner"},
            {"name": "Fresh Atlantic Salmon Fillets", "raw_item": "Salmon Fillets", "qty": "1.25 lbs", "dept": "Seafood", "query": "salmon fillets", "meal": "Dinner"},
            {"name": "93/7 Lean Ground Turkey", "raw_item": "Ground Turkey", "qty": "1 lb", "dept": "Meat & Poultry", "query": "ground turkey", "meal": "Dinner"},
            {"name": "Fresh Green Beans", "raw_item": "Green Beans", "qty": "1 bag", "dept": "Produce", "query": "green beans", "meal": "Dinner"},
            {"name": "Sweet Bell Peppers", "raw_item": "Bell Peppers", "qty": "2 medium", "dept": "Produce", "query": "bell peppers", "meal": "Dinner"},
        ]

    to_buy = []
    skipped_pantry = []
    for item in raw_items:
        if _is_in_pantry(item, pantry_keys):
            skipped_pantry.append(item)
        else:
            to_buy.append(item)

    return to_buy, skipped_pantry


def _parse_price(price_text: str) -> Optional[float]:
    m = re.search(r"\$\s*([0-9]+(?:\.[0-9]{1,2})?)", price_text or "")
    return float(m.group(1)) if m else None


def _contains_excluded_term(title: str, item_query: str, exclusions: List[str]) -> Optional[str]:
    title_low = (title or "").lower()
    query_low = (item_query or "").lower()
    for term in exclusions:
        if term in title_low and term not in query_low:
            # Allow explicit dairy-free alternatives
            if "dairy free" in title_low or "dairy-free" in title_low or "plant-based" in title_low:
                continue
            return term
    return None


def select_best_candidate(
    item: Dict[str, Any],
    candidates: List[Dict[str, Any]],
    exclusions: List[str],
    use_llm: bool = True,
) -> Optional[Dict[str, Any]]:
    """
    Filters candidates for dietary exclusions, then picks the closest SKU + pack count
    using LocalLLMClient (with deterministic token/price scoring fallback).
    """
    safe_candidates = []
    for c in candidates:
        blocked = _contains_excluded_term(c.get("title", ""), item.get("query", ""), exclusions)
        if not blocked:
            safe_candidates.append(c)
        else:
            logger.debug("Filtered candidate '%s' due to excluded term '%s'", c.get("title"), blocked)

    if not safe_candidates:
        return None
    if len(safe_candidates) == 1:
        chosen = dict(safe_candidates[0])
        chosen["packs"] = 1
        chosen["selection_reason"] = "Only safe match"
        return chosen

    if use_llm:
        try:
            from engine.llm_client import LocalLLMClient
            client = LocalLLMClient(timeout=20)
            prompt_cands = [
                {
                    "idx": idx,
                    "title": c.get("title", ""),
                    "size": c.get("size_text", ""),
                    "price": c.get("price_text", ""),
                }
                for idx, c in enumerate(safe_candidates)
            ]
            prompt = (
                f"Needed grocery item: {item.get('name')} (qty needed: {item.get('qty')}, search: {item.get('query')}).\n"
                f"Candidates:\n{json.dumps(prompt_cands, indent=2)}\n"
                "Return ONLY JSON: {\"index\": <int>, \"packs\": <int 1-4>, \"reason\": \"<short>\"}"
            )
            raw = client.generate(prompt, system_prompt="Pick the best value grocery SKU matching the needed item. Respond with JSON only.")
            if raw:
                m = re.search(r"\{.*\}", raw, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    idx = int(parsed.get("index", 0))
                    packs = max(1, min(4, int(parsed.get("packs", 1))))
                    if 0 <= idx < len(safe_candidates):
                        chosen = dict(safe_candidates[idx])
                        chosen["packs"] = packs
                        chosen["selection_reason"] = str(parsed.get("reason") or "LLM SKU match")
                        return chosen
        except Exception as e:
            logger.debug("LLM candidate selection fell back to heuristic: %s", e)

    # Deterministic fallback: keyword overlap + lower price tie-breaker
    q_tokens = set(re.findall(r"[a-z]+", (item.get("raw_item") or item.get("query") or "").lower()))

    def score_cand(c):
        t_tokens = set(re.findall(r"[a-z]+", (c.get("title") or "").lower()))
        overlap = len(q_tokens.intersection(t_tokens))
        price = c.get("price") if c.get("price") is not None else 999.0
        return (overlap, -price)

    best = dict(max(safe_candidates, key=score_cand))
    best["packs"] = 1
    best["selection_reason"] = "Heuristic token/price match"
    return best


def dispatch_bluebubbles(message: str, config: dict) -> bool:
    bb_cfg = config.get("network", {})
    url = bb_cfg.get("bluebubbles_url", "")
    password = bb_cfg.get("bluebubbles_password", "")
    recipient = bb_cfg.get("recipient_guid", "")
    if not url or not password or not recipient:
        logger.warning("BlueBubbles network config incomplete; skipping cart alert.")
        return False

    payload = {
        "chatGuid": recipient,
        "tempGuid": f"aldi-{uuid.uuid4()}",
        "message": message,
    }
    try:
        resp = requests.post(f"{url}/api/v1/message/text?password={password}", json=payload, timeout=15)
        if resp.status_code == 200:
            logger.info("Sent cart update to BlueBubbles (%s)", recipient)
            return True
        logger.warning("BlueBubbles returned %s: %s", resp.status_code, resp.text[:200])
    except Exception as e:
        logger.error("Failed to dispatch cart update: %s", e)
    return False


def record_spend_log(
    items_added: List[Dict[str, Any]],
    cart_total_str: str,
    status: str,
    db_path: str = DB_PATH,
):
    ensure_shopper_tables(db_path)
    parsed_checkout_total = _parse_price(cart_total_str)
    if parsed_checkout_total is None:
        parsed_checkout_total = round(
            sum((it.get("price") or 0.0) * (it.get("packs") or 1) for it in items_added),
            2,
        )
    with sqlite3.connect(db_path, timeout=5.0) as conn:
        conn.execute(
            """
            INSERT INTO grocery_spend_log (run_date, store, item_count, estimated_total, cart_total_text, items_json, status)
            VALUES (?, 'aldi', ?, ?, ?, ?, ?)
            """,
            (
                datetime.date.today().strftime("%Y-%m-%d"),
                len(items_added),
                parsed_checkout_total,
                cart_total_str or "",
                json.dumps(items_added),
                status,
            ),
        )
        conn.commit()


async def _scrape_search_candidates(page, max_cards: int = 6) -> List[Dict[str, Any]]:
    """Extracts candidate product card metadata + Add button index from Aldi search results."""
    cards = await page.query_selector_all("button[aria-label*='Add']")
    candidates = []
    for dom_idx, btn in enumerate(cards[:max_cards]):
        try:
            if not await btn.is_visible():
                continue
            aria = (await btn.get_attribute("aria-label")) or ""
            card_text = await btn.evaluate(
                """el => {
                    let p = el.closest('[data-testid*="item"], [class*="ProductCard"], [class*="item"], li, article');
                    return p ? p.innerText : (el.parentElement ? el.parentElement.innerText : '');
                }"""
            )
            lines = [ln.strip() for ln in (card_text or "").splitlines() if ln.strip()]
            price_line = next((ln for ln in lines if "$" in ln), "")
            size_line = next((ln for ln in lines if re.search(r"\b(oz|lb|lbs|ct|pack|fl oz|ml|g|kg)\b", ln, re.I)), "")
            title = next((ln for ln in lines if "$" not in ln and "add" not in ln.lower()), aria)
            candidates.append({
                "dom_idx": dom_idx,
                "aria_label": aria,
                "title": title,
                "size_text": size_line,
                "price_text": price_line,
                "price": _parse_price(price_line),
            })
        except Exception:
            continue
    return candidates


def _parse_session_cookie(raw_cookie: str) -> Tuple[str, str]:
    """Extracts cookie name and value even if pasted as a DevTools TSV row."""
    raw = (raw_cookie or "").strip()
    if "\t" in raw:
        parts = [p.strip() for p in raw.split("\t")]
        if len(parts) >= 2 and parts[1]:
            return (parts[0] or "_instacart_session_id"), parts[1]
    return "_instacart_session_id", raw


async def run_shopper(dry_run: bool = False, notify: bool = True, use_llm: bool = True) -> Dict[str, Any]:
    cfg = load_config()
    exclusions = load_hard_exclusions()
    items, skipped_pantry = get_grocery_items()

    if dry_run:
        summary = {
            "mode": "dry_run",
            "items_to_buy_count": len(items),
            "items_to_buy": items,
            "skipped_pantry_count": len(skipped_pantry),
            "skipped_pantry": [s["name"] for s in skipped_pantry],
            "hard_exclusions_count": len(exclusions),
        }
        logger.info("Dry run prepared %d items (%d skipped via pantry).", len(items), len(skipped_pantry))
        return summary

    from playwright.async_api import async_playwright

    os.makedirs(PROFILE_DIR, exist_ok=True)
    added_items: List[Dict[str, Any]] = []
    unmatched_items: List[str] = []
    cart_total_str = ""
    status = "completed"

    async with async_playwright() as p:
        browser = await p.chromium.launch_persistent_context(
            user_data_dir=PROFILE_DIR,
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"],
            viewport={"width": 1280, "height": 800},
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        )

        cookie_name, cookie_val = _parse_session_cookie(cfg.get("aldi", {}).get("session_cookie") or "")
        if cookie_val:
            try:
                await browser.add_cookies([{
                    "name": cookie_name,
                    "value": cookie_val,
                    "domain": ".aldi.us",
                    "path": "/",
                }])
                logger.info("Injected authenticated user session cookie (%s) for aldi.us", cookie_name)
            except Exception as e:
                logger.warning("Could not set session cookie: %s", e)

        page = await browser.new_page()
        try:
            logger.info("Opening Aldi storefront...")
            await page.goto("https://www.aldi.us/store/aldi/storefront", wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(3000)

            page_text = (await page.content()).lower()
            cur_url = page.url.lower()
            if "captcha" in page_text or "verify you are human" in page_text or "cloudflare" in page_text:
                status = "CHALLENGE_DETECTED"
                logger.warning("Anti-bot/CAPTCHA challenge detected on aldi.us; halting without bypass.")
            elif "/login" in cur_url or "sign in" in (await page.title()).lower():
                status = "AUTH_REQUIRED"
                logger.warning("Aldi session requires manual sign-in / cookie refresh.")
            else:
                confirm_btn = await page.query_selector('button:has-text("Confirm")')
                if confirm_btn and await confirm_btn.is_visible():
                    await confirm_btn.click(timeout=5000)
                    await page.wait_for_timeout(1500)

                for item in items:
                    q = item["query"]
                    encoded = urllib.parse.quote_plus(q)
                    url = f"https://www.aldi.us/store/aldi/s?k={encoded}"
                    logger.info("Searching: %s...", q)
                    await page.goto(url, wait_until="domcontentloaded", timeout=20000)
                    await page.wait_for_timeout(2500)

                    candidates = await _scrape_search_candidates(page, max_cards=6)
                    chosen = select_best_candidate(item, candidates, exclusions, use_llm=use_llm)
                    if chosen:
                        btns = await page.query_selector_all("button[aria-label*='Add']")
                        if chosen["dom_idx"] < len(btns):
                            target_btn = btns[chosen["dom_idx"]]
                            packs = int(chosen.get("packs", 1))
                            await target_btn.click(timeout=5000)
                            await page.wait_for_timeout(1200)
                            added_items.append({
                                "requested": item["name"],
                                "qty": item.get("qty", ""),
                                "matched_title": chosen["title"],
                                "price": chosen.get("price"),
                                "price_text": chosen.get("price_text", ""),
                                "packs": packs,
                                "reason": chosen.get("selection_reason", ""),
                            })
                            logger.info("  ✓ Added %s (%s) — %s", chosen["title"], chosen.get("price_text", "?"), chosen.get("selection_reason"))
                            continue
                    unmatched_items.append(item["name"])
                    logger.warning("  ✗ No compliant SKU match for: %s", q)

                await page.goto("https://www.aldi.us/store/aldi/storefront", wait_until="domcontentloaded")
                await page.wait_for_timeout(2000)
                cart_btn = await page.query_selector('button:has-text("View cart")')
                if cart_btn:
                    await cart_btn.click()
                    await page.wait_for_timeout(2000)
                    checkout_btn = await page.query_selector('button:has-text("Go to checkout")')
                    if checkout_btn:
                        cart_total_str = (await checkout_btn.inner_text()).strip()

                os.makedirs(os.path.join(BASE_DIR, "static"), exist_ok=True)
                await page.screenshot(path=os.path.join(BASE_DIR, "static/aldi_cart_live.png"))

            record_spend_log(added_items, cart_total_str, status=status)

            if notify:
                if status in ("AUTH_REQUIRED", "CHALLENGE_DETECTED"):
                    msg = (
                        f"🛒 ALDI SHOPPER PAUSED ({status})\n"
                        f"Please sign in / refresh `_instacart_session` for {len(items)} planned items.\n"
                        "Storefront: https://shop.aldi.us/store/aldi/storefront"
                    )
                else:
                    lines = [
                        f"🛒 ALDI US GROCERY CART | {len(added_items)} Added ({len(skipped_pantry)} skipped in pantry)",
                        f"Status: {cart_total_str or 'Items In Cart'}\n",
                        "Added SKUs:",
                    ]
                    for itm in added_items:
                        p_str = f" [{itm['price_text']}]" if itm.get("price_text") else ""
                        lines.append(f"  ✓ {itm['matched_title']}{p_str}")
                    if unmatched_items:
                        lines.append("\nManual Check Needed:")
                        for u in unmatched_items[:6]:
                            lines.append(f"  • {u}")
                    lines.append("\nReview & Checkout: https://shop.aldi.us/store/aldi/storefront")
                    msg = "\n".join(lines)
                dispatch_bluebubbles(msg, cfg)

        except Exception as e:
            status = f"error:{str(e)[:80]}"
            logger.error("Shopper error: %s", e)
            try:
                os.makedirs(os.path.join(BASE_DIR, "static"), exist_ok=True)
                await page.screenshot(path=os.path.join(BASE_DIR, "static/aldi_error.png"))
            except Exception:
                pass
        finally:
            await browser.close()

    return {
        "status": status,
        "added_count": len(added_items),
        "skipped_pantry_count": len(skipped_pantry),
        "unmatched_count": len(unmatched_items),
        "cart_total": cart_total_str,
        "added_items": added_items,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Smart Autonomous Aldi Cart Shopper")
    parser.add_argument("--dry-run", action="store_true", help="Plan consolidated list with pantry filtering without opening browser")
    parser.add_argument("--no-notify", action="store_true", help="Do not send BlueBubbles notification")
    parser.add_argument("--no-llm", action="store_true", help="Disable LLM SKU matching (use deterministic scoring only)")
    parser.add_argument("--pantry-list", action="store_true", help="List tracked pantry inventory items")
    parser.add_argument("--pantry-set", nargs=2, metavar=("ITEM", "IN_STOCK"), help="Mark a pantry item 1 (in stock) or 0 (out of stock)")
    args = parser.parse_args()

    if args.pantry_list:
        print(json.dumps(list_pantry(), indent=2))
    elif args.pantry_set:
        res = set_pantry_item(args.pantry_set[0], int(args.pantry_set[1]))
        print(json.dumps(res, indent=2))
    else:
        res = asyncio.run(run_shopper(dry_run=args.dry_run, notify=not args.no_notify, use_llm=not args.no_llm))
        print(json.dumps(res, indent=2))
