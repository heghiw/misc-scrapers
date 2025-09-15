# -*- coding: utf-8 -*-
"""
division.az | noutbuki scraper (filter by real SKU on list; tolerant details)
schema:
  nb_name, price_before_sale, price_current, is_on_sale, discount_text,
  brand, cpu, ram, storage, gpu, product_code, product_url
"""

import re
import time
import json
import logging
from urllib.parse import urljoin, urlsplit, urlunsplit, parse_qsl, urlencode
from typing import List, Dict, Tuple, Optional

import requests
from bs4 import BeautifulSoup
import pandas as pd

BASE = "https://division.az"
START_URL = "https://division.az/catalog/noutbuki/?VIEW=SQUARES"

HEADERS = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "accept-language": "ru,az,en;q=0.9",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("division_scraper")

session = requests.Session()
session.headers.update(HEADERS)
TIMEOUT = 40
PAUSE = 0.7


def get_soup(url: str) -> BeautifulSoup:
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


def parse_price(text: str) -> Optional[float]:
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


def to_num(s):
    return pd.to_numeric(s, errors="coerce")


def parse_list_page(url: str) -> Tuple[List[Dict], Optional[str]]:
    soup = get_soup(url)
    items: List[Dict] = []

    for card in soup.select("div.item.product.sku"):
        prod_id = card.get("data-product-id")
        add_btn = card.select_one("a.addCart[data-id]")
        if not prod_id and not add_btn:
            name_probe = (card.select_one("a.name") or card.select_one(".productColText a"))
            if name_probe:
                log.info(f"skip non-sku card: {name_probe.get_text(strip=True)[:60]}")
            continue

        a = card.select_one("a.name") or card.select_one(".productColText a[href]")
        if not a:
            continue
        href = (a.get("href") or "").strip()
        if not href.startswith("/catalog/noutbuki/"):
            continue  

        name = a.get_text(strip=True)
        product_url = urljoin(BASE, href)

        price_current = None
        for sel in ["a.price.activated", "div.price.activated", ".price", ".productColText"]:
            el = card.select_one(sel)
            if el:
                v = parse_price(el.get_text(" ", strip=True))
                if v:
                    price_current = v
                    break

        items.append({
            "name": name,
            "price_current": price_current,
            "product_url": product_url,
            "source": "division.az",
        })

    
    next_a = soup.select_one("li.bx-pag-next a[href]")
    next_url = None
    if next_a:
        raw = urljoin(BASE, next_a["href"])
        u = urlsplit(raw)
        path = "/catalog/noutbuki/"
        q = dict(parse_qsl(u.query))
        q["VIEW"] = "SQUARES"
        if "PAGEN_1" not in q:
            q["PAGEN_1"] = "2"
        next_url = urlunsplit((u.scheme, u.netloc, path, urlencode(q, doseq=True), ""))

    return items, next_url


