# -*- coding: utf-8 -*-
# scrsp_irsad_playwright.py — irshad.az notbuklar → parquet (via playwright)
# all comments kept in lowercase per your style

import re, time, random, logging, sys, os, json
from urllib.parse import urljoin
import requests
import pandas as pd
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ---------- logging ----------
def setup_logging(log_path: str = "irshad_scrape.log", level=logging.INFO):
    logger = logging.getLogger("irshad_scraper")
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

BASE = "https://irshad.az"
CATEGORY = f"{BASE}/az/notbuk-planset-ve-komputer-texnikasi/notbuklar"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# ---------- price parsing ----------
MONEY = re.compile(r"(\d{1,3}(?:[ .]\d{3})*|\d+)(?:[.,](\d{2}))?\s*AZN", re.I)
def parse_money(text: str):
    if not text: return None
    m = MONEY.search(text)
    if not m: return None
    whole = m.group(1).replace(" ", "").replace(".", "")
    frac = m.group(2) or "00"
    try: return float(f"{whole}.{frac}")
    except Exception: return None

# ---------- details via requests ----------
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "az,ru;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
    "Referer": CATEGORY,
})

PRODUCT_PATH_RE = re.compile(r"/(mehsul|mehsullar|product|products)/", re.I)

def is_navigable_url(url: str) -> bool:
    if not url: return False
    u = url.strip().lower()
    return not (u in {"#", "#!", "/#", "/#!"} or u.startswith("javascript"))

def is_product_like(url: str) -> bool:
    return bool(url) and is_navigable_url(url) and bool(PRODUCT_PATH_RE.search(url))

