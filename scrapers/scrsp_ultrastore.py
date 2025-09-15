#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
ultrastore.az notebooks scraper (fixed mapping/composition)
usage:
  python ultrastore_az.py --start 1 --end 3 --verbose
output:
  ultrastore_laptops.parquet
"""

import re, time, random, argparse, logging
from typing import Dict, List, Optional
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import pandas as pd
from urllib.parse import urljoin

BASE = "https://ultrastore.az"
LIST_URL = f"{BASE}/elektronika-az/noutbuklar_ve_plansetler-az/noutbuklar-az/"
OUT_FILE = "ultrastore_laptops.parquet"

# ---------------- UA + logging ----------------
UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:124.0) Gecko/20100101 Firefox/124.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Safari/605.1.15",
]
def ua(): return random.choice(UAS)

def setup_logger(verbose=True):
    log = logging.getLogger("ultrastore")
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
    h = logging.StreamHandler(); h.setFormatter(fmt)
    h.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.handlers.clear(); log.addHandler(h)
    return log
log = setup_logger()

# ---------------- helpers ----------------
SPACE_RE = re.compile(r"\s+")
PRICE_RE = re.compile(r"([\d\.,\s]+)")

def t(x: str) -> str:
    return SPACE_RE.sub(" ", x).strip()

def norm_key(k: str) -> str:
    k = t(k).lower()
    for a,b in {"ö":"o","ü":"u","ə":"e","ı":"i","ş":"s","ç":"c","ğ":"g"}.items():
        k = k.replace(a,b)
    return k

def parse_price(txt: str) -> Optional[float]:
    if not txt: return None
    m = PRICE_RE.search(txt.replace("\xa0"," "))
    if not m: return None
    num = m.group(1).replace("₼","").replace(" ","")
    if num.count(",")==1 and "." not in num: num = num.replace(",", ".")
    else: num = num.replace(",", "")
    try: return float(num)
    except: return None

BRANDS = ["Lenovo","HP","Hewlett-Packard","Apple","Asus","Acer","MSI",
          "Huawei","Dell","Samsung","Microsoft","Xiaomi","Honor","Gigabyte","Razer"]

def guess_brand(name: str) -> Optional[str]:
    if not name: return None
    lname = name.lower()
    for b in BRANDS:
        if b.lower() in lname:
            return "HP" if b=="Hewlett-Packard" else b
    return None

# label -> canonical key (raw)
KEY_MAP = {
    # cpu
    "prosessorun novu": "cpu_family",
    "prosessor novu": "cpu_family",
    "prosessor": "cpu_family",
    "prosessorun kodu": "cpu_code",
    "prosessorun tezliyi": "cpu_freq",
    # ram
    "operativ yaddasin hecmi": "ram_size",
    "operativ yaddasin hecmi (ram)": "ram_size",
    "operativ yaddasin novu": "ram_type",
    "yaddasin novu": "ram_type",   # sometimes used this way
    # storage
    "yigicinin novu": "drive_type",
    "yigicinin hecm": "drive_size",
    "yigicinin hecmi": "drive_size",
    # gpu
    "qrafik kontrollerin novu": "gpu_kind",
    "videoyaddasin hecmi": "vram_size",
    "video yaddasin hecmi": "vram_size",
    "qrafik cipsetin istehsalçisi": "gpu_vendor",
    "qrafik cipsetin istehsalchisi": "gpu_vendor",
    "qrafik cipset": "gpu_chip",
    "videokart": "gpu_chip",
    "video kart": "gpu_chip",
    "qrafika": "gpu_chip",
    # product code / sku
    "mehsul kodu": "product_code",
    "model": "product_code",
}

def new_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "user-agent": ua(),
        "accept-language": "en;q=0.7,az;q=0.6,ru;q=0.5,cs;q=0.4",
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "connection": "keep-alive",
        "upgrade-insecure-requests": "1",
    })
    retry = Retry(total=5, connect=5, read=5, status=5,
                  backoff_factor=1.3,
                  status_forcelist=(429,500,502,503,504),
                  allowed_methods=frozenset(["GET","HEAD"]),
                  raise_on_status=False)
    adapter = HTTPAdapter(max_retries=retry, pool_connections=50, pool_maxsize=50)
    s.mount("https://", adapter); s.mount("http://", adapter)
    return s

def fetch(sess: requests.Session, url: str, timeout: int = 25) -> requests.Response:
    for i in range(6):
        try:
            if i: sess.headers["user-agent"] = ua()
            r = sess.get(url, timeout=timeout)
            if r.status_code in (429,500,502,503,504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            return r
        except Exception as e:
            wait = min(2 + 1.3*i, 9)
            log.warning(f"retry {i+1}/6: {url} | {e} | sleep {wait:.1f}s")
            time.sleep(wait)
    r = sess.get(url, timeout=timeout); r.raise_for_status(); return r

# ---------------- parsing ----------------
def find_cards(soup: BeautifulSoup) -> List:
    return soup.select("ul.products__list li, div.products__item, li.products__item")

def detect_max_page(soup: BeautifulSoup) -> int:
    nums = [int(a.get_text(strip=True)) for a in soup.select("ul.pagination a") if a.get_text(strip=True).isdigit()]
    return max(nums) if nums else 1

def parse_list_card(li) -> Dict:
    a = li.select_one("a.products__item-title")
    name = t(a.get_text()) if a else None
    url = urljoin(BASE, a["href"]) if a and a.has_attr("href") else None
    price_el = li.select_one("p.products__item-price")
    price_current = parse_price(price_el.get_text()) if price_el else None
    old = li.select_one(".products__item-oldprice, .old-price, del")
    price_before = parse_price(old.get_text()) if old else price_current
    badge = li.select_one(".products__item-status, .badge, .label, .popular")
    discount_text = t(badge.get_text()) if badge else ""
    return {
        "nb_name": name,
        "price_before_sale": price_before,
        "price_current": price_current,
        "is_on_sale": bool(old),
        "discount_text": discount_text,
        "product_url": url,
        "brand": None, "cpu": None, "ram": None, "storage": None, "gpu": None,
        "product_code": None
    }

def parse_detail(sess: requests.Session, url: str) -> Dict[str, Optional[str]]:
    try:
        r = fetch(sess, url, timeout=25)
    except Exception as e:
        log.warning(f"detail fail: {url} | {e}")
        return {}

    soup = BeautifulSoup(r.text, "lxml")
    raw: Dict[str,str] = {}

    # specs table: <table class="details__specifications-table"><tr><th>label</th><td>value</td>
    for tr in soup.select("table.details__specifications-table tbody tr"):
        th, td = tr.find("th"), tr.find("td")
        if not th or not td: continue
        k = norm_key(th.get_text())
        v = t(td.get_text())
        raw[k] = v

    data: Dict[str, Optional[str]] = {}
    # map exact or partial keys
    for k,v in raw.items():
        nk = KEY_MAP.get(k)
        if not nk:
            for kk,vv in KEY_MAP.items():
                if kk in k:
                    nk = vv; break
        if nk: data[nk] = v

    # Fallbacks – sometimes product code sits elsewhere
    if "product_code" not in data:
        code_el = soup.select_one(".products__item-id, .sku, [data-product-code]")
        if code_el:
            data["product_code"] = t(code_el.get_text())

    # ----- compose final fields -----
    # cpu
    fam = data.get("cpu_family")  # e.g. "Intel Core i7"
    code = data.get("cpu_code")   # e.g. "13620H"
    cpu = None
    if fam and code:
        cpu = f"{fam} {code}"
    elif fam:
        cpu = fam
    elif code:
        cpu = code
    # ram
    ram = None
    if data.get("ram_size") or data.get("ram_type"):
        # normalize 16 Gb / 16GB
        size = data.get("ram_size")
        if size:
            m = re.search(r"(\d+)\s*[Gg][Bb]", size) or re.search(r"(\d+)", size)
            size = f"{m.group(1)} GB" if m else size
        rtype = data.get("ram_type")
        ram = f"{size} {rtype}".strip() if rtype else size
    # storage
    storage = None
    if data.get("drive_size") or data.get("drive_type"):
        cap = data.get("drive_size")
        if cap:
            # 1000 Gb -> 1000 GB
            m = re.search(r"(\d+\.?\d*)\s*(TB|Gb|GB)", cap, re.I)
            if m:
                val = m.group(1); unit = m.group(2).upper().replace("GB","GB").replace("GB","GB").replace("GB","GB").replace("GB","GB").replace("GB","GB").replace("GB","GB")
                unit = "GB" if unit in ["GB","GB","GB","GB","GB","GB","GB","GB","GB"] else ("TB" if unit=="TB" else "GB")
                cap = f"{val} {unit}"
            else:
                cap = cap.replace("Gb","GB").replace("gb","GB")
        typ = data.get("drive_type")
        storage = f"{cap} {typ}".strip() if typ else cap
    # gpu
    gpu = None
    if any(k in data for k in ("gpu_chip","gpu_vendor","vram_size")):
        chip = data.get("gpu_chip")
        vend = data.get("gpu_vendor")
        vram = data.get("vram_size")
        if vram:
            m = re.search(r"(\d+)\s*[Gg][Bb]", vram)
            vram = f"{m.group(1)} GB" if m else vram
        if vend and chip and vend.lower() not in chip.lower():
            chip = f"{vend} {chip}"
        gpu = f"{chip} ({vram})" if chip and vram else (chip or vend or vram)

    return {
        "cpu": cpu,
        "ram": ram,
        "storage": storage,
        "gpu": gpu,
        "product_code": data.get("product_code")
    }

# ---------------- crawl ----------------
def crawl(start: int, end: Optional[int], sess: requests.Session) -> List[Dict]:
    results: List[Dict] = []
    seen_urls = set()
    log.info(f"list page 1: {LIST_URL}?page=1")
    r = fetch(sess, f"{LIST_URL}?page=1")
    soup = BeautifulSoup(r.text, "lxml")
    max_page = detect_max_page(soup)
    log.info(f"detected max pages: {max_page}")
    if end is None: end = max_page

    for p in range(max(1,start), min(end, max_page)+1):
        url = f"{LIST_URL}?page={p}"
        log.info(f"fetch page {p}: {url}")
        r = fetch(sess, url)
        soup = BeautifulSoup(r.text, "lxml")
        cards = find_cards(soup)
        log.info(f"  found {len(cards)} items on page {p}")

        for li in cards:
            row = parse_list_card(li)
            if not row["nb_name"] or not row["product_url"]:
                continue
            if row["product_url"] in seen_urls:
                continue
            seen_urls.add(row["product_url"])

            row["brand"] = guess_brand(row["nb_name"])
            det = parse_detail(sess, row["product_url"])
            row.update({k: det.get(k, row.get(k)) for k in ["cpu","ram","storage","gpu","product_code"]})
            results.append(row)
            time.sleep(0.35)
    return results

# ---------------- cli ----------------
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
        "discount_text","brand","cpu","ram","storage","gpu",
        "product_code","product_url"
    ])

    # final normalization
    def norm_ram(x):
        if not isinstance(x,str): return x
        m = re.search(r"(\d+)\s*GB", x, re.I)
        if not m: return x
        base = f"{m.group(1)} GB"
        typ = "DDR4" if "DDR4" in x.upper() else ("DDR5" if "DDR5" in x.upper() else "")
        return f"{base} {typ}".strip()
    def norm_storage(x):
        if not isinstance(x,str): return x
        m = re.search(r"(\d+\.?\d*)\s*(TB|GB)", x, re.I)
        if not m: return x
        val, unit = m.group(1), m.group(2).upper()
        typ = "SSD" if "SSD" in x.upper() else ("HDD" if "HDD" in x.upper() else "")
        return f"{val} {unit}{' '+typ if typ else ''}"

    df["ram"] = df["ram"].map(norm_ram)
    df["storage"] = df["storage"].map(norm_storage)

    # drop obvious duplicates by URL (and by name+code as fallback)
    df = df.drop_duplicates(subset=["product_url"]).reset_index(drop=True)
    if "product_code" in df.columns:
        df = df.drop_duplicates(subset=["nb_name","product_code","product_url"])

    df.to_parquet(OUT_FILE, index=False)
    log.info(f"saved {len(df)} rows -> {OUT_FILE}")

if __name__ == "__main__":
    main()
