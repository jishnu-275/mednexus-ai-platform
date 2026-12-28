import re, sys, time
from playwright.sync_api import sync_playwright
BASE = "http://127.0.0.1:8011"
creds = {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(r"^\s+(\w+)\s+(\S+@\S+)\s+(\S+)\s*$", open(sys.argv[1]).read(), re.M)}
bad, errs = [], []
with sync_playwright() as p:
    b = p.chromium.launch(channel="msedge", headless=True)
    for role in ("ADMIN", "DOCTOR", "ANALYST"):
        pg = b.new_page()
        pg.on("console", lambda m: bad.append((role, m.text[:160])) if ("Content Security Policy" in m.text or "Refused to" in m.text) else None)
        pg.on("pageerror", lambda e: errs.append((role, str(e)[:120])))
        pg.goto(BASE + "/login"); pg.get_by_label("Email address").fill(creds[role][0]); pg.get_by_label("Password", exact=True).fill(creds[role][1])
        pg.get_by_role("button", name="Sign in").click(); pg.wait_for_url("**/dashboard"); pg.wait_for_load_state("networkidle")
        hrefs = [a.get_attribute("href") for a in pg.get_by_role("navigation", name="Main").get_by_role("link").all()]
        for h in hrefs:
            pg.goto(BASE + h); pg.wait_for_load_state("networkidle"); time.sleep(0.6)
        pg.goto(BASE + "/query-studio"); pg.get_by_label("Your question").fill("Beds by status"); pg.get_by_role("button", name="Ask", exact=True).click()
        pg.get_by_label("Chart").wait_for(timeout=60000); time.sleep(0.8)
        pg.get_by_label("Chart").select_option("donut"); time.sleep(0.5)
        ok_chart = pg.locator("svg").count() > 0
        print(role, "pages visited:", len(hrefs), "| chart svg present:", ok_chart, flush=True)
        pg.close()
    b.close()
print("CSP violations:", bad or "none"); print("page errors:", errs or "none")
