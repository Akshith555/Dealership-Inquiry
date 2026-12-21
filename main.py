"""One dealership, one vehicle, at most one authorized submit attempt."""

import argparse
import json
import os
import re
import sys
from time import perf_counter
from urllib.parse import unquote_plus, urlsplit

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Page, sync_playwright
from playwright.sync_api import TimeoutError as BrowserTimeout

from locations import apply_location, dealer_sites, dealership_zip, location_dialog

LEAD = {
    "first": "Test",
    "last": "Lead",
    "email": "test@gmail.com",
    "phone": "847-654-3210",
}
VIN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.IGNORECASE)
STOCK = re.compile(
    r"\bstock\s*(?:number|no\.?|#|:)\s*:?\s*([A-Z0-9-]{3,})\b", re.IGNORECASE
)
USED = re.compile(
    r"\b(?:used|pre[- ]?owned|certified used|sold|no longer available|pending sale)\b",
    re.IGNORECASE,
)
CHALLENGE = re.compile(
    r"verify (?:that )?you(?:'re| are) (?:a )?human|access denied|(?:verifying|checking) your browser|complete (?:the )?captcha|unusual traffic|i.?m not a robot",
    re.IGNORECASE,
)


class Stop(Exception):
    def __init__(self, reason, outcome="NOT_SUBMITTED"):
        self.reason, self.outcome = reason, outcome
        super().__init__(reason)


def origin(url):
    try:
        u = urlsplit(url)
        if (
            u.scheme in ("http", "https")
            and u.hostname
            and u.username is None
            and u.password is None
        ):
            return (
                u.scheme,
                u.hostname,
                u.port or (443 if u.scheme == "https" else 80),
            )
    except ValueError:
        pass
    return None


def safe_url(url):
    # Query strings may carry personal information.
    return url.split("?")[0].split("#")[0] if origin(url) else ""


def check_page(page):
    if (
        page.title().strip().lower() == "client challenge"
        or CHALLENGE.search(page.locator("body").inner_text())
        or page.locator(
            'iframe[title*="captcha" i]:visible, iframe[title*="challenge" i]:visible'
        ).count()
    ):
        raise Stop(
            "A verification challenge or access restriction is visible.", "BLOCKED"
        )


def visit(page, url, report, step):
    report["page_step"] = step
    response = page.goto(url, wait_until="commit")
    if origin(page.url) != origin(url):
        raise Stop("Navigation left the original dealership origin.")
    if response and response.status in (401, 403, 429):
        status = response.status
        report.update(http_status=status, blocked_url=safe_url(response.url))
        detail = {
            401: "Sign-in required",
            403: "Access denied",
            429: "Too many requests",
        }
        # Record the response before attempting a preview. A denial page can
        # be empty or still loading at commit. Never repeat the navigation.
        try:
            page.wait_for_load_state("domcontentloaded", timeout=1000)
        except BrowserError:
            pass
        raise Stop(
            f"{step} returned HTTP {status} ({detail[status]}). No inquiry sent.",
            "BLOCKED",
        )
    if response and response.status >= 400:
        return False
    # Some storefronts render inventory links while deferred scripts are still
    # loading. Continue on a usable document and let each step wait for its UI.
    try:
        page.wait_for_load_state("domcontentloaded", timeout=4500)
    except BrowserTimeout:
        page.wait_for_function("() => !!document.body?.innerText.trim()", timeout=7500)
    if origin(page.url) != origin(url):
        raise Stop("Navigation left the original dealership origin.")
    check_page(page)
    return True


def identity(text):
    return {
        name: match.group(1 if name == "stock" else 0).upper()
        for name, rx in [("vin", VIN), ("stock", STOCK)]
        if (match := rx.search(text))
    }


def differs(a, b):
    return any(a[key] != b[key] for key in a.keys() & b.keys())


