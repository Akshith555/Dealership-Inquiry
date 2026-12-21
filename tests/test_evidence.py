"""Browser regressions for the live observations. All traffic stays local or is fulfilled in memory."""

import json
import os
import sys

import pytest
from playwright.sync_api import sync_playwright

import main
import viewer
from simulator import dealership


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        engine = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        yield engine
        engine.close()


@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("step", ["Homepage", "New inventory"])
def test_access_stop(browser, status, step):
    page = browser.new_page()
    visits = []

    def serve(route):
        request = route.request
        visits.append(request.method)
        if step == "New inventory" and "/inv" not in request.url:
            return route.fulfill(
                content_type="text/html",
                body='<a href="/inv?token=private">New inventory</a>',
            )
        route.fulfill(status=status, content_type="text/html", body="<h1>Denied</h1>")

    page.route("**/*", serve)
    try:
        result = main.workflow(
            page, "https://dealer.example/?q=private", approved=True, wait=800
        )
        assert result["outcome"] == "BLOCKED" and result["http_status"] == status
        assert result["page_step"] == step
        assert result["attempted"] is False and "private" not in json.dumps(result)
        assert visits == ["GET"] * (1 if step == "Homepage" else 2)
    finally:
        page.close()


def test_blocked_dashboard(browser):
    with dealership("forbidden") as (url, received):
        panel = browser.new_page()
        try:
            viewer.setup_panel(panel, {"url": url}, approved=True)
            result = viewer.process_next(panel, browser, main.run_site, approved=True)
            assert result["outcome"] == "BLOCKED" and not received
            assert "HTTP 403" in panel.locator("#metrics").inner_text()
            assert "Homepage blocked" in panel.locator("#previewTitle").inner_text()
            assert panel.locator("#image").evaluate("el=>el.naturalWidth") > 0
        finally:
            panel.close()


def test_brand_navigation(browser):
    page = browser.new_page()
    page.route(
        "**/*",
        lambda route: route.fulfill(
            content_type="text/html",
            body="""
      <a href="/inventory/new-specials/">New Example</a>
      <a href="/inventory/used/">New Example</a>
      <a href="/inventory/new-vehicles/">New Example</a>
      <a href="/service/">New Example</a>
    """,
        ),
    )
    page.goto("https://dealer.example/")
    try:
        assert [x["url"] for x in main.inventory_options(page, 600)] == [
            "https://dealer.example/inventory/new-vehicles/"
        ]
    finally:
        page.close()


@pytest.mark.parametrize(
    "case,expected",
    [
        ("replace", "CONFIRMED"),
        ("nested", "CONFIRMED"),
        ("delay", "CONFIRMED"),
        ("optimistic", "UNCONFIRMED"),
        ("unrelated", "UNCONFIRMED"),
        ("stale", "UNCONFIRMED"),
        ("bad_status", "UNCONFIRMED"),
        ("wrong_vin", "UNCONFIRMED"),
        ("negative", "REJECTED"),
    ],
)
def test_information_message(browser, case, expected):
    page = browser.new_page()
    posts = []
    vin = "1EX5A6567D783494D"

    def serve(route):
        if route.request.method == "POST":
            posts.append(route.request.url)
            return route.fulfill(status=500 if case == "bad_status" else 200, body="ok")
        route.fulfill(
            content_type="text/html",
            body="""
        <div role="dialog">
        <form method="post" action="/send"><button>Send message</button></form>
        <p id="summary"></p>
        </div>
        <form id="second"><p id="another"></p></form>
        <script>
          const mode=CASE_NAME, msg="Thank you, your information has been received and a dealer representative will contact you soon!";
          const receipt=document.querySelector('#summary');
          if(mode==='stale') receipt.textContent=msg;
          document.forms[0].onsubmit=async event=>{
            event.preventDefault();
            const form=event.target;
            const send=()=>fetch('/api/submitLead',{method:'POST',headers:{'Content-Type':'application/json'},
              body:JSON.stringify({lead:{email_address:'test@gmail.com',vin:mode==='wrong_vin'?'2EX5A6567D783494D':'1EX5A6567D783494D'}})});
            if(mode==='delay') setTimeout(send,175);
            else if(mode==='nested'||mode==='wrong_vin') await send();
            else if(mode!=='optimistic') await fetch(form.action,{method:'POST'});
            form.remove();
            if(mode==='unrelated') document.querySelector('#another').textContent=msg;
            else if(mode==='negative') receipt.textContent="Your information was not received.";
            else receipt.innerHTML=msg.replace('has been','has<br>been');
          };
        </script>""".replace("CASE_NAME", json.dumps(case)),
        )

    page.route("**/*", serve)
    page.goto("https://dealer.example/detail")
    report = {"vehicle_url": page.url, "vin": vin}
    try:
        outcome, _ = main.submit_and_verify(page, page.locator("button"), report, 850)
        assert outcome == expected, report
        assert len(posts) == (0 if case == "optimistic" else 1)
        assert "test@gmail.com" not in json.dumps(report)
        assert report["website_acknowledgment"] == (
            case not in ("negative", "stale", "unrelated")
        )
        if expected == "CONFIRMED":
            assert report["post_status"] == 200
    finally:
        page.close()


