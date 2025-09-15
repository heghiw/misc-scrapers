# -*- coding: utf-8 -*-
# scrsp_mgstore.py — mgstore.az notbuklar → parquet (via playwright)
# features:
# - clicks listing "Daha çox göstər" to load all items
# - on PDP: activates specs tab ("Xüsusiyyətlər"/"Ətraflı") then clicks "Hamısını göstər"/"Daha çox göstər"
# - price parser ignores "12 ay", "%", tiny ints; prefers real prices
# - same logging style as your other scrapers

import re, time, random, logging, sys, os, json
from urllib.parse import urljoin
import requests
import pandas as pd
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

# ---------- logging ----------
def setup_logging(log_path: str = "mgstore_scrape.log", level=logging.INFO):
    logger = logging.getLogger("mgstore_scraper")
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

BASE = "https://mgstore.az"
CATEGORY = f"{BASE}/notbuk-ve-kompyuterler/kompyuterler/notbuklar"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

# ---------- price parsing ----------
MONEY = re.compile(r"(\d{1,3}(?:[ .]\d{3})*|\d+)(?:[.,](\d{2}))?", re.I)

def money_to_float(whole: str, frac: str | None):
    whole = (whole or "").replace(" ", "").replace(".", "")
    frac = frac or "00"
    try:
        return float(f"{whole}.{frac}")
    except Exception:
        return None

def parse_prices_blob(blob: str):
    """
    returns (old_price, new_price) from a mixed text blob.
    filters out 'N ay' and '%'; prefers first two numbers >= 100.
    """
    if not blob:
        return (None, None)
    txt = blob.replace("₼", " ").replace("AZN", " ").replace("manat", " ")
    txt = re.sub(r"\b\d{1,2}\s*ay\b", " ", txt, flags=re.I)      # remove '12 ay'
    txt = re.sub(r"-?\s*\d{1,3}\s*%", " ", txt)                   # remove '-25%'
    nums = []
    for m in MONEY.finditer(txt):
        val = money_to_float(m.group(1), m.group(2))
        if val is not None:
            nums.append(val)
    prices = [x for x in nums if x >= 100]
    if len(prices) >= 2:
        return (prices[0], prices[1])
    if len(prices) == 1:
        return (None, prices[0])
    if len(nums) >= 2:
        nums_sorted = sorted(nums, reverse=True)
        return (nums_sorted[1], nums_sorted[0])
    return (None, nums[0] if nums else None)

# ---------- requests session (fallback only) ----------
SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "az,ru;q=0.9,en;q=0.8",
    "Connection": "keep-alive",
    "Referer": CATEGORY,
})

# ---------- cookie/banner dismiss ----------
def dismiss_cookie_banner(page):
    for txt in [r"Qəbul et", r"Qebul et", r"Razıyam", r"Accept", r"Agree", r"Təsdiqlə", r"Bağla", r"OK"]:
        try:
            page.get_by_role("button", name=re.compile(txt, re.I)).click(timeout=1500)
            logger.info(f"dismissed cookie/banner via '{txt}'"); return True
        except Exception:
            pass
    return False

# ---------- listing: click "Daha çox göstər" ----------
def click_load_more_until_gone(page, max_clicks=80):
    clicks = 0
    for _ in range(max_clicks):
        locator = page.locator("button.contentosResult")
        if locator.count() == 0:
            logger.info("no 'Daha çox göstər' button found in DOM."); break
        try:
            btn = locator.first
            btn.wait_for(state="visible", timeout=3000)
            page.evaluate("(sel)=>{const el=document.querySelector(sel); if(el) el.scrollIntoView({block:'center'});}",
                          "button.contentosResult")
            btn.click(timeout=5000, no_wait_after=True)
            page.wait_for_timeout(int((0.8 + random.random()*0.4) * 1000))
            clicks += 1
            logger.info(f"clicked 'Daha çox göstər' {clicks} times")
        except Exception as e:
            logger.warning(f"failed clicking 'Daha çox göstər': {e}")
            break
    return clicks

