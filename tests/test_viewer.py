"""Run the actual HTML controls and the Python workflow against local servers."""

import os
import sys

import pytest
from playwright.sync_api import sync_playwright

import main
import viewer
from simulator import dealership


@pytest.mark.parametrize("args", [[], ["--demo", "--headed"], ["--submit"]])
def test_start_window(args, monkeypatch):
    calls = []
    monkeypatch.setattr(sys, "argv", ["main.py", *args])
    monkeypatch.setattr(
        viewer,
        "open_viewer",
        lambda *params, approved: calls.append((*params, approved)) or 0,
    )
    assert main.cli() == 0
    demo = "success" if "--demo" in args else None
    assert calls == [(main.run_site, None, demo, "--submit" in args)]


def test_demo_cannot_enable_live_mode(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "--demo", "--submit"])
    with pytest.raises(SystemExit) as error:
        main.cli()
    assert error.value.code == 2


def test_repeated_checks():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        panel = browser.new_page()
        panel.set_default_timeout(2500)
        viewer.setup_panel(panel, {"demo": "success"})
        assert panel.locator("#inspect").is_disabled()
        result = viewer.process_next(panel, browser, main.run_site)
        assert result["outcome"] == "CONFIRMED"
        assert result["requests_received"] == 1
        assert panel.locator("#steps button").count() == 5
        panel.locator("#steps button").first.click()
        assert panel.locator("#previewTitle").inner_text() == "Homepage"
        panel.locator("#image").click()
        assert panel.locator("#large").is_visible()
        panel.keyboard.press("Escape")
        panel.locator("#url").fill("file:///example.html")
        panel.locator("#inspect").click()
        failed = viewer.process_next(panel, browser, main.run_site)
        assert not failed["attempted"]
        assert panel.locator("#image").is_hidden()
        assert panel.locator("#steps button").count() == 0
        for case in ("success", "grouped"):
            with dealership(case) as (url, received):
                panel.locator("#url").fill(url)
                panel.locator("#url").press("Enter")
                inspection = viewer.process_next(panel, browser, main.run_site)
                assert inspection["mode"] == "inspect"
                assert inspection["form_found"] and not inspection["attempted"]
                assert received == []
                assert panel.locator("#title").inner_text() == "Inquiry form found"
                assert panel.locator("#url").is_editable()
                assert panel.locator("#previewTitle").inner_text() == "Inquiry form"
                assert panel.locator("#image").evaluate("el=>el.naturalWidth") > 0
        panel.reload()
        assert panel.locator("select, #demo").count() == 0
        assert panel.locator("#results").is_hidden()
        assert panel.locator("#session").inner_text() == "Read-only"
        assert panel.locator("#action").inner_text() == "Inspect site"
        assert not panel.evaluate("!!window.pending")
        # A browser-side field cannot override the Python launch mode.
        with dealership() as (url, received):
            panel.evaluate("url=>start({url, approved:true})", url)
            checked = viewer.process_next(panel, browser, main.run_site)
            assert not checked["attempted"] and received == []
        browser.close()


@pytest.mark.parametrize(
    "case,expected,count",
    [
        ("success", "CONFIRMED", 1),
        ("challenge", "BLOCKED", 0),
        ("rejected", "REJECTED", 1),
        ("optimistic", "UNCONFIRMED", 0),
        ("timeout", "UNCONFIRMED", 1),
    ],
)
def test_submission_window(case, expected, count):
    with sync_playwright() as p, dealership(case) as (url, received):
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        panel = browser.new_page()
        panel.set_default_timeout(2500)
        viewer.setup_panel(panel, approved=True)
        assert panel.locator("#session").inner_text() == "Live mode"
        assert panel.locator("#action").inner_text() == "Run inquiry"
        assert panel.locator("#results").is_hidden()
        assert panel.locator("button:visible").count() == 1
        assert panel.locator("select, #demo").count() == 0
        panel.locator("#url").fill(url)
        panel.locator("#inspect").click()
        assert panel.locator("#inspect").is_disabled()
        assert not panel.locator("#url").is_editable()
        result = viewer.process_next(panel, browser, main.run_site, approved=True)
        assert result["mode"] == "authorized"
        assert result["outcome"] == expected
        assert len(received) == count
        assert panel.locator("#reason").inner_text() == result["reason"]
        if result["attempted"]:
            assert not panel.locator("#url").input_value()
            assert panel.locator("#inspect").is_disabled()
            panel.locator("#url").press("Enter")
            assert not panel.evaluate("!!window.pending")
            assert result["vin"] in panel.locator("#metrics").inner_text()
        if count and case != "timeout":
            assert (
                f"HTTP {result['post_status']}"
                in panel.locator("#metrics").inner_text()
            )
        panel.reload()
        assert not panel.evaluate("!!window.pending")
        assert panel.locator("#session").inner_text() == "Live mode"
        assert len(received) == count
        browser.close()


def test_window_loses_result_after_submission():
    def lost_response(engine, url, **options):
        result = main.run_site(engine, url, **options)
        assert result["attempted"]
        raise viewer.BrowserError("Connection closed")

    with sync_playwright() as p, dealership() as (url, received):
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        panel = browser.new_page()
        viewer.setup_panel(panel, approved=True)
        panel.locator("#url").fill(url)
        panel.locator("#inspect").click()
        result = viewer.process_next(panel, browser, lost_response, approved=True)
        assert result["outcome"] == "UNCONFIRMED"
        assert result["attempted"] is None
        assert len(received) == 1
        assert not panel.locator("#url").input_value()
        browser.close()
