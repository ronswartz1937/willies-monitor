"""Playwright browser automation with two independent detection paths."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from playwright.async_api import Browser, Page, Playwright, async_playwright

logger = logging.getLogger(__name__)

BASE_URL = "https://drinkwillies.com"
NAV_TIMEOUT_MS = 30_000
AGE_GATE_TIMEOUT_MS = 5_000
LOGS_DIR = Path(__file__).parent / "logs"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

TARGET_PRODUCT_RE = re.compile(
    r"WILLIE.?S REMEDY.*(?:5\s*MG|THC|SELTZER|BLACK CHERRY LIME|8[\s-]*pack)",
    re.IGNORECASE | re.DOTALL,
)
REMEDY_SHORT_RE = re.compile(r"WILLIE.?S REMEDY", re.IGNORECASE)
CHERRY_LIME_RE = re.compile(r"BLACK CHERRY LIME", re.IGNORECASE)
SOLD_OUT_RE = re.compile(r"sold\s*out|out of stock|unavailable", re.IGNORECASE)
ADD_TO_CART_RE = re.compile(r"add(\s+to\s+cart)?|add\s*\+", re.IGNORECASE)

PathResult = dict[str, Any]


def _result(result: str, detail: str, error: Optional[str] = None) -> PathResult:
    return {"result": result, "detail": detail, "error": error}


def _coordinator_result(
    fast: PathResult,
    slow: Optional[PathResult],
    final: str,
    should_notify: bool,
    notify_admin_only: bool,
) -> dict[str, Any]:
    return {
        "fast": fast,
        "slow": slow,
        "final": final,
        "should_notify": should_notify,
        "notify_admin_only": notify_admin_only,
    }


async def _save_error_screenshot(page: Page, label: str) -> Optional[str]:
    """Save a screenshot on error; return the file path or None on failure."""
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        path = LOGS_DIR / f"error_{timestamp}.png"
        await page.screenshot(path=path, full_page=True)
        logger.info("Saved error screenshot to %s", path)
        return str(path)
    except Exception as exc:
        logger.warning("Failed to save error screenshot: %s", exc)
        return None


async def _launch_browser(playwright: Playwright) -> tuple[Browser, Page]:
    browser = await playwright.chromium.launch(headless=True, slow_mo=500)
    context = await browser.new_context(
        viewport={"width": 1280, "height": 800},
        user_agent=USER_AGENT,
    )
    context.set_default_timeout(NAV_TIMEOUT_MS)
    page = await context.new_page()
    return browser, page


async def _handle_age_gate(page: Page) -> None:
    """Dismiss the age gate if present; ignore if it does not appear."""
    try:
        button = page.get_by_role(
            "button",
            name=re.compile(r"I.?M OVER 21", re.IGNORECASE),
        )
        if await button.count() > 0:
            await button.first.click(timeout=AGE_GATE_TIMEOUT_MS)
            return
        text_match = page.get_by_text(re.compile(r"I.?M OVER 21", re.IGNORECASE))
        if await text_match.count() > 0:
            await text_match.first.click(timeout=AGE_GATE_TIMEOUT_MS)
    except Exception:
        logger.debug("Age gate not found or already dismissed")


async def _click_nav_item(page: Page, *labels: str) -> None:
    """Click the first visible nav control matching one of the given labels."""
    last_error: Optional[Exception] = None
    for label in labels:
        pattern = re.compile(re.escape(label), re.IGNORECASE)
        candidates = [
            page.get_by_role("link", name=pattern),
            page.get_by_role("button", name=pattern),
            page.get_by_text(pattern, exact=False),
        ]
        for locator in candidates:
            try:
                if await locator.count() == 0:
                    continue
                target = locator.first
                await target.wait_for(state="visible", timeout=NAV_TIMEOUT_MS)
                await target.click(timeout=NAV_TIMEOUT_MS)
                return
            except Exception as exc:
                last_error = exc
                continue
    message = f"Could not find navigation item: {', '.join(labels)}"
    if last_error:
        raise TimeoutError(message) from last_error
    raise TimeoutError(message)


async def _wait_for_navigation(page: Page) -> None:
    await page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
    try:
        await page.wait_for_load_state("networkidle", timeout=NAV_TIMEOUT_MS)
    except Exception:
        await page.wait_for_load_state("load", timeout=NAV_TIMEOUT_MS)


async def _find_product_card(page: Page):
    """Locate the product card for the monitored Willie's Remedy seltzer."""
    specific = page.locator("*").filter(has_text=TARGET_PRODUCT_RE)
    if await specific.count() > 0:
        return specific.first

    cherry = page.get_by_text(CHERRY_LIME_RE)
    if await cherry.count() > 0:
        card = cherry.first.locator(
            "xpath=ancestor::*[contains(@class,'product') or contains(@class,'card') "
            "or contains(@class,'grid__item') or self::article][1]"
        )
        if await card.count() > 0:
            return card.first
        return cherry.first

    remedy = page.get_by_text(REMEDY_SHORT_RE)
    if await remedy.count() > 0:
        card = remedy.first.locator(
            "xpath=ancestor::*[contains(@class,'product') or contains(@class,'card') "
            "or contains(@class,'grid__item') or self::article][1]"
        )
        if await card.count() > 0:
            return card.first
        return remedy.first

    return None


