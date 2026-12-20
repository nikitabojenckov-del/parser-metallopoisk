#!/usr/bin/env python3
"""Разведка mc.ru v7: региональные URL каталога на реальном слаге."""
import re
from playwright.sync_api import sync_playwright

SLUG = "armatura_10_a1_razmer_10_marka_st3_dlina_11700"
CITIES = ["speterburg", "msk", "novosibirsk", "ekaterinburg"]

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    page = b.new_page(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                 "AppleWebKit/537.36 (KHTML, like Gecko) "
                                 "Chrome/120.0 Safari/537.36",
                      locale="ru-RU")
    for city in CITIES:
        url = f"https://mc.ru/region/{city}/metalloprokat/{SLUG}"
        try:
            r = page.goto(url, timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(3500)
            html = page.content()
            text = re.sub(r"<[^>]+>", " ", html)
            prices = re.findall(r"\d[\d ]{3,}\s*(?:руб|₽)", text)[:3]
            loc = ""
            try:
                loc = page.eval_on_selector(
                    "[class*='headerLocation' i]",
                    "e => (e.innerText||'').trim()")
            except Exception:
                pass
            print(f"{city:13} {r.status if r else '?'} | локация: {loc[:20]} | "
                  f"цены: {prices}")
        except Exception as e:
            print(f"{city:13} ERR {type(e).__name__}")
    b.close()
