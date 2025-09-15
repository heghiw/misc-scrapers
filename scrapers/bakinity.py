# -*- coding: utf-8 -*-
"""
bakinity.biz | notebooks scraper (with rich logging + debug dumps)

What it does
------------
- Requests pages with SIZEN_1=20 and walks PAGEN_1=1..N until a page returns 0 cards
- Logs HTTP status, final URL, payload size
- Saves first page HTML to: bakinity_debug_page1.html  (for quick inspection)
- Logs how many elements each selector hits (cardsA/cardsB/titles)
- Extracts:
    nb_name, price_before_sale, price_current, is_on_sale, discount_text,
    brand, cpu, ram, storage, gpu, product_code, product_url
- Saves parquet only: bakinity_notebooks.parquet

Run
---
python bakinity.py
"""

import re
import os
import json
import time
import logging
from typing import List, Dict, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
import pandas as pd

# ------------- config -------------
BASE = "https://www.bakinity.biz"
CAT_PATH = "/catalog/computers/notebooks/"
SIZEN = 20               # items per page to force via querystring
PAUSE = 0.6              # politeness delay between pages
TIMEOUT = 40
SAVE_FIRST_PAGE_HTML = True  # write page 1 html to disk for debugging

HEADERS = {
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
    "upgrade-insecure-requests": "1",
    "cache-control": "no-cache",
    "pragma": "no-cache",
}

# ------------- logging -------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("bakinity_scraper")

# ------------- session -------------
session = requests.Session()
session.headers.update(HEADERS)


# ------------- helpers -------------
def build_page_url(page: int) -> str:
    if page <= 1:
        return f"{BASE}{CAT_PATH}?SIZEN_1={SIZEN}"
    return f"{BASE}{CAT_PATH}?SIZEN_1={SIZEN}&PAGEN_1={page}"


def fetch_soup(url: str, *, dump_path: Optional[str] = None) -> BeautifulSoup:
    r = session.get(url, timeout=TIMEOUT)
    log.info(f"HTTP {r.status_code} | final_url={r.url} | bytes={len(r.text)}")
    r.raise_for_status()
    if dump_path:
        with open(dump_path, "w", encoding="utf-8") as f:
            f.write(r.text)
        log.info(f"wrote debug html -> {dump_path}")
    return BeautifulSoup(r.text, "html.parser")


def parse_price_text(text: str) -> Optional[float]:
    if not text:
        return None
    t = text.replace("\xa0", " ")
    m = re.search(r"([\d\s]+(?:[.,]\d+)?)", t)
    if not m:
        return None
    try:
        return float(m.group(1).replace(" ", "").replace(",", "."))
    except ValueError:
        return None


# ------------- list page parser (with heavy logging) -------------
def parse_list_page(page: int) -> List[Dict]:
    url = build_page_url(page)
    dump = "bakinity_debug_page1.html" if SAVE_FIRST_PAGE_HTML and page == 1 else None
    soup = fetch_soup(url, dump_path=dump)

    # debug counts for common selectors
    cardsA = soup.select("div.list_item.item_wrap")
    cardsB = soup.select("div.catalog_item")  # another pattern sometimes used on Bitrix templates
    titles = soup.select("div.item-title a[href]")
    log.info(f"debug counts: cardsA={len(cardsA)} | cardsB={len(cardsB)} | titles={len(titles)}")

    # anchor-first approach (most reliable)
    anchors = titles
    if not anchors:
        # fallback: sometimes title is a span inside link, but anchor is still there
        anchors = soup.select("a.dark_link.js-notice-block__title[href]")
        log.info(f"fallback anchors: {len(anchors)}")

    items: List[Dict] = []

    for a in anchors:
        name = a.get_text(" ", strip=True)
        href = (a.get("href") or "").strip()
        if not href:
            continue
        product_url = urljoin(BASE, href)

        # find nearest card DIV to scan for price/specs
        card = a
        for _ in range(8):
            if card and card.name != "div":
                card = card.parent
            else:
                break
        if not card or card.name != "div":
            card = a.parent

        # price: try common containers first, otherwise any text with AZN/number on the card row
        price_current = None
        price_before = None

        price_el = (
            card.select_one(".price, .cost, .prices .price, .price_value, .price_value_block, .price_matrix_block")
            or card.find(
                lambda tag: tag.name in ["div", "span"]
                and tag.get_text(strip=True)
                and (("AZN" in tag.get_text()) or re.search(r"\d", tag.get_text()))
            )
        )
        if price_el:
            txt = price_el.get_text(" ", strip=True)
            # sometimes both old and new prices show near each other
            nums = []
            for m in re.finditer(r"([\d\s]+(?:[.,]\d+)?)", txt.replace("\xa0", " ")):
                try:
                    nums.append(float(m.group(1).replace(" ", "").replace(",", ".")))
                except Exception:
                    pass
            if nums:
                price_current = nums[-1]
                bigger = [n for n in nums[:-1] if n > price_current]
                price_before = max(bigger) if bigger else None

        # inline specs on the card
        kv = {}
        for row in card.select(".properties__item, .properties_item"):
            k = row.select_one(".properties__title, .properties_title")
            v = row.select_one(".properties__value, .properties_value, .darken.properties__item--inline")
            if k and v:
                kk = k.get_text(" ", strip=True)
                vv = v.get_text(" ", strip=True)
                if kk and vv:
                    kv[kk] = vv

        items.append({
            "nb_name": name,
            "price_current": price_current,
            "price_before_sale": price_before,
            "product_url": product_url,
            "specs_raw_json": json.dumps(kv, ensure_ascii=False),
        })

    return items