# ---------- PDP: activate specs tab + expand show-more ----------
def open_specs_tab_and_expand(page):
    activated = False
    try:
        for sel in [
            "#0-tab", "[data-id='0-tab']",
            "button:has-text('Xüsusiyyətlər')",
            "a:has-text('Xüsusiyyətlər')",
            "button:has-text('Ətraflı')",
            "a:has-text('Ətraflı')",
        ]:
            loc = page.locator(sel)
            if loc.count() > 0:
                loc.first.click(timeout=3000)
                page.wait_for_timeout(400)
                logger.info("activated PDP specs tab")
                activated = True
                break
    except Exception as e:
        logger.debug(f"could not click specs tab: {e}")

    for sel in [
        "a.contentosResult", "button.contentosResult",
        "a:has(strong:has-text('Hamısını göstər'))",
        "a:has-text('Hamısını göstər')", "button:has-text('Hamısını göstər')",
        "a:has-text('Daha çox göstər')", "button:has-text('Daha çox göstər')",
    ]:
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=3000, no_wait_after=True)
                page.wait_for_timeout(500)
                logger.info("expanded PDP specs via show-more control")
                break
        except Exception as e:
            logger.debug(f"could not click show-more: {e}")

    return activated

# ---------- selectors (listing) ----------
CARD_SELECTOR = ".prodItem.product-item, .prodItem"
TITLE_SELECTOR = ".prodItem__title"
PRICE_BOX = ".prodItem__prices"

# ---------- parse PDP HTML into fields ----------
def parse_pdp_html(html: str):
    s = BeautifulSoup(html, "lxml")

    # name_guess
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
            if t and t.text: name_guess = t.text.strip()
    except Exception:
        pass

    # specs: har__row -> har__title / har__znach
    spec_map = {}
    for it in s.select(".har__row"):
        k = it.select_one(".har__title")
        v = it.select_one(".har__znach")
        key = (k.get_text(" ", strip=True) if k else "").strip()
        val = (v.get_text(" ", strip=True) if v else "").strip()
        if key and val:
            spec_map[key] = val

    # generic fallbacks
    for tr in s.select("table tr"):
        tds = tr.find_all(["th","td"])
        if len(tds) >= 2:
            spec_map[tds[0].get_text(" ", strip=True)] = tds[-1].get_text(" ", strip=True)
    for li in s.select("ul li"):
        t = li.get_text(" ", strip=True)
        if ":" in t:
            k, v = [x.strip() for x in t.split(":", 1)]
            spec_map[k] = v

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

    # product_code (best-effort)
    text = s.get_text(" ", strip=True)
    product_code = ""
    for pat in (r"Kod[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"Model(?:\s*kodu)?[:\s]+([0-9A-Za-z\-_/\.]+)",
                r"SKU[:\s]+([0-9A-Za-z\-_/\.]+)"):
        m = re.search(pat, text, flags=re.I)
        if m:
            product_code = m.group(1); break

    return {
        "product_code": product_code,
        "brand": pick("Brend", "Brand", "İstehsalçı", "Marka"),
        "cpu": pick("Prosessor", "Processor", "CPU", "Prosessor (CPU)"),
        "ram": pick("Operativ yaddaş (RAM)", "Operativ yaddaş", "RAM"),
        "storage": pick("Daxili yaddaş", "Yaddaş", "SSD", "HDD"),
        "gpu": pick("Videokart", "Video kart", "Video kartı", "Ekran kartı", "Qrafik yaddaş", "GPU", "Videokartın növü"),
        "name_guess": name_guess,
    }