# Read only visible links. Preserve the surrounding vehicle card for identity checks.
LINKS = r"""mode => {
 const rows = [];
 for(const a of document.querySelectorAll('a[href]')) {
   if(!a.getClientRects().length || getComputedStyle(a).visibility==='hidden') continue;
   const url=a.href;
   if(!url || url===location.href || !url.startsWith(location.origin+'/')) continue;
   const label=(a.innerText.trim() || a.getAttribute('aria-label') || a.querySelector('img')?.alt || '').trim();
   if(mode==='inventory') {
     if(!/\bnew\b/i.test(label) || /special|incentive|research|lease|offers?|used|pre.?owned|build|order|parts|service/i.test(label)) continue;
     // A brand-only label such as "New <make>" can point to the inventory.
     const inventoryPath = /(?:^|[\/_-])(?:inventory|new-vehicles|new-cars)(?:[\/_.-]|$)/i.test(a.pathname)
       && !/special|incentive|research|offers?|used|pre.?owned|service/i.test(a.pathname);
     if(!inventoryPath && !/vehicles?|inventory|cars?|shop|search|view|all|browse|models?|^new$/i.test(label)) continue;
   } else {
     if(!/\b20\d\d\b|view (?:vehicle|details)|see (?:vehicle|details)|\d+ available|vehicle details/i.test(label)) continue;
     if(/sticker|compare|test drive|research|history|pre.?owned|\bused\b/i.test(label)) continue;
     // A full vehicle card can include lease terms. Require a new-car VIN link.
     const newCar = /\bnew\b/i.test(a.pathname) && /\b[A-HJ-NPR-Z0-9]{17}\b/i.test(a.pathname);
     if(!newCar && /finance|payment|lease|trade|special|offers?/i.test(label)) continue;
   }
   const card=a.closest('article,li,[data-vin],[class*="vehicle-card"],[class*="vehicleCard"]');
   rows.push({url,label,text:card?.innerText || label});
 }
 return rows.length ? rows : false;
}"""


def links(page, kind, wait):
    try:
        handle = page.wait_for_function(LINKS, arg=kind, timeout=wait)
        rows = handle.json_value()
        return list({row["url"]: row for row in rows}.values())
    except BrowserTimeout:
        check_page(page)
        return []


def resolve_location(page, report, wait, observe):
    # A region is not a recipient. Offer the store links without silently
    # changing the destination of a live inquiry.
    stores = dealer_sites(page)
    if stores:
        report["dealers"] = stores
        raise Stop(
            f"Directory of {len(stores)} stores. Choose one approved dealership and run its homepage."
        )
    zipcode = dealership_zip(page)
    if zipcode:
        report["dealer_zip"] = zipcode
    prompt = location_dialog(page)
    if not prompt:
        return False
    if not zipcode:
        raise Stop(
            "A location prompt needs a ZIP, but the site has no unique dealership ZIP."
        )
    if report.get("location_zip"):
        raise Stop("The dealership ZIP prompt appeared again.")
    report["location_zip"] = zipcode
    if not apply_location(prompt, zipcode, wait):
        check_page(page)
        raise Stop("The location prompt stayed open after entering the dealership ZIP.")
    check_page(page)
    if observe:
        observe(page, "Location set")
    return True


def inventory_options(page, wait):
    # A closed menu can be opened immediately. Do not wait for invisible links.
    if not page.evaluate(LINKS, "inventory"):
        menu = page.get_by_role(
            "button",
            name=re.compile(r"^(?:new(?: vehicles)?|menu|shop)$", re.IGNORECASE),
        )
        if menu.count() and not menu.first.evaluate("el => Boolean(el.form)"):
            menu.first.click()
    return links(page, "inventory", wait)


def vehicle_condition(page, vin):
    """Read the listed condition only when the structured VIN matches the visible VIN."""
    if not vin:
        return ""
    return page.evaluate(
        """vin => {
        const states = new Set();
        for (const tag of document.querySelectorAll('script[type="application/ld+json"]')) {
            let json;
            try { json=JSON.parse(tag.textContent); } catch { continue; }
            for (const root of [json].flat()) {
                for (const car of [root,...[root?.['@graph'] || []].flat()]) {
                    if (String(car?.vehicleIdentificationNumber).toUpperCase()!==vin) continue;
                    for (const info of [car,...[car.offers || []].flat()]) {
                        if (info?.itemCondition) states.add(String(info.itemCondition).split('/').pop());
                    }
                }
            }
        }
        return !states.size ? '' : states.size===1 && states.has('NewCondition') ? 'new' : 'other';
    }""",
        vin,
    )


