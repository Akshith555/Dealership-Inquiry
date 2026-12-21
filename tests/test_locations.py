import os

import pytest
from playwright.sync_api import sync_playwright

import main
import viewer
from locations import dealership_zip, location_dialog
from simulator import dealership


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        instance = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        yield instance
        instance.close()


@pytest.mark.parametrize(
    "markup,expected",
    [
        ("<footer>Fox Lake, IL 60020-1234</footer>", "60020"),
        ('<meta itemprop="postalCode" content="02134">', "02134"),
        (
            '<script type="application/ld+json">{"@graph":[{"@type":"AutoDealer","address":{"postalCode":"12345-0123"}}]}</script>',
            "12345",
        ),
        ("<address>Example, OH 45202</address><footer>Example, IL 60018</footer>", ""),
        ('<footer>Stock 12345</footer><input placeholder="ZIP Code">', ""),
    ],
)
def test_store_zip(browser, markup, expected):
    page = browser.new_page()
    page.set_content(markup)
    assert dealership_zip(page) == expected
    page.close()


@pytest.mark.parametrize(
    "extra", ['<input type="email">', '<input type="checkbox">', "Request a quote"]
)
def test_no_location_click_on_contact_forms(browser, extra):
    page = browser.new_page()
    page.set_content(
        f'<dialog open>Enter ZIP code<input name="zip">{extra}<button>Submit</button></dialog>'
    )
    assert location_dialog(page) is None
    page.close()


def test_zip_dialog_without_reliable_address(browser):
    page = browser.new_page()
    page.set_content(
        '<dialog open>Enter ZIP code<input name="zip"><button>Submit</button></dialog>'
    )
    with pytest.raises(main.Stop, match="no unique dealership ZIP"):
        main.resolve_location(page, {}, 400, None)
    assert page.locator("input").input_value() == ""
    page.close()


def test_location_then_read_only_inspection(browser):
    with dealership("zip_gate") as (url, received):
        report = main.run_site(browser, url, approved=False, wait=1800)
        assert report["form_found"] and not report["attempted"]
        assert report["location_zip"] == "60614"
        assert not received


def test_directory_is_never_a_recipient(browser):
    with dealership("directory") as (url, received):
        panel = browser.new_page()
        panel.set_default_timeout(2100)
        viewer.setup_panel(panel, approved=True)
        panel.locator("#url").fill(url)
        panel.locator("#inspect").click()
        report = viewer.process_next(panel, browser, main.run_site, approved=True)
        assert not report["attempted"]
        assert panel.locator("#stores button").count() == 2
        assert "60020" in panel.locator("#stores button").first.inner_text()
        panel.locator("#stores button").last.click()
        assert panel.locator("#url").input_value() == "https://oak.example/"
        assert not panel.evaluate("!!window.pending")
        assert received == []
        panel.close()


def test_dealer_address_reference_excludes_other_businesses(browser):
    page = browser.new_page()
    page.set_content("""<script type="application/ld+json">{"@graph":[
        {"@type":"AutoDealer","address":{"@id":"https://cars.example/#address"}},
        {"@type":"PostalAddress","@id":"https://cars.example/#address","postalCode":"60632"},
        {"@type":"PostalAddress","@id":"https://cars.example/#other","postalCode":"60126"}
    ]}</script>""")
    assert dealership_zip(page) == "60632"
    page.close()


@pytest.mark.parametrize(
    "case,expected",
    [("success", True), ("get_form", False), ("consent", False), ("no_zip", False)],
)
def test_inspect_checks_before_writing(browser, case, expected):
    def verify_empty(page, label):
        if label == "Inquiry form":
            assert page.locator("dialog input[type=email]").input_value() == ""
            assert page.locator("dialog input[name=given]").input_value() == ""

    with dealership(case) as (url, received):
        report = main.run_site(
            browser, url, approved=False, observe=verify_empty, wait=1800
        )
        assert report["form_found"]
        assert report["form_checks_passed"] is expected
        assert report["outcome"] == "NOT_SUBMITTED"
        assert report["attempted"] is False and not received
        if expected:
            assert report["mapped_fields"] == ["email", "first", "last", "phone", "zip"]
        else:
            assert "passed" not in report["reason"]


def test_asterisk_in_zip_placeholder(browser):
    page = browser.new_page()
    page.set_content('<input type="text" placeholder="Zip Code*">')
    assert page.locator("input").evaluate_all(main.FIELDS)[0]["required"]
    page.close()
