import os
import sys
import json
import asyncio
import sqlite3
import subprocess
import datetime
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Form, BackgroundTasks
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import aiosqlite
from playwright.async_api import async_playwright

# -----------------------------------------------------------------------------
# CONFIGURATION & ASSERTIONS
# -----------------------------------------------------------------------------

BROWSER_PROFILE_PATH = os.environ.get("BROWSER_PROFILE_PATH")
if not BROWSER_PROFILE_PATH:
    print("FATAL: BROWSER_PROFILE_PATH environment variable not set. Inject the path.", file=sys.stderr)
    sys.exit(1)

LOGSEQ_GRAPH_PATH = os.environ.get("LOGSEQ_GRAPH_PATH")
if not LOGSEQ_GRAPH_PATH:
    print("FATAL: LOGSEQ_GRAPH_PATH environment variable not set. Provide Logseq path.", file=sys.stderr)
    sys.exit(1)

DB_PATH = os.environ.get("PREDATOR_DB_PATH", "/dev/shm/predator_grid.db")

# Strict tmpfs verification
db_dir = os.path.dirname(DB_PATH)
try:
    mount_info = subprocess.check_output(["df", "-T", db_dir]).decode('utf-8')
    if "tmpfs" not in mount_info:
        print(f"FATAL: Database directory {db_dir} is NOT mounted as tmpfs.", file=sys.stderr)
        print("I will not tolerate disk I/O bottlenecks. Halt.", file=sys.stderr)
        sys.exit(1)
except Exception as e:
    print(f"FATAL: Could not verify if {db_dir} is tmpfs: {e}", file=sys.stderr)
    sys.exit(1)