def find_vehicle(page: Page, url: str, report: dict, wait: int, observe=None):
    """Walk the site's own links. A stale result can be replaced before filling."""
    if not visit(page, url, report, "Homepage"):
        raise Stop("Homepage unavailable.")
    if observe:
        observe(page, "Homepage")
    resolve_location(page, report, wait, observe)
    choices = inventory_options(page, wait)
    # Some sites mount their location modal after the initial HTML.
    if not choices and resolve_location(page, report, wait, observe):
        choices = inventory_options(page, wait)
    if not choices:
        raise Stop("No visible new-inventory link found on this page.")
    zipcode = report.get("dealer_zip", "")
    choices.sort(
        key=lambda c: (
            not re.search(r"inventory|all new|new vehicles", c["label"], re.IGNORECASE)
        )
    )
    for option in choices[:2]:
        if not visit(page, option["url"], report, "New inventory"):
            continue
        report["inventory_url"] = safe_url(page.url)
        cards = links(page, "vehicle", wait)
        if cards:
            if observe:
                observe(page, "New inventory")
            break
    else:
        raise Stop("No vehicle links appeared on the inventory page.")
    if all(
        re.search(r"\d+\s+available|starting at", c["label"], re.IGNORECASE)
        for c in cards
    ):
        if not visit(page, cards[0]["url"], report, "Model group"):
            raise Stop("Model group unavailable.")
        cards = links(page, "vehicle", wait)
        if observe:
            observe(page, "Model group")
    cards = [c for c in cards if not USED.search(c["text"])]
    cards.sort(
        key=lambda c: not re.search(r"\bin stock\b|on lot", c["text"], re.IGNORECASE)
    )
    for index, card in enumerate(cards[:2], 1):
        report["listings_checked"] = index
        if not visit(page, card["url"], report, "Vehicle details"):
            continue
        try:
            page.wait_for_function(
                r"""() => {
              const text=(document.querySelector('main')||document.body).innerText;
              return /VIN\s*[:#]?\s*[A-HJ-NPR-Z0-9]{17}|stock\s*(number|no|#|:)|no longer available|vehicle not found/i.test(text);
            }""",
                timeout=wait,
            )
        except BrowserTimeout:
            check_page(page)
            continue
        main = (
            page.locator("main").first
            if page.locator("main").count()
            else page.locator("body")
        )
        heading = main.locator("h1:visible,h2:visible").first
        if not heading.count():
            continue
        title = " ".join(heading.inner_text().split())
        details = re.split(
            r"you may also like|similar vehicles|related vehicles|other vehicles",
            main.inner_text(),
            flags=re.IGNORECASE,
        )[0]
        current = identity(details)
        if not current or differs(identity(card["text"]), current):
            continue
        linked_vin = VIN.search(urlsplit(card["url"]).path)
        if linked_vin and linked_vin.group().upper() != current.get("vin"):
            continue
        condition = vehicle_condition(page, current.get("vin"))
        if (
            condition == "other"
            or USED.search(title)
            or re.search(
                r"condition\s*:?\s*(used|pre.owned)|no longer available|vehicle not found",
                details,
                re.IGNORECASE,
            )
        ):
            continue
        if (
            condition != "new"
            and not re.search(r"\bnew\b", title, re.IGNORECASE)
            and not re.search(r"condition\s*:?\s*new\b", details, re.IGNORECASE)
        ):
            continue
        if not re.search(r"\b20\d\d\b", title):
            continue
        if condition == "new":
            report["condition_evidence"] = "NewCondition for the visible VIN"
        report.update(vehicle=title[:120], vehicle_url=safe_url(page.url), **current)
        if observe:
            observe(page, "Vehicle details")
        detail_zip = dealership_zip(page)
        if detail_zip and zipcode and detail_zip != zipcode:
            raise Stop(
                "The homepage and vehicle page show different dealership ZIP codes."
            )
        if detail_zip:
            report["dealer_zip"] = detail_zip
        return zipcode or detail_zip
    raise Stop("No verified new vehicle. Checked up to two eligible listings.")


