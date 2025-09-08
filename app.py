import os
import re
import requests
from bs4 import BeautifulSoup

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse

from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes

# --- Config ---
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable. Set it in Railway > Variables.")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0 Safari/537.36"

# --- Telegram app ---
application = Application.builder().token(BOT_TOKEN).build()

# --- FastAPI app ---
app = FastAPI()

# -------- Helpers --------
def screener_search_slug(query: str):
    url = f"https://www.screener.in/api/company/search/?q={requests.utils.quote(query)}"
    r = requests.get(url, timeout=15, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    data = r.json()
    if not data:
        raise ValueError("Company not found on Screener")
    return data[0]["slug"], data[0]["name"]

def get_soup(url: str) -> BeautifulSoup:
    resp = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "lxml")

def extract_kv_summary(soup: BeautifulSoup) -> str:
    labels = [e.get_text(strip=True) for e in soup.select("li.flex.flex-space-between span")]
    values = [e.get_text(strip=True) for e in soup.select("li.flex.flex-space-between b")]
    pairs = list(zip(labels, values))
    lines = [f"{k}: {v}" for k, v in pairs if k and v]
    return "\n".join(lines[:14])

def find_table_by_heading(soup: BeautifulSoup, pattern: str):
    h = soup.find(lambda tag: tag.name in ["h2", "h3"] and re.search(pattern, tag.get_text(strip=True), re.I))
    if not h:
        return None
    return h.find_next("table")

def table_to_text(table, max_rows: int = 12, last_n_cols: int = 5) -> str:
    rows = []
    for tr in table.find_all("tr"):
        cols = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        rows.append(cols)
    if not rows:
        return "No data."
    trimmed = [row[-last_n_cols:] if len(row) > last_n_cols else row for row in rows]
    trimmed = trimmed[:max_rows]
    out_lines = []
    for r in trimmed:
        out_lines.append(" | ".join(r))
    return "\n".join(out_lines)

def shareholding_with_changes(table) -> str:
    rows, headers = [], []
    for idx, tr in enumerate(table.find_all("tr")):
        cols = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
        if idx == 0: headers = cols
        else: rows.append(cols)
    if not headers or len(headers) < 3:
        return table_to_text(table)

    latest_idx, prev_idx = len(headers) - 1, len(headers) - 2
    def pct(x): 
        try: return float(re.sub(r"[^0-9.\-]", "", x))
        except: return None

    lines, keep = [], ["Promoters", "FIIs", "DIIs", "Public"]
    for r in rows:
        name = r[0]
        if any(k.lower() in name.lower() for k in keep):
            latest, prev = pct(r[latest_idx]), pct(r[prev_idx])
            delta = None if latest is None or prev is None else round(latest - prev, 2)
            delta_txt = f" ({'+' if delta>=0 else ''}{delta} pp)" if delta is not None else ""
            lines.append(f"{name}: {r[latest_idx]}{delta_txt}")
    return "\n".join(lines) if lines else table_to_text(table)

# -------- Telegram Handlers --------
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 Welcome to Market Analyzer Bot.\n"
        "Send: /stock <company name>\n"
        "Example: /stock RELIANCE or /stock KPI GREEN"
    )

async def cmd_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text("Usage: /stock <company name>")
        return
    query = " ".join(context.args).strip()
    try:
        slug, official_name = screener_search_slug(query)
        url = f"https://www.screener.in/company/{slug}/"
        soup = get_soup(url)
        summary = extract_kv_summary(soup)
        text = f"📊 {official_name}\n\n{summary}\n\nChoose a section:"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("📑 P&L", callback_data=f"pl|{slug}"),
             InlineKeyboardButton("📊 Balance Sheet", callback_data=f"bs|{slug}")],
            [InlineKeyboardButton("💵 Cash Flow", callback_data=f"cf|{slug}"),
             InlineKeyboardButton("📈 Ratios", callback_data=f"rt|{slug}")],
            [InlineKeyboardButton("🧑‍🤝‍🧑 Shareholding", callback_data=f"sh|{slug}")],
        ])
        await update.message.reply_text(text, reply_markup=kb)
    except Exception as e:
        await update.message.reply_text(f"⚠️ {e}")

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try: which, slug = query.data.split("|", 1)
    except: 
        await query.edit_message_text("Invalid selection."); return
    try:
        page = get_soup(f"https://www.screener.in/company/{slug}/consolidated/")
        if which == "pl":
            tbl = find_table_by_heading(page, r"Profit")
            txt = "📑 Profit & Loss\n\n" + (table_to_text(tbl) if tbl else "No data.")
        elif which == "bs":
            tbl = find_table_by_heading(page, r"Balance")
            txt = "📊 Balance Sheet\n\n" + (table_to_text(tbl) if tbl else "No data.")
        elif which == "cf":
            tbl = find_table_by_heading(page, r"Cash")
            txt = "💵 Cash Flow\n\n" + (table_to_text(tbl) if tbl else "No data.")
        elif which == "rt":
            tbl = find_table_by_heading(page, r"Ratios")
            txt = "📈 Ratios\n\n" + (table_to_text(tbl) if tbl else "No data.")
        elif which == "sh":
            tbl = find_table_by_heading(page, r"Shareholding")
            txt = "🧑‍🤝‍🧑 Shareholding\n\n" + (shareholding_with_changes(tbl) if tbl else "No data.")
        else:
            txt = "Unknown section."
    except Exception as e:
        txt = f"⚠️ {e}"
    await query.message.reply_text(txt)

# Register handlers
application.add_handler(CommandHandler("start", cmd_start))
application.add_handler(CommandHandler("stock", cmd_stock))
application.add_handler(CallbackQueryHandler(on_button))

# --- FastAPI routes ---
@app.post("/webhook/{token}")
async def telegram_webhook(token: str, request: Request):
    if token != BOT_TOKEN:
        return PlainTextResponse("Unauthorized", status_code=401)
    data = await request.json()
    update = Update.de_json(data, application.bot)
    await application.process_update(update)
    return {"ok": True}

@app.get("/")
async def root():
    return PlainTextResponse("OK")
      
