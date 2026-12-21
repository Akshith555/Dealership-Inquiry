# Dealership Inquiry

**Akshith Goud Kasipuram**

## Overview

An automated dealership inquiry tool that takes a dealership homepage URL and completes the entire inquiry workflow without manual intervention.

- Discovers the new-vehicle inventory page.
- Selects a vehicle and verifies its details.
- Identifies and completes the inquiry form.
- Submits a test inquiry and evaluates the website's response.

Built using Python and Playwright, with zero runtime LLM calls, no API keys and no hard-coded dealership URLs.

## Quick Start

Requires Python 3.10 or newer.

Open a terminal in the project directory and install the dependencies.

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Option 1 — Browser Interface

```bash
python main.py --submit
```

Enter a dealership homepage URL and click **Run inquiry**.

The application automatically executes the workflow, displays step-by-step screenshots and reports the final outcome. The window remains open for additional URLs.

### Option 2 — Command Line

```bash
python main.py --submit "https://dealer.example/"
```

Replace the example URL with an approved dealership homepage. The application runs once and returns a structured JSON result.

Both options use the assessment-provided test details and automatically determine the dealership's ZIP code when required.

## Engineering Approach

The application uses deterministic browser automation to accommodate different dealership website structures.

- **Dynamic discovery** — Identifies inventory and vehicle links using page content and navigation patterns.
- **Vehicle validation** — Checks vehicle condition, VIN and stock information when available.
- **Form detection** — Maps contact fields across different form layouts and supported JavaScript-driven forms.
- **Submission verification** — Evaluates newly displayed acknowledgment messages alongside matching network responses.
- **Failure handling** — Reports access restrictions, validation errors and uncertain outcomes without automatically repeating submissions.

## Testing and Troubleshooting

### Live Inquiry — Honda City Chicago

Website: https://www.hondacitychicago.com/

| Parameter | Result |
|---|---|
| Vehicle | 2027 Honda Civic Sedan LX CVT |
| Inventory discovery | Successful |
| Vehicle selection | Successful |
| Form completion | Successful |
| Website acknowledgment | Received |
| Execution time | 20.80 seconds |

The dealership displayed the following acknowledgment after submission.

> Thank you, your information has been received and a dealer representative will contact you soon!

### Blocker 1 — Confirmation Detection

During live testing, the dealership acknowledged the inquiry, while the original verification logic returned `UNCONFIRMED`.

I compared the captured browser response with the verification logic and identified an unsupported acknowledgment phrase. The original run also lacked a matching network response in its report.

Expanding the text matcher alone was insufficient in a local reproduction where the form disappeared after submission.

I updated the verification logic to track the original dialog, recognize additional acknowledgment patterns and correlate the result with the submission response.

The regression test returned `CONFIRMED` with exactly one recorded request. A separate test displaying the same acknowledgment without a matching request remained `UNCONFIRMED`, preventing a false positive.

### Blocker 2 — Different Website Structures

Testing across Honda City Chicago, Muller Honda, Dial Chevrolet and Golf Mill Ford revealed differences in navigation labels, JavaScript-driven forms and embedded submission frames.

I improved inventory discovery and form handling, then repeated the inspections. All four websites passed the updated form compatibility checks.

### Blocker 3 — Website Access Restrictions

Some dealerships, including Woodfield Nissan, returned HTTP 403 during homepage navigation.

I investigated navigation behavior, response handling and browser connectivity. I also reproduced access-denial scenarios in a controlled environment.

The application now identifies the affected workflow stage, captures the HTTP status and reports whether a submission was attempted. Restricted websites remain classified as `BLOCKED`.

## Automated Testing

**99 automated tests passed.**

The test suite covers inventory discovery, vehicle validation, form mapping, submission verification, access restrictions, false confirmations and duplicate-submission prevention.

Run the complete test suite with:

```bash
python -m pytest -q
```

To experience the complete workflow using a local dealership simulator without contacting an external dealership:

```bash
python main.py --demo information --headed
```

## Possible Outcomes

| Status | Description |
|---|---|
| CONFIRMED | Matching submission response and website acknowledgment verified |
| UNCONFIRMED | Submission attempted but verification evidence was incomplete |
| REJECTED | Website explicitly rejected the inquiry |
| BLOCKED | Website access restriction encountered |
| NOT_SUBMITTED | Inspection completed or workflow stopped before submission |

The application attempts at most one submission per run to avoid duplicate inquiries.