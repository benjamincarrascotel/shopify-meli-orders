"""One purchase run for a store: approvals, the balance, and the order of steps
that keeps Shopify truthful. There is no price or shipping cap: the cost is what the listing and the
delivery cost that day, shown to the user on the first purchase. When the first listing that works charges
delivery, the listings are compared and the lowest total is bought.

Integrity rules, in the order the code enforces them:
1. An order is fulfilled (and the customer emailed) only after Mercado Libre's confirmation page.
2. TAG_CHECK goes on the order before the pay click and becomes TAG_PURCHASED on confirmation; an
   order left with TAG_CHECK is never bought again until the user has looked at it.
3. An order that could not be bought gets TAG_MANUAL and the reason in its note; nothing else changes.
   That path is closed once the pay click is possible: from there a failure is "unconfirmed", never "not bought".
"""
from datetime import datetime

from . import browser, config, geocode, ledger, shopify
from .meli import checkout, session
from .meli.site import site as site_of
from .messages import t
from .orders import ListingProblem, OrderProblem, Stop, TAG_CHECK, TAG_MANUAL, TAG_PURCHASED, estimate, plan, recipient

EXIT_OK, EXIT_ERROR, EXIT_MANUAL, EXIT_APPROVAL, EXIT_LIMIT = 0, 1, 10, 20, 30
STOPS_RUN = {"needs_approval", "stopped", "unconfirmed", "dry_run"}


def exit_code(results):
    kinds = {r["result"] for r in results}
    for kind, code in (("unconfirmed", EXIT_ERROR), ("needs_approval", EXIT_APPROVAL), ("stopped", EXIT_LIMIT), ("manual", EXIT_MANUAL)):
        if kind in kinds:
            return code
    return EXIT_ERROR if any(r.get("fulfilled") is False for r in results) else EXIT_OK


def run(slug, only=None, dry_run=False, approve=None, retry_manual=False, only_configured=False, by_hand=False):
    """Buy every eligible order of the store. Returns one result dict per order touched."""
    store = config.store(slug)
    site = site_of(store["meli"]["site"])
    products = config.products(slug)
    results, todo = [], []
    for order in shopify.open_paid_orders(store["shopify"]["domain"]):
        if only and order["name"] != only:
            continue
        decided = plan(order, products, retry_manual, only_configured)
        if decided["action"] == "buy":
            todo.append((order, decided))
        elif decided["action"] == "manual":
            results.append(_manual(store, order, Stop(decided["reason"]), dry_run))
        elif decided["action"] == "skip":
            results.append({"order": order["name"], "result": "skipped", "reason": decided["reason"],
                            "text": t(f"reason.{decided['reason']}")})
    if not todo:
        return results
    shots = config.store_dir(slug) / "runs" / datetime.now().date().isoformat()
    shots.mkdir(parents=True, exist_ok=True)
    with browser.session(slug) as page:
        session.ensure(page, store, site)
        for index, (order, decided) in enumerate(todo):
            later = sum(estimate(d["product"], d["units"]) for _, d in todo[index + 1:]) if index == 0 else 0
            files = shots / order["name"].lstrip("#")
            try:
                result = _prepare(page, store, site, order, decided, later, files, dry_run, approve, by_hand)
            except shopify.ShopifyError:
                raise  # Shopify itself is failing: flagging the order there would fail too
            except Stop as problem:
                _snapshot(page, files, "stopped")
                result = _manual(store, order, problem, dry_run)
            except Exception as error:  # a screen changed or the browser died; nothing has been paid yet
                _snapshot(page, files, "stopped")
                result = _manual(store, order, Stop("unexpected_screen", detail=str(error).splitlines()[0][:200]), dry_run)
            if result["result"] == "ready":
                try:
                    result = _pay(page, store, site, order, decided, result, files)
                except Exception as error:  # never "not bought" from here: the click may have gone through
                    _snapshot(page, files, "unconfirmed")
                    result = {"order": order["name"], "result": "unconfirmed",
                              "text": t("reason.unconfirmed_payment") + f" ({str(error).splitlines()[0][:200]})"}
            results.append(result)
            if result["result"] in STOPS_RUN:
                break
    return results


def _snapshot(page, files, label, html=True):
    try:
        page.screenshot(path=f"{files}-{label}.png", full_page=True, timeout=5000)
        if html:
            open(f"{files}-{label}.html", "w", encoding="utf-8").write(page.content())
    except Exception:
        pass  # a frozen page must not hide why the order stopped


