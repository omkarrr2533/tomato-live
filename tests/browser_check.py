"""Run against an isolated demo instance with Chrome and Playwright installed."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

OUTPUT = Path("screenshots")
OUTPUT.mkdir(exist_ok=True)


def exercise(browser, width, height, name):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  timezone_id="Asia/Kolkata", locale="en-IN")
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("response", lambda r: errors.append(f"{r.status}: {r.url}") if r.status >= 400 else None)
    try:
        page.goto("http://127.0.0.1:8000/demo", wait_until="domcontentloaded")
        expect(page.locator("#app")).to_be_visible()
        expect(page.locator("#connection")).to_have_text("Live tracking")
        rider = page.locator("#rider")
        expect(rider).to_have_attribute("visibility", "visible")
        assert page.locator("body").evaluate("(e) => e.scrollWidth <= innerWidth")
        assert page.locator("#streets").evaluate("""map => {
            const r = map.getBoundingClientRect();
            return [...map.querySelectorAll('g.marker')].every(el => {
                const b = el.getBoundingClientRect();
                return b.x >= r.x && b.right <= r.right && b.y >= r.y && b.bottom <= r.bottom;
            });
        }""")
        expect(page.locator("#finish")).to_be_visible()
        page.screenshot(path=OUTPUT / f"{name}.png", full_page=True)
        start = rider.get_attribute("transform")
        expect(rider).not_to_have_attribute("transform", start, timeout=12000)
        page.locator("#zoomIn").click()
        expect(page.locator("#zoomOut")).to_be_enabled()
        page.locator("#center").click()
        expect(page.locator("#zoomOut")).to_be_disabled()
        page.locator("#receiptButton").click()
        expect(page.locator("#lines")).to_contain_text("Paid")
        page.locator("#support").click()
        page.get_by_text("Where is my order?", exact=True).click()
        expect(page.locator("#messages .a")).to_contain_text("picked up", ignore_case=True)
        page.keyboard.press("Escape")
        page.locator("#new").click()
        page.locator("#menu").select_option("Lime soda")
        page.locator("#more").click()
        page.locator("#drop").select_option("office")
        page.locator("#confirm").click()
        expect(page.locator("#item")).to_have_text("2 × Lime soda")
        expect(page.locator("#total")).to_contain_text("178")
        expect(page.locator("#address")).to_have_text("Office")
        page.locator("#cancelOrder").click()
        page.locator("#confirmCancel").click()
        expect(page.locator("#estimate")).to_have_text("Cancelled")
        page.locator("#ordersTab").click()
        expect(page.locator("#history button")).to_have_count(2)
        page.locator("#history button").last.click()
        page.locator("#finish").click()
        expect(page.locator("#estimate")).to_have_text("Delivered")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator("#estimate")).to_have_text("Delivered")
        assert not errors, errors
        print(f"{name}: browser flow passed")
    except Exception:
        print("Browser errors", errors)
        page.screenshot(path=OUTPUT / f"{name}-failure.png", full_page=True)
        raise
    finally:
        context.close()


def device_trip(browser):
    """Separate browser contexts with controlled GPS fixes. No simulator endpoints."""
    origin = "http://127.0.0.1:8000"
    customer = browser.new_context(viewport={"width": 1360, "height": 850},
                                   geolocation={"latitude": 18.532, "longitude": 73.871},
                                   permissions=["geolocation", "clipboard-read", "clipboard-write"])
    driver = browser.new_context(viewport={"width": 390, "height": 844},
                                 geolocation={"latitude": 18.531, "longitude": 73.87},
                                 permissions=["geolocation"])
    try:
        c = customer.new_page()
        c.set_default_timeout(15000)
        c.goto(origin, wait_until="domcontentloaded")
        c.locator("#delivery").click()
        c.locator("#locate").click()
        expect(c.locator("#to")).to_contain_text("18.532")
        c.locator("#manual").click()
        c.locator("#lat").fill("18.530")
        c.locator("#lng").fill("73.868")
        c.get_by_text("Set point", exact=True).click()
        c.locator("#create").click()
        c.locator("#copyLink").click()
        expect(c.locator("#copyLink")).to_have_text("Link copied")
        invitation = c.evaluate("navigator.clipboard.readText()")
        assert invitation.startswith(origin + "/rider#")
        r = driver.new_page()
        r.set_default_timeout(18000)
        r.goto(invitation, wait_until="domcontentloaded")
        r.locator("#redeem").click()
        r.locator("#gpsToggle").click()
        expect(r.locator("#action")).to_contain_text("Accept offer", timeout=16000)
        r.locator("#action").click()
        expect(c.locator("#hint")).to_have_text("Live GPS", timeout=15000)
        expect(r.locator("#action")).to_have_text("Confirm pickup", timeout=8000)
        r.locator("#action").click()
        expect(c.locator("#phase")).to_have_text("On the way", timeout=10000)
        for page, name in [(c, "customer"), (r, "rider")]:
            assert page.locator("body").evaluate("(el) => el.scrollWidth <= innerWidth")
            page.screenshot(path=OUTPUT / f"{name}.png", full_page=True)
        r.locator("#gpsToggle").click()
        expect(c.locator("#hint")).to_have_text("GPS offline", timeout=15000)
        driver.set_geolocation({"latitude": 18.532, "longitude": 73.871})
        r.locator("#gpsToggle").click()
        expect(c.locator("#hint")).to_have_text("Live GPS", timeout=15000)
        r.locator("#action").click()
        expect(c.locator("#phase")).to_have_text("Delivered", timeout=15000)
        print("Two-device browser flow passed")
    finally:
        driver.close()
        customer.close()


if __name__ == "__main__":
    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome")
        try:
            exercise(browser, 1440, 960, "desktop")
            exercise(browser, 390, 844, "mobile")
            device_trip(browser)
        finally:
            browser.close()