INQUIRY = re.compile(
    r"(?:confirm|check)(?: vehicle)? availability|(?:request|more|send)(?: more)? info(?:rmation)?|"
    r"(?:get|request|unlock|secure)\b.{0,35}\b(?:price|quote)\b|vehicle inquiry|i.m interested|ask a question",
    re.IGNORECASE,
)
UNRELATED = re.compile(
    r"finance|financing|credit|test drive|reserve|book (?:a|an)|trade.in|service appointment|newsletter|pre.?qualif",
    re.IGNORECASE,
)
FIELD_TYPES = {
    "first": r"first.?name|given.?name|\bfirst\b",
    "last": r"last.?name|family.?name|surname|\blast\b",
    "full": r"full.?name|your.?name|^name\b",
    "email": r"e.?mail",
    "phone": r"phone|mobile|\btel\b",
    "zip": r"\bzip|postal",
}
FIELDS = r"""inputs => inputs.map(e=>({
  label:[e.labels?.[0]?.innerText,e.getAttribute('aria-label'),e.placeholder,
        e.autocomplete,e.name,e.id,e.type].filter(Boolean).join(' '),
  required:e.required || e.getAttribute('aria-required')==='true' ||
        [e.labels?.[0]?.innerText,e.placeholder,e.getAttribute('aria-label')].some(t=>/\*/.test(t||'')),
  kind:e.type, checked:e.checked
}))"""


def sales_form(page, wait):
    """Reject unrelated forms even if they contain the same contact fields."""
    forms = page.locator("form:visible").filter(has=page.locator("input:visible"))

    def select(opened):
        options = []
        for form in forms.all():
            heading = " ".join(
                form.locator("h1,h2,h3,legend,button[type=submit]").all_inner_texts()
            )
            if UNRELATED.search(heading):
                continue
            if INQUIRY.search(heading) or (
                opened
                and form.locator("input[type=email],input[name*=email i]").count()
            ):
                options.append(form)
        if len(options) > 1:
            raise Stop("Multiple possible inquiry forms.")
        return options[0] if options else None

    inline = select(False)
    if inline is not None:
        return inline
    buttons = (
        page.get_by_role("button", name=INQUIRY)
        .or_(page.get_by_role("link", name=INQUIRY))
        .or_(page.locator("a[tabindex]:not([href])").filter(has_text=INQUIRY))
    )
    try:
        buttons.first.wait_for(state="visible", timeout=wait)
    except BrowserTimeout:
        check_page(page)
        raise Stop("No vehicle sales inquiry control appeared.") from None
    # A store can paint its button before its click handler has loaded.
    try:
        page.wait_for_load_state("domcontentloaded", timeout=wait)
    except BrowserTimeout:
        check_page(page)
    target = buttons.first
    if target.evaluate("""el=>!!el.form && el.type==='submit'""") or UNRELATED.search(
        target.inner_text()
    ):
        raise Stop("Ambiguous inquiry control.")
    target.click()
    check_page(page)
    try:
        page.locator("form:visible input:visible:not([type=checkbox])").first.wait_for(
            timeout=wait
        )
        # A contact form can arrive after an unrelated form was already visible.
        page.wait_for_function(
            """() => [...document.forms].some(f =>
            f.getClientRects().length && f.querySelectorAll('input:not([type=hidden])').length>=2)""",
            timeout=wait,
        )
    except BrowserTimeout:
        check_page(page)
        raise Stop("Inquiry control did not open a supported contact form.") from None
    form = select(True)
    if form is None:
        raise Stop("No distinct sales form after opening the inquiry control.")
    return form


