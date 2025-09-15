# -*- coding: utf-8 -*-
"""
deltastore.az | noutbuklar scraper
schema:
  nb_name, price_before_sale, price_current, is_on_sale, discount_text,
  brand, cpu, ram, storage, gpu, product_code, product_url
"""

import re
import time
import json
import logging
from urllib.parse import urljoin
from typing import List, Dict, Optional, Tuple

import requests
from bs4 import BeautifulSoup
import pandas as pd


BASE = "https://deltastore.az"
START = "https://deltastore.az/noutbuklar"
RECORD_SIZE = 20  # you can change if needed
PAUSE = 0.6
TIMEOUT = 40

HEADERS = {
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    ),
    "accept-language": "az,ru,en;q=0.9",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("deltastore_scraper")

session = requests.Session()
session.headers.update(HEADERS)


# -------- helpers
def fetch_soup(url: str) -> BeautifulSoup:
    for attempt in range(3):
        try:
            r = session.get(url, timeout=TIMEOUT)
            r.raise_for_status()
            return BeautifulSoup(r.text, "html.parser")
        except Exception as e:
            wait = 1.5 * (attempt + 1)
            log.warning(f"fetch fail {url} ({e}); retry {wait:.1f}s")
            time.sleep(wait)
    raise RuntimeError(f"failed to fetch {url}")


def to_num(x):
    return pd.to_numeric(x, errors="coerce")


def parse_price_text(text: str) -> Optional[float]:
    if not text:
        return None
    t = text.replace("\xa0", " ")
    m = re.search(r"([\d\s]+(?:[.,]\d+)?)", t)
    if not m:
        return None
    num = m.group(1).replace(" ", "").replace(",", ".")
    try:
        return float(num)
    except ValueError:
        return None


# -------- list page
def parse_list_page(page_no: int) -> Tuple[List[Dict], bool]:
    """
    returns (items, has_more)
    items: dicts with name, product_url, price_current/price_before_sale if visible
    """
    url = START if page_no == 1 else f"{START}?pageNo={page_no}&recordSize={RECORD_SIZE}"
    log.info(f"list page {page_no}: {url}")
    soup = fetch_soup(url)

    # product anchors appear as /az/product/... (sometimes /en/ or no locale)
    anchors = soup.select('a[href*="/product/"]')
    # dedup hrefs while preserving order
    seen = set()
    product_links = []
    for a in anchors:
        href = a.get("href", "").strip()
        if not href or "/product/" not in href:
            continue
        # skip "breadcrumb" or repeated overlay link duplicates by url set
        abs_url = urljoin(BASE, href)
        if abs_url in seen:
            continue
        seen.add(abs_url)
        product_links.append((a, abs_url))

    items: List[Dict] = []

    for a, abs_url in product_links:
        # name text from anchor (fallback to title inside)
        name = a.get_text(" ", strip=True)
        if not name:
            # try a child span/p inside
            inner = a.select_one("span, p, h3, h2")
            name = inner.get_text(" ", strip=True) if inner else None

        # walk up to a sensible card container and sniff prices within
        card = a
        for _ in range(5):
            if card and card.name != "div":
                card = card.parent
            else:
                break
        if not card or card.name != "div":
            card = a.parent

        # current price: search nearby text containing ₼ or digits
        price_current = None
        price_before = None

        # gather candidate texts from siblings/descendants in the card
        texts = []
        # current price often in a <div> or <p> close to anchor
        for sel in ["div", "p", "span"]:
            for el in card.select(sel):
                t = el.get_text(" ", strip=True)
                if t:
                    texts.append(t)
        # try to find two numbers: an "old" (struck/grey) and a current
        # site uses one price usually; if two are present, first is old
        numbers = [parse_price_text(t) for t in texts if parse_price_text(t)]
        if numbers:
            # heuristic: take the last as current (usually displayed prominently)
            price_current = numbers[-1]
            if len(numbers) > 1:
                price_before = numbers[-2] if numbers[-2] and numbers[-2] > price_current else None

        items.append(
            {
                "name": name,
                "price_current": price_current,
                "price_before_sale": price_before,
                "product_url": abs_url,
            }
        )

    has_more = len(items) > 0
    return items, has_more


