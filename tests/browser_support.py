"""A real headless browser for the pages, driven with the standard library only.

No browser library is a dependency: the test finds a Chrome or Chromium binary already on
``PATH`` and speaks the DevTools protocol to it over a pipe (``--remote-debugging-pipe``: JSON
messages ended by NUL on the child's file descriptors 3 and 4), so no DevTools port is opened.
Without a binary the tests that need one are skipped and say so.

The browser cannot reach a Unix socket, so :class:`PageProxy` (``tests/page_proxy.py``)
stands in for the private network's HTTPS proxy. The browser resolves the page's name to the
proxy's port (``--host-resolver-rules``), so it sends the real ``Host`` and ``Origin`` the web
program checks, and the proxy counts the event streams where the server sees them.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from tests import js_coverage
from tests.page_proxy import EVENTS_PATH, PageProxy
from tests.web_support import PAGE

BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
__all__ = ["EVENTS_PATH", "Browser", "BrowserRig", "PageProxy", "browser_binary"]


def browser_binary() -> str | None:
    for name in BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    return None


# -- the browser ----------------------------------------------------------------------


#: How many times a page that lost a resource to a network change is opened again.
REOPEN = 3
NETWORK_CHANGED = "net::ERR_NETWORK_CHANGED"
#: Whether a script or stylesheet of the page shown never arrived (status 0).
_LOST_A_RESOURCE = (
    "performance.getEntriesByType('resource').some((r) => r.responseStatus === 0"
    " && ['script', 'link'].includes(r.initiatorType))"
)


class BrowserError(Exception):
    pass


class Browser:
    """Headless Chrome on a DevTools pipe, with one page target attached."""

    def __init__(self, binary: str, proxy: PageProxy, profile: Path):
        to_child_r, self._to_child = os.pipe()
        self._from_child, from_child_w = os.pipe()
        args = [
            binary,
            "--headless=new",
            "--remote-debugging-pipe",
            f"--user-data-dir={profile}",
            f"--host-resolver-rules=MAP {PAGE} 127.0.0.1:{proxy.port}",
            f"--ignore-certificate-errors-spki-list={proxy.spki}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-gpu",
            "--mute-audio",
            # the cookie key from a fixed store: the desktop keyring may be locked, and Chrome
            # then waits for it before its first request
            "--password-store=basic",
            "about:blank",
        ]

        def fds() -> None:  # the child reads commands on 3 and writes answers on 4
            os.dup2(to_child_r, 3)
            os.dup2(from_child_w, 4)

        self.proc = subprocess.Popen(  # noqa: S603 - a fixed argv, no shell
            args,
            close_fds=False,  # 3 and 4 are made by dup2 in the child; Python's own are CLOEXEC
            preexec_fn=fds,  # noqa: PLW1509 - only dup2 before exec
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os.close(to_child_r)
        os.close(from_child_w)
        self._buf = b""
        self._next_id = 0
        self.events: list[dict[str, Any]] = []
        self.session = ""
        target = self.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        attached = self.call("Target.attachToTarget", {"targetId": target, "flatten": True})
        self.session = attached["sessionId"]
        for domain in ("Page.enable", "Runtime.enable", "Log.enable"):
            self.call(domain)
        js_coverage.start(self)

    def _send(self, message: dict[str, Any]) -> None:
        os.write(self._to_child, json.dumps(message).encode() + b"\0")

    def _read(self, deadline: float) -> dict[str, Any]:
        while b"\0" not in self._buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError("the browser did not answer in time")
            ready, _, _ = select.select([self._from_child], [], [], left)
            if ready:
                chunk = os.read(self._from_child, 1 << 20)
                if not chunk:
                    raise BrowserError("the browser closed its pipe")
                self._buf += chunk
        line, self._buf = self._buf.split(b"\0", 1)
        return json.loads(line)

    def call(self, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        self._next_id += 1
        message: dict[str, Any] = {"id": self._next_id, "method": method, "params": params or {}}
        if self.session:
            message["sessionId"] = self.session
        self._send(message)
        deadline = time.monotonic() + timeout
        while True:
            got = self._read(deadline)
            if got.get("id") == self._next_id:
                if "error" in got:
                    raise BrowserError(f"{method}: {got['error']}")
                return got.get("result", {})
            self.events.append(got)

    def wait_event(self, method: str, timeout: float = 30.0) -> dict[str, Any]:
        """The next DevTools event named ``method`` (earlier ones are kept in ``events``)."""
        deadline = time.monotonic() + timeout
        for index, event in enumerate(self.events):
            if event.get("method") == method:
                return self.events.pop(index)
        while True:
            got = self._read(deadline)
            if got.get("method") == method:
                return got
            self.events.append(got)

    def phone(self, width: int = 390, height: int = 844) -> None:
        """A phone's screen: ``width`` CSS pixels, touch, the mobile viewport rules."""
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 3, "mobile": True},
        )
        self.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 5})

    def open(self, url: str) -> None:
        """Open ``url``. When the host's network interfaces change (a container starting on
        the test machine does it), Chrome ends requests in flight with ERR_NETWORK_CHANGED, so
        a page can arrive without its script or stylesheet: such a page is opened again, at
        most :data:`REOPEN` times. Nothing else is retried."""
        for _ in range(REOPEN + 1):
            self.events = [e for e in self.events if e.get("method") != "Page.loadEventFired"]
            js_coverage.take(self)  # what the page shown ran, before it is replaced
            self.call("Page.navigate", {"url": url})
            self.wait_event("Page.loadEventFired")
            if not self.eval(_LOST_A_RESOURCE):
                return

    def eval(self, expression: str, timeout: float = 30.0) -> Any:
        """The value of a JavaScript expression in the page (a promise is awaited)."""
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
            timeout=timeout,
        )
        if "exceptionDetails" in result:
            raise BrowserError(json.dumps(result["exceptionDetails"])[:2000])
        return result["result"].get("value")

    def wait_for(self, condition: str, timeout_ms: int = 15000) -> Any:
        """Wait in the page until ``condition`` (an expression) is truthy; its value.

        The page is watched with a MutationObserver and its resize event, with a deadline, so the
        test waits for the page to change, never for a fixed time.
        """
        script = (
            "new Promise((resolve, reject) => {"
            f" const check = () => {{ try {{ return ({condition}); }}"
            " catch (e) { return null; } };"
            " const first = check(); if (first) { resolve(first); return; }"
            " const changed = () => { const v = check(); if (v) { observer.disconnect();"
            "   window.removeEventListener('resize', changed); clearTimeout(timer);"
            "   resolve(v); } };"
            " const observer = new MutationObserver(changed);"
            " window.addEventListener('resize', changed);"
            f" const timer = setTimeout(() => {{ observer.disconnect();"
            f"   reject(new Error('timed out waiting for: ' + {json.dumps(condition)}"
            "     + ' at ' + location.pathname + location.search + ' showing: '"
            "     + (document.body ? document.body.innerText.slice(0, 300) : '')"
            "     + ' storage: ' + JSON.stringify(Object.entries(sessionStorage))"
            "     + ' loaded: ' + performance.getEntriesByType('resource').map((r) =>"
            "       r.name.split('/').pop() + '=' + r.responseStatus).join(' ')"
            "     + ' nav: ' + performance.getEntriesByType('navigation').map((n) =>"
            "       n.type + '/' + n.redirectCount + '/' + n.responseStatus).join(' ')));"
            " },"
            f" {timeout_ms});"
            " observer.observe(document, {subtree: true, childList: true, attributes: true,"
            "   characterData: true}); })"
        )
        return self.eval(script, timeout=timeout_ms / 1000 + 10)

    def problems(self) -> list[str]:
        """Script errors and policy violations the browser reported so far."""
        found = []
        for event in self.events:
            method = event.get("method")
            params = event.get("params", {})
            if method == "Runtime.exceptionThrown":
                found.append(json.dumps(params.get("exceptionDetails", {}))[:500])
            elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
                found.append(params["entry"].get("text", "")[:500])
        return [text for text in found if NETWORK_CHANGED not in text]  # the host's, see open()

    def close(self) -> None:
        js_coverage.take(self)
        try:
            self._send({"id": 0, "method": "Browser.close"})
        except OSError:
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        os.close(self._to_child)
        os.close(self._from_child)


class BrowserRig:
    """A proxy and a browser for one person; closed together."""

    def __init__(self, binary: str, web_socket: Path, login: str):
        self._dir = tempfile.TemporaryDirectory(prefix="cc-browser-")
        base = Path(self._dir.name)
        self.proxy = PageProxy(web_socket, login, base)
        try:
            self.browser = Browser(binary, self.proxy, base / "profile")
        except BaseException:
            self.proxy.close()
            self._dir.cleanup()
            raise

    def url(self, path: str) -> str:
        return f"https://{PAGE}{path}"

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self.proxy.close()
            self._dir.cleanup()
