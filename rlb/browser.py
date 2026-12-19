import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
window.chrome = window.chrome || {runtime: {}};
"""


def _configure_browsers_path():
    """In a frozen exe Playwright defaults to a .local-browsers folder next to
    its driver; point it at the standard system browser cache instead."""
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return
    if not getattr(sys, "frozen", False):
        return
    local = os.environ.get("LOCALAPPDATA")
    candidates = []
    if local:
        candidates.append(Path(local) / "ms-playwright")
    home = Path.home()
    candidates.append(home / "Library" / "Caches" / "ms-playwright")
    candidates.append(home / ".cache" / "ms-playwright")
    exe_dir = Path(sys.executable).resolve().parent
    candidates.append(exe_dir / "browsers")
    candidates.append(
        exe_dir / "_internal" / "playwright" / "driver" / "package" / ".local-browsers"
    )
    for c in candidates:
        try:
            if c.exists() and any(c.glob("chromium-*")):
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(c)
                return
        except Exception:
            continue
    if local:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(Path(local) / "ms-playwright")


class BrowserSession:
    """Persistent Chromium profile so the operator logs in once per platform."""

    def __init__(self, profile_dir, headless=False):
        self.profile_dir = Path(profile_dir)
        self.headless = bool(headless)
        self.pw = None
        self.ctx = None

    def __enter__(self):
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        _configure_browsers_path()
        self.pw = sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(self.profile_dir),
            channel="chromium" if self.headless else None,
            headless=self.headless,
            viewport={"width": 1440, "height": 1000},
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            args=["--disable-blink-features=AutomationControlled", "--disable-infobars"],
        )
        self.ctx.add_init_script(STEALTH_JS)
        if self.ctx.pages:
            self.ctx.pages[0].wait_for_timeout(200)
        return self.ctx

    def __exit__(self, exc_type, exc, tb):
        try:
            if self.ctx:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass
        return False


def page_fetch(page, url, method="GET", form=None, headers=None, json_body=None):
    """Run fetch() inside the page (same cookies, same origin context)."""
    payload = {
        "url": url,
        "method": method,
        "form": form,
        "headers": headers or {},
        "json_body": json_body,
    }
    return page.evaluate(
        """
        async ({url, method, form, headers, json_body}) => {
            const opt = {method: method, credentials: 'include', headers: Object.assign({}, headers)};
            if (json_body !== null && json_body !== undefined) {
                opt.headers['Content-Type'] = 'application/json; charset=UTF-8';
                opt.body = JSON.stringify(json_body);
            } else if (form) {
                opt.headers['Content-Type'] = 'application/x-www-form-urlencoded; charset=UTF-8';
                opt.body = new URLSearchParams(form).toString();
            }
            const controller = new AbortController();
            opt.signal = controller.signal;
            const timer = setTimeout(() => controller.abort(), 30000);
            try {
                const r = await fetch(url, opt);
                const text = await r.text();
                let json = null;
                try { json = JSON.parse(text); } catch (e) {}
                return {status: r.status, json: json, text: json ? null : text.slice(0, 800)};
            } catch (e) {
                return {status: 0, json: null, text: String(e)};
            } finally {
                clearTimeout(timer);
            }
        }
        """,
        payload,
    )