def _manual(store, order, problem, dry_run):
    """Flag the order for manual review in Shopify. Its fulfillment status is never touched."""
    reason = t(f"reason.{problem.code}", **problem.details)
    if not dry_run:
        domain = store["shopify"]["domain"]
        if TAG_MANUAL not in order["tags"]:
            shopify.add_tag(domain, order["id"], TAG_MANUAL)
        shopify.append_note(domain, order, t("note.manual", day=datetime.now().date().isoformat(), reason=reason))
        ledger.append(store["slug"], order=order["name"], result="manual", reason=problem.code, details=problem.details)
    return {"order": order["name"], "result": "manual", "reason": problem.code, "text": reason}


def payment_label(payment):
    """«Mercado Pago balance», or the card as Mercado Libre lists it, with its installments for a credit card."""
    if payment["method"] == "account_money":
        return t("payment.balance")
    return payment["card"] + (f" · {t('payment.installments', n=payment['installments'])}" if payment.get("kind") == "credit" else "")


def _stopped(order, code, **details):
    return {"order": order["name"], "result": "stopped", "reason": code, "text": t(f"reason.{code}", **details), **details}


def _best_listing(page, listings, units, who, ours):
    """(listing, review, compared), with the page left on that listing's review screen.

    The first listing that works is taken when it delivers free. When it charges delivery to this address, every
    listing is measured and the lowest total wins; on a tie, the earlier one in the list.
    """
    options, problem, on_screen = [], None, None
    for listing in listings:
        on_screen = None
        try:
            review = checkout.prepare(page, listing, units, who, ours)
        except ListingProblem as error:  # the next listing may still work
            problem = error
            continue
        except Exception as error:
            # with an option in hand, a screen that fails on another listing only drops that one; any other
            # Stop (a captcha, a purchase that may be this very order) still ends the order
            if not options or isinstance(error, Stop) and not isinstance(error, OrderProblem):
                raise
            continue
        options.append((listing, review))
        on_screen = listing
        if len(options) == 1 and review.shipping == 0:
            break
    place = options[0][1].place if options else None
    options.sort(key=lambda option: option[1].total)
    compared = [{"seller": o["seller"], "listing": o["url"], "shipping": r.shipping, "total": r.total, "delivery": r.delivery}
                for o, r in options]
    for listing, review in options:
        if listing is not on_screen:
            on_screen = None
            try:  # the browser has moved on to other listings: open the chosen one again
                review = checkout.prepare(page, listing, units, who, ours)
            except ListingProblem as error:
                problem = error
                continue
        # the address is chosen again at each listing: it must be the one of the first pass
        if not checkout.same_street(review.place, place):
            raise OrderProblem("address_changed", first=place, second=review.place)
        return listing, review, compared
    raise problem


def _prepare(page, store, site, order, decided, later, files, dry_run, approve, by_hand=False):
    """Reach the review screen and decide: stop, ask the user, or 'ready' to pay. Nothing is paid here."""
    slug = store["slug"]
    product, units, name = decided["product"], decided["units"], order["name"]
    who = geocode.check(recipient(order, site), site, page)
    who["address_limit"] = store["meli"].get("address_limit", False)
    if by_hand:  # the form's region comes from the map's full address; without a confirmed street, the commune's
        # Google's label names no region («Street 12, Commune», observed 2026-12-16): the commune's own address adds it
        region = geocode.commune(who["city"], site["tld"].split(".")[-1])
        who = {**who, "by_hand": True, "map": ", ".join(filter(None, (who.get("map"), region)))}

    # purchases this tool made for other orders: the only ones a «compra igual» warning may point at
    ours = {e["purchase_id"] for e in ledger.entries(slug) if e["result"] == "purchased" and e.get("purchase_id")}
    try:
        listing, review, compared = _best_listing(page, product["listings"], units, who, ours)
    finally:  # the account reached its address limit: later runs edit an address from the start
        if who["address_limit"] and not store["meli"].get("address_limit"):
            store["meli"]["address_limit"] = True
            config.save_store(store)
    payment = store["payment"]
    try:
        # chosen before the figures are shown: the user approves what the chosen method really costs
        review = checkout.select_payment(page, units, review.place, payment)
    except Stop as stop:  # never another method on its own: the run stops and the user chooses
        return _stopped(order, stop.code, **stop.details)
    by_balance = payment["method"] == "account_money"
    if by_balance and review.balance is None:
        return _stopped(order, "balance_unreadable")
    if by_balance and review.balance < review.total + later:
        # checked before the first purchase against everything still pending, so a run never ends half bought
        return _stopped(order, "insufficient_balance", balance=review.balance, needed=review.total + later)

    facts = {
        "order": name, "product": product["key"], "listing": listing["url"], "seller": listing["seller"],
        "recipient": who["name"], "address": f"{review.place}, {who['city']}", "units": units,
        "items": review.total - (review.shipping or 0), "shipping": review.shipping or 0, "total": review.total,
        "delivery": review.delivery,
        "balance": review.balance, "balance_after": None if review.balance is None else review.balance - review.total,
        "currency": store["limits"]["currency"], "payment": payment_label(payment),
    }
    if len(compared) > 1:
        facts["compared"] = compared
    _snapshot(page, files, "review", html=False)
    if dry_run:
        return {**facts, "result": "dry_run"}
    mode = product["approval"]["mode"]
    if mode != "auto":
        asked = ledger.last(slug, name, "needs_approval")
        # an approval covers the total the user saw; a higher one is asked again
        if approve != name or (asked and review.total > asked["total"]):
            ledger.append(slug, result="needs_approval", **facts)
            return {**facts, "result": "needs_approval", "first_purchase": mode == "first_purchase_pending"}
    return {**facts, "result": "ready", "place": review.place}


