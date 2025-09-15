# -*- coding: utf-8 -*-
# scrape_bakuelectronics_laptops.py

import csv, time, re, sys
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE = "https://www.bakuelectronics.az"
CATEGORY = f"{BASE}/catalog/noutbuklar-komputerler/noutbuklar/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126 Safari/537.36"
}

def soup_from(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    # prefer lxml but fall back gracefully
    try:
        return BeautifulSoup(r.text, "lxml")
    except Exception:
        return BeautifulSoup(r.text, "html.parser")

def parse_money(s):
    # find 1st number followed by ₼, convert to float
    m = re.search(r"(\d{1,4}(?:[.,]\d{2})?)\s*₼", s)
    if not m: 
        return None
    t = m.group(1).replace(" ", "").replace(",", ".")
    try:
        return float(t)
    except:
        return None

def find_last_page(soup):
    pages = []
    for a in soup.select("a[href*='?page=']"):
        m = re.search(r"[?&]page=(\d+)", a.get("href",""))
        if m:
            pages.append(int(m.group(1)))
    return max(pages) if pages else 1

def extract_card_prices(card):
    """Return (price_before_sale, price_current, discount_text)."""
    price_texts = []
    discount_text = ""
    for el in card.find_all(text=True):
        t = str(el).strip()
        if "₼" in t:
            price_texts.append(t)
        if ("ENDİRİM" in t) or ("Endirim" in t) or ("Onlayn" in t):
            # keep the first short badge-like text
            if len(t) <= 40 and not discount_text:
                discount_text = t

    money = [parse_money(x) for x in price_texts]
    money = [x for x in money if x is not None]

    price_before_sale = None
    price_current = None
    if len(money) >= 2:
        # usually old price appears before new price on these cards
        price_before_sale, price_current = money[-2], money[-1]
        if price_before_sale and price_current and price_before_sale < price_current:
            # if the “old” is smaller, treat it as a single-price card
            price_before_sale = None
    elif len(money) == 1:
        price_current = money[0]

    return price_before_sale, price_current, discount_text

def collect_listing_items(soup):
    """
    Pick real product anchors whose visible text starts with 'Notbuk'.
    """
    seen = set()
    items = []
    for a in soup.select("a[href*='/catalog/']"):
        title = a.get_text(strip=True)
        if not title or not title.startswith("Notbuk"):
            continue
        href = a.get("href","")
        if "/noutbuklar" not in href:
            continue

        url = urljoin(BASE, href)
        if url in seen:
            continue
        seen.add(url)

        # walk up a few parents to get the full product card
        card = a
        for _ in range(5):
            if not card or card.name in ("li","article","div","section"):
                # heuristic good enough for this site
                pass
            card = card.parent

        # if we walked too far, fallback one level
        card = a.parent if not hasattr(card, "find_all") else card

        price_before, price_current, discount_text = extract_card_prices(card)

        items.append({
            "nb_name": re.sub(r"\s+", " ", title),
            "product_url": url,
            "price_before_sale": price_before,
            "price_current": price_current,
            "discount_text": discount_text,
            "is_on_sale": bool(price_before and price_current and price_current < price_before),
        })
    return items

def parse_details(url):
    """
    Pull product_code and hardware specs from detail page.
    """
    try:
        s = soup_from(url)
    except Exception:
        return {}

    text_all = s.get_text(" ", strip=True)

    # product code (Məhsul kodu: XXXXX)
    m = re.search(r"M[əe]hsul kod[uı]:\s*([0-9A-Za-z\-\_/]+)", text_all, flags=re.I)
    product_code = m.group(1) if m else ""

    # generic KV scrape from features area
    spec_map = {}
    for node in s.select("li, tr"):
        t = re.sub(r"\s+", " ", node.get_text(" ", strip=True))
        if ":" in t:
            k, v = [x.strip() for x in t.split(":", 1)]
            if k and v and len(k) <= 60:
                spec_map[k] = v

    def pick(*keys):
        for k in keys:
            if k in spec_map:
                return spec_map[k]
        return ""

    hardware = {
        "brand": pick("Brend"),
        "cpu": pick("Prosessorun kodu", "Prosessor tipi", "Prosessor"),
        "ram": pick("Operativ yaddaş (RAM)", "Operativ yaddaş"),
        "storage": pick("Quraşdırılmış yaddaş (ROM)", "Daxili yaddaş", "Yaddaş həcmi"),
        "gpu": pick("Videokart modeli", "Videokart", "Qrafika"),
    }

    return {"product_code": product_code, **hardware}

def scrape_all(deep=True, delay=0.6):
    first = soup_from(CATEGORY)
    last = find_last_page(first)
    print(f"Found {last} pages")

    rows = []
    # page 1
    rows += collect_listing_items(first)

    # next pages
    for p in range(2, last + 1):
        s = soup_from(f"{CATEGORY}?page={p}")
        more = collect_listing_items(s)
        if not more:
            break
        rows += more
        time.sleep(delay)

    if deep:
        for r in rows:
            try:
                det = parse_details(r["product_url"])
                r.update(det)
                time.sleep(delay)
            except Exception:
                pass
    return rows

if __name__ == "__main__":
    deep = True  # always fetch hardware
    rows = scrape_all(deep=deep, delay=0.7)

    out = r"C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\bakuelectronics_laptops.csv"
    fieldnames = [
        "nb_name",
        "price_before_sale",
        "price_current",
        "is_on_sale",
        "discount_text",
        "brand","cpu","ram","storage","gpu",
        "product_code",
        "product_url",
    ]
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)
    print(f"Wrote {len(rows)} rows to {out}")