# ---------- main scrape ----------
def scrape_mgstore(headless=True):
    with sync_playwright() as p:
        logger.info("launching browser…")
        browser = p.chromium.launch(headless=headless, args=["--disable-features=NetworkService"])
        ctx = browser.new_context(user_agent=UA, viewport={"width":1366,"height":900},
                                  java_script_enabled=True, ignore_https_errors=False)
        ctx.set_default_timeout(60000); ctx.set_default_navigation_timeout(120000)

        # listing page
        page = ctx.new_page()
        logger.info(f"navigating to: {CATEGORY}")
        page.goto(CATEGORY, wait_until="domcontentloaded", timeout=90000)
        dismiss_cookie_banner(page)

        try:
            page.wait_for_selector(CARD_SELECTOR, state="visible", timeout=60000)
        except PWTimeout:
            logger.warning("no cards visible yet; small scroll…")
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)"); page.wait_for_timeout(800)

        logger.info("clicking 'Daha çox göstər' until gone…")
        clicks = click_load_more_until_gone(page, max_clicks=80)
        logger.info(f"finished clicking: {clicks} times")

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
            const a = card.querySelector("a[href]");
            const nameEl = card.querySelector("{TITLE_SELECTOR}");
            let href = a ? a.getAttribute("href") : "";
            href = absolutize(href);
            let name = (nameEl ? nameEl.textContent : (a ? a.textContent : "")).trim();

            const priceBox = card.querySelector("{PRICE_BOX}") || card;
            const priceText = (priceBox ? priceBox.textContent : card.textContent) || "";

            let discount = "";
            const txts = Array.from(card.querySelectorAll("*")).map(n => (n.textContent || "").trim()).filter(Boolean);
            for (const t of txts) {{
              if (/(%-|%|faizsiz|ay|endirim)/i.test(t) && t.length <= 50) {{ discount = t; break; }}
            }}

            out.push({{ name, href, priceText, discount }});
          }}
          return out;
        }}
        """)

        # parse listing rows
        rows = []
        logger.info(f"cards extracted: {len(products)}")
        for pinfo in products:
            name = re.sub(r"\s+", " ", (pinfo.get("name") or "")).strip()
            url = pinfo.get("href") or ""
            old_price, new_price = parse_prices_blob(pinfo.get("priceText", "") or "")
            rows.append({
                "nb_name": name or "",
                "product_url": url,
                "price_before_sale": old_price,
                "price_current": new_price,
                "discount_text": pinfo.get("discount", ""),
                "is_on_sale": bool(old_price and new_price and new_price < old_price),
            })

        # details via dedicated tab-aware page
        dpage = ctx.new_page()
        logger.info("opening PDPs to activate specs tab, expand, and parse details…")
        details_ok = 0
        for i, r in enumerate(rows, 1):
            url = r.get("product_url")
            if not url:
                logger.warning(f"[{i}/{len(rows)}] skip details (no url)")
                continue
            try:
                dpage.goto(url, wait_until="domcontentloaded", timeout=90000)
                open_specs_tab_and_expand(dpage)
                dpage.wait_for_timeout(250)
                html = dpage.content()
                det = parse_pdp_html(html)
                r.update(det)
                if (not r.get("nb_name")) and det.get("name_guess"):
                    r["nb_name"] = det["name_guess"]
                label = r.get("nb_name") or det.get("name_guess") or (url.rstrip("/").rsplit("/",1)[-1] or "(no name)")
                logger.info(f"[{i}/{len(rows)}] details fetched for: {label}")
                details_ok += 1
            except Exception as e:
                logger.warning(f"[{i}/{len(rows)}] failed details for {url}: {e}")
            time.sleep(0.25 + random.random()*0.35)

        browser.close()

    # finalize brand fallback + sale flag
    for r in rows:
        if not r.get("brand"):
            name = r.get("nb_name","").strip()
            tokens = name.split()
            if tokens and tokens[0].lower() in {"notbuk","noutbuk"} and len(tokens) >= 2:
                r["brand"] = tokens[1].title()
            else:
                m = re.match(r"([A-ZÇƏĞİÖŞÜ0-9\-]+)", name, flags=re.I)
                if m: r["brand"] = m.group(1).title()
        r["is_on_sale"] = bool(r.get("price_before_sale") and r.get("price_current") and r["price_current"] < r["price_before_sale"])

    logger.info(f"details populated for ~{details_ok}/{len(rows)} rows")
    return rows

if __name__ == "__main__":
    logger.info("starting mgstore scrape…")
    rows = scrape_mgstore(headless=True)

    fieldnames = [
        "nb_name","price_before_sale","price_current","is_on_sale","discount_text",
        "brand","cpu","ram","storage","gpu","product_code","product_url",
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

    out_parquet = r"C:\Users\Livi La Vida Loca\Documents\GitHub\lenovo\mgstore_laptops.parquet"
    os.makedirs(os.path.dirname(out_parquet), exist_ok=True)
    df.to_parquet(out_parquet, engine="pyarrow", index=False)
    logger.info(f"wrote {len(df)} rows to {out_parquet}")
    logger.info("done.")