DESTINATION = """b=>{
    const form=b.form, target=b.getAttribute('formtarget') ?? form.target;
    const frames=[...document.querySelectorAll('iframe[name]')].filter(f=>f.name===target);
    const f=frames[0];
    return {
      method: (b.getAttribute('formmethod') ?? form.method).toLowerCase(),
      implicit: !form.hasAttribute('method') && !form.hasAttribute('action') &&
                !b.hasAttribute('formmethod') && !b.hasAttribute('formaction'),
      url: b.hasAttribute('formaction') ? b.formAction : form.action,
      target,
      localFrame: !!target && !target.startsWith('_') && frames.length===1 &&
        !f.hasAttribute('srcdoc') && !!f.contentDocument &&
        (!f.src || f.src==='about:blank' || new URL(f.src).origin===location.origin)
    };
}"""


def prepare_inquiry(page, report, zipcode, wait, approved):
    check_page(page)
    report["page_step"] = "Inquiry form"
    vehicle_page = page.url
    form = sales_form(page, wait)
    check_page(page)
    if origin(page.url) != origin(vehicle_page):
        raise Stop("The inquiry form is outside the dealership origin.")
    if page.url.split("#")[0] != vehicle_page.split("#")[0] and not (
        identity(form.inner_text()).keys() & report.keys()
    ):
        raise Stop("The new page did not identify the selected vehicle.")
    if differs(identity(form.inner_text()), report):
        raise Stop("The form identifies a different vehicle.")
    report["form_found"] = True
    # Both modes check the same controls and field mapping. Inspection stops
    # immediately before the first write, including when the form is unsupported.
    report["form_checks_passed"] = False
    submit = form.locator(
        "button[type=submit]:visible, input[type=submit]:visible, button:not([type]):visible"
    )
    if submit.count() != 1:
        raise Stop("Need exactly one submit control in the inquiry form.")
    destination = submit.evaluate(DESTINATION)
    if origin(destination["url"]) != origin(page.url):
        raise Stop("The form points outside the dealership.")
    if destination["method"] == "post":
        if destination["target"] in ("", "_self"):
            report["transport"] = "form"
        elif destination["localFrame"]:
            report["transport"] = "embedded form"
        else:
            raise Stop("The form targets an unknown window or frame.")
    elif (
        destination["implicit"]
        and not destination["target"]
        and report.get("vin")
        and identity(form.inner_text()).get("vin") == report["vin"]
        and INQUIRY.search(form.inner_text())
    ):
        # Allow the store's own script to process the click. A native GET would
        # put contact data in the address bar, so cancel the default action.
        report["transport"] = "script"
    else:
        raise Stop("No supported POST form or vehicle-specific scripted inquiry.")
    fields = form.locator(
        "input:visible:enabled:not([readonly]),select:visible:enabled,textarea:visible:enabled"
    )
    values = {**LEAD, "full": LEAD["first"] + " " + LEAD["last"], "zip": zipcode}
    plan = {}
    for i, field in enumerate(fields.evaluate_all(FIELDS)):
        label = field["label"]
        if field["kind"] in ("submit", "button", "reset"):
            continue
        if field["kind"] in ("checkbox", "radio"):
            if field["required"] or field["checked"]:
                raise Stop("The form requires a choice or has a preselected opt-in.")
            continue
        key = next(
            (
                k
                for k, pattern in FIELD_TYPES.items()
                if re.search(pattern, label, re.IGNORECASE)
            ),
            None,
        )
        if field["kind"] not in ("text", "email", "tel", "number") or not key:
            if field["required"]:
                raise Stop("Unsupported required field.")
            continue
        if not values[key]:
            if field["required"]:
                raise Stop("No unambiguous dealership ZIP.")
            continue
        if key in plan:
            raise Stop("Contact field mapping is ambiguous.")
        plan[key] = fields.nth(i)
    if "email" not in plan or not ("full" in plan or {"first", "last"} <= plan.keys()):
        raise Stop("The form is missing a recognizable name or email.")
    report["form_checks_passed"] = True
    report["mapped_fields"] = sorted(plan)
    if not approved:
        raise Stop("Form checks passed. No contact details entered or inquiry sent.")
    for key, field in plan.items():
        field.fill(values[key])
    if differs(identity(form.inner_text()), report) or origin(page.url) != origin(
        vehicle_page
    ):
        raise Stop("Vehicle identity or dealership changed while filling.")
    if form.locator(":invalid").count() or not submit.is_enabled():
        raise Stop("Form is invalid or submission is disabled.")
    if submit.evaluate(DESTINATION) != destination:
        raise Stop("The form destination changed while filling.")
    if report["transport"] == "script":
        form.evaluate(
            "form=>form.addEventListener('submit', e=>e.preventDefault(), true)"
        )
    check_page(page)
    return submit


