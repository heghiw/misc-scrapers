#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import re, sys, time, math, argparse, unicodedata, json
from typing import List, Dict, Optional
from urllib.parse import urljoin, urlparse, parse_qs

import requests
import pandas as pd
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE = "https://aztechshop.az"
LIST_URL = f"{BASE}/noutbuklar/?limit=96"
HEADERS = {
    "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "accept-language": "az,ru;q=0.9,en;q=0.8,cs;q=0.7",
    "referer": "https://aztechshop.az/",
}

RX_WS = re.compile(r"\s+")
def log(msg): print(time.strftime("%Y-%m-%d %H:%M:%S"), "| INFO |", msg, flush=True)
def clean(s): return RX_WS.sub(" ", s).strip() if s else ""

# -------------------------- HTTP helpers --------------------------

def soup_get(url: str) -> BeautifulSoup:
    for i in range(4):
        try:
            r = requests.get(url, headers=HEADERS, timeout=25)
            if r.status_code == 200:
                return BeautifulSoup(r.text, "html.parser")
            log(f"HTTP {r.status_code} | {url}")
        except requests.RequestException as e:
            log(f"request error {e} | {url}")
        time.sleep(0.6 + i*0.5)
    raise RuntimeError(f"failed {url}")

def detect_pages(soup: BeautifulSoup) -> int:
    # tries pagination text (e.g., "(xx səhifə)") or explicit links
    txt = soup.select_one("div.pagination-text")
    if txt:
        t = clean(txt.get_text(" ", strip=True))
        m = re.search(r"\((\d+)\s*s[eə]hif[əa]\)", t, flags=re.I)
        if m:
            return int(m.group(1))
        nums = [int(x) for x in re.findall(r"\d+", t)]
        if nums:
            return max(1, math.ceil(nums[-1] / 96))
    pages = {1}
    for a in soup.select("div.pagination a[href]"):
        try:
            p = int(parse_qs(urlparse(a["href"]).query).get("page", ["1"])[0])
            pages.add(p)
        except Exception:
            pass
    return max(pages) if pages else 1

def _first_number(text: str) -> Optional[int]:
    if not text: return None
    m = re.findall(r"\d[\d\s]*", text)
    if not m: return None
    return int(m[0].replace(" ", ""))

def price_from_card(price_wrap):
    if not price_wrap: return None, None, False, ""
    current = None
    data_val = price_wrap.get("data-special") or price_wrap.get("data-price")
    if data_val and str(data_val).isdigit():
        current = int(data_val)
    if current in (None, 0):
        current = _first_number(price_wrap.get_text(" ", strip=True))

    old_el = (
        price_wrap.select_one(".old")
        or price_wrap.select_one(".price-old")
        or price_wrap.select_one(".product-thumb__old")
        or price_wrap.select_one(".product-thumb__price-old")
    )
    old = _first_number(old_el.get_text(" ", strip=True)) if old_el else None

    disc_el = price_wrap.select_one("[data-diff]")
    discount_text = f"-{disc_el['data-diff']}m" if (disc_el and disc_el.has_attr("data-diff")) else ""

    return old, current, bool(old or discount_text), discount_text

# -------------------------- list page --------------------------

def parse_list_page(soup: BeautifulSoup) -> List[Dict]:
    out = []
    for card in soup.select("div.product-layout"):
        a = card.select_one("a.product-thumb__name[href]")
        if not a:
            continue
        url = urljoin(BASE, a["href"])
        title = clean(a.get_text())
        old, cur, is_sale, disc = price_from_card(card.select_one("div.product-thumb__price"))
        out.append({
            "nb_name": title,
            "price_before_sale": old,
            "price_current": cur,
            "is_on_sale": is_sale,
            "discount_text": disc,
            "product_url": url
        })
    log(f"  found {len(out)} items on page")
    return out

# -------------------------- detail parsing --------------------------