async def _evaluate_product_availability(page: Page) -> PathResult:
    """Determine stock status from the current product or collection page."""
    card = await _find_product_card(page)
    if card is None:
        return _result("unknown", "Willie's Remedy product not found on page")

    card_text = await card.inner_text()
    normalized = " ".join(card_text.split())
    if SOLD_OUT_RE.search(normalized) or re.search(
        r"coming\s+soon", normalized, re.IGNORECASE
    ):
        return _result("out_of_stock", "Product found with sold-out indicator")

    add_controls = card.get_by_role("button", name=ADD_TO_CART_RE)
    add_controls = add_controls.or_(card.get_by_role("link", name=ADD_TO_CART_RE))
    add_controls = add_controls.or_(card.get_by_text(ADD_TO_CART_RE))

    if await add_controls.count() > 0:
        control = add_controls.first
        try:
            if await control.is_disabled():
                return _result(
                    "out_of_stock",
                    "Product found but add-to-cart control is disabled",
                )
        except Exception:
            pass
        return _result("in_stock", "Product found with add-to-cart available")

    if re.search(r"add to cart", normalized, re.IGNORECASE):
        return _result("in_stock", "Product page shows add-to-cart text")

    return _result(
        "unknown",
        "Product located but availability could not be determined",
    )


async def _run_path(
    label: str,
    steps,
) -> PathResult:
    browser: Optional[Browser] = None
    page: Optional[Page] = None
    try:
        async with async_playwright() as playwright:
            browser, page = await _launch_browser(playwright)
            return await steps(page)
    except Exception as exc:
        logger.exception("%s path failed", label)
        detail = f"{label} path failed: {exc}"
        screenshot = None
        if page is not None:
            screenshot = await _save_error_screenshot(page, label)
            if screenshot:
                detail = f"{detail} (screenshot: {screenshot})"
        return _result("error", detail, str(exc))
    finally:
        if browser is not None:
            await browser.close()


async def fast_path_check() -> PathResult:
    """
    Fast detection: browse SHOP → SELTZER CANS and inspect the product page.
    """

    async def _steps(page: Page) -> PathResult:
        await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await _handle_age_gate(page)

        await _click_nav_item(page, "SHOP")
        await _wait_for_navigation(page)

        await _click_nav_item(page, "SELTZER CANS", "SELTZER", "Seltzer Cans")
        await _wait_for_navigation(page)

        current_url = page.url.lower()
        if "coming-soon" in current_url:
            return _result(
                "out_of_stock",
                f"Redirected to coming-soon page: {page.url}",
            )

        return await _evaluate_product_availability(page)

    return await _run_path("fast", _steps)