# Scope updates to the submitted form or its dialog. A full navigation
# replaces that DOM, so inspect only the new page's receipt region.
POSITIVE = r"\b(?:(?:we(?:'ve| have)? (?:received|got) your|thank(?:s| you) for (?:sending|submitting) your) (?:inquiry|request|message|information)|your (?:inquiry|request|message|information) (?:has been |was |is )?(?:successfully )?(?:sent|received|submitted))\b"
NEGATIVE = r"\b(?:could not (?:be )?(?:sent|submitted|send|submit)|(?:request|submission|inquiry) failed|invalid (?:email|phone|zip)|not (?:received|sent|submitted)|error (?:sending|submitting)|please correct|field is required)\b"
# Remember actual nodes. Forms can disappear or change index after a click.
SNAPSHOT = r"""b => {
  const form = b.form;
  const dialog = form.closest('dialog,[role=dialog],[aria-modal=true],.modal,.modal-content');
  const parent = form.parentElement;
  const panel = parent?.matches('section,article,div') &&
      parent.querySelectorAll('form').length === 1 ? parent : null;
  window.__inquiryScope = {form, dialog, panel};
  return {
    before: document.body.innerText.replace(/\s+/g,' ').toLowerCase(),
    opened: performance.timeOrigin,
    action: b.hasAttribute('formaction') ? b.formAction : form.action
  };
}"""

WAIT_OUTCOME = r"""arg => {
  const sameDoc = performance.timeOrigin === arg.opened;
  const scope = window.__inquiryScope;
  const visible = el => el?.isConnected && el.getClientRects().length &&
      !el.closest('[hidden],[aria-hidden=true]') && getComputedStyle(el).visibility==='visible';
  let root;
  if(sameDoc){
    if(!scope) return false;
    root = [scope.dialog,scope.form,scope.panel].find(visible);
    if(!root) return false;
  } else {
    root = document.querySelector('main') || document.body;
    if(!visible(root)) return false;
  }
  // Exclude receipts from adjacent forms even when both share a popup.
  const nodes = sameDoc ? [root] :
      root.querySelectorAll('h1,h2,p,.confirmation,[role=status],[role=alert],.error');
  const texts = [...nodes].filter(n=>visible(n) && !n.closest('aside,footer,nav'))
    .map(n=>{
      let text=n.innerText;
      for(const other of n.querySelectorAll('form,aside,nav,footer')){
        if(other!==scope?.form && visible(other) && other.innerText)
          text=text.replace(other.innerText,'');
      }
      return text.replace(/\s+/g,' ').trim();
    });
  for(const [state,pattern] of [['REJECTED',arg.no],['CONFIRMED',arg.yes]]){
    for(const text of texts){
      for(const match of text.matchAll(new RegExp(pattern,'gi'))){
        if(!arg.before.includes(match[0].toLowerCase())) return [state,match[0]];
      }
    }
  }
  return false;
}"""


def matches_inquiry_post(request, action, vin, *, scripted=False):
    """Correlate one form action or a store's scripted inquiry with its response."""
    if request.method != "POST" or origin(request.url) != origin(action):
        return False
    if request.url == action and not scripted:
        return True
    if not vin or request.resource_type not in ("fetch", "xhr"):
        return False
    if not re.search(
        r"/(?:(?:submit|send|save|create)?(?:leads?|inquir(?:y|ies))|checkavailability|contactus)(?:/|$)",
        urlsplit(request.url).path,
        re.IGNORECASE,
    ):
        return False
    try:
        data = request.post_data_json
    except (ValueError, BrowserError):
        return False
    if not isinstance(data, dict):
        return False
    # Nested data from an API is accepted only when the VIN and email
    # belong to the same record. Do not log contact details or request bodies.
    for record in (data, data.get("lead"), data.get("inquiry"), data.get("data")):
        if not isinstance(record, dict):
            continue
        fields = {
            str(k).lower().replace("_", ""): str(v).strip() for k, v in record.items()
        }
        email = fields.get("email") or fields.get("emailaddress") or fields.get("mail")
        number = fields.get("vin") or fields.get("vehicleidentificationnumber")
        if (
            email
            and email.lower() == LEAD["email"].lower()
            and number
            and number.upper() == vin
        ):
            return True
    return False


