"""A small loopback-only dealership. The receiver counts requests, independent of the browser."""

import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from secrets import token_hex
from threading import Thread
from urllib.parse import parse_qs

CASES = (
    "success",
    "information",
    "forbidden",
    "zip_gate",
    "directory",
    "grouped",
    "used",
    "challenge",
    "rejected",
    "stale",
    "timeout",
    "fallback",
    "mismatch",
    "consent",
    "wrong_form",
    "no_zip",
    "other_car",
    "old_receipt",
    "other_widget",
    "unrelated_receipt",
    "optimistic",
    "get_form",
    "generic_thanks",
)


PREAMBLE = """<!doctype html><meta charset="utf-8"><style>
* { box-sizing: border-box }
body { margin: 40px auto; color: #192945; background: #f5f8fc; max-width: 980px;
       font: 19px/1.4 Arial, sans-serif; padding: 0 24px }
body::before { content: "EXAMPLE MOTORS    /    LOCAL DEMO"; color: #2f5793;
               font-size: 16px; letter-spacing: 2px; font-weight: bold }
h1 { margin: 12px 0; font-size: 39px } h2 { margin: 0 0 6px; font-size: 26px }
p { margin: 6px 0 12px } footer, aside, section { margin: 22px 0 }
a { display: inline-block; color: #154f9d; margin: 10px 25px 10px 0; font-weight: bold }
article, main>form, dialog { padding: 20px 25px; margin: 14px 0; background: white;
                 border: 1px solid #d3deed; border-radius: 14px }
dialog { margin: auto; width: 565px; padding: 26px 34px; color: inherit }
dialog::backdrop { background: #13263db3 }
label { display: block; margin: 10px 0; font-weight: bold; font-size: 17px }
input, button { border: 1px solid #abbcd3; border-radius: 6px;
                padding: 7px 12px; font: inherit; margin: 3px 5px }
label input:not([type=checkbox]) { display: block; width: 100%; margin-left: 0 }
button { margin-left: 0; color: white; background: #1d549c; border: none; padding: 10px 25px }
p[role=status]:not(:empty) { padding: 9px 15px; background: #e2edf9; font-weight: bold; margin-bottom: 0 }
</style>"""


