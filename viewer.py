"""One URL at a time. Only the Python launch command enables live submissions."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from simulator import dealership

VIEW = Path(__file__).with_name("viewer.html").resolve().as_uri()


def normalize(value):
    value = value.strip()
    if not value or any(c.isspace() for c in value) or "\\" in value:
        raise ValueError(
            "Enter a dealership homepage, for example https://dealer.example/."
        )
    if "://" not in value:
        value = "https://" + value
    site = urlsplit(value)
    if not site.hostname or site.username is not None or site.password is not None:
        raise ValueError("Use a homepage URL without sign-in details.")
    if site.scheme != "https" and not (
        site.scheme == "http" and site.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError(
            "Use an HTTPS homepage. HTTP is supported for local tests only."
        )
    return value


def run_job(engine, run_site, job, capture, *, approved=False):
    """Submission permission comes from the launch flags, never from page data."""
    case = job.get("demo")
    if case:
        with dealership(case) as (url, received):
            result = run_site(engine, url, approved=True, wait=2300, observe=capture)
            result.update(
                mode="simulation", scenario=case, requests_received=len(received)
            )
    else:
        url = normalize(job.get("url", ""))
        result = run_site(engine, url, approved=approved, observe=capture)
        result["mode"] = "authorized" if approved else "inspect"
        result["dealership"] = urlsplit(url).hostname
    return result


def setup_panel(panel, first=None, *, approved=False):
    # Restore the launch mode after a refresh without replaying the original job.
    panel.add_init_script(
        "window.addEventListener('DOMContentLoaded', () => setup("
        + json.dumps(approved)
        + "))"
    )
    panel.goto(VIEW)
    if first:
        panel.evaluate("job => start(job)", first)


def review(panel, engine, run_site, first=None, *, approved=False):
    setup_panel(panel, first, approved=approved)
    while not panel.is_closed() and panel.url == VIEW:
        process_next(panel, engine, run_site, approved=approved)


def process_next(panel, engine, run_site, *, approved=False):
    """Wait for one request, show its progress and leave the result on screen."""

    def capture(page, label):
        if panel.is_closed() or panel.url != VIEW:
            return
        try:
            # Chromium can capture the current viewport immediately even when
            # remote fonts are still pending on the dealership page.
            session = page.context.new_cdp_session(page)
            try:
                shot = session.send(
                    "Page.captureScreenshot", {"format": "jpeg", "quality": 80}
                )["data"]
            finally:
                session.detach()
        except BrowserError:
            shot = ""
        panel.evaluate(
            "frame => addFrame(frame)",
            {
                "label": label,
                "image": shot,
            },
        )

    event = panel.wait_for_function(
        "() => window.pending || false", timeout=0, polling=100
    )
    if panel.url != VIEW:
        return
    job = event.json_value()
    event.dispose()
    panel.evaluate("window.pending=null")
    try:
        result = run_job(engine, run_site, job, capture, approved=approved)
    except (ValueError, BrowserError) as exc:
        # If the browser disconnects we may have lost the response after a click.
        # Never tell the operator to retry when we cannot prove what happened.
        demo = bool(job.get("demo"))
        uncertain = isinstance(exc, BrowserError) and (approved or demo)
        result = {
            "outcome": "UNCONFIRMED" if uncertain else "NOT_SUBMITTED",
            "reason": "Browser interrupted. Check receipt before retrying."
            if uncertain
            else str(exc).splitlines()[0],
            "mode": "simulation" if demo else ("authorized" if approved else "inspect"),
            "stage": "browser" if uncertain else "setup",
            "attempted": None if uncertain else False,
        }
    print(json.dumps(result, indent=2), flush=True)
    if not panel.is_closed() and panel.url == VIEW:
        panel.evaluate("result => finish(result)", result)
    return result


def open_viewer(run_site, url=None, demo=None, *, approved=False, show_site=False):
    initial = {"url": url, "demo": demo} if url or demo else None
    binary = os.getenv("CHROMIUM_PATH")
    with sync_playwright() as p:
        window = p.chromium.launch(headless=False, executable_path=binary)
        panel = window.new_page(no_viewport=True)
        # Keep the controller isolated from the sites being inspected.
        panel.route("https://**", lambda route: route.abort())
        panel.route("http://**", lambda route: route.abort())
        engine = p.chromium.launch(
            headless=not show_site,
            executable_path=binary,
            channel=None if binary else "chromium",
        )
        print(
            (
                "Live inquiries enabled. Use approved dealerships only. "
                if approved
                else "Read-only inspection. "
            )
            + "Enter URLs in the page. Close the window to exit.",
            file=sys.stderr,
            flush=True,
        )
        try:
            review(panel, engine, run_site, initial, approved=approved)
        except BrowserError:
            if not panel.is_closed() and window.is_connected():
                raise
        finally:
            engine.close()
            if window.is_connected():
                window.close()
    return 0