def check_submission_access(report):
    status = report.get("post_status")
    if status in (401, 403, 429):
        report["http_status"] = status
        raise Stop(
            f"The inquiry request returned HTTP {status}. Delivery is unknown. Do not resend.",
            "BLOCKED",
        )


def submit_and_verify(page, submit, report, wait):
    """One click. A positive result needs both a matching POST and a fresh receipt."""
    report["page_step"] = "Website response"
    snapshot = submit.evaluate(SNAPSHOT)
    action = snapshot.pop("action").split("#")[0]
    if origin(action) != origin(page.url) or origin(page.url) != origin(
        report["vehicle_url"]
    ):
        raise Stop("The form changed destination.")

    def observe(response):
        if matches_inquiry_post(
            response.request,
            action,
            report.get("vin"),
            scripted=report.get("transport") == "script",
        ):
            report["post_status"] = response.status
            report["post_match"] = (
                "form action"
                if response.url == action
                else "inquiry endpoint, VIN and email"
            )

    page.on("response", observe)
    report["attempted"] = True
    report["website_acknowledgment"] = False
    try:
        submit.click(no_wait_after=True, timeout=wait)
        deadline = perf_counter() + wait / 1000
        result = page.wait_for_function(
            WAIT_OUTCOME,
            arg={**snapshot, "yes": POSITIVE, "no": NEGATIVE},
            timeout=wait,
        )
        state, excerpt = result.json_value()
        if origin(page.url) != origin(action):
            return "UNCONFIRMED", "The result redirected outside the dealership origin."
        if state == "CONFIRMED":
            report.update(website_acknowledgment=True, acknowledgment_text=excerpt)
            # A page may show the message while its request is still in flight.
            # Let Playwright dispatch late responses without another click.
            until = min(deadline, perf_counter() + 1.5)
            while "post_status" not in report and perf_counter() < until:
                page.wait_for_timeout(50)
            check_submission_access(report)
            if not 200 <= report.get("post_status", 0) < 400:
                return (
                    "UNCONFIRMED",
                    "The website displayed an acknowledgment, but the matching request could not be verified. Do not resend.",
                )
        check_submission_access(report)
        return state, excerpt
    except BrowserTimeout:
        check_submission_access(report)
        return (
            "UNCONFIRMED",
            "No confirmation or rejection was detected. The dealership may have received the inquiry. Do not resend.",
        )
    finally:
        page.remove_listener("response", observe)


def workflow(page, url, *, approved=False, wait=5500, observe=None):
    report = {"attempted": False, "stage_ms": {}}

    def step(stage, fn, *args):
        report["stage"] = stage
        start = perf_counter()
        try:
            return fn(*args)
        finally:
            report["stage_ms"][stage] = round((perf_counter() - start) * 1000)

    page.set_default_timeout(wait)
    page.set_default_navigation_timeout(max(12000, wait))
    try:
        zipcode = step("discovery", find_vehicle, page, url, report, wait, observe)
        button = step(
            "preparation", prepare_inquiry, page, report, zipcode, wait, approved
        )
        if observe:
            observe(page, "Inquiry form")
        report["outcome"], report["reason"] = step(
            "verification", submit_and_verify, page, button, report, wait
        )
    except Stop as e:
        report.update(outcome=e.outcome, reason=e.reason)
    except BrowserError as e:
        # Never serialize the raw browser exception. It can include a URL with PII.
        code = re.search(r"net::(ERR_[A-Z0-9_]+)", str(e))
        if code:
            report["network_error"] = code.group(1)
        reason = (
            "Timed out"
            if isinstance(e, BrowserTimeout)
            else "Browser or navigation failed"
        )
        report.update(
            outcome="UNCONFIRMED" if report["attempted"] else "NOT_SUBMITTED",
            reason=f"{reason} during {report['stage']}.",
        )
    if observe and not report.get("dealers"):
        if report["attempted"]:
            observe(page, "Response")
        elif report.get("form_found") and not approved:
            observe(page, "Inquiry form")
        else:
            label = "Stopped here"
            if report.get("outcome") == "BLOCKED":
                label = report.get("page_step", "Page") + " blocked"
            observe(page, label)
    return report


