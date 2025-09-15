# -*- coding: utf-8 -*-
# scrsp_soliton.py
#
# Soliton.az laptops → Parquet (same schema as bakuelectronics)
# - Listing grid: #products-list .product-item
# - Detail link:  a.thumbholder / a.title  (ends with .html)
# - Prices:       card @data-price (current), .price text (old/new)
# - Details:      brand / cpu / ram / storage / gpu / product_code
#
# Output: C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\soliton_laptops.parquet

import logging
import time, re, random
from urllib.parse import urljoin, urlparse, urlunparse
import requests
from bs4 import BeautifulSoup
import pandas as pd

# ---------- logging ----------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("soliton")

# ---------- config ----------
BASE = "https://soliton.az"
CATEGORY = f"{BASE}/az/komputer-ve-aksesuarlar/noutbuklar/"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "az,ru;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
}
SESSION = requests.Session()
SESSION.headers.update(HEADERS)

# ---------- utils ----------
def soup_from(url, referer=None):
    headers = {}
    if referer:
        headers["Referer"] = referer
    try:
        r = SESSION.get(url, headers=headers, timeout=40)
        log.info("GET %s -> %s", url, r.status_code)
        r.raise_for_status()
    except Exception:
        log.exception("Request failed: %s", url)
        raise
    try:
        soup = BeautifulSoup(r.text, "lxml")
    except Exception:
        soup = BeautifulSoup(r.text, "html.parser")
    # keep a trace of where this came from
    soup.base_url = url
    return soup

def clean_url(u):
    pr = urlparse(u)
    return urlunparse((pr.scheme, pr.netloc, pr.path, "", "", ""))

# accept both "1234.56 M" and "₼ 1234.56"
MONEY_RE = re.compile(r"(?:₼\s*|)(\d{1,6}(?:[.,]\d{2})?)\s*(?:M|₼)?", flags=re.I)

def parse_money_all(text):
    vals = []
    for m in MONEY_RE.finditer(text):
        raw = m.group(1)
        if not raw:
            continue
        t = raw.replace(" ", "").replace(",", ".")
        try:
            vals.append(float(t))
        except Exception:
            pass
    return vals

def is_detail_url(u: str) -> bool:
    pr = urlparse(u)
    return pr.path.endswith(".html") and "/noutbuklar/" in pr.path

def discover_brand_pages(root_soup: BeautifulSoup):
    """
    Brand subcategory URLs like .../noutbuklar/<brand>/
    """
    out, seen = [], set()
    for a in root_soup.select("a[href*='/noutbuklar/']"):
        href = a.get("href") or ""
        u = clean_url(urljoin(BASE, href))
        if not u.startswith(CATEGORY):
            continue
        if u.endswith("/noutbuklar/"):
            continue
        if u.endswith(".html"):  # product
            continue
        if u in seen:
            continue
        seen.add(u)
        out.append(u)
    return sorted(out)

# ---------- listing parsing ----------
def collect_listing_items_from_page(soup: BeautifulSoup):
    log.info("Parsing listing grid on: %s", getattr(soup, "base_url", "(unknown)"))
    grid = soup.select_one("#products-list")
    if not grid:
        log.info("No #products-list found on this page.")
        return []

    rows, seen = [], set()
    for card in grid.select(".product-item"):
        a = card.select_one("a.thumbholder[href], a.title[href]")
        if not a:
            continue
        href = a.get("href", "")
        url = clean_url(urljoin(BASE, href))
        if not is_detail_url(url):
            continue
        if url in seen:
            continue
        seen.add(url)

        title = a.get("title") or a.get_text(strip=True)
        if not title:
            nm = card.select_one(".title, .product-title, h3, h4, a[title]")
            if nm:
                title = nm.get("title") or nm.get_text(strip=True)
        title = re.sub(r"\s+", " ", title or "").strip()
        if not title:
            continue

        price_current = None
        dp = card.get("data-price")
        if dp:
            try:
                price_current = float(dp.replace(",", "."))
            except Exception:
                pass

        price_before = None
        discount_text = ""
        price_block = card.select_one(".price")
        if price_block:
            txt = price_block.get_text(" ", strip=True)
            nums = parse_money_all(txt)
            if len(nums) >= 2:
                cand_old, cand_new = nums[-2], nums[-1]
                if price_current is None:
                    price_current = cand_new
                    price_before = cand_old if cand_old and cand_old > price_current else None
                else:
                    for v in nums:
                        if v > (price_current + 0.001):
                            price_before = v
                            break
            elif len(nums) == 1 and price_current is None:
                price_current = nums[0]

            lab = price_block.find(string=lambda t: t and any(w in t for w in ("Endirim", "ENDİRİM", "%", "ay")))
            if lab:
                t = str(lab).strip()
                if 0 < len(t) <= 40:
                    discount_text = t

        rows.append({
            "nb_name": title,
            "product_url": url,
            "price_before_sale": price_before,
            "price_current": price_current,
            "discount_text": discount_text,
            "is_on_sale": bool(price_before and price_current and price_current < price_before),
        })
    log.info("Found %d tiles on this page.", len(rows))
    return rows