def parse_details(url: str):
    if not is_navigable_url(url):
        logger.debug(f"skipping non-navigable url: {url}")
        return {}

    logger.debug(f"fetching details: {url}")
    try:
        r = SESSION.get(url, timeout=40); r.raise_for_status()
        s = BeautifulSoup(r.text, "lxml")
    except Exception as e:
        logger.warning(f"failed to fetch details {url}: {e}")
        return {}

    # name_guess from json-ld -> og:title -> h1 -> <title>
    name_guess = ""
    try:
        for sc in s.select("script[type='application/ld+json']"):
            try:
                data = json.loads(sc.string or "")
                items = data if isinstance(data, list) else [data]
                found = ""
                for d in items:
                    if isinstance(d, dict):
                        if d.get("@type") in ("Product","ProductModel") and d.get("name"):
                            found = str(d["name"]).strip(); break
                        if isinstance(d.get("@graph"), list):
                            for g in d["@graph"]:
                                if isinstance(g, dict) and g.get("@type") in ("Product","ProductModel") and g.get("name"):
                                    found = str(g["name"]).strip(); break
                    if found: break
                if found: name_guess = found; break
            except Exception:
                pass
        if not name_guess:
            ogt = s.select_one("meta[property='og:title'], meta[name='og:title']")
            if ogt and ogt.get("content"): name_guess = ogt["content"].strip()
        if not name_guess:
            for sel in ["h1.product-title", ".product-title h1", "h1.title", "h1",
                        ".product__title h1", ".product__title", ".product-name h1", ".product-name"]:
                el = s.select_one(sel)
                if el:
                    t = el.get_text(" ", strip=True)
                    if t: name_guess = t; break
        if not name_guess:
            t = s.find("title")
            if t and t.text: name_guess = re.sub(r"\s+\|\s*Irshad.*$", "", t.text.strip(), flags=re.I)
    except Exception:
        pass

    text = s.get_text(" ", strip=True)
    product_code = ""
    for pat in (r"Kod[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"Model(?:\s*kodu)?[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"SKU[:\s]+([0-9A-Za-z\-_/\.]+)"):
        m = re.search(pat, text, flags=re.I)
        if m: product_code = m.group(1); break

    spec_map = {}
    for tr in s.select("table tr"):
        tds = tr.find_all(["th","td"])
        if len(tds) >= 2:
            k = tds[0].get_text(" ", strip=True); v = tds[-1].get_text(" ", strip=True)
            if k and v: spec_map[k] = v
    for li in s.select("ul li"):
        t = li.get_text(" ", strip=True)
        if ":" in t:
            k, v = [x.strip() for x in t.split(":",1)]
            if k and v: spec_map[k] = v

    def pick(*keys):
        for k in keys:
            if k in spec_map: return spec_map[k]
        lk = {k.lower(): v for k, v in spec_map.items()}
        for k in keys:
            kk = k.lower()
            if kk in lk: return lk[kk]
            for sk, sv in lk.items():
                if kk in sk: return sv
        return ""

    return {
        "product_code": product_code,
        "brand": pick("Brend", "Brand", "İstehsalçı"),
        "cpu": pick("Prosessor (CPU)", "Prosessor", "CPU"),
        "ram": pick("Əməli yaddaş (RAM)", "RAM", "Operativ yaddaş"),
        "storage": pick("Daxili yaddaş", "SSD", "HDD", "Yaddaş"),
        "gpu": pick("Qrafik yaddaş", "Qrafik yaddas", "Ekran kartı", "Videokart", "Video kartı", "GPU"),
        "name_guess": name_guess,
    }

# ---------- cookie dismiss ----------
def dismiss_cookie_banner(page):
    for pattern in [r"Qəbul et", r"Qebul et", r"Razıyam", r"Razıyam\!", r"Razıyam\.",
                    r"Accept", r"Agree", r"Təsdiqlə", r"Bağla", r"Got it", r"OK"]:
        try:
            page.get_by_role("button", name=re.compile(pattern, re.I)).click(timeout=2000)
            logger.info(f"dismissed cookie banner via '{pattern}'"); return True
        except Exception:
            pass
    try:
        page.get_by_role("link", name=re.compile(r"Qəbul|Accept|Razıyam", re.I)).click(timeout=2000)
        logger.info("dismissed cookie banner via link"); return True
    except Exception:
        return False

# ---------- resilient load-more clicker ----------
def click_load_more_until_gone(page, max_clicks=40):
    """
    repeatedly clicks the 'load more' button.
    handles dom detachments by re-locating the button and retrying once.
    """
    clicks = 0
    for _ in range(max_clicks):
        locator = page.locator("#loadMore, button#loadMore")
        if locator.count() == 0:
            logger.info("no 'load more' button in dom."); break
        try:
            btn = locator.first
            btn.wait_for(state="visible", timeout=3000)
            page.evaluate("(sel) => { const el = document.querySelector(sel); if (el) el.scrollIntoView({block:'center'}); }",
                          "#loadMore, button#loadMore")
            btn.click(timeout=5000, no_wait_after=True)
            page.wait_for_timeout(int((0.7 + random.random() * 0.5) * 1000))
            clicks += 1
            logger.info(f"clicked 'load more' {clicks} times")
        except Exception as e:
            logger.warning(f"'load more' click attempt failed (pass 1): {e}")
            try:
                locator = page.locator("#loadMore, button#loadMore")
                if locator.count() == 0:
                    logger.info("no 'load more' button after failure."); break
                btn = locator.first
                btn.wait_for(state="visible", timeout=2000)
                btn.click(timeout=5000, no_wait_after=True)
                page.wait_for_timeout(800)
                clicks += 1
                logger.info(f"clicked 'load more' {clicks} times (after retry)")
            except Exception as e2:
                logger.warning(f"'load more' click failed again; stopping. reason: {e2}")
                break
    return clicks

# ---------- selectors ----------
CARD_SELECTOR = "section#productList .product, .products_list_body .product, div.product"
# primary PDP anchor (double underscore version first):
PRIMARY_NAME_LINK = "a.product__name.product-link[href]"
# graceful fallbacks if theme changes classnames:
FALLBACK_NAME_LINKS = [
    "a.product_name.product-link[href]",
    "a.product_name.product_type[href]",
    ".product__name a[href]",
    ".product_name a[href]",
    "a[aria-label][href]"
]
WAIT_ANY_PRODUCT_ANCHOR = f"{PRIMARY_NAME_LINK}, " + ", ".join(FALLBACK_NAME_LINKS)

# ---------- main scrape ----------
def scrape_irshad(headless=True, delay=0.6):
    with sync_playwright() as p:
        logger.info("launching browser…")
        browser = p.chromium.launch(headless=headless, args=["--disable-features=NetworkService"])
        ctx = browser.new_context(user_agent=UA, viewport={"width":1366,"height":900},
                                  java_script_enabled=True, ignore_https_errors=False)
        ctx.set_default_timeout(60000); ctx.set_default_navigation_timeout(120000)
        page = ctx.new_page()

        logger.info(f"navigating to: {CATEGORY}")
        for attempt in range(2):
            try:
                page.goto(CATEGORY, wait_until="domcontentloaded", timeout=90000); break
            except PWTimeout:
                if attempt == 1: raise
                logger.warning("timeout, retry navigation…")

        dismiss_cookie_banner(page)

        # wait for any recognizable product anchor to appear
        try:
            page.wait_for_selector(WAIT_ANY_PRODUCT_ANCHOR, state="visible", timeout=60000)
        except PWTimeout:
            logger.warning("no product anchors visible yet; scrolling & retrying…")

        logger.info("scroll to trigger lazy load…")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)"); time.sleep(0.8)

        logger.info("clicking 'load more'…")
        clicked = click_load_more_until_gone(page, max_clicks=40)
        logger.info(f"finished clicking: {clicked} times")

        # extract products (strict product-link filter; skip compare/cart/etc.)
        logger.info("extracting product cards in browser…")
        bad_href_re = r"(compare|secilenlere|wishlist|basket|cart|share|javascript|#)"
        products = page.evaluate(f"""
        () => {{
          const cards = Array.from(document.querySelectorAll("{CARD_SELECTOR}"));
          const out = [];
          const absolutize = (u) => {{
            if (!u) return "";
            try {{ return /^https?:/i.test(u) ? u : new URL(u, document.baseURI).href; }} catch {{ return u; }}
          }};
          const isProductHref = (h) => /(\\/az\\/)?(mehsul|mehsullar)\\//i.test(h || "");
          const isBadHref = (h) => /{bad_href_re}/i.test(h || "");

          for (const card of cards) {{
            const anchors = Array.from(card.querySelectorAll("a[href]"));
            let a = anchors.find(a => isProductHref(a.getAttribute("href")) && !isBadHref(a.getAttribute("href")));
            if (!a) {{
              a = card.querySelector("{PRIMARY_NAME_LINK}") ||
                  { "||".join(f'card.querySelector("{sel}")' for sel in FALLBACK_NAME_LINKS) } ||
                  null;
              if (a && (isBadHref(a.getAttribute("href")) || !a.getAttribute("href"))) a = null;
            }}
            if (!a) continue;

            let href = absolutize(a.getAttribute("href") || "");
            let name = (a.getAttribute("aria-label") || a.getAttribute("title") || a.innerText || "").trim();

            const oldEl = card.querySelector(".old-price, .product_price_old, .price-old, s, del");
            const newEl = card.querySelector(".product__price .price, .new-price, .product_price_current .new-price") ||
                          card.querySelector(".product_price, .product_price_current, .product__price, .price");

            const oldTxt = oldEl ? (oldEl.textContent || "").trim() : "";
            const newTxt = newEl ? (newEl.textContent || "").trim() : "";

            let discount = "";
            const texts = Array.from(card.querySelectorAll("*"))
                               .map(n => (n.textContent || "").trim())
                               .filter(Boolean);
            for (const t of texts) {{
              if (/(Faizsiz|Endirim|ENDİRİM|% ay|%)/i.test(t) && t.length <= 50) {{ discount = t; break; }}
            }}

            out.push({{ name, href, oldTxt, newTxt, discount }});
          }}
          return out;
        }}
        """)

        # dump artifacts if nothing found
        if not products:
            dump_html = os.path.abspath("irshad_debug.html")
            screenshot_png = os.path.abspath("irshad_debug.png")
            with open(dump_html, "w", encoding="utf-8") as f: f.write(page.content())
            try: page.screenshot(path=screenshot_png, full_page=True)
            except Exception: pass
            logger.error(f"0 products. saved HTML → {dump_html} and screenshot → {screenshot_png}")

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
            "price_before_sale": old_price,
            "price_current": new_price,
            "discount_text": p.get("discount", ""),
            "is_on_sale": bool(old_price and new_price and new_price < old_price),
        })

    logger.info(f"collected {len(rows)} product cards from grid")

    # dedup
    seen, deduped = set(), []
    for r in rows:
        key = f"url::{r['product_url']}" if is_product_like(r["product_url"]) else f"name::{r['nb_name'].lower()}::{r.get('price_current')}"
        if key in seen: continue
        seen.add(key); deduped.append(r)
    rows = deduped
    logger.info(f"{len(rows)} unique product rows after de-duplication")

    # details
    details_ok = 0
    for idx, r in enumerate(rows, 1):
        try:
            det = parse_details(r["product_url"]); r.update(det)
            if (not r.get("nb_name")) and det.get("name_guess"):
                r["nb_name"] = det["name_guess"]
            label = r.get("nb_name") or det.get("name_guess") or (r.get("product_url","").rstrip("/").rsplit("/",1)[-1] or "(no name)")
            logger.info(f"[{idx}/{len(rows)}] details fetched for: {label}")
            if det: details_ok += 1
        except Exception as e:
            logger.warning(f"failed details for {r.get('product_url','')}: {e}")
        time.sleep(0.25 + random.random()*0.35)

    # finalize
    for r in rows:
        if not r.get("brand"):
            m = re.match(r"([A-ZÇƏĞİÖŞÜ0-9\-]+)", r.get("nb_name","").strip())
            if m: r["brand"] = m.group(1).title()
        r["is_on_sale"] = bool(r.get("price_before_sale") and r.get("price_current") and r["price_current"] < r["price_before_sale"])

    logger.info(f"details populated for ~{details_ok}/{len(rows)} rows")
    return rows

if __name__ == "__main__":
    logger.info("starting irshad scrape…")
    rows = scrape_irshad(headless=True)

    fieldnames = [
        "nb_name","price_before_sale","price_current","is_on_sale","discount_text",
        "brand","cpu","ram","storage","gpu","product_code","product_url",
    ]
    df = pd.DataFrame(rows, columns=fieldnames)

    logger.info("previewing scraped data…")
    pd.set_option("display.max_columns", None); pd.set_option("display.max_colwidth", None); pd.set_option("display.max_rows", 40)
    try: print(df.head(20))
    except Exception: pass

    out_parquet = r"C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\irshad_laptops.parquet"
    os.makedirs(os.path.dirname(out_parquet), exist_ok=True)
    df.to_parquet(out_parquet, engine="pyarrow", index=False)
    logger.info(f"wrote {len(df)} rows to {out_parquet}")
    logger.info("done.")

