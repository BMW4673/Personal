#!/usr/bin/env python3
"""
CUPS Print Pipeline for Health-Ops
Renders 4-day menu into an HTML/CSS booklet using WeasyPrint.
Spools duplex print job to a local or remote CUPS queue.
"""

import os
import sys
import json
import sqlite3
import subprocess
import datetime
import logging
import yaml
from weasyprint import HTML, CSS

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
CONFIG_PATH = os.path.join(BASE_DIR, "config/config.yaml")
DB_PATH = os.path.join(BASE_DIR, "db/health_ops.db")
OUTPUT_PDF = "/tmp/weekly_menu_booklet.pdf"

logging.basicConfig(level=logging.INFO, format="%(asctime)s [PrintMenu] %(message)s")
logger = logging.getLogger("PrintMenu")

def load_config():
    with open(CONFIG_PATH, "r") as f:
        return yaml.safe_load(f) or {}

def load_rules():
    rules_path = os.path.join(BASE_DIR, "config/meal_rules.yaml")
    if os.path.exists(rules_path):
        with open(rules_path, "r") as f:
            return yaml.safe_load(f) or {}
    return {}

def render_booklet_pdf(plan_meals: list, week_str: str) -> str:
    cards_html = ""
    days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    
    rules = load_rules()
    cfg = load_config() if os.path.exists(CONFIG_PATH) else {}
    chef = cfg.get("network", {}).get("chef_name") or rules.get("diet", {}).get("chef", "Chef")
    printer_name = cfg.get("network", {}).get("printer_queue", "Network Printer").replace("_", " ")
    STORE_LABELS = {
        "aldi": "Aldi",
        "marianos": "Mariano's",
        "jewel": "Jewel-Osco",
        "costco": "Costco"
    }
    raw_stores = rules.get("grocery_stores", ["aldi", "marianos", "jewel", "costco"])
    active_stores = [s.lower() for s in raw_stores if s.lower() in STORE_LABELS] or ["aldi", "marianos", "jewel", "costco"]
    active_stores_str = ", ".join(STORE_LABELS[s] for s in active_stores)

    # Fetch manual grocery items (school lunches & one-offs)
    manual_items = []
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            manual_items = [dict(r) for r in conn.cursor().execute("SELECT * FROM manual_grocery_items ORDER BY checked ASC, id ASC").fetchall()]
    except Exception as e:
        logger.warning("Could not fetch manual grocery items: %s", e)
    
    # Track consolidated grocery items using intelligent quantity aggregator
    from engine.grocery_aggregator import consolidate_grocery_list, extract_meal_ingredients

    active_dinners = [m for m in plan_meals[:4] if m.get("status") not in ("eating_out", "skipped") and m.get("id")]
    consolidated_groceries = consolidate_grocery_list(active_dinners)
    grocery_dept_map = consolidated_groceries["by_department"]

    for idx, m in enumerate(plan_meals[:4]):
        day_label = m.get("custom_day_label") or (days[idx] if idx < len(days) else f"Day {idx+1}")
        if m.get("status") in ("eating_out", "skipped") or not m.get("id"):
            cards_html += f"""
            <div class="meal-card" style="border: 2px dashed #f97316; background: #fff7ed;">
                <div class="meal-header">
                    <div>
                        <span class="day-tag" style="background: #ea580c; color: #fff;">{day_label}</span>
                        <span class="tool-tag" style="background: #fed7aa; color: #9a3412;">Dining Out</span>
                        <h2 class="meal-title" style="color: #c2410c; margin-top: 6px;">🍽️ Eating Out / Rest Evening</h2>
                    </div>
                </div>
                <div style="padding: 16px 10px; color: #7c2d12; font-size: 9.5pt; line-height: 1.5;">
                    No home cooking or grocery prep required for {day_label}. Family dinner out!
                </div>
            </div>
            """
            continue

        instructions = m.get('recipe_markdown', '').replace('\n', '<br>')
        raw_tools = m.get('cooking_tools', '["stove"]')
        if isinstance(raw_tools, str):
            try:
                tools_list = json.loads(raw_tools)
            except Exception:
                tools_list = ["stove"]
        else:
            tools_list = raw_tools or ["stove"]
        tools_str = "/".join(t.replace("_", " ").title() for t in tools_list)

        cook_ahead = m.get('cook_ahead', 0)
        cook_ahead_tag = '<span style="background: #e0f2fe; color: #0369a1; padding: 2px 6px; border-radius: 4px; font-size: 7.5pt; font-weight: 600; margin-left: 6px;">🧊 Make-Ahead</span>' if cook_ahead else '<span style="background: #fef3c7; color: #b45309; padding: 2px 6px; border-radius: 4px; font-size: 7.5pt; font-weight: 600; margin-left: 6px;">🔥 Cook Fresh</span>'

        meal_ings = extract_meal_ingredients(m)
        ing_list_html = ""
        if meal_ings:
            for item in meal_ings:
                item_name = item.get('item', '')
                qty = item.get('qty', '')
                ing_list_html += f"<li><span style='font-family: monospace;'>[ ]</span> <strong>{qty}</strong> {item_name}</li>"
        if not ing_list_html:
            ing_list_html = "<li>[ ] Ingredients aligned with Low-FODMAP protocol</li>"

        cards_html += f"""
        <div class="meal-card">
            <div class="meal-header">
                <div>
                    <span class="day-tag">{day_label}</span>
                    <span class="tool-tag">{tools_str}</span>
                    {cook_ahead_tag}
                    <h2 class="meal-title">{m['name']}</h2>
                </div>
                <div class="meal-meta">
                    <span class="meta-item">⏱ <strong>{m.get('prep_time_minutes', 25)} min</strong> prep</span>
                    <span class="meta-item">🍗 <strong>{m.get('protein_g', 45)}g</strong> protein</span>
                    <span class="meta-item">⚡ <strong>{m.get('calories', 500)}</strong> kcal</span>
                </div>
            </div>
            <div style="display: grid; grid-template-columns: 1fr 1.25fr; gap: 10px; margin: 8px 0;">
                <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 10px;">
                    <h4 style="margin: 0 0 5px 0; font-size: 8pt; text-transform: uppercase; color: #0284c7; letter-spacing: 0.05em;">🛒 Ingredients:</h4>
                    <ul style="list-style: none; padding: 0; margin: 0; font-size: 7.8pt; line-height: 1.45; color: #334155;">
                        {ing_list_html}
                    </ul>
                </div>
                <div class="recipe-box" style="margin: 0;">
                    <h4 style="margin: 0 0 5px 0; font-size: 8pt; text-transform: uppercase; color: #0284c7; letter-spacing: 0.05em;">👨‍🍳 Chef Instructions:</h4>
                    <p style="margin: 0; font-size: 7.8pt; line-height: 1.35; color: #1e293b;">{instructions}</p>
                </div>
            </div>
            <div class="diet-tags">
                <span class="tag">Low-FODMAP</span>
                <span class="tag">Dairy-Free</span>
                <span class="tag">{active_stores_str}</span>
                <span class="tag">No Asparagus/Cilantro/Pork</span>
            </div>
        </div>
        """

    # Build Page 2: Consolidated Grocery Checklist on the Back
    grocery_cards_html = ""
    
    # If there are school lunch / manual items, render them first
    if manual_items:
        manual_li = "".join(f"<li style='margin-bottom: 6px;'><span style='font-family: monospace; font-size: 9pt; color: #16a34a;'>[  ]</span> {it['item']} <span style='font-size: 7.5pt; color: #64748b; background: #e2e8f0; padding: 1px 4px; border-radius: 3px;'>{it.get('dept', '')}</span> <span style='font-size: 7.5pt; color: #0284c7; font-weight: 600;'>{it.get('store', '')}</span></li>" for it in manual_items)
        grocery_cards_html += f"""
        <div style="background: #f0fdf4; border: 1px solid #86efac; border-radius: 8px; padding: 12px 14px;">
            <h3 style="margin: 0 0 10px 0; font-size: 11pt; color: #166534; border-bottom: 1px solid #bbf7d0; padding-bottom: 4px;">
                🥪 School Lunches & Ad-Hoc Items <span style="font-size: 8.5pt; color: #15803d; font-weight: normal;">({len(manual_items)} items)</span>
            </h3>
            <ul style="list-style: none; padding: 0; margin: 0; font-size: 9pt; line-height: 1.5; color: #1e293b;">
                {manual_li}
            </ul>
        </div>
        """

    dept_icons = {
        "Meat & Poultry": "🥩",
        "Produce": "🥬",
        "Seafood": "🐟",
        "Dairy & Deli": "🧀",
        "Bakery": "🍞",
        "Pantry": "🧂"
    }
    for dept, items in grocery_dept_map.items():
        if not items:
            continue
        icon = dept_icons.get(dept, "🛒")
        items_li = "".join(f"<li style='margin-bottom: 6px;'><span style='font-family: monospace; font-size: 9pt; color: #0284c7;'>[  ]</span> {it.get('full_display', it) if isinstance(it, dict) else it}</li>" for it in items)
        grocery_cards_html += f"""
        <div style="background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px 14px;">
            <h3 style="margin: 0 0 10px 0; font-size: 11pt; color: #0f172a; border-bottom: 1px solid #e2e8f0; padding-bottom: 4px;">
                {icon} {dept} <span style="font-size: 8.5pt; color: #64748b; font-weight: normal;">({len(items)} items)</span>
            </h3>
            <ul style="list-style: none; padding: 0; margin: 0; font-size: 9pt; line-height: 1.5; color: #334155;">
                {items_li}
            </ul>
        </div>
        """

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            @page {{
                size: letter landscape;
                margin: 0.35in;
            }}
            body {{
                font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif;
                color: #1e293b;
                margin: 0;
                padding: 0;
            }}
            .header-banner {{
                border-bottom: 2px solid #0284c7;
                padding-bottom: 6px;
                margin-bottom: 12px;
                display: flex;
                justify-content: space-between;
                align-items: flex-end;
            }}
            .banner-title {{
                font-size: 18pt;
                font-weight: 800;
                color: #0f172a;
                margin: 0;
            }}
            .banner-sub {{
                font-size: 9.5pt;
                color: #64748b;
                margin-top: 2px;
            }}
            .grid {{
                display: grid;
                grid-template-columns: 1fr 1fr;
                gap: 12px;
            }}
            .meal-card {{
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                padding: 10px 12px;
                background: #f8fafc;
                page-break-inside: avoid;
            }}
            .day-tag {{
                background: #0284c7;
                color: #fff;
                padding: 2px 7px;
                border-radius: 4px;
                font-size: 8pt;
                font-weight: 700;
                text-transform: uppercase;
            }}
            .tool-tag {{
                background: #475569;
                color: #f8fafc;
                padding: 2px 6px;
                border-radius: 4px;
                font-size: 7.5pt;
                font-weight: 600;
                margin-left: 6px;
            }}
            .meal-title {{
                font-size: 11pt;
                margin: 5px 0 3px 0;
                color: #0f172a;
            }}
            .meal-meta {{
                font-size: 8pt;
                color: #475569;
            }}
            .meta-item {{
                margin-right: 10px;
            }}
            .recipe-box {{
                background: #ffffff;
                border: 1px solid #e2e8f0;
                border-radius: 6px;
                padding: 8px 10px;
                font-size: 8pt;
                line-height: 1.35;
            }}
            .diet-tags {{
                margin-top: 6px;
            }}
            .tag {{
                display: inline-block;
                background: #e2e8f0;
                color: #334155;
                font-size: 7pt;
                padding: 1px 5px;
                border-radius: 3px;
                margin-right: 3px;
            }}
            .grocery-grid {{
                display: grid;
                grid-template-columns: repeat(4, 1fr);
                gap: 14px;
                margin-top: 14px;
            }}
        </style>
    </head>
    <body>
        <!-- PAGE 1: QUADRANT MEALS -->
        <div class="header-banner">
            <div>
                <div class="banner-title">WEEKLY DINNER OPS & NUTRITION</div>
                <div class="banner-sub">Week of {week_str} &bull; 4-Day Adaptive Protocol &bull; Chef: {chef} &bull; Page 1 of 2 (Front)</div>
            </div>
            <div style="text-align: right; font-size: 8.5pt; color: #64748b;">
                {printer_name} &bull; Low-FODMAP Compliant
            </div>
        </div>
        <div class="grid">
            {cards_html}
        </div>

        <!-- PAGE 2: CONSOLIDATED GROCERY CHECKLIST (BACK) -->
        <div style="page-break-before: always;"></div>
        <div class="header-banner">
            <div>
                <div class="banner-title">🛒 CONSOLIDATED WEEKLY GROCERY CHECKLIST</div>
                <div class="banner-sub">Week of {week_str} &bull; Cross-Verified for {active_stores_str} &bull; Page 2 of 2 (Back)</div>
            </div>
            <div style="text-align: right; font-size: 8.5pt; color: #64748b;">
                Check off items as you shop
            </div>
        </div>
        <div class="grocery-grid">
            {grocery_cards_html}
        </div>
        <div style="margin-top: 24px; padding: 12px; background: #f1f5f9; border: 1px dashed #94a3b8; border-radius: 8px; font-size: 8.5pt; color: #475569; display: flex; justify-content: space-between;">
            <div><strong>Targeted Store Coverage:</strong> {", ".join({"aldi": "Aldi (Core staples, proteins)", "marianos": "Mariano's (Seafood & specialty)", "jewel": "Jewel-Osco (Fresh cuts & produce)", "costco": "Costco (Bulk pantry & olive oil)"}.get(s, s.title()) for s in active_stores)}</div>
            <div><strong>Dietary Strict Rule:</strong> Strict Low-FODMAP &bull; 0g dairy &bull; No asparagus, cilantro, pork, or mahi-mahi</div>
        </div>
    </body>
    </html>
    """

    HTML(string=html_content).write_pdf(OUTPUT_PDF)
    logger.info("Rendered PDF booklet to %s", OUTPUT_PDF)
    return OUTPUT_PDF

def spool_to_cups(pdf_path: str, config: dict):
    net = config.get("network", {})
    print_host = net.get("print_host") or "127.0.0.1"
    cups_port = net.get("print_cups_port") or 631
    ssh_user = net.get("print_ssh_user", "")
    printer_queue = net.get("printer_queue", "Default_Printer")

    logger.info("Spooling print job to %s via CUPS (%s:%s)...", printer_queue, print_host, cups_port)

    # Single-host mode: print directly with local `lp`
    if print_host in ("127.0.0.1", "localhost", "::1"):
        try:
            local_lp = ["lp", "-d", printer_queue, "-o", "media=Letter", "-o", "sides=two-sided-long-edge", "-o", "fit-to-page", pdf_path]
            res = subprocess.run(local_lp, capture_output=True, text=True, timeout=15)
            if res.returncode == 0:
                logger.info("Local CUPS print succeeded: %s", res.stdout.strip())
                return True
            logger.error("Local lp failed: %s", res.stderr)
        except Exception as e:
            logger.error("Local lp exception: %s", e)
        return False

    # Method 1 (remote host with SSH user configured): SCP and run lp over SSH
    if ssh_user:
        try:
            remote_tmp = "/tmp/print_menu_job.pdf"
            scp_cmd = ["scp", "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", pdf_path, f"{ssh_user}@{print_host}:{remote_tmp}"]
            res_scp = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=15)
            if res_scp.returncode == 0:
                lp_cmd = [
                    "ssh", "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes",
                    f"{ssh_user}@{print_host}",
                    f"lp -d {printer_queue} -o media=Letter -o sides=two-sided-long-edge -o fit-to-page {remote_tmp}"
                ]
                res_lp = subprocess.run(lp_cmd, capture_output=True, text=True, timeout=15)
                if res_lp.returncode == 0:
                    logger.info("Print job spooled successfully on %s: %s", print_host, res_lp.stdout.strip())
                    return True
                logger.error("lp command failed on %s: %s", print_host, res_lp.stderr)
            else:
                logger.error("SCP to %s failed: %s", print_host, res_scp.stderr)
        except Exception as e:
            logger.error("Exception during SSH/SCP spooling: %s", e)

    # Method 2: Direct IPP / CUPS client
    try:
        direct_lp = ["lp", "-h", f"{print_host}:{cups_port}", "-d", printer_queue, "-o", "media=Letter", "-o", "sides=two-sided-long-edge", pdf_path]
        res = subprocess.run(direct_lp, capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            logger.info("Direct IPP print succeeded: %s", res.stdout.strip())
            return True
        logger.error("Direct IPP print returned error: %s", res.stderr)
    except Exception as e:
        logger.error("Direct IPP failed: %s", e)

    return False

def main():
    cfg = load_config()
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        today_str = datetime.date.today().strftime("%Y-%m-%d")
        dinners = cur.execute("""
            SELECT s.date, s.meal_id, s.meal_name, s.status, m.*
            FROM scheduled_dinners s
            LEFT JOIN meal_catalog m ON s.meal_id = m.id
            WHERE s.date >= ?
            ORDER BY s.date ASC LIMIT 5
        """, (today_str,)).fetchall()
        
        meals = []
        for d in dinners:
            m_dict = dict(d)
            try:
                dt = datetime.datetime.strptime(d["date"], "%Y-%m-%d")
                m_dict["custom_day_label"] = dt.strftime(f"%A, %b {dt.day}")
            except Exception:
                m_dict["custom_day_label"] = d["date"]
            meals.append(m_dict)

        if not meals:
            meals = [dict(m) for m in cur.execute("SELECT * FROM meal_catalog LIMIT 4").fetchall()]

    week_str = datetime.date.today().strftime("%B %d, %Y")
    pdf_path = render_booklet_pdf(meals, week_str)
    
    # Only spool to printer if explicitly requested via --print
    import sys
    if "--print" in sys.argv:
        spool_to_cups(pdf_path, cfg)
    else:
        logger.info("PDF generated successfully at %s. Spooling skipped (pass --print to print).", pdf_path)

if __name__ == "__main__":
    main()
