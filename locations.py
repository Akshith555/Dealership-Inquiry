"""Distinguish a store address, a ZIP-only search dialog and a directory."""

import re

from playwright.sync_api import TimeoutError as BrowserTimeout


def dealer_sites(page):
    """Read explicit dealer website links without opening a store on the user's behalf."""
    rows = page.evaluate(r"""() => {
        const sites = new Map();
        for (const a of document.querySelectorAll('a[href]')) {
            const label = (a.innerText || a.getAttribute('aria-label') || '').trim();
            if (!/^(?:visit\s+)?(?:dealer(?:ship)?|store)\s+(?:web\s*site|site)$/i.test(label)) continue;
            if (!a.getClientRects().length || getComputedStyle(a).visibility==='hidden') continue;
            const u = new URL(a.href);
            if (!['https:', 'http:'].includes(u.protocol) || u.username || u.password ||
                u.origin === location.origin || u.port) continue;
            u.protocol='https:';
            u.search=''; u.hash='';
            if (sites.has(u.hostname)) continue;
            let name = u.hostname, zip = '';
            for (let card=a.parentElement; card && card!==document.body; card=card.parentElement) {
                const text=card.innerText || '';
                if(text.length>1100) break;
                const codes = [...text.matchAll(/\b[A-Z]{2}\s+(\d{5})\b/g)];
                if (codes.length>1) break;
                if (codes.length) zip=codes[0][1];
                const title = [...card.querySelectorAll('a[href]')].find(
                    n=>n!==a && n.hostname===a.hostname && n.innerText.trim() && n.innerText.trim()!==label);
                if (title) name=title.innerText.trim().slice(0,85);
                if (zip && title) break;
            }
            sites.set(u.hostname, {name, zip, url:u.href});
        }
        return [...sites.values()];
    }""")
    return rows if len(rows) >= 2 else []


def dealership_zip(page):
    """Accept one consistent five-digit store ZIP, including ZIP+4 addresses."""
    evidence = page.evaluate("""() => {
        const text = [...document.querySelectorAll(
          'address,footer,header,[itemprop="address"],[class*="dealer-address" i],a[href*="maps"]'
        )].map(n=>n.innerText || '');
        const postal = [...document.querySelectorAll('[itemprop="postalCode"]')]
          .map(n=>n.getAttribute('content') || n.innerText || '');
        for(const s of document.querySelectorAll('script[type="application/ld+json"]')){
            let data;
            try { data=JSON.parse(s.textContent); } catch { continue; }
            for(const node of [data].flat()) {
                const nodes = [node,...[node?.['@graph'] || []].flat()];
                for(const obj of nodes){
                    if(![obj?.['@type']].flat().some(t=>
                       /^(AutoDealer|AutomotiveBusiness|LocalBusiness|CarDealer)$/i.test(t))) continue;
                    for(const addr of [obj.address].flat()){
                        if(addr?.postalCode) postal.push(String(addr.postalCode));
                        // A dealer may link its PostalAddress by ID in this same graph.
                        // Never pick a ZIP from an unrelated business in the graph.
                        const ref = addr?.['@id'];
                        if (!ref) continue;
                        for(const location of nodes){
                            if(location?.['@id']===ref && location.postalCode)
                                postal.push(String(location.postalCode));
                        }
                    }
                }
            }
        }
        return {text,postal};
    }""")
    codes = {
        s.strip()[:5]
        for s in evidence["postal"]
        if re.fullmatch(r"\s*\d{5}(?:-\d{4})?\s*", s)
    }
    for text in evidence["text"]:
        codes.update(re.findall(r"\b[A-Z]{2},?\s+(?:US\s+)?(\d{5})\b", text))
    return codes.pop() if len(codes) == 1 else ""


def location_dialog(page):
    """Never treat a lead, finance, sign-up or multi-field form as a location search."""
    modals = page.locator(
        'dialog:visible,[role="dialog"]:visible,.modal:visible,'
        '[class*="zip-gate" i]:visible,[class*="zip-modal" i]:visible,'
        '[class*="zip-popup" i]:visible'
    )
    for modal in modals.all():
        fields = modal.locator(
            "input:visible:not([type=submit]):not([type=button]),select:visible,textarea:visible"
        )
        if fields.count() != 1:
            continue
        if not fields.evaluate(r"""e=> /^(text|number|tel|search)$/.test(e.type) &&
            /zip|postal/i.test([e.placeholder,e.name,e.id,e.autocomplete,
            e.getAttribute('aria-label'),e.labels?.[0]?.innerText].join(' '))"""):
            continue
        text = modal.inner_text()
        if not re.search(r"\b(?:zip|postal)\b", text, re.IGNORECASE) or re.search(
            r"finance|credit|marketing|consent|subscribe|test drive|inquiry|request a quote",
            text,
            re.IGNORECASE,
        ):
            continue
        button = modal.get_by_role(
            "button",
            name=re.compile(
                r"^(submit(?: zip(?: code)?)?|go|search|continue|apply|set location|find (?:a )?dealers?)$",
                re.IGNORECASE,
            ),
        )
        if button.count() != 1 or not button.evaluate("""b => !b.form ||
            (b.form.method === 'get' && !b.hasAttribute('formmethod') &&
             new URL(b.formAction && b.hasAttribute('formaction') ? b.formAction : b.form.action).origin === location.origin &&
             !b.form.target && !b.hasAttribute('formtarget'))"""):
            continue
        return fields, button
    return None


def apply_location(prompt, zipcode, wait):
    field, button = prompt
    try:
        field.fill(zipcode, timeout=wait)
        button.click(timeout=wait)
        field.wait_for(state="hidden", timeout=wait)
        return True
    except BrowserTimeout:
        return False