@contextmanager
def dealership(case="success"):
    """Yield a fresh homepage URL and an in-memory list of received POST bodies."""
    if case not in CASES:
        raise ValueError("Unknown example")
    received = []
    home, inventory, group, used, missing, car, post = [
        "/" + token_hex(5) for _ in range(7)
    ]
    vin = "1EX" + token_hex(7).upper()
    other = "2EX" + token_hex(7).upper()
    stock = "S" + token_hex(3).upper()
    zip_text = "" if case == "no_zip" else "60614"
    address = (
        f"<footer><address>18 Example Lane, Chicago, IL {zip_text}</address></footer>"
    )
    models = f'<a href="{group}">2026 Meridian • 4 available</a>'
    card = f"""<article><a href="{car}">2026 Meridian Touring</a>
        <p>New • In Stock</p> VIN: {vin} • Stock #: {stock}</article>"""
    used_card = f"""<article><a href="{used}">2026 Meridian Sport</a>
        <p>Certified Pre-Owned</p> VIN: {other}</article>"""
    if case == "used":
        card = ""
    if case == "fallback":
        card = (
            f'<article><a href="{missing}">New 2026 Meridian Base</a> In Stock • Stock #: X111</article>'
            + card
        )
    if case == "grouped":
        cards = models
    else:
        cards = used_card + card
    nav = f'<a href="{inventory}">View All New Vehicles</a>'
    if case == "grouped":
        nav = f'<button onclick="document.querySelector(&quot;nav&quot;).hidden=false">New</button><nav hidden><a href="{inventory}">Search New Inventory</a></nav>'

    form_vin = other if case == "mismatch" else vin
    form_title = (
        "Schedule a Test Drive" if case == "wrong_form" else "Check Availability"
    )
    consent = (
        '<label><input required type="checkbox">I consent to marketing texts</label>'
        if case == "consent"
        else ""
    )
    method = "get" if case == "get_form" else "post"
    fields = """<label>First name *<input name="given" required></label>
        <label>Last name *<input name="family" required></label>
        <label>Email *<input type="email" name="mail" required></label>
        <label>Phone<input type="tel" name="number"></label>
        <label>ZIP code *<input name="postal" required pattern="[0-9]{5}"></label>"""
    if case == "grouped":
        fields = """<input aria-label="Full name" name="full" required>
            <input name="mail" placeholder="Email address" required type="email">
            <input type="tel" name="number" autocomplete="tel">"""
    form = f"""<form method="{method}" action="{post}">
        <h2>{form_title}</h2><p>VIN: {form_vin}</p>{fields}{consent}
        <label><input type="checkbox" name="promotions">Send promotional offers</label>
        <button type="submit">Submit</button><p role="status" hidden>Your inquiry has been received.</p></form>"""
    if case == "grouped":
        widget = form.replace("Check Availability", "Request More Information")
    else:
        widget = f"""<button onclick="document.querySelector('dialog').showModal()">{form_title}</button>
        <dialog>{form}</dialog>
        <script>
        document.querySelector('dialog form').onsubmit = async ev => {{
          ev.preventDefault();
          const form = ev.target;
          const res = await fetch(form.action, {{method:"POST",body:new URLSearchParams(new FormData(form))}});
          const result = await res.text();
          if (result === 'same') return;
          const box = result.includes('newsletter') ? document.querySelector('aside') : form.querySelector('[role=status]');
          box.hidden = false;
          box.textContent = result;
        }};
        </script>"""
    if case == "information":
        # Recreate the visible acknowledgment. The real site's transport is unknown.
        widget = widget.replace(
            "box.textContent = result;",
            """const summary = document.createElement("p");
               summary.textContent = result;
               form.replaceWith(summary);""",
        )
    if case == "optimistic":
        # A bad frontend can show a receipt even if the page sends nothing.
        widget = widget.replace(
            "const form = ev.target;",
            """ev.target.querySelector('[role=status]').hidden=false; return;
        const form = ev.target;""",
        )
    if case == "unrelated_receipt":
        widget = widget.replace(
            "const result = await res.text();",
            """document.querySelector('#finance').textContent='Your request was received.'; return;
        const result = await res.text();""",
        )
    if case == "challenge":
        widget = "<h2>Verify you are human</h2>"
    if case == "old_receipt":
        widget = widget.replace('role="status" hidden', 'role="status"')
    shown_vin = other if case == "other_car" else vin
    pages = {
        home: f'<h1>Example Motors</h1><a href="{used}">New vehicle specials</a>{nav}{address}',
        inventory: f"""<h1>New Inventory</h1><section id="results"></section>
            <script>setTimeout(()=>document.querySelector('#results').innerHTML={json.dumps(cards)},100)</script>""",
        group: f"<h1>New Meridian vehicles</h1>{card}",
        used: f"<h1>Used 2026 Meridian Sport</h1><p>VIN: {other}</p>",
        missing: f"<h1>Vehicle no longer available</h1>Other vehicles {used_card}",
        car: f"""<main><h1>New 2026 Meridian Touring</h1>
          <p>VIN: {shown_vin} • Stock #: {stock}</p>
          <p>Thank you for visiting our dealership!</p>
          <form method="post" action="{post}"><h2>Apply for Financing</h2>
          <label>Email<input type="email" name="credit"></label><button>Apply</button><p id="finance" role="status"></p></form>
          {widget}</main><aside role="status">Join our newsletter</aside>
          <section><h2>You may also like</h2>{used_card}</section>""",
    }

    if case == "zip_gate":
        pages[home] = f"""<h1>Example Motors</h1><nav hidden>{nav}</nav>
            <footer><address>Chicago, IL {zip_text}-1234</address></footer>
            <dialog><p>Please enter your ZIP code</p><input placeholder="ZIP Code">
            <button aria-label="Submit ZIP code">Submit</button><button>Cancel</button></dialog>
            <script>
              const modal = document.querySelector("dialog");
              modal.showModal();
              modal.querySelector("button").onclick = () => {{
                if (modal.querySelector('input').value === "{zip_text}") {{
                  modal.close();
                  document.querySelector('nav').hidden = false;
                }}
              }};
            </script>"""
    if case == "directory":
        pages[home] = """<h1>Dealer specials</h1>
           <article><a href="https://lake.example/">Lake Motors</a>
             <p>Example, IL 60020-1234</p><a href="https://lake.example/">DEALER  WEBSITE</a></article>
           <article><a href="https://oak.example/">Oak Motors</a>
             <p>Example, IL 60018</p><a href="https://oak.example/">Dealer Website</a></article>
           <dialog><p>Please enter your ZIP code</p><input placeholder="ZIP Code">
             <button>Submit</button></dialog><script>document.querySelector('dialog').showModal()</script>"""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, text, code=200):
            body = text.encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == home and case == "forbidden":
                return self.reply("<h1>Access denied</h1>", 403)
            if self.path in pages:
                self.reply(PREAMBLE + pages[self.path])
            else:
                self.reply("Not found", 404)

        def do_POST(self):
            fields = parse_qs(
                self.rfile.read(int(self.headers.get("Content-Length", "0"))).decode()
            )
            received.append(fields)
            if self.path != post or case == "rejected" or "mail" not in fields:
                return self.reply(
                    "Your inquiry could not be submitted. Invalid email address.", 422
                )
            if case == "timeout":
                self.connection.settimeout(10)
                try:
                    self.connection.recv(1)  # No receipt. Wait for the client to close.
                except OSError:
                    pass
                return
            if case == "grouped":
                return self.reply(
                    PREAMBLE + "<main><h1>We received your request.</h1></main>"
                )
            self.reply(
                {
                    "information": "Thank you, your information has been received and a dealer representative will contact you soon!",
                    "stale": "same",
                    "other_widget": "Your newsletter request was received.",
                    "generic_thanks": "Thank you!",
                }.get(case, "Your inquiry has been received.")
            )

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{home}", received
        finally:
            server.shutdown()
            thread.join()
