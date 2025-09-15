#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
almali.az notebooks scraper
- pagination: https://almali.az/product-category/noutbuklar-pc/notebooks[/page/N/]
- list: name, url, price_before_sale, price_current, discount_text
- detail: table mapping -> brand, cpu, ram, storage, gpu, product_code (+color optional)
usage:
    python almali_az.py --start 1 --end 5 --verbose
    # výstup se vždy uloží jako almali_laptops.parquet
"""

import re
import time
import argparse
import logging
import random
from typing import Dict, List, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import pandas as pd
from urllib.parse import urljoin

BASE = "https://almali.az"
LIST_URL = f"{BASE}/product-category/noutbuklar-pc/notebooks/"
OUT_FILE = "almali_laptops.parquet"

UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
]

def random_ua():
    return random.choice(UAS)

# ---------- logging ----------
def setup_logger(verbose: bool = True) -> logging.Logger:
    logger = logging.getLogger("almali")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    sh.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    logger.addHandler(sh)
    return logger

log = setup_logger()

# ---------- helpers ----------
_price_re = re.compile(r"([\d\.,]+)")
space_re = re.compile(r"\s+")

def clean_text(x: str) -> str:
    return space_re.sub(" ", x).strip()

def parse_price(txt: str) -> Optional[float]:
    if not txt:
        return None
    m = _price_re.search(txt.replace("\xa0", " "))
    if not m:
        return None
    num = m.group(1)
    num = num.replace(" ", "").replace("₼", "")
    if num.count(",") == 1 and num.count(".") == 0:
        num = num.replace(",", ".")
    elif num.count(",") > 1 and "." not in num:
        i = num.rfind(",")
        num = num[:i].replace(",", "") + "." + num[i+1:]
    else:
        num = num.replace(",", "")
    try:
        return float(num)
    except ValueError:
        return None

def guess_brand(name: str) -> Optional[str]:
    brands = ["Lenovo","HP","Hewlett-Packard","Apple","Asus","Acer","MSI",
              "Huawei","Dell","Samsung","Microsoft","Xiaomi","Honor"]
    for b in brands:
        if name.lower().startswith(b.lower()):
            return "HP" if b == "Hewlett-Packard" else b
    return name.split()[0] if name else None

def get_max_page(soup: BeautifulSoup) -> int:
    nav = soup.select_one("nav.woocommerce-pagination ul.page-numbers")
    if not nav:
        return 1
    nums = [int(a.get_text(strip=True)) for a in nav.select("a.page-numbers") if a.get_text(strip=True).isdigit()]
    return max(nums) if nums else 1

KEY_MAP = {
    "model": "product_code",
    "cpu": "cpu",
    "ram": "ram",
    "sax": "storage",
    "qrafika": "gpu",
    "rəng": "color",
    "ekran ölçüsü": "display_size",
    "ekran növü": "display_type",
}

def normalize_key(k: str) -> str:
    k = clean_text(k).lower()
    for a, b in {"ö":"o","ü":"u","ə":"e","ı":"i","ş":"s","ç":"c","ğ":"g"}.items():
        k = k.replace(a, b)
    return k

# ---------- network ----------
def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "user-agent": random_ua(),
        "accept-language": "en;q=0.7,az;q=0.6,ru;q=0.5,cs;q=0.4",
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "connection": "keep-alive",
        "upgrade-insecure-requests": "1",
    })
    retry = Retry(
        total=5, connect=5, read=5, status=5,
        backoff_factor=1.5,
        status_forcelist=(429,500,502,503,504),
        allowed_methods=frozenset(["GET","HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=50, pool_maxsize=50)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    return s

def fetch(session: requests.Session, url: str, timeout: int = 25) -> requests.Response:
    for attempt in range(6):
        try:
            if attempt > 0:
                session.headers["user-agent"] = random_ua()
            r = session.get(url, timeout=timeout)
            if r.status_code in (429,500,502,503,504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            return r
        except Exception as e:
            wait = min(2 + attempt*1.5, 10)
            log.warning(f"retry {attempt+1}/6 after error on {url}: {e} | sleep {wait:.1f}s")
            time.sleep(wait)
    r = session.get(url, timeout=timeout)
    r.raise_for_status()
    return r

# ---------- parsing ----------
def parse_list_card(card) -> Dict:
    a = card.select_one("h3.wd-entities-title a")
    nb_name = clean_text(a.get_text()) if a else None
    product_url = urljoin(BASE, a["href"]) if a and a.has_attr("href") else None

    price_wrap = card.select_one("span.price")
    price_before = price_current = None
    is_on_sale = False
    if price_wrap:
        del_price = price_wrap.select_one("del .woocommerce-Price-amount, del span.amount")
        ins_price = price_wrap.select_one("ins .woocommerce-Price-amount, ins span.amount")
        single = price_wrap.select_one(".woocommerce-Price-amount, span.amount")
        if del_price and ins_price:
            price_before = parse_price(del_price.get_text())
            price_current = parse_price(ins_price.get_text())
            is_on_sale = True
        else:
            price_current = parse_price(single.get_text()) if single else None
            price_before = price_current

    badge = card.select_one(".onsale, .wd-badge")
    discount_text = clean_text(badge.get_text()) if badge else ""

    return {
        "nb_name": nb_name,
        "price_before_sale": price_before,
        "price_current": price_current,
        "is_on_sale": bool(is_on_sale),
        "discount_text": discount_text,
        "product_url": product_url,
        "brand": None, "cpu": None, "ram": None, "storage": None,
        "gpu": None, "product_code": None
    }

def parse_detail(session: requests.Session, url: str) -> Dict[str, Optional[str]]:
    try:
        r = fetch(session, url, timeout=25)
    except Exception as e:
        log.warning(f"detail fail: {url} | {e}")
        return {}
    soup = BeautifulSoup(r.text, "lxml")
    data = {}
    for tr in soup.select("table tbody tr"):
        tds = tr.find_all("td")
        if len(tds) >= 2:
            k = normalize_key(tds[0].get_text())
            v = clean_text(tds[1].get_text())
            data[k] = v
    mapped = {}
    for k, v in data.items():
        nk = KEY_MAP.get(k)
        if not nk:
            for kk, vv in KEY_MAP.items():
                if kk in k:
                    nk = vv
                    break
        if nk:
            mapped[nk] = v
    return mapped

def discover_cards(soup: BeautifulSoup) -> List:
    return soup.select("div.wd-product.product-grid-item, div.product-grid-item")

# ---------- main crawl ----------
def crawl(start: int, end: Optional[int], session: requests.Session) -> List[Dict]:
    results = []
    log.info(f"list page 1: {LIST_URL}")
    r = fetch(session, LIST_URL)
    soup = BeautifulSoup(r.text, "lxml")
    max_page = get_max_page(soup)
    log.info(f"detected max pages: {max_page}")
    if end is None: end = max_page

    for p in range(max(1, start), min(end, max_page) + 1):
        url = LIST_URL if p == 1 else f"{LIST_URL}page/{p}/"
        log.info(f"fetch page {p}: {url}")
        r = fetch(session, url)
        soup = BeautifulSoup(r.text, "lxml")
        cards = discover_cards(soup)
        log.info(f"  found {len(cards)} items on page {p}")
        for card in cards:
            row = parse_list_card(card)
            if not row["nb_name"] or not row["product_url"]:
                continue
            row["brand"] = guess_brand(row["nb_name"] or "")
            det = parse_detail(session, row["product_url"])
            row.update({k: det.get(k, row.get(k)) for k in ["cpu","ram","storage","gpu","product_code"]})
            results.append(row)
            time.sleep(0.5)  # small delay between details
    return results

# ---------- cli ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    global log
    log = setup_logger(verbose=args.verbose)

    sess = new_session()
    data = crawl(args.start, args.end, sess)

    df = pd.DataFrame(data, columns=[
        "nb_name","price_before_sale","price_current","is_on_sale",
        "discount_text","brand","cpu","ram","storage","gpu",
        "product_code","product_url"
    ])

    def norm_ram(x):
        if not isinstance(x, str): return x
        m = re.search(r"(\d+)\s*GB", x, re.I)
        return f"{m.group(1)} GB" if m else x
    def norm_storage(x):
        if not isinstance(x, str): return x
        m = re.search(r"(\d+\.?\d*)\s*(TB|GB)\s*(SSD|HDD)?", x, re.I)
        if not m: return x
        val, unit, typ = m.group(1), m.group(2).upper(), (m.group(3) or "").upper()
        return f"{val} {unit}{' '+typ if typ else ''}"

    df["ram"] = df["ram"].map(norm_ram)
    df["storage"] = df["storage"].map(norm_storage)

    df.to_parquet(OUT_FILE, index=False)
    log.info(f"saved {len(df)} rows -> {OUT_FILE}")

if __name__ == "__main__":
    main()