# -------- detail page
def parse_detail(url: str) -> Dict:
    """
    Parses the specification block (ul>li with <strong>CPU:</strong> value)
    Fills brand/cpu/ram/storage/gpu plus product_code (P/N line).
    """
    soup = fetch_soup(url)

    # title for nb_name
    h1 = soup.select_one("h1")
    title = h1.get_text(" ", strip=True) if h1 else None

    # spec list – li items with <strong>Label:</strong>
    specs: Dict[str, str] = {}
    for li in soup.select("ul li"):
        label_el = li.select_one("strong")
        if not label_el:
            continue
        key = label_el.get_text(" ", strip=True).strip(" :：")
        # remove the strong from li to get the value text
        label_el.extract()
        val = li.get_text(" ", strip=True)
        if key and val:
            specs[key] = val

    # normalize fields
    text_blob = " | ".join([title or ""] + list(specs.values()))

    def pick(keys: List[str]) -> Optional[str]:
        for k in keys:
            if k in specs and specs[k].strip():
                return specs[k].strip()
        return None

    brand = None
    if title:
        m = re.match(r"([A-Za-z]+)", title)
        if m:
            brand = m.group(1)

    cpu = pick(["CPU", "Cpu", "Processor", "Prosessor"]) or (
        re.search(r"(Intel|AMD)\s+[^\|]+", text_blob, re.I).group(0)
        if re.search(r"(Intel|AMD)\s+[^\|]+", text_blob, re.I) else None
    )
    ram = pick(["RAM", "Ram", "Yaddaş (RAM)", "Оперативная память"])
    storage = pick(["SSD", "HDD", "Storage", "Daxili yaddaş"])
    gpu = pick(["GFX", "GPU", "Video", "Graphics", "Видеокарта"])

    product_code = pick(["P/N", "PN", "Part Number", "Model"])

    return {
        "title_detail": title,
        "brand": brand,
        "cpu": cpu,
        "ram": ram,
        "storage": storage,
        "gpu": gpu,
        "product_code": product_code,
        "specs_raw_json": json.dumps(specs, ensure_ascii=False),
    }


# -------- crawl
def scrape_all() -> List[Dict]:
    all_rows: List[Dict] = []
    page = 1
    while True:
        rows, has_more = parse_list_page(page)
        if not has_more:
            break
        log.info(f"  items on page {page}: {len(rows)}")
        for r in rows:
            try:
                det = parse_detail(r["product_url"])
                r.update(det)
            except Exception as e:
                log.warning(f"detail fail {r['product_url']} ({e})")
            all_rows.append(r)
        page += 1
        time.sleep(PAUSE)
    return all_rows


# -------- main (shape to schema + parquet)
if __name__ == "__main__":
    data = scrape_all()
    df = pd.DataFrame(data)

    # nb_name
    if "title_detail" not in df.columns:
        df["title_detail"] = pd.NA
    if "name" not in df.columns:
        df["name"] = pd.NA
    df["nb_name"] = df["title_detail"].fillna(df["name"])

    # prices
    df["price_current"] = to_num(df.get("price_current"))
    df["price_before_sale"] = to_num(df.get("price_before_sale"))

    # sale flags + discount text
    df["is_on_sale"] = (
        df["price_before_sale"].notna()
        & df["price_current"].notna()
        & (df["price_before_sale"] > df["price_current"])
    )

    def disc(before, current):
        if pd.notna(before) and pd.notna(current) and before > current > 0:
            return f"-{round((1 - current / before) * 100)}%"
        return None

    df["discount_text"] = [disc(b, c) for b, c in zip(df["price_before_sale"], df["price_current"])]

    # final order + fill missing cols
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
    for c in cols:
        if c not in df.columns:
            df[c] = pd.NA
    final_df = df[cols].copy()

    # save parquet only
    out_path = "deltastore_laptops.parquet"
    final_df.to_parquet(out_path, index=False)

    print(final_df.head(10))
    print("rows:", len(final_df))
