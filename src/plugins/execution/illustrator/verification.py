"""Exercise the delivered document in a disposable offline browser context."""
import asyncio
from html import escape
import re

from playwright.async_api import Page, async_playwright


def sandbox_document(html: str) -> str:
    """Apply the same resource restrictions during verification and publication."""
    if not re.search(r"<html\b", html, re.I) or not re.search(r"</html\s*>", html, re.I):
        raise ValueError("Expected a complete HTML document")
    return f"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>交互插图</title>
<style>html,body,iframe{{border:0;margin:0;width:100%;height:100%;display:block;color-scheme:light dark}}</style>
</head><body><iframe title="交互插图" sandbox="allow-scripts" srcdoc="{escape(html)}"></iframe></body></html>"""


async def _exercise(page: Page, document: str) -> str:
    page.set_default_timeout(4000)
    failures = []
    page.on("pageerror", lambda _: failures.append("script error"))
    page.on("console", lambda msg: failures.append("console error") if msg.type == "error" else None)
    page.on("request", lambda _: failures.append("external request"))
    await page.set_content(document)
    frame = page.frame_locator("iframe")
    control = frame.locator('input[type="range"][data-control]')
    result = frame.locator("[data-result]")
    reset = frame.locator("button[data-reset]")
    if await result.locator("[data-control]").count():
        raise ValueError("The result must be separate from the slider")
    label = await control.evaluate("""el => el.getAttribute('aria-label')
        || document.getElementById(el.getAttribute('aria-labelledby'))?.innerText
        || el.labels[0]?.innerText || ''""")
    if not label.strip():
        raise ValueError("Missing primary slider label")
    initial = await control.input_value()
    before = (await result.inner_text()).strip()
    image = await result.screenshot(animations="disabled")
    await control.press("End")
    if float(await control.input_value()) == float(initial):
        await control.press("Home")
    changed = await control.input_value()
    updated = await result.screenshot(animations="disabled")
    after = (await result.inner_text()).strip()
    if float(changed) == float(initial) or updated == image or not before or not after or before == after:
        raise ValueError("Moving the slider did not change the rendered result and text")
    await reset.click()
    await result.wait_for(state="visible")
    restored = (await result.inner_text()).strip()
    if float(await control.input_value()) != float(initial) or restored != before:
        raise ValueError("Reset did not restore the slider and visible result text")
    await page.emulate_media(color_scheme="dark")
    await page.set_viewport_size({"width": 375, "height": 740})
    await result.wait_for(state="visible")
    if await frame.locator("html").evaluate("el => el.scrollWidth > el.clientWidth + 1"):
        raise ValueError("Horizontal overflow in narrow view")
    if failures:
        raise ValueError(f"Illustration browser check failed: {failures[0]}")
    return (
        f"Firefox 离线实测，主控件 {label[:80]}。以下文字采自插图页面。\n"
        f"初始值 {initial} → {before[:240]}\n调至 {changed} → {after[:240]}\n"
        f"重置回 {initial} → {restored[:240]}\n"
        "结果区域截图随调节发生变化。375px 深色视口下结果可见且页面无横向溢出。"
        "未自动核对公式、数据或预期观察。"
    )


async def verify_interaction(document: str) -> str:
    """Never execute the model's JavaScript in the application process."""
    async with asyncio.timeout(25), async_playwright() as playwright:
        browser = await playwright.firefox.launch(firefox_user_prefs={"media.peerconnection.enabled": False})
        try:
            context = await browser.new_context(
                offline=True, service_workers="block", accept_downloads=False,
                viewport={"width": 900, "height": 740}, color_scheme="light",
            )
            await context.route("**/*", lambda route: route.abort())
            return await _exercise(await context.new_page(), document)
        finally:
            await browser.close()
