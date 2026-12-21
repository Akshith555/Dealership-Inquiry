"""Black-box checks against the receiver, with no mocked page methods."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from main import run, submit_and_verify
from simulator import CASES, dealership

RESULTS = {
    "success": ("CONFIRMED", 1),
    "information": ("CONFIRMED", 1),
    "forbidden": ("BLOCKED", 0),
    "zip_gate": ("CONFIRMED", 1),
    "directory": ("NOT_SUBMITTED", 0),
    "grouped": ("CONFIRMED", 1),
    "fallback": ("CONFIRMED", 1),
    "used": ("NOT_SUBMITTED", 0),
    "challenge": ("BLOCKED", 0),
    "rejected": ("REJECTED", 1),
    "stale": ("UNCONFIRMED", 1),
    "timeout": ("UNCONFIRMED", 1),
    "old_receipt": ("UNCONFIRMED", 1),
    "generic_thanks": ("UNCONFIRMED", 1),
    "optimistic": ("UNCONFIRMED", 0),
    "unrelated_receipt": ("UNCONFIRMED", 1),
    "other_widget": ("UNCONFIRMED", 1),
    "mismatch": ("NOT_SUBMITTED", 0),
    "consent": ("NOT_SUBMITTED", 0),
    "wrong_form": ("NOT_SUBMITTED", 0),
    "no_zip": ("NOT_SUBMITTED", 0),
    "other_car": ("NOT_SUBMITTED", 0),
    "get_form": ("NOT_SUBMITTED", 0),
}


@pytest.mark.parametrize("case", CASES)
def test_browser_run(case):
    expected, count = RESULTS[case]
    with dealership(case) as (url, received):
        result = run(url, approved=True, wait=1600)
        assert result["outcome"] == expected, result
        assert len(received) == count
        assert result["attempted"] == (bool(count) or case == "optimistic")
        assert result["stage"] in result["stage_ms"]
        if case == "zip_gate":
            assert result["dealer_zip"] == result["location_zip"] == "60614"
        if case == "directory":
            assert [d["zip"] for d in result["dealers"]] == ["60020", "60018"]
            assert "location_zip" not in result
        raw = json.dumps(result)
        assert "test@gmail.com" not in raw and "847-654-3210" not in raw
        if count:
            data = {"mail": ["test@gmail.com"], "number": ["847-654-3210"]}
            if case == "grouped":
                data["full"] = ["Test Lead"]
            else:
                data.update(given=["Test"], family=["Lead"], postal=["60614"])
            assert received == [data]


@pytest.mark.parametrize(
    "flag,status,exitcode,count",
    [([], "NOT_SUBMITTED", 1, 0), (["--submit"], "CONFIRMED", 0, 1)],
)
def test_cli_by_url(flag, status, exitcode, count):
    with dealership() as (url, received):
        cmd = [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "main.py"),
            *flag,
            url,
        ]
        child = subprocess.run(
            cmd, capture_output=True, text=True, timeout=25, check=False
        )
        assert child.returncode == exitcode, child.stderr
        assert json.loads(child.stdout)["outcome"] == status
        assert len(received) == count


@pytest.mark.parametrize(
    "bad",
    [
        "file:///tmp/index.html",
        "http://dealer.invalid",
        "https://user:pass@example.com",
        "not a URL",
    ],
)
def test_reject_unsupported_url(bad):
    with pytest.raises(ValueError):
        run(bad)


@pytest.mark.parametrize(
    "target,vin,email,expected",
    [
        ("/api/inquiries", "1EX5A6567D783494D", "test@gmail.com", "CONFIRMED"),
        ("/api/inquiries", "2EX5A6567D783494D", "test@gmail.com", "UNCONFIRMED"),
        ("/api/inquiries", "1EX5A6567D783494D", "other@example.test", "UNCONFIRMED"),
        ("/api/analytics", "1EX5A6567D783494D", "test@gmail.com", "UNCONFIRMED"),
    ],
)
def test_scripted_receipt_correlation(target, vin, email, expected):
    """A JS form can submit to an API instead of the vehicle page."""

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page()
        requests = []

        def respond(route):
            if route.request.method == "POST":
                requests.append(route.request.url)
                return route.fulfill(status=200, body="ok")
            route.fulfill(
                content_type="text/html",
                body=f"""
            <form method="post"><button>Check availability</button><p role="status"></p></form>
            <script>
            document.forms[0].onsubmit=async event=>{{
                event.preventDefault();
                await fetch('{target}', {{method:'POST',headers:{{'Content-Type':'application/json'}},
                    body:JSON.stringify({{emailAddress:'{email}',vin:'{vin}'}})}});
                document.querySelector('p').textContent='We received your inquiry.';
            }};
            </script>""",
            )

        page.route("**/*", respond)
        page.goto("https://store.example/vehicle")
        report = {"vin": "1EX5A6567D783494D", "vehicle_url": page.url}
        outcome, _ = submit_and_verify(page, page.locator("button"), report, 1800)
        assert outcome == expected
        assert len(requests) == 1 and report["attempted"]
        assert email not in json.dumps(report)
        browser.close()