def validate_homepage(url):
    scope = origin(url)
    if not scope or (
        scope[0] != "https" and scope[1] not in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Enter an HTTPS homepage URL or a loopback HTTP URL.")
    return scope


def run_site(browser, url, *, approved=False, wait=5500, observe=None):
    """One isolated context per run, even when the review window stays open."""
    scope = validate_homepage(url)
    started = perf_counter()
    context = browser.new_context(service_workers="block")

    def guard(route):
        req = route.request
        outside = origin(req.url) != scope
        if req.method == "GET" and approved:
            decoded = unquote_plus(req.url).lower()
            if LEAD["email"] in decoded or re.sub(r"\D", "", LEAD["phone"]) in re.sub(
                r"\D", "", decoded
            ):
                return route.abort()
        if (req.is_navigation_request() and outside) or (
            req.method not in ("GET", "HEAD", "OPTIONS") and (outside or not approved)
        ):
            return route.abort()
        return route.continue_()

    context.route("**/*", guard)
    try:
        report = workflow(
            context.new_page(), url, approved=approved, wait=wait, observe=observe
        )
    finally:
        context.close()
    report["elapsed_ms"] = round((perf_counter() - started) * 1000)
    return report


def run(url, *, approved=False, wait=5500, headed=False):
    started = perf_counter()
    validate_homepage(url)
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not headed, executable_path=os.getenv("CHROMIUM_PATH")
        )
        try:
            report = run_site(browser, url, approved=approved, wait=wait)
        finally:
            browser.close()
    report["elapsed_ms"] = round((perf_counter() - started) * 1000)
    return report


def cli():
    from simulator import CASES, dealership

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "url", nargs="?", help="Dealership homepage (inspection by default)"
    )
    parser.add_argument(
        "--demo",
        choices=CASES,
        metavar="CASE",
        nargs="?",
        const="success",
        help="Use an isolated local dealership",
    )
    parser.add_argument(
        "--submit",
        action="store_true",
        help="Enable live inquiries for approved tests. Omit the URL to open the window.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Show the site browser for troubleshooting, or open the review window for a demo",
    )
    args = parser.parse_args()
    if args.demo and (args.url or args.submit):
        parser.error(
            "Use --demo on its own or with --headed. It cannot be combined with a URL or --submit."
        )
    try:
        if not (args.url or args.demo) or (args.headed and not args.submit):
            from viewer import open_viewer

            options = {"show_site": True} if args.headed and not args.demo else {}
            return open_viewer(
                run_site, args.url, args.demo, approved=args.submit, **options
            )
        if args.demo:
            with dealership(args.demo) as (url, requests):
                result = run(url, approved=True, wait=2300, headed=args.headed)
                result.update(
                    mode="simulation",
                    scenario=args.demo,
                    requests_received=len(requests),
                )
        else:
            result = run(args.url, approved=args.submit, headed=args.headed)
            result["mode"] = "authorized" if args.submit else "inspect"
    except ValueError as e:
        parser.error(str(e))
    except KeyboardInterrupt:
        return 130
    except BrowserError as exc:
        print(
            "Browser error. Run 'python -m playwright install chromium' using the same Python. "
            "If a submission was attempted, check before retrying. "
            + str(exc).splitlines()[0],
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["outcome"] == "CONFIRMED" else 1


if __name__ == "__main__":
    sys.exit(cli())