# -----------------------------------------------------------------------------
# DATABASE SCHEMA & INITIALIZATION
# -----------------------------------------------------------------------------

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS listings (
                id TEXT PRIMARY KEY,
                site TEXT,
                title TEXT,
                price TEXT,
                description TEXT,
                url TEXT,
                seller_url TEXT,
                time_posted TEXT,
                discovered_at TEXT,
                status TEXT DEFAULT 'NEW'
            )
        """)
        await db.commit()

# -----------------------------------------------------------------------------
# FASTAPI SETUP
# -----------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await init_db()
    yield
    # Shutdown

app = FastAPI(lifespan=lifespan)
templates = Jinja2Templates(directory=".")

# -----------------------------------------------------------------------------
# HTMX + TAILWIND FRONTEND TEMPLATE
# -----------------------------------------------------------------------------
# Writing template to a file to be served
html_template = """
<!DOCTYPE html>
<html lang="en" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-width=1.0">
    <title>PREDATOR GRID</title>
    <script src="https://cdn.tailwindcss.com"></script>
    <script src="https://unpkg.com/htmx.org@1.9.10"></script>
    <script>
        tailwind.config = {
            darkMode: 'class',
            theme: {
                extend: {
                    colors: {
                        'term-bg': '#000000',
                        'term-text': '#00ff00',
                        'term-dim': '#005500',
                        'term-alert': '#ff0000',
                    },
                    fontFamily: {
                        mono: ['Courier New', 'Courier', 'monospace'],
                    }
                }
            }
        }
        function copyToClipboard(text) {
            navigator.clipboard.writeText(text).then(function() {
                console.log('Async: Copying to clipboard was successful!');
            }, function(err) {
                console.error('Async: Could not copy text: ', err);
            });
        }
    </script>
    <style>
        body { background-color: black; color: #00ff00; font-family: monospace; }
        .grid-container { display: grid; grid-template-columns: 1fr 4fr 1fr; gap: 1rem; padding: 1rem; }
        .panel { border: 1px solid #005500; padding: 1rem; }
    </style>
</head>
<body class="bg-term-bg text-term-text min-h-screen">
    <div class="p-4 border-b border-term-dim flex justify-between items-center">
        <h1 class="text-2xl font-bold tracking-widest">PREDATOR GRID :: SALT LAKE VALLEY</h1>
        <div class="flex space-x-4">
            <button hx-post="/api/scrape/trigger" hx-swap="none" class="border border-term-text px-4 py-1 hover:bg-term-text hover:text-term-bg transition-colors">
                [ ENGAGE SCRAPERS ]
            </button>
            <button hx-get="/api/grid" hx-target="#grid-content" class="border border-term-text px-4 py-1 hover:bg-term-text hover:text-term-bg transition-colors">
                [ REFRESH GRID ]
            </button>
        </div>
    </div>

    <div class="grid-container">
        <!-- Sidebar: Status -->
        <div class="panel h-[calc(100vh-6rem)] overflow-y-auto">
            <h2 class="text-xl mb-4 border-b border-term-dim">SYSTEM STATUS</h2>
            <div id="status-log" hx-get="/api/status" hx-trigger="every 5s" class="text-sm space-y-1">
                Loading status...
            </div>
        </div>

        <!-- Main Grid -->
        <div class="panel h-[calc(100vh-6rem)] overflow-y-auto flex flex-col">
            <h2 class="text-xl mb-4 border-b border-term-dim">LIVE TARGETS</h2>
            <div class="grid grid-cols-12 gap-2 text-sm font-bold border-b border-term-dim pb-2 mb-2">
                <div class="col-span-1">SITE</div>
                <div class="col-span-3">TITLE</div>
                <div class="col-span-1">PRICE</div>
                <div class="col-span-3">DESC</div>
                <div class="col-span-2">MARGIN (ORACLE)</div>
                <div class="col-span-2 text-right">ACTION</div>
            </div>
            <div id="grid-content" hx-get="/api/grid" hx-trigger="load, every 10s" class="flex-col space-y-2">
                Loading grid...
            </div>
        </div>

        <!-- Right Panel: Intelligence -->
        <div class="panel h-[calc(100vh-6rem)] overflow-y-auto">
            <h2 class="text-xl mb-4 border-b border-term-dim">LATEST EXPORTS</h2>
             <div id="export-log" hx-get="/api/exports" hx-trigger="every 10s" class="text-sm space-y-1">
                Loading exports...
            </div>
        </div>
    </div>
</body>
</html>
"""
with open("index.html", "w") as f:
    f.write(html_template)

# -----------------------------------------------------------------------------
# LOGSEQ EXPORT
# -----------------------------------------------------------------------------
def export_to_logseq(listing: dict):
    pages_dir = Path(LOGSEQ_GRAPH_PATH) / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    # Sanitize title for filename
    safe_title = "".join([c for c in listing['title'] if c.isalpha() or c.isdigit() or c==' ']).rstrip()
    safe_title = safe_title.replace(' ', '_')
    filename = f"{safe_title}_{listing['site']}_{listing['id']}.md"
    filepath = pages_dir / filename

    content = f"""# {listing['title']}

tags:: [[Hardware]], [[{listing['site']}]], [[Target]]
price:: {listing['price']}
url:: {listing['url']}
seller:: {listing['seller_url']}
time_posted:: {listing['time_posted']}
discovered_at:: {listing['discovered_at']}

## Description
{listing['description']}
"""
    with open(filepath, "w") as f:
        f.write(content)
    return filename

# -----------------------------------------------------------------------------
# PLAYWRIGHT SCRAPER LOGIC
# -----------------------------------------------------------------------------
# Globals for simple status tracking
scaper_status = "IDLE"
last_scraped = "N/A"
export_history = []

async def run_scrapers():
    global scaper_status, last_scraped
    scaper_status = "RUNNING"
    print("Engaging Playwright scrapers...")

    try:
        async with async_playwright() as p:
            # Connect to existing profile. Headless=False helps avoid bot detection sometimes,
            # but we use headless here assuming the authenticated profile is robust enough.
            # Using headless=False if debugging is needed, but for server headless=True
            browser = await p.chromium.launch_persistent_context(
                user_data_dir=BROWSER_PROFILE_PATH,
                headless=True,
                args=["--disable-blink-features=AutomationControlled"]
            )

            # --- GOVDEALS (Salt Lake City Region - Example Query) ---
            # Using generic search for example. Real query would use location filters
            gov_page = await browser.new_page()
            await gov_page.goto("https://www.govdeals.com/search?kWord=server", timeout=60000)
            await gov_page.wait_for_load_state("networkidle")

            # Extract logic (Simplified for robust execution. Real DOM structure needs constant tuning)
            gov_listings = []
            elements = await gov_page.query_selector_all(".search_result_item, .listing-card") # Trying common classes
            for el in elements[:5]: # grab top 5
                try:
                    title_el = await el.query_selector("h2, .title, a")
                    title = await title_el.inner_text() if title_el else "Unknown Title"

                    price_el = await el.query_selector(".price, .current-bid")
                    price = await price_el.inner_text() if price_el else "$???"

                    link_el = await el.query_selector("a")
                    href = await link_el.get_attribute("href") if link_el else ""
                    url = f"https://www.govdeals.com{href}" if href.startswith('/') else href

                    listing_id = url.split('/')[-1] if url else str(hash(title))

                    gov_listings.append({
                        "id": listing_id,
                        "site": "GovDeals",
                        "title": title.strip(),
                        "price": price.strip(),
                        "description": "Raw description requires deep link visit...", # Usually need to visit page
                        "url": url,
                        "seller_url": "N/A",
                        "time_posted": "Unknown",
                        "discovered_at": datetime.datetime.now().isoformat()
                    })
                except Exception as e:
                    print(f"Error extracting govdeals item: {e}")

            await gov_page.close()

            # --- PUBLIC SURPLUS (Salt Lake Area) ---
            ps_page = await browser.new_page()
            await ps_page.goto("https://www.publicsurplus.com/sms/browse/search?keyWord=server&region=Utah", timeout=60000)
            await ps_page.wait_for_load_state("networkidle")

            ps_listings = []
            ps_elements = await ps_page.query_selector_all("tr") # Table rows usually
            for el in ps_elements[1:6]: # Skip header
                try:
                    cols = await el.query_selector_all("td")
                    if len(cols) > 3:
                        title_el = await cols[2].query_selector("a")
                        title = await title_el.inner_text() if title_el else "Unknown"
                        href = await title_el.get_attribute("href") if title_el else ""
                        url = f"https://www.publicsurplus.com{href}" if href.startswith('/') else href

                        price = await cols[3].inner_text()
                        listing_id = str(hash(url))

                        ps_listings.append({
                            "id": listing_id,
                            "site": "PublicSurplus",
                            "title": title.strip(),
                            "price": price.strip(),
                            "description": "Needs deep link extraction...",
                            "url": url,
                            "seller_url": "N/A",
                            "time_posted": "Unknown",
                            "discovered_at": datetime.datetime.now().isoformat()
                        })
                except Exception as e:
                     print(f"Error extracting publicsurplus item: {e}")
            await ps_page.close()

            await browser.close()

            # Save to DB & Export
            all_listings = gov_listings + ps_listings
            async with aiosqlite.connect(DB_PATH) as db:
                for lst in all_listings:
                    try:
                        await db.execute("""
                            INSERT INTO listings (id, site, title, price, description, url, seller_url, time_posted, discovered_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (lst['id'], lst['site'], lst['title'], lst['price'], lst['description'], lst['url'], lst['seller_url'], lst['time_posted'], lst['discovered_at']))

                        filename = export_to_logseq(lst)
                        export_history.insert(0, f"[{lst['site']}] {filename}")
                        if len(export_history) > 20:
                            export_history.pop()

                    except sqlite3.IntegrityError:
                        pass # Already exists
                await db.commit()

            last_scraped = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    except Exception as e:
        print(f"Scraper Error: {e}")
    finally:
        scaper_status = "IDLE"

# -----------------------------------------------------------------------------
# API ROUTES
# -----------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
async def get_index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.post("/api/scrape/trigger")
async def trigger_scrape(background_tasks: BackgroundTasks):
    if scaper_status != "RUNNING":
        background_tasks.add_task(run_scrapers)
    return HTMLResponse("OK")

@app.get("/api/status", response_class=HTMLResponse)
async def get_status():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM listings") as cursor:
            row = await cursor.fetchone()
            count = row[0] if row else 0

    html = f"""
        <div>STATUS: <span class="{'text-term-text' if scaper_status == 'IDLE' else 'text-[#ffff00] animate-pulse'}">{scaper_status}</span></div>
        <div>LAST RUN: {last_scraped}</div>
        <div>TOTAL TARGETS: {count}</div>
        <div>TMPFS DB: OK</div>
    """
    return HTMLResponse(html)

@app.get("/api/exports", response_class=HTMLResponse)
async def get_exports():
    html = "".join([f"<div class='truncate'>+ {e}</div>" for e in export_history])
    if not html:
        html = "<div class='text-term-dim'>No exports yet...</div>"
    return HTMLResponse(html)

@app.get("/api/grid", response_class=HTMLResponse)
async def get_grid():
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT id, site, title, price, description, url FROM listings ORDER BY discovered_at DESC LIMIT 50") as cursor:
            rows = await cursor.fetchall()

    html = ""
    for r in rows:
        lid, site, title, price, desc, url = r
        desc_short = desc[:50] + "..." if len(desc) > 50 else desc
        # Oracle Margin is a placeholder for real logic. Usually requires fetching eBay API.
        margin = "CALCULATING..."

        html += f"""
        <div class="grid grid-cols-12 gap-2 border-b border-term-dim py-2 hover:bg-[#002200]">
            <div class="col-span-1 text-term-dim">[{site[:3].upper()}]</div>
            <div class="col-span-3 truncate"><a href="{url}" target="_blank" class="hover:underline">{title}</a></div>
            <div class="col-span-1">{price}</div>
            <div class="col-span-3 truncate text-term-dim">{desc_short}</div>
            <div class="col-span-2 text-[#ffff00]">{margin}</div>
            <div class="col-span-2 text-right">
                <button hx-post="/api/strike/{lid}" hx-swap="none" class="bg-term-alert text-white px-2 py-1 text-xs hover:bg-white hover:text-term-alert">
                    ENGAGE
                </button>
            </div>
        </div>
        """
    if not html:
         html = "<div class='col-span-12 text-center text-term-dim py-4'>NO TARGETS ACQUIRED.</div>"
    return HTMLResponse(html)

@app.post("/api/strike/{listing_id}")
async def execute_strike(listing_id: str):
    # Fetch description
    desc = ""
    async with aiosqlite.connect(DB_PATH) as db:
         async with db.execute("SELECT description FROM listings WHERE id = ?", (listing_id,)) as cursor:
             row = await cursor.fetchone()
             if row:
                 desc = row[0]

    if not desc:
        return HTMLResponse("<script>console.error('No description found for strike.')</script>")

    try:
        # The Kill Shot: Pipe description to fabric
        # Using check_output, piping via stdin
        process = subprocess.Popen(
            ["fabric", "-pattern", "one_call_close"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        stdout, stderr = process.communicate(input=desc)

        counter_offer = stdout.strip()
        if not counter_offer:
             counter_offer = f"ERR: Fabric failed. {stderr}"

        # Escape for JS template string
        safe_counter_offer = counter_offer.replace("`", "\\`").replace("$", "\\$")

        # Return script to copy to clipboard
        js = f"<script>copyToClipboard(`{safe_counter_offer}`);</script>"
        return HTMLResponse(js)

    except FileNotFoundError:
        js = f"<script>copyToClipboard('ERROR: fabric CLI not found in PATH.');</script>"
        return HTMLResponse(js)
    except Exception as e:
         js = f"<script>copyToClipboard('ERROR: {str(e)}');</script>"
         return HTMLResponse(js)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
