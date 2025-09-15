# -*- coding: utf-8 -*-
# scrsp_wtaz.py — w-t.az notbuklar → parquet (via playwright)
# mirrors the structure/logs used for irshad

import re, time, random, logging, sys, os, json
from urllib.parse import urljoin
import requests
import pandas as pd
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ---------- logging ----------
def setup_logging(log_path: str = "wtaz_scrape.log", level=logging.INFO):
    logger = logging.getLogger("wtaz_scraper")
    logger.setLevel(level)
    if logger.handlers:
        return logger
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    ch = logging.StreamHandler(stream=sys.stdout); ch.setLevel(level); ch.setFormatter(fmt); logger.addHandler(ch)
    try:
        fh = logging.FileHandler(log_path, encoding="utf-8"); fh.setLevel(level); fh.setFormatter(fmt); logger.addHandler(fh)
    except Exception as e:
        ch.handle(logging.makeLogRecord({"levelno": logging.WARNING, "levelname": "WARNING", "msg": f"could not attach file logger: {e}"}))
    return logger

logger = setup_logging()

BASE = "https://www.w-t.az"
CATEGORY = f"{BASE}/k6+notbuklar"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# ---------- price parsing ----------
# accept 999, 999.00, 9 999.00, 9.999,00 — currency is optional (₼, AZN, manat not required)
MONEY = re.compile(r"(\d{1,3}(?:[ .]\d{3})*|\d+)(?:[.,](\d{2}))?", re.I)
def parse_money(text: str):
    if not text:
        return None
    m = MONEY.search(text.replace("₼", " ").replace("AZN", " ").replace("manat", " "))
    if not m:
        return None
    whole = m.group(1).replace(" ", "").replace(".", "")
    frac = m.group(2) or "00"
    try:
        return float(f"{whole}.{frac}")
    except Exception:
        return None

# ---------- details via requests ----------
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "az,ru;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
    "Referer": CATEGORY,
})