def _pay(page, store, site, order, decided, facts, files):
    """Pay with the Mercado Pago balance and, only on confirmation, record and fulfil the order."""
    slug, domain = store["slug"], store["shopify"]["domain"]
    product, units, name = decided["product"], decided["units"], order["name"]
    facts = {k: v for k, v in facts.items() if k != "result"}
    place = facts.pop("place")
    review = checkout.read_review(page, units, place)  # the method was chosen in _prepare
    if not checkout.still_delivers_to(page, place):
        return _manual(store, order, OrderProblem("review_shows_other_address"), dry_run=False)
    if store["payment"]["method"] == "account_money" and (review.balance is None or review.balance < review.total):
        return _stopped(order, "insufficient_balance", balance=review.balance or 0, needed=review.total)
    facts |= {"items": review.total - (review.shipping or 0), "shipping": review.shipping or 0,
              "total": review.total, "balance": review.balance,
              "balance_after": None if review.balance is None else review.balance - review.total}

    shopify.add_tag(domain, order["id"], TAG_CHECK)  # from here a later run must not buy this order again
    checkout.pay(page)
    if not checkout.confirmed(page, minutes=5):
        _snapshot(page, files, "unconfirmed")
        ledger.append(slug, result="unconfirmed", **facts)
        return {**facts, "result": "unconfirmed", "text": t("reason.unconfirmed_payment")}
    _snapshot(page, files, "paid", html=False)
    # the list in «Mis compras» can lag and show an older purchase first (seen 2026-11-24)
    facts["purchase_id"] = checkout.purchase_id_of(page.url) or checkout.purchase_id_in(page.content()) or checkout.latest_purchase_id(page, site)

    try:
        shopify.add_tag(domain, order["id"], TAG_PURCHASED)
        shopify.remove_tag(domain, order["id"], TAG_CHECK)
        if TAG_MANUAL in order["tags"]:
            shopify.remove_tag(domain, order["id"], TAG_MANUAL)
        shopify.append_note(domain, order, t("note.purchased", day=datetime.now().date().isoformat(),
                                             purchase=facts["purchase_id"] or "?", total=review.total,
                                             currency=facts["currency"], account=store["meli"]["account"]))
        shopify.fulfill(domain, order["id"])  # only now: the purchase is confirmed
        facts["fulfilled"] = True
    except shopify.ShopifyError as error:
        # bought but Shopify is behind; whatever tag is on the order keeps a later run from buying it again
        facts |= {"fulfilled": False, "text": t("reason.shopify_sync_failed", detail=str(error)[:200])}
    ledger.append(slug, result="purchased", **facts)

    if product["approval"]["mode"] == "first_purchase_pending":
        # the first purchase is done; until the user chooses, every purchase keeps asking
        product["approval"] = {"mode": "each_purchase", "first_order": name, "decided_at": None}
        config.save_product(slug, product)
        facts["ask_approval_mode"] = True
    return {**facts, "result": "purchased"}