# ------------- normalize fields -------------
def normalize_specs(specs_json: str, name: Optional[str]) -> Dict:
    try:
        specs = json.loads(specs_json or "{}")
    except Exception:
        specs = {}

    def pick(keys: List[str]) -> Optional[str]:
        for k in keys:
            if k in specs and str(specs[k]).strip():
                return str(specs[k]).strip()
        return None

    # brand from name
    brand = None
    if name:
        m = re.search(r"\b(HP|Lenovo|Acer|ASUS|Dell|MSI|HUAWEI|Apple|Gigabyte|Xiaomi)\b", name, re.I)
        if m:
            brand = m.group(1)

    cpu = pick(["Тип процессора", "Код процессора", "CPU"])
    ram = pick(["Объем оперативной памяти", "RAM"])
    storage = pick(["Объем накопителя", "SSD", "HDD", "Storage"])
    gpu = pick(["Видеокарта", "Графика", "GPU"])
    product_code = pick(["Артикул", "Код товара", "Модель"])

    return {
        "brand": brand,
        "cpu": cpu,
        "ram": ram,
        "storage": storage,
        "gpu": gpu,
        "product_code": product_code,
    }


# ------------- crawl -------------
def scrape_all() -> pd.DataFrame:
    page = 1
    rows: List[Dict] = []
    while True:
        log.info(f"list page {page}: {build_page_url(page)}")
        try:
            batch = parse_list_page(page)
        except Exception as e:
            log.error(f"page {page} fetch/parse error: {e}")
            break

        log.info(f"  found {len(batch)} items on page {page}")
        if not batch:
            break

        rows.extend(batch)
        page += 1
        time.sleep(PAUSE)

    df = pd.DataFrame(rows)
    if df.empty:
        log.warning("no rows parsed — check bakinity_debug_page1.html and selector counts in logs.")
        return df

    # normalize columns
    norm = df.apply(lambda r: normalize_specs(r.get("specs_raw_json"), r.get("nb_name")), axis=1, result_type="expand")
    for col in ["brand", "cpu", "ram", "storage", "gpu", "product_code"]:
        df[col] = norm[col]

    # sale flags + discount
    b = pd.to_numeric(df.get("price_before_sale"), errors="coerce")
    c = pd.to_numeric(df.get("price_current"), errors="coerce")
    df["is_on_sale"] = b.notna() & c.notna() & (b > c)

    def disc(before, current):
        if pd.notna(before) and pd.notna(current) and before > current > 0:
            return f"-{round((1 - current / before) * 100)}%"
        return None

    df["discount_text"] = [disc(bb, cc) for bb, cc in zip(b, c)]

    # final schema
    cols = [
        "nb_name",
        "price_before_sale",
        "price_current",
        "is_on_sale",
        "discount_text",
        "brand",
        "cpu",
        "ram",
        "storage",
        "gpu",
        "product_code",
        "product_url",
    ]
    for col in cols:
        if col not in df.columns:
            df[col] = pd.NA

    return df[cols].copy()


# ------------- main -------------
if __name__ == "__main__":
    df = scrape_all()
    if not df.empty:
        out_path = "bakinity_notebooks.parquet"
        df.to_parquet(out_path, index=False)
        log.info(f"saved {out_path} ({len(df)} rows)")
        print(df.head(10))
        print("rows:", len(df))
    else:
        # We already logged guidance; also print a tiny hint to console
        print("No rows parsed. Open bakinity_debug_page1.html and check log counts for selectors.")