# ---------- detail parsing ----------
def parse_details(url: str):
    s = soup_from(url, referer=CATEGORY)
    text_all = s.get_text(" ", strip=True)

    # product code from text first
    product_code = ""
    for pat in [
        r"SKU[:\s]+([0-9A-Za-z\-\_/\.]+)",
        r"M[əe]hsul kod[uı]:\s*([0-9A-Za-z\-\_/\.]+)",
        r"Model(?:\s*kodu)?[:\s]+([0-9A-Za-z\-\_/\.]+)",
        r"Kod[:\s]+([0-9A-Za-z\-\_/\.]+)"
    ]:
        m = re.search(pat, text_all, flags=re.I)
        if m:
            product_code = m.group(1)
            break

    # price fallback
    nums = parse_money_all(text_all)
    d_before = d_current = None
    if len(nums) >= 2:
        d_before, d_current = nums[-2], nums[-1]
        if d_before and d_current and d_before < d_current:
            d_before = None
    elif len(nums) == 1:
        d_current = nums[0]

    # build a flexible spec map
    spec_map = {}

    # 1) rows like .name/.value
    for row in s.select(
        ".characteristics .row, .characteristics__row, .product-parameters .row, "
        ".parameters .row, .params .row, .tech-specs .row, .product-characteristics__item"
    ):
        name = row.select_one(".name, .label, .left, .param, .title")
        value = row.select_one(".value, .right, .val, .desc")
        if name and value:
            k = name.get_text(" ", strip=True)
            v = value.get_text(" ", strip=True)
            if k and v:
                spec_map[k] = v

    # 2) standard tables
    for tr in s.select("table tr"):
        cells = tr.find_all(["th", "td"])
        if len(cells) >= 2:
            k = cells[0].get_text(" ", strip=True)
            v = cells[-1].get_text(" ", strip=True)
            if k and v:
                spec_map[k] = v

    # 3) ul/li with colon or spans
    for li in s.select("ul li"):
        t = re.sub(r"\s+", " ", li.get_text(" ", strip=True))
        if ":" in t:
            k, v = [x.strip() for x in t.split(":", 1)]
            if k and v:
                spec_map[k] = v
        else:
            spans = li.find_all("span")
            if len(spans) >= 2:
                k = spans[0].get_text(" ", strip=True)
                v = spans[-1].get_text(" ", strip=True)
                if k and v:
                    spec_map[k] = v

    # product code from spec map if still empty
    if not product_code:
        for k, v in spec_map.items():
            kl = k.lower().strip()
            if "məhsul kodu" in kl or kl in {"kod", "model kodu"}:
                product_code = v
                break

    def pick(*keys):
        # exact
        for k in keys:
            if k in spec_map:
                return spec_map[k]
        # case-insensitive / contains
        lk = {k.lower(): v for k, v in spec_map.items()}
        for k in keys:
            kk = k.lower()
            if kk in lk:
                return lk[kk]
            for sk, sv in lk.items():
                if kk in sk:
                    return sv
        return ""

    hardware = {
        "brand": pick("Brend", "Brand", "İstehsalçı"),
        "cpu": pick("Prosessor (CPU)", "Prosessor", "Prosessor tipi", "CPU", "Processor"),
        "ram": pick("Əməli yaddaş (RAM)", "Operativ yaddaş", "RAM", "Yaddaş (RAM)"),
        "storage": pick("Daxili yaddaş", "Yaddaş həcmi", "ROM", "SSD", "HDD"),
        "gpu": pick("Qrafik yaddaş", "Qrafik yaddas", "Ekran kartı", "Videokart", "Video kartı", "GPU"),
    }

    return {
        "product_code": product_code,
        "detail_price_before": d_before,
        "detail_price_current": d_current,
        **hardware
    }

# ---------- driver ----------
def scrape_all(delay=0.6):
    rows = []

    # root
    root = soup_from(CATEGORY)
    root_items = collect_listing_items_from_page(root)
    rows += root_items
    log.info("root items: %d", len(root_items))

    # brands
    brands = discover_brand_pages(root)
    log.info("brand pages found: %d", len(brands))
    for b in brands:
        try:
            s = soup_from(b, referer=CATEGORY)
        except Exception:
            continue
        items = collect_listing_items_from_page(s)
        log.info("  - %s : %d items", b, len(items))
        rows += items
        time.sleep(delay + random.random() * 0.3)

    # dedupe by URL
    dedup = {}
    for r in rows:
        dedup[r["product_url"]] = r
    rows = list(dedup.values())
    log.info("unique products before details: %d", len(rows))

    # enrich
    for r in rows:
        try:
            det = parse_details(r["product_url"])
            if r.get("price_current") is None and det.get("detail_price_current") is not None:
                r["price_current"] = det["detail_price_current"]
                r["price_before_sale"] = det.get("detail_price_before")
            r.update({
                "brand": det.get("brand", "") or r.get("brand", ""),
                "cpu": det.get("cpu", ""),
                "ram": det.get("ram", ""),
                "storage": det.get("storage", ""),
                "gpu": det.get("gpu", ""),
                "product_code": det.get("product_code", ""),
            })
            time.sleep(delay + random.random() * 0.3)
        except Exception:
            log.exception("Detail parse failed: %s", r["product_url"])

    # fill missing brand from first token of nb_name + finalize is_on_sale
    for r in rows:
        if not r.get("brand"):
            m = re.match(r"([A-ZÇƏĞİÖŞÜ0-9\-]+)", r.get("nb_name","").strip())
            if m:
                r["brand"] = m.group(1).title()
        r["is_on_sale"] = bool(
            r.get("price_before_sale") and r.get("price_current") and r["price_current"] < r["price_before_sale"]
        )

    return rows

if __name__ == "__main__":
    log.info("Starting Soliton scrape…")
    rows = scrape_all(delay=0.7)
    log.info("Collected %d rows before DataFrame", len(rows))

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
    df = pd.DataFrame(rows, columns=fieldnames)

    out_parquet = r"C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\soliton_laptops.parquet"
    df.to_parquet(out_parquet, engine="pyarrow", index=False)
    log.info("WROTE %d rows -> %s", len(df), out_parquet)