def norm_key(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    return re.sub(r"[^a-z0-9]+", "", s)

KEY_RULES = [
    (("brend",), "brand"),
    (("model",), "model"),
    (("pn","pnkodu","pncode","pncodu","pnumber","p/n"), "product_code"),
    (("prosessorcpu","processorcpu","cpu"), "cpu"),
    (("ekrangostericileri","ekrangostercileri","ekrangostericilari","display"), "display"),
    (("videokartgfx","videokart","gfx","videocard","graphics","videokarta"), "gpu"),
    (("ram",), "ram"),
    (("ssd","yaddas"), "storage"),
]

def map_label_to_col(label: str) -> Optional[str]:
    nk = norm_key(label)
    for keys, col in KEY_RULES:
        if any(k in nk for k in keys):
            return col
    return None

def parse_json_ld(soup: BeautifulSoup) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for s in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(s.string or "")  # can be array or dict
        except Exception:
            continue
        def add(d):
            if not isinstance(d, dict): return
            if d.get("@type") == "Product":
                brand = d.get("brand")
                if isinstance(brand, dict): brand = brand.get("name")
                if brand and "brand" not in out: out["brand"] = str(brand)
                if d.get("sku") and "product_code" not in out: out["product_code"] = str(d["sku"])
                name = d.get("name")
                if name and "model" not in out: out["model"] = str(name)
            # some shops put specs under additionalProperty
            for ap in d.get("additionalProperty", []) if isinstance(d.get("additionalProperty"), list) else []:
                n, v = ap.get("name"), ap.get("value")
                col = map_label_to_col(n or "")
                if col and v and col not in out:
                    out[col] = str(v)
        if isinstance(data, list):
            for dd in data: add(dd)
        else:
            add(data)
    return out

def click_possible_spec_tabs(page):
    # try expand/show all characteristics/specs
    texts = [
        "Bütün göstəricilər", "Bütün göst\u0259ricil\u0259r",
        "Xüsusiyyətlər", "X\u00fcsusiyy\u0259tl\u0259r",
        "Характеристики", "Specifications", "Specs"
    ]
    for t in texts:
        try:
            if page.is_visible(f"text={t}", timeout=500):
                page.click(f"text={t}")
                page.wait_for_timeout(400)
        except Exception:
            pass

def extract_specs_from_dom(soup: BeautifulSoup) -> Dict[str, str]:
    data: Dict[str, str] = {}

    # collect rows from known containers
    containers = [
        "div.product-page_short-attribute.product-data",
        "div.product-page_more-attr-holder",
        "div.product-data",
        "div.product-block_left-block",
    ]
    rows = []
    for sel in containers:
        rows.extend(soup.select(f"{sel} .product-data_item"))

    # fallback: any .product-data_item on page
    if not rows:
        rows = soup.select(".product-data_item")

    for row in rows:
        k = row.select_one(".product-data_item-div-title")
        v = row.select_one(".product-data_item-div-text")
        if not (k and v): 
            continue
        col = map_label_to_col(k.get_text())
        if col and not data.get(col):
            val = clean(v.get_text())
            if val:
                data[col] = val
    return data

def parse_detail_playwright(pw_page, url: str) -> Dict[str, str]:
    # navigate and wait for core content
    pw_page.goto(url, wait_until="domcontentloaded", timeout=30000)
    try:
        # try to ensure product block is rendered
        pw_page.wait_for_selector(".product-block_left-block, .product-data_item", timeout=5000)
    except PWTimeout:
        pass

    # try to expand/show specs if hidden in a tab/accordion
    click_possible_spec_tabs(pw_page)

    # small wait for lazy chunks
    pw_page.wait_for_timeout(600)
    html = pw_page.content()
    soup = BeautifulSoup(html, "html.parser")

    # 1) dom extraction
    dom_specs = extract_specs_from_dom(soup)

    # 2) json-ld fallback/merge
    ld_specs = parse_json_ld(soup)

    # merge (DOM wins, then JSON-LD fills gaps)
    data = {**ld_specs, **dom_specs}

    # normalize common typos/variants
    if "storage" in data:
        data["storage"] = data["storage"].replace("GB G4", "GB G4").strip()

    return data

def enrich_with_playwright(rows: List[Dict]):
    if not rows:
        return
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent=HEADERS["user-agent"],
            locale="az-AZ",
        )
        page = context.new_page()
        for i, r in enumerate(rows, 1):
            try:
                det = parse_detail_playwright(page, r["product_url"])
                r.update(det)
            except Exception as e:
                log(f"detail error: {e} | {r['product_url']}")
            if i % 10 == 0:
                log(f"  detailed {i}/{len(rows)}")
            time.sleep(0.2)
        context.close()
        browser.close()

# -------------------------- driver --------------------------

def scrape(start: int, end: Optional[int], dup_streak: int) -> List[Dict]:
    seen, dups, rows = set(), 0, []
    s0 = soup_get(LIST_URL + (f"&page={start}" if start > 1 else ""))
    last = end or detect_pages(s0)
    if not end:
        log(f"detected total pages: {last}")

    for p in range(start, last + 1):
        url = LIST_URL + (f"&page={p}" if p > 1 else "")
        log(f"list page {p}: {url}")
        s = s0 if p == start else soup_get(url)
        items = parse_list_page(s)
        for it in items:
            if it["product_url"] in seen:
                dups += 1
            else:
                seen.add(it["product_url"])
                rows.append(it)
                dups = 0
        if dup_streak and dups >= dup_streak:
            log(f"dup streak {dup_streak} reached, stopping")
            break
        time.sleep(0.35)

    log(f"collected {len(rows)} items from listings")
    return rows

def main():
    ap = argparse.ArgumentParser(description="scrape aztechshop.az laptops → parquet")
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--dup-streak", type=int, default=0)
    ap.add_argument("--out", type=str, default="aztech_laptops.parquet")
    args = ap.parse_args()

    rows = scrape(args.start, args.end, args.dup_streak)

    # detail pages for specs
    enrich_with_playwright(rows)

    cols = [
        "nb_name","price_before_sale","price_current","is_on_sale","discount_text",
        "brand","cpu","ram","storage","gpu","product_code","product_url"
    ]
    df = pd.DataFrame(rows)
    for c in cols:
        if c not in df.columns:
            df[c] = None
    df = df[cols]

    df.to_parquet(args.out, index=False)
    log(f"saved parquet -> {args.out}")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