def test_headed_inspection_option(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "--headed", "https://dealer.example/"])
    options = {}
    monkeypatch.setattr(viewer, "open_viewer", lambda *a, **kw: options.update(kw) or 0)
    assert main.cli() == 0
    assert options == {"approved": False, "show_site": True}


@pytest.mark.parametrize("status", [401, 403, 429])
def test_block_on_submission_is_not_a_preflight_failure(browser, status):
    with dealership() as (url, received):
        page = browser.new_page()
        attempts = []

        def route_request(route):
            if route.request.method == "POST":
                attempts.append(route.request.method)
                return route.fulfill(status=status, body="Access denied")
            return route.continue_()

        page.route("**/*", route_request)
        try:
            report = main.workflow(page, url, approved=True, wait=850)
            assert report["outcome"] == "BLOCKED" and report["attempted"]
            assert report["page_step"] == "Website response"
            assert report["http_status"] == status
            assert "Do not resend" in report["reason"]
            assert attempts == ["POST"] and not received
        finally:
            page.close()


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("script", "CONFIRMED"),
        ("no_handler", "UNCONFIRMED"),
        ("frame", "CONFIRMED"),
        ("unknown", "NOT_SUBMITTED"),
        ("different", "NOT_SUBMITTED"),
        ("explicit_get", "NOT_SUBMITTED"),
        ("no_identity", "NOT_SUBMITTED"),
    ],
)
def test_inquiry_transports(browser, kind, expected):
    # Missing attributes are common on JavaScript popups. Only the website
    # triggers a POST. The fallback must never transmit via native GET.
    page = browser.new_page()
    visits = []
    vin = "1EX5A6567D783494D"

    def serve(route):
        req = route.request
        visits.append((req.method, req.url))
        if req.method == "POST":
            return route.fulfill(content_type="text/html", body="<p>OK</p>")
        method = 'method="get"' if kind == "explicit_get" else ""
        if kind in ("frame", "unknown", "different"):
            method = 'method="post" action="/save" target="reply"'
        frame = '<iframe name="reply" hidden></iframe>' if kind == "frame" else ""
        if kind == "different":
            frame = '<iframe name="reply" src="https://elsewhere.example/x" hidden></iframe>'
            if req.url.startswith("https://elsewhere.example/"):
                return route.fulfill(content_type="text/html", body="<p>Other</p>")
        details = "" if kind == "no_identity" else "VIN: " + vin
        route.fulfill(
            content_type="text/html",
            body=f"""
          <div class="modal"><form {method}>
          <h2>Confirm Availability</h2><p>{details}</p>
          <label>First Name<input name="FirstName" required></label>
          <label>Last Name<input name="LastName" required></label>
          <label>Email<input name="Email" required></label>
          <button type="submit">Submit</button></form>
          <p id="result"></p>{frame}</div>
          <script>
          const form=document.forms[0];
          function show() {{document.getElementById('result').textContent='Your information has been received.'}}
          if('{kind}'==='script') form.addEventListener('submit',async e=>{{
            await fetch('/api/leads',{{method:'POST',headers:{{'Content-Type':'application/json'}},
              body:JSON.stringify({{email:form.Email.value,vin:'{vin}'}})}});
            show();
          }});
          if('{kind}'==='frame') form.addEventListener('submit',()=>{{
            document.querySelector('iframe').addEventListener('load',show,{{once:true}});
          }});
          </script>""",
        )

    page.route("**/*", serve)
    page.goto("https://dealer.example/car")
    report = {"vin": vin, "vehicle_url": page.url}
    try:
        try:
            button = main.prepare_inquiry(page, report, "60632", 800, True)
            outcome, _ = main.submit_and_verify(page, button, report, 800)
        except main.Stop as stop:
            outcome = stop.outcome
        assert outcome == expected, report
        assert sum(m == "POST" for m, _ in visits) == int(expected == "CONFIRMED")
        assert all("?" not in u for m, u in visits if m == "GET")
    finally:
        page.close()
