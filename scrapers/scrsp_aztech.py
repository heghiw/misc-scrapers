#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
aztechshop.az notebooks scraper (fixed selectors)
- List: https://aztechshop.az/noutbuklar/?page=1  (pagination ?page=N)
- Output file is ALWAYS aztechshop_laptops.parquet
"""

import re, json, time, random, argparse, logging
from typing import Dict, List, Optional
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import pandas as pd
from urllib.parse import urljoin

BASE = "https://aztechshop.az"
LIST_URL = f"{BASE}/noutbuklar/"
OUT_FILE = "aztechshop_laptops.parquet"

# ---------- UA pool & brands ----------
UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
]
BRANDS = ["Lenovo","HP","Hewlett-Packard","Apple","Asus","Acer","MSI","Huawei","Dell",
          "Samsung","Microsoft","Xiaomi","Honor","Gigabyte","Razer"]
def ua(): return random.choice(UAS)

# ---------- logging ----------
def setup_logger(verbose=True):
    log = logging.getLogger("aztechshop")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    h = logging.StreamHandler(); h.setFormatter(fmt)
    h.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear(); log.addHandler(h)
    return log
log = setup_logger()

# ---------- helpers ----------
SPACE_RE = re.compile(r"\s+")
PRICE_RE = re.compile(r"([\d\.,\s]+)")
def t(x: str) -> str: return SPACE_RE.sub(" ", x).strip()

def parse_price(txt: str) -> Optional[float]:
    if not txt: return None
    m = PRICE_RE.search(txt.replace("\xa0"," "))
    if not m: return None
    num = m.group(1).replace("₼","").replace(" ", "")
    if num.count(",")==1 and "." not in num: num = num.replace(",", ".")
    else: num = num.replace(",", "")
    try: return float(num)
    except: return None

def guess_brand(name: str) -> Optional[str]:
    if not name: return None
    ln = name.lower()
    for b in BRANDS:
        if b.lower() in ln:
            return "HP" if b=="Hewlett-Packard" else b
    return None

# ---------- session & fetch ----------
def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "user-agent": ua(),
        "accept-language": "en;q=0.7,az;q=0.6,ru;q=0.5",
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "connection": "keep-alive",
        "upgrade-insecure-requests": "1",
        "referer": LIST_URL,
    })
    retry = Retry(
        total=5, connect=5, read=5, status=5,
        backoff_factor=1.3,
        status_forcelist=(401,403,404,408,429,500,502,503,504),
        allowed_methods=frozenset(["GET","HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=50, pool_maxsize=50)
    s.mount("https://", adapter); s.mount("http://", adapter)
    return s

def fetch(sess: requests.Session, url: str, referer: Optional[str] = None, timeout: int = 25) -> requests.Response:
    for i in range(6):
        try:
            if i: sess.headers["user-agent"] = ua()
            if referer: sess.headers["referer"] = referer
            r = sess.get(url, timeout=timeout)
            if r.status_code != 200:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            return r
        except Exception as e:
            wait = min(2 + 1.3*i, 10)
            log.warning(f"retry {i+1}/6: {url} | {e} | sleep {wait:.1f}s")
            time.sleep(wait)
    r = sess.get(url, timeout=timeout); r.raise_for_status(); return r

# ---------- list parsing ----------
def detect_max_page(soup: BeautifulSoup) -> int:
    nums = [int(a.get_text(strip=True)) for a in soup.select("ul.pagination a") if a.get_text(strip=True).isdigit()]
    return max(nums) if nums else 1

def find_cards(soup: BeautifulSoup) -> List:
    return soup.select("div.product-layout.product-grid")

def parse_list_card(card) -> Dict:
    a = card.select_one("a.product-thumb__name")
    name = t(a.get_text()) if a else None
    url = urljoin(BASE, a["href"]) if a and a.has_attr("href") else None

    old = card.select_one(".product-thumb__price .price-old, .price__old, del")
    new = card.select_one(".product-thumb__price .price-new, .product-thumb__price .price, .price__new, .price")
    price_before = parse_price(old.get_text()) if old else None
    price_current = parse_price(new.get_text()) if new else price_before
    if price_before is None and price_current is not None: price_before = price_current
    is_on_sale = bool(old and new)

    badge = card.select_one(".product-thumb__price .price-percent, .price-percent")
    discount_text = t(badge.get_text()) if badge else ""

    return {
        "nb_name": name,
        "price_before_sale": price_before,
        "price_current": price_current,
        "is_on_sale": is_on_sale,
        "discount_text": discount_text,
        "product_url": url,
        "brand": guess_brand(name or ""),
        "cpu": None, "ram": None, "storage": None, "gpu": None, "product_code": None
    }

# ---------- detail parsing ----------
def parse_detail(sess: requests.Session, url: str) -> Dict[str, Optional[str]]:
    r = fetch(sess, url, referer=LIST_URL, timeout=25)
    soup = BeautifulSoup(r.text, "lxml")

    raw: Dict[str, str] = {}

    # 1) primary layout: product-data__item / product-data_item
    for box in soup.select('div[class*="product-data__item"], div[class*="product-data_item"]'):
        k_el = box.select_one('[class*="item-div-title"]')
        v_el = box.select_one('[class*="item-div-text"]')
        if not k_el or not v_el: continue
        k = t(k_el.get_text()).strip(" :").lower()
        v = t(v_el.get_text())
        raw[k] = v

    # 2) fallback: table rows
    if not raw:
        for tr in soup.select("table tbody tr"):
            tds = tr.find_all(["th","td","div","span"])
            if len(tds) >= 2:
                k = t(tds[0].get_text()).strip(" :").lower()
                v = t(tds[1].get_text())
                if k and v: raw[k] = v

    # 3) JSON-LD fallback (brand/sku)
    brand_ld = sku_ld = None
    for s in soup.find_all("script", {"type":"application/ld+json"}):
        try:
            data = json.loads(s.string or "{}")
        except Exception:
            continue
        def dig(obj):
            nonlocal brand_ld, sku_ld
            if isinstance(obj, dict):
                if obj.get("@type") == "Product":
                    b = obj.get("brand")
                    if isinstance(b, dict): brand_ld = brand_ld or b.get("name")
                    elif isinstance(b, str): brand_ld = brand_ld or b
                    sku_ld = sku_ld or obj.get("sku") or obj.get("mpn")
                for v in obj.values(): dig(v)
            elif isinstance(obj, list):
                for v in obj: dig(v)
        dig(data)

    # helpers
    def find_any(*keys):
        for key in keys:
            for rk in list(raw.keys()):
                if key in rk:
                    return raw[rk]
        return None

    # Compose fields
    brand = find_any("brend","brand") or brand_ld
    product_code = find_any("p/n","pn","p-n","model") or sku_ld

    cpu = find_any("prosessor (cpu)","prosessor","processor")
    gpu = find_any("videokart","video kart","qrafika","gfx","qrafik cipset")

    ram_raw = find_any("ram","operativ")
    ram = None
    if ram_raw:
        m = re.search(r"(\d+)\s*[gG][bB]", ram_raw) or re.search(r"(\d+)", ram_raw)
        ram = f"{m.group(1)} GB" if m else ram_raw
        if re.search(r"DDR\d", ram_raw, re.I):
            d = re.search(r"(DDR\d)", ram_raw, re.I).group(1).upper()
            ram = f"{ram} {d}"

    stor_raw = find_any("ssd","yaddaş","yaddas","yigici","yığıcı","yigicinin hecmi","yigicinin novu")
    storage = None
    if stor_raw:
        m = re.search(r"(\d+\.?\d*)\s*(TB|GB|Gb)", stor_raw, re.I)
        if m:
            val, unit = m.group(1), m.group(2).upper()
            unit = "TB" if "TB" in unit else "GB"
            typ = "SSD" if re.search(r"SSD", stor_raw, re.I) else ("HDD" if re.search(r"HDD", stor_raw, re.I) else "")
            storage = f"{val} {unit}{' '+typ if typ else ''}"
        else:
            storage = stor_raw

    return {"brand": brand, "cpu": cpu, "ram": ram, "storage": storage, "gpu": gpu, "product_code": product_code}

# ---------- crawl ----------
def crawl(start:int, end:Optional[int], sess:requests.Session) -> List[Dict]:
    results, seen = [], set()
    r = fetch(sess, f"{LIST_URL}?page=1")
    soup = BeautifulSoup(r.text, "lxml")
    max_page = detect_max_page(soup)
    log.info(f"detected max pages: {max_page}")
    if end is None: end = max_page

    for p in range(max(1,start), min(end,max_page)+1):
        url = f"{LIST_URL}?page={p}"
        log.info(f"fetch page {p}: {url}")
        r = fetch(sess, url, referer=LIST_URL)
        soup = BeautifulSoup(r.text, "lxml")
        cards = find_cards(soup)
        log.info(f"  found {len(cards)} items on page {p}")

        for card in cards:
            row = parse_list_card(card)
            if not row["nb_name"] or not row["product_url"]: continue
            if row["product_url"] in seen: continue
            seen.add(row["product_url"])

            det = parse_detail(sess, row["product_url"])
            for k in ["brand","cpu","ram","storage","gpu","product_code"]:
                row[k] = det.get(k) or row.get(k)

            results.append(row)
            time.sleep(0.3)
    return results

# ---------- CLI ----------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    global log
    log = setup_logger(args.verbose)

    sess = new_session()
    data = crawl(args.start, args.end, sess)

    df = pd.DataFrame(data, columns=[
        "nb_name","price_before_sale","price_current","is_on_sale",
        "discount_text","brand","cpu","ram","storage","gpu","product_code","product_url"
    ])

    # normalize
    def norm_ram(x):
        if not isinstance(x,str): return x
        m = re.search(r"(\d+)\s*GB", x, re.I)
        return f"{m.group(1)} GB" if m else x
    def norm_storage(x):
        if not isinstance(x,str): return x
        m = re.search(r"(\d+\.?\d*)\s*(TB|GB)", x, re.I)
        if not m: return x
        val, unit = m.group(1), m.group(2).upper()
        typ = "SSD" if "SSD" in x.upper() else ("HDD" if "HDD" in x.upper() else "")
        return f"{val} {unit}{' '+typ if typ else ''}"

    df["ram"] = df["ram"].map(norm_ram)
    df["storage"] = df["storage"].map(norm_storage)

    df = df.drop_duplicates(subset=["product_url"]).reset_index(drop=True)
    df.to_parquet(OUT_FILE, index=False)
    log.info(f"saved {len(df)} rows -> {OUT_FILE}")

if __name__ == "__main__":
    main()