def parse_details(url: str):
    try:
        r = SESSION.get(url, timeout=40); r.raise_for_status()
        s = BeautifulSoup(r.text, "lxml")
    except Exception as e:
        logger.warning(f"failed to fetch details {url}: {e}")
        return {}

    # name_guess: try JSON-LD -> og:title -> h1 -> title
    name_guess = ""
    try:
        for sc in s.select("script[type='application/ld+json']"):
            try:
                data = json.loads(sc.string or "")
                items = data if isinstance(data, list) else [data]
                for d in items:
                    if isinstance(d, dict):
                        if d.get("@type") in ("Product","ProductModel") and d.get("name"):
                            name_guess = str(d["name"]).strip(); break
                        if isinstance(d.get("@graph"), list):
                            for g in d["@graph"]:
                                if isinstance(g, dict) and g.get("@type") in ("Product","ProductModel") and g.get("name"):
                                    name_guess = str(g["name"]).strip(); break
                    if name_guess: break
                if name_guess: break
            except Exception:
                pass
        if not name_guess:
            ogt = s.select_one("meta[property='og:title'], meta[name='og:title']")
            if ogt and ogt.get("content"):
                name_guess = ogt["content"].strip()
        if not name_guess:
            for sel in ["h1.product-title", ".product-title h1", "h1.title", "h1",
                        ".product__title h1", ".product__title", ".product-name h1", ".product-name"]:
                el = s.select_one(sel)
                if el:
                    t = el.get_text(" ", strip=True)
                    if t: name_guess = t; break
        if not name_guess:
            t = s.find("title")
            if t and t.text:
                name_guess = t.text.strip()
    except Exception:
        pass

    # specs: techParamsItem blocks: title in .techParamsItemTitle, value in .techParam
    spec_map = {}
    for it in s.select(".techParamsItem"):
        k = it.select_one(".techParamsItemTitle")
        v = it.select_one(".techParam")
        key = (k.get_text(" ", strip=True) if k else "").strip()
        val = (v.get_text(" ", strip=True) if v else "").strip()
        if key and val:
            spec_map[key] = val

    # also parse generic table/ul just in case
    for tr in s.select("table tr"):
        tds = tr.find_all(["th","td"])
        if len(tds) >= 2:
            key = tds[0].get_text(" ", strip=True)
            val = tds[-1].get_text(" ", strip=True)
            if key and val:
                spec_map[key] = val
    for li in s.select("ul li"):
        t = li.get_text(" ", strip=True)
        if ":" in t:
            k, v = [x.strip() for x in t.split(":", 1)]
            if k and v:
                spec_map[k] = v

    def pick(*keys):
        # exact key, then lowercase map, then substring contains
        for k in keys:
            if k in spec_map:
                return spec_map[k]
        lk = {k.lower(): v for k, v in spec_map.items()}
        for k in keys:
            kk = k.lower()
            if kk in lk:
                return lk[kk]
            for sk, sv in lk.items():
                if kk in sk:
                    return sv
        return ""

    # product code – optional; try common keys
    text = s.get_text(" ", strip=True)
    product_code = ""
    for pat in (r"Kod[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"Model(?:\s*kodu)?[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"SKU[:\s]+([0-9A-Za-z\-_/\.]+)"):
        m = re.search(pat, text, flags=re.I)
        if m:
            product_code = m.group(1)
            break

    return {
        "product_code": product_code,
        "brand": pick("Brend", "Brand", "İstehsalçı", "Marka"),
        "cpu": pick("Prosessor", "Processor", "CPU", "Prosessor (CPU)"),
        "ram": pick("Operativ yaddaş (RAM)", "Operativ yaddaş", "RAM"),
        "storage": pick("Daxili yaddaş", "Yaddaş", "SSD", "HDD"),
        # gpu keys per wt.az ("Videokart")
        "gpu": pick("Videokart", "Video kart", "Video kartı", "Ekran kartı", "Qrafik yaddaş", "GPU"),
        "name_guess": name_guess,
    }

# ---------- cookie dismiss (if any) ----------
def dismiss_cookie_banner(page):
    # wt.az usually doesn't hard-block with a consent; keep a quick sweep just in case
    for txt in [r"Qəbul et", r"Qebul et", r"Razıyam", r"Accept", r"Agree", r"Təsdiqlə", r"Bağla", r"OK"]:
        try:
            page.get_by_role("button", name=re.compile(txt, re.I)).click(timeout=1500)
            logger.info(f"dismissed cookie banner via '{txt}'"); return True
        except Exception:
            pass
    return False

# ---------- infinite scroll (no load-more) ----------
def scroll_until_stable(page, item_selector: str, max_rounds=30, idle_ms=900):
    """
    scrolls to the bottom repeatedly until the number of items stops growing
    or max_rounds is reached.
    """
    last = 0
    for i in range(max_rounds):
        count = page.locator(item_selector).count()
        if count > last:
            last = count
            logger.info(f"items visible: {count} — scrolling more…")
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            page.wait_for_timeout(idle_ms)
        else:
            logger.info(f"item count stabilized at {count} (round {i+1})")
            break
    return last

# ---------- selectors ----------
# listing
CARD_SELECTOR = "section.filterProducts .item, .filterProducts .item, .container section .item"
PRODUCT_ANCHOR = "a.productUrl[href]"
PRODUCT_NAME = ".productName"
PRICE_CONTAINER = ".priceContainer"

# ---------- main scrape ----------
def scrape_wtaz(headless=True, delay=0.5):
    with sync_playwright() as p:
        logger.info("launching browser…")
        browser = p.chromium.launch(headless=headless, args=["--disable-features=NetworkService"])
        ctx = browser.new_context(user_agent=UA, viewport={"width":1366,"height":900},
                                  java_script_enabled=True, ignore_https_errors=False)
        ctx.set_default_timeout(60000); ctx.set_default_navigation_timeout(120000)
        page = ctx.new_page()

        logger.info(f"navigating to: {CATEGORY}")
        page.goto(CATEGORY, wait_until="domcontentloaded", timeout=90000)
        dismiss_cookie_banner(page)

        # wait for first card
        try:
            page.wait_for_selector(CARD_SELECTOR, state="visible", timeout=60000)
        except PWTimeout:
            logger.warning("no cards visible yet; trying a small scroll…")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)"); page.wait_for_timeout(800)

        # infinite scroll until stable
        total = scroll_until_stable(page, CARD_SELECTOR, max_rounds=40, idle_ms=1000)
        logger.info(f"final items after scroll: {total}")

        # extract in page
        logger.info("extracting product cards in browser…")
        products = page.evaluate(f"""
        () => {{
          const cards = Array.from(document.querySelectorAll("{CARD_SELECTOR}"));
          const absolutize = (u) => {{
            if (!u) return "";
            try {{ return /^https?:/i.test(u) ? u : new URL(u, document.baseURI).href; }} catch {{ return u; }}
          }};
          const out = [];
          for (const card of cards) {{
            const a = card.querySelector("{PRODUCT_ANCHOR}");
            const nameDiv = card.querySelector("{PRODUCT_NAME}");
            let href = a ? a.getAttribute("href") : "";
            href = absolutize(href);
            let name = (nameDiv ? nameDiv.textContent : (a ? a.textContent : "")).trim();

            const priceBox = card.querySelector("{PRICE_CONTAINER}") || card;
            const raw = (priceBox ? priceBox.textContent : card.textContent) || "";
            const oldTxt = raw;
            const newTxt = raw;

            // short badges (delivery / months / %)
            let discount = "";
            const txts = Array.from(card.querySelectorAll("*")).map(n => (n.textContent || "").trim()).filter(Boolean);
            for (const t of txts) {{
              if (/(Pulsuz çatdırılma|Faizsiz|Endirim|%|\\bay\\b|\\b12 ay\\b|\\b18 ay\\b)/i.test(t) && t.length <= 50) {{ discount = t; break; }}
            }}

            out.push({{ name, href, oldTxt, newTxt, discount }});
          }}
          return out;
        }}
        """)
        browser.close()

    # convert to rows
    logger.info(f"cards extracted: {len(products)}")
    rows = []
    for p in products:
        name = re.sub(r"\s+", " ", (p.get("name") or "")).strip()
        url = p.get("href") or ""
        old_price = parse_money(p.get("oldTxt", "")) if p.get("oldTxt") is not None else None
        new_price = parse_money(p.get("newTxt", "")) if p.get("newTxt") is not None else None

        rows.append({
            "nb_name": name or "",
            "product_url": url,
            "price_before_sale": old_price,   # site rarely shows strikethrough; both parsed from same blob
            "price_current": new_price,
            "discount_text": p.get("discount", ""),
            "is_on_sale": bool(old_price and new_price and new_price < old_price),
        })

    logger.info(f"collected {len(rows)} product cards from grid")

    # de-dup (prefer url; fallback to (name, price))
    seen, deduped = set(), []
    for r in rows:
        key = f"url::{r['product_url']}" if r["product_url"] else f"name::{r['nb_name'].lower()}::{r.get('price_current')}"
        if key in seen: continue
        seen.add(key); deduped.append(r)
    rows = deduped
    logger.info(f"{len(rows)} unique product rows after de-duplication")

    # details
    details_ok = 0
    for idx, r in enumerate(rows, 1):
        try:
            det = parse_details(r["product_url"])
            r.update(det)
            if (not r.get("nb_name")) and det.get("name_guess"):
                r["nb_name"] = det["name_guess"]
            label = r.get("nb_name") or det.get("name_guess") or (r.get("product_url","").rstrip("/").rsplit("/",1)[-1] or "(no name)")
            logger.info(f"[{idx}/{len(rows)}] details fetched for: {label}")
            if det: details_ok += 1
        except Exception as e:
            logger.warning(f"failed details for {r.get('product_url','')}: {e}")
        time.sleep(0.25 + random.random()*0.35)

    # finish fields
    for r in rows:
        if not r.get("brand"):
            m = re.match(r"([A-ZÇƏĞİÖŞÜ0-9\\-]+)", r.get("nb_name","").strip(), flags=re.I)
            if m: r["brand"] = m.group(1).title()
        r["is_on_sale"] = bool(r.get("price_before_sale") and r.get("price_current") and r["price_current"] < r["price_before_sale"])

    logger.info(f"details populated for ~{details_ok}/{len(rows)} rows")
    return rows

if __name__ == "__main__":
    logger.info("starting wt.az scrape…")
    rows = scrape_wtaz(headless=True)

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

    logger.info("previewing scraped data…")
    pd.set_option("display.max_columns", None)
    pd.set_option("display.max_colwidth", None)
    pd.set_option("display.max_rows", 40)
    try:
        print(df.head(20))
    except Exception:
        pass

    out_parquet = r"C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\wtaz_laptops.parquet"
    os.makedirs(os.path.dirname(out_parquet), exist_ok=True)
    df.to_parquet(out_parquet, engine="pyarrow", index=False)
    logger.info(f"wrote {len(df)} rows to {out_parquet}")
    logger.info("done.")