async def slow_path_check() -> PathResult:
    """
    Slow detection: add LUCK TOTE to cart, upsell Willie's Remedy, attempt checkout.
    """

    async def _steps(page: Page) -> PathResult:
        await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await _handle_age_gate(page)

        await _click_nav_item(page, "SHOP")
        await _wait_for_navigation(page)

        await _click_nav_item(page, "MERCH")
        await _wait_for_navigation(page)

        luck_tote = page.get_by_text(re.compile(r"LUCK TOTE", re.IGNORECASE))
        if await luck_tote.count() == 0:
            luck_tote = page.get_by_text(re.compile(r"\$18\.00"))

        if await luck_tote.count() == 0:
            return _result("unknown", "LUCK TOTE product not found on MERCH page")

        tote_card = luck_tote.first.locator(
            "xpath=ancestor::*[contains(@class,'product') or contains(@class,'card') "
            "or contains(@class,'grid__item') or self::article][1]"
        )
        if await tote_card.count() == 0:
            tote_card = luck_tote.first

        add_tote = tote_card.get_by_role("button", name=ADD_TO_CART_RE)
        add_tote = add_tote.or_(tote_card.get_by_role("link", name=ADD_TO_CART_RE))
        add_tote = add_tote.or_(tote_card.get_by_text(ADD_TO_CART_RE))
        if await add_tote.count() == 0:
            return _result("unknown", "Add to Cart not found for LUCK TOTE")

        await add_tote.first.click(timeout=NAV_TIMEOUT_MS)

        cart_pane = page.locator(
            "[class*='cart-drawer'], [id*='CartDrawer'], [data-cart-drawer], "
            "[class*='cart__items'], aside"
        ).filter(has_text=re.compile(r"cart|checkout|subtotal", re.IGNORECASE))
        if await cart_pane.count() == 0:
            cart_pane = page.locator("body")
        else:
            cart_pane = cart_pane.first

        await cart_pane.wait_for(state="visible", timeout=NAV_TIMEOUT_MS)

        try:
            await cart_pane.evaluate(
                "(el) => { el.scrollTop = el.scrollHeight; }"
            )
        except Exception:
            await page.mouse.wheel(0, 1200)

        remedy_row = cart_pane.get_by_text(
            re.compile(
                r"WILLIE.?S REMEDY.*(?:SELTZER|BLACK CHERRY|5\s*MG)",
                re.IGNORECASE,
            )
        )
        if await remedy_row.count() == 0:
            remedy_row = cart_pane.get_by_text(REMEDY_SHORT_RE)

        if await remedy_row.count() == 0:
            return _result(
                "unknown",
                "Willie's Remedy upsell not found in cart pane",
            )

        remedy_container = remedy_row.first.locator(
            "xpath=ancestor::*[self::li or self::div or self::article][position()<=6][1]"
        )
        if await remedy_container.count() == 0:
            remedy_container = remedy_row.first

        add_remedy = remedy_container.get_by_role(
            "button",
            name=re.compile(r"^ADD$|^ADD\s|add", re.IGNORECASE),
        )
        add_remedy = add_remedy.or_(
            remedy_container.get_by_text(re.compile(r"^ADD$", re.IGNORECASE))
        )
        if await add_remedy.count() == 0:
            return _result(
                "unknown",
                "ADD button not found next to Willie's Remedy in cart",
            )

        await add_remedy.first.click(timeout=NAV_TIMEOUT_MS)

        await page.wait_for_function(
            """() => {
                const text = document.body.innerText.toLowerCase();
                return text.includes('luck tote')
                    && (text.includes("willie's remedy") || text.includes('willies remedy'));
            }""",
            timeout=NAV_TIMEOUT_MS,
        )

        checkout = page.get_by_role(
            "button",
            name=re.compile(r"checkout securely", re.IGNORECASE),
        )
        checkout = checkout.or_(
            page.get_by_text(re.compile(r"checkout securely", re.IGNORECASE))
        )
        if await checkout.count() == 0:
            return _result("unknown", "CHECKOUT SECURELY button not found")

        await checkout.first.click(timeout=NAV_TIMEOUT_MS)

        sold_out_modal = page.locator(
            "[role='dialog'], .modal, [class*='modal'], [class*='drawer']"
        ).filter(has_text=SOLD_OUT_RE)
        sold_out_modal = sold_out_modal.or_(
            page.get_by_text(re.compile(r"^SOLD OUT$", re.IGNORECASE))
        )

        try:
            await sold_out_modal.first.wait_for(
                state="visible",
                timeout=10_000,
            )
            return _result(
                "out_of_stock",
                "SOLD OUT modal appeared during checkout",
            )
        except Exception:
            return _result(
                "in_stock",
                "Checkout proceeded without a sold-out modal",
            )

    return await _run_path("slow", _steps)


async def run_stock_check() -> dict[str, Any]:
    """
    Run fast and slow detection paths and reconcile results.

    Fast out_of_stock skips slow. Fast in_stock confirms via slow. Unknown/error
    falls back to slow unless both paths error.
    """
    fast = await fast_path_check()

    if fast["result"] == "out_of_stock":
        return _coordinator_result(fast, None, "out_of_stock", False, False)

    if fast["result"] == "in_stock":
        slow = await slow_path_check()
        if slow["result"] == "in_stock":
            return _coordinator_result(fast, slow, "in_stock", True, False)
        if slow["result"] == "error":
            noted_fast = {
                **fast,
                "detail": (
                    f"{fast['detail']}; slow path error: {slow.get('error') or slow['detail']}"
                ),
            }
            return _coordinator_result(noted_fast, slow, "in_stock", True, False)
        return _coordinator_result(fast, slow, "disagreement", False, True)

    slow = await slow_path_check()

    if fast["result"] == "error" and slow["result"] == "error":
        return _coordinator_result(fast, slow, "error", False, False)

    if slow["result"] != "error":
        final = slow["result"]
        should_notify = final == "in_stock"
        return _coordinator_result(fast, slow, final, should_notify, False)

    final = fast["result"] if fast["result"] != "error" else "error"
    return _coordinator_result(fast, slow, final, False, False)
