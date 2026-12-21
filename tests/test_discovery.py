import os

import pytest
from playwright.sync_api import sync_playwright

from main import Stop, find_vehicle
from simulator import dealership


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        instance = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        yield instance
        instance.close()


@pytest.mark.parametrize(
    "case", ["success", "grouped", "fallback", "used", "other_car", "challenge"]
)
def test_discovery(case, browser):
    with dealership(case) as (url, requests):
        page = browser.new_page()
        page.set_default_timeout(2300)
        try:
            report = {}
            if case in ("used", "other_car", "challenge"):
                with pytest.raises(Stop) as caught:
                    find_vehicle(page, url, report, 1400)
                assert caught.value.outcome == (
                    "BLOCKED" if case == "challenge" else "NOT_SUBMITTED"
                )
            else:
                assert find_vehicle(page, url, report, 1600) == "60614"
                assert report["vehicle"] == "New 2026 Meridian Touring"
                assert report["listings_checked"] == (2 if case == "fallback" else 1)
                assert report["vin"] in page.locator("main").inner_text()
                assert len({url, report["inventory_url"], report["vehicle_url"]}) == 3
            assert not requests
        finally:
            page.close()


@pytest.mark.parametrize(
    "condition,vin,verified",
    [
        ("NewCondition", "1EX5A6567D783494D", True),
        ("UsedCondition", "1EX5A6567D783494D", False),
        ("NewCondition", "2EX5A6567D783494D", False),
    ],
)
def test_vehicle_card_with_payment_copy(browser, condition, vin, verified):
    """Check a title without 'New' against the visible VIN and structured condition."""
    page = browser.new_page()
    url = "https://dealership.example/"
    listing = "1EX5A6567D783494D"
    pages = {
        "/": '<a href="/all">New Inventory</a><footer>Example, IL 60126</footer>',
        "/all": f'<a href="/vehicle/new/{listing.lower()}/touring">2027 Meridian Touring – Lease for $250. Value your trade.</a>',
        f"/vehicle/new/{listing.lower()}/touring": f'''<main>
          <h1>2027 Meridian Touring</h1><p>VIN: {listing}</p></main>
          <script type="application/ld+json">{{"@graph":[{{"@type":"Vehicle",
          "vehicleIdentificationNumber":"{vin}","offers":{{"itemCondition":"https://schema.org/{condition}"}}}}]}}</script>''',
    }
    page.route(
        "**/*",
        lambda r: r.fulfill(
            content_type="text/html",
            body=pages.get("/" + r.request.url.removeprefix(url), ""),
        ),
    )
    report = {}
    try:
        if verified:
            assert find_vehicle(page, url, report, 1000) == "60126"
            assert report["vin"] == listing
        else:
            with pytest.raises(Stop, match="No verified new vehicle"):
                find_vehicle(page, url, report, 1000)
    finally:
        page.close()


def test_client_verification_counts_as_blocked(browser):
    page = browser.new_page()
    page.route(
        "**/*",
        lambda r: r.fulfill(
            content_type="text/html",
            body="<title>Client Challenge</title><p>Verifying your browser...</p>",
        ),
    )
    with pytest.raises(Stop) as error:
        find_vehicle(page, "https://dealer.example/", {}, 500)
    assert error.value.outcome == "BLOCKED"
    page.close()