# nb details
def parse_specs_page(url: str) -> Dict:
    soup = get_soup(url)

    h1 = soup.select_one("h1")
    title = h1.get_text(strip=True) if h1 else None

    kv: Dict[str, str] = {}

    
    for row in soup.select("#elementProperties .stats tr, .elementProperties .stats tr"):
        tds = row.select("td")
        if not tds:
            continue
        key = row.select_one("td.name") or (tds[0] if len(tds) >= 1 else None)
        val = row.select_one("td.right") or (tds[1] if len(tds) >= 2 else None)
        if key and val:
            k = key.get_text(" ", strip=True)
            v = val.get_text(" ", strip=True)
            if k and v:
                kv[k] = v

    for block in soup.select("#elementProperties .propertyList .propertyTable, .elementProperties .propertyList .propertyTable"):
        k_el = block.select_one(".propertyName")
        v_el = block.select_one(".propertyValue")
        if k_el and v_el:
            k = k_el.get_text(" ", strip=True)
            v = v_el.get_text(" ", strip=True)
            if k and v:
                kv[k] = v

    text_blob = " | ".join([title or ""] + list(kv.values()))

    def pick(keys):
        for k in keys:
            if k in kv and kv[k].strip():
                return kv[k].strip()
        return None

    brand = pick(["Производитель", "Бренд", "Brand", "İstehsalçı"])
    if not brand and title:
        m = re.match(r"([A-Za-z]+)", title)
        if m: brand = m.group(1)

    cpu = pick(["Процессор", "CPU", "Processor", "Prosessor"]) or (
        re.search(r"(Intel|AMD)\s+[^\|]+", text_blob, re.I).group(0)
        if re.search(r"(Intel|AMD)\s+[^\|]+", text_blob, re.I) else None
    )
    ram = pick(["Оперативная память", "RAM", "Память ОЗУ", "Yaddaş (RAM)"]) or (
        re.search(r"(\d+)\s?GB\s?RAM|\b(\d+)\s?ГБ\b", text_blob, re.I).group(0)
        if re.search(r"(\d+)\s?GB\s?RAM|\b(\d+)\s?ГБ\b", text_blob, re.I) else None
    )
    storage = pick(["Накопитель", "Память", "Storage", "SSD", "HDD", "Daxili yaddaş"]) or (
        re.search(r"(\d+)\s?(GB|TB)\s?(SSD|HDD)?", text_blob, re.I).group(0)
        if re.search(r"(\d+)\s?(GB|TB)\s?(SSD|HDD)?", text_blob, re.I) else None
    )
    gpu = pick(["Видеокарта", "Графика", "GPU", "Video kart"]) or (
        re.search(r"(RTX|GTX|RX|UHD|Iris|Radeon|GeForce)[^\|,]*", text_blob, re.I).group(0)
        if re.search(r"(RTX|GTX|RX|UHD|Iris|Radeon|GeForce)[^\|,]*", text_blob, re.I) else None
    )

    #product code / SKU / MPN
    product_code = None
    for k in ["Код товара", "Артикул", "Модель", "Model", "Part Number", "PN", "PartNumber"]:
        if k in kv and kv[k].strip():
            product_code = kv[k].strip(); break
    if not product_code and title:
        m = re.search(r"\(([^)]+)\)\s*$", title)
        if m: product_code = m.group(1).strip()

    return {
        "title_detail": title,
        "brand": brand,
        "cpu": cpu,
        "ram": ram,
        "storage": storage,
        "gpu": gpu,
        "product_code": product_code,
        "specs_raw_json": json.dumps(kv, ensure_ascii=False),
    }


# cral
def scrape_division() -> List[Dict]:
    url = START_URL
    all_rows: List[Dict] = []
    page_idx = 1

    while url:
        log.info(f"listing page {page_idx}: {url}")
        rows, next_url = parse_list_page(url)
        log.info(f"found {len(rows)} items")

        for r in rows:
            try:
                det = parse_specs_page(r["product_url"])
                r.update(det)
            except Exception as e:
                log.warning(f"detail fail {r['product_url']} ({e})")
            all_rows.append(r)

        if not next_url or next_url == url:
            break
        url = next_url
        page_idx += 1
        time.sleep(PAUSE)

    return all_rows


# schema
if __name__ == "__main__":
    data = scrape_division()
    df = pd.DataFrame(data)

    if "title_detail" not in df.columns: df["title_detail"] = pd.NA
    if "name" not in df.columns: df["name"] = pd.NA

    df["nb_name"] = df["title_detail"].fillna(df["name"])

    df["price_current"] = to_num(df.get("price_current"))
    df["price_before_sale"] = to_num(df.get("price_before_sale"))

    df["is_on_sale"] = (
        df["price_before_sale"].notna()
        & df["price_current"].notna()
        & (df["price_before_sale"] > df["price_current"])
    )

    def disc(b, c):
        if pd.notna(b) and pd.notna(c) and b > c > 0:
            return f"-{round((1 - c / b) * 100)}%"
        return None

    df["discount_text"] = [disc(b, c) for b, c in zip(df["price_before_sale"], df["price_current"])]

    if "product_url" in df.columns:
        df = df.drop_duplicates(subset=["product_url"]).reset_index(drop=True)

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
        if c not in df.columns: df[c] = pd.NA

    final_df = df[cols].copy()
    final_df.to_parquet("division_laptops.parquet", index=False)

    print(final_df.head(10))
    print("rows:", len(final_df))
