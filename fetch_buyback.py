import os
import json
import re
import requests
from bs4 import BeautifulSoup
from datetime import datetime, date
import yfinance as yf

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
CACHE_FILE = "sent_buybacks.json"
DATA_FILE = "buyback_data.json"

def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return []
    return []

def save_cache(data):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def send_telegram_message(message):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Error: Telegram credentials missing!")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True
    }
    try:
        res = requests.post(url, json=payload, timeout=15)
        return res.status_code == 200
    except Exception as e:
        print(f"Telegram send error: {e}")
        return False

def is_upcoming_or_active(close_date_str, record_date_str):
    today = date.today()
    for d_str in [close_date_str, record_date_str]:
        if not d_str or d_str.strip() in ["-", "", "TBA", "N/A", "Announced"]:
            return True
        cleaned = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', d_str.strip())
        for fmt in ("%b %d, %Y", "%d %b %Y", "%d %B %Y", "%B %d, %Y", "%d-%m-%Y", "%Y-%m-%d", "%d-%b-%Y"):
            try:
                parsed_date = datetime.strptime(cleaned, fmt).date()
                return parsed_date >= today
            except ValueError:
                continue
    return True

def get_stock_info_from_yf(company_name):
    """Yahoo Finance থেকে বর্তমান দাম (CMP) এবং আনুমানিক Buyback % হিসাবের জন্য Total Shares নেওয়ার চেষ্টা করে"""
    try:
        clean_name = re.sub(r'\b(Limited|Ltd\.?|India|Holdings|Corp\.?)\b', '', company_name, flags=re.IGNORECASE).strip()
        search_url = f"https://query2.finance.yahoo.com/v1/finance/search?q={clean_name}&quotesCount=3"
        headers = {"User-Agent": "Mozilla/5.0"}
        res = requests.get(search_url, headers=headers, timeout=10).json()
        
        symbol = None
        for q in res.get("quotes", []):
            sym = q.get("symbol", "")
            if sym.endswith(".NS") or sym.endswith(".BO"):
                symbol = sym
                break
        
        if symbol:
            ticker = yf.Ticker(symbol)
            info = ticker.info
            cmp = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
            shares = info.get("sharesOutstanding")
            return symbol.replace(".NS", "").replace(".BO", ""), cmp, shares
    except Exception as e:
        print(f"YF Error for {company_name}: {e}")
    return None, None, None

def fetch_from_chittorgarh():
    url = "https://www.chittorgarh.com/report/buyback-in-india-list-buyback-offers-calendar/82/"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    buybacks = []
    try:
        res = requests.get(url, headers=headers, timeout=20)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "html.parser")
        table = soup.find("table", class_="table")
        if not table:
            return []
        rows = table.find("tbody").find_all("tr") if table.find("tbody") else table.find_all("tr")[1:]
        for row in rows:
            cols = [td.get_text(" ", strip=True) for td in row.find_all("td")]
            if len(cols) >= 5:
                company = cols[0]
                record_date = cols[1]
                open_date = cols[2]
                close_date = cols[3]
                price = cols[4]
                size = cols[5] if len(cols) > 5 else "N/A"
                bb_type = cols[6] if len(cols) > 6 else "Tender/Open"
                if is_upcoming_or_active(close_date, record_date):
                    buybacks.append({
                        "company": company,
                        "record_date": record_date or "TBA",
                        "open_date": open_date or "TBA",
                        "close_date": close_date or "TBA",
                        "price": price,
                        "size": size,
                        "type": bb_type,
                        "source": "Chittorgarh"
                    })
    except Exception as e:
        print(f"Chittorgarh error: {e}")
    return buybacks

def fetch_from_nse():
    """Chittorgarh কাজ না করলে NSE India Corporate Actions API থেকে ফলব্যাক ডেটা"""
    buybacks = []
    session = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept": "application/json",
        "Referer": "https://www.nseindia.com/"
    }
    try:
        session.get("https://www.nseindia.com", headers=headers, timeout=10)
        api_url = "https://www.nseindia.com/api/corporates-corporateActions?index=equities"
        res = session.get(api_url, headers=headers, timeout=15)
        if res.status_code == 200:
            for item in res.json():
                subject = item.get("subject", "")
                if "buyback" in subject.lower() or "buy back" in subject.lower():
                    rec_date = item.get("recDate", "TBA")
                    if is_upcoming_or_active("", rec_date):
                        buybacks.append({
                            "company": item.get("comp", item.get("symbol", "")),
                            "record_date": rec_date,
                            "open_date": "TBA",
                            "close_date": "TBA",
                            "price": subject,
                            "size": "Check Announcement",
                            "type": "Tender/Open",
                            "source": "NSE India"
                        })
    except Exception as e:
        print(f"NSE fallback error: {e}")
    return buybacks

def main():
    sent_cache = load_cache()
    is_first_run = len(sent_cache) == 0

    buybacks = fetch_from_chittorgarh()
    if not buybacks:
        print("Trying NSE fallback...")
        buybacks = fetch_from_nse()

    display_list = []
    new_alerts = 0
    for bb in buybacks:
        ticker_sym, cmp_val, total_shares = get_stock_info_from_yf(bb["company"])
        cmp_text = f"₹{cmp_val:,.2f}" if cmp_val else "N/A"
        
        bb_pct_text = "PDF চেক করুন"
        try:
            price_num = float(re.sub(r'[^\d.]', '', bb["price"]))
            size_match = re.search(r'([\d,.]+)', bb["size"])
            if price_num > 0 and size_match and total_shares:
                size_val = float(size_match.group(1).replace(",", ""))
                if "cr" in bb["size"].lower():
                    bb_shares = (size_val * 10_000_000) / price_num
                    pct = (bb_shares / total_shares) * 100
                    bb_pct_text = f"~{pct:.2f}%"
        except Exception:
            pass

        screener_link = f"https://www.screener.in/company/{ticker_sym}/" if ticker_sym else "https://www.screener.in/"

        display_list.append({
            "company": bb["company"],
            "type": bb["type"],
            "price": bb["price"],
            "cmp": cmp_text,
            "size": bb["size"],
            "buyback_pct": bb_pct_text,
            "record_date": bb["record_date"],
            "open_date": bb["open_date"],
            "close_date": bb["close_date"],
            "screener_link": screener_link,
            "source": bb["source"]
        })

        uid = f"{bb['company']}_{bb['record_date']}_{bb['price']}".replace(" ", "")
        if uid not in sent_cache:
            tag = "📌 <b>চলমান/আসন্ন বাইব্যাক</b>" if is_first_run else "🚨 <b>নতুন বাইব্যাক অ্যালার্ট!</b>"

            msg = (
                f"{tag}\n\n"
                f"🏢 <b>Stock:</b> {bb['company']}\n"
                f"📊 <b>Buyback %:</b> {bb_pct_text}\n"
                f"🔄 <b>Type:</b> {bb['type']}\n"
                f"💵 <b>Pre-Record/CMP:</b> {cmp_text}\n"
                f"💰 <b>Buyback Price:</b> {bb['price']}\n"
                f"📦 <b>Buyback Size:</b> {bb['size']}\n"
                f"📅 <b>Record Date:</b> {bb['record_date']}\n"
                f"🗓️ <b>Offer Period:</b> {bb['open_date']} - {bb['close_date']}\n\n"
                f"👥 <b>Small Shareholder Holding:</b> Screener-এ দেখুন\n"
                f"🔗 <a href='{screener_link}'>Screener.in (Shareholding)</a>\n"
                f"🌐 <i>Source: {bb['source']}</i>"
            )
            if send_telegram_message(msg):
                sent_cache.append(uid)
                new_alerts += 1

    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump({
            "updated_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
            "buybacks": display_list
        }, f, indent=2, ensure_ascii=False)

    if len(sent_cache) > 200:
        sent_cache = sent_cache[-200:]
    save_cache(sent_cache)
    print(f"Done. Sent {new_alerts} alerts.")

if __name__ == "__main__":
    main()
