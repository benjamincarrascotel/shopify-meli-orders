"""The purchase run against fakes: what gets written to Shopify, and in which order."""
from contextlib import contextmanager
from dataclasses import replace

import pytest

from conftest import PRODUCT, order
from meli_orders import browser, config, geocode, ledger, run as run_module, shopify
from meli_orders.meli import checkout, session
from meli_orders.meli.checkout import Review
from meli_orders.orders import ListingProblem, OrderProblem, Stop, TAG_CHECK, TAG_MANUAL, TAG_PURCHASED


class Page:
    url = ""

    def screenshot(self, **_):
        pass

    def content(self):
        return ""


@pytest.fixture
def world(home, monkeypatch):
    """Fake Shopify and Mercado Libre; `calls` is everything the run did, in order."""
    state = {"orders": [order()], "calls": [], "review": Review(1, 11980, 0, 13990, 50000, "Los Aromos 1234", "Llega mañana"),
             "confirmed": True, "prepare_error": None}
    calls = state["calls"]

    @contextmanager
    def fake_session(slug):
        yield Page()

    def shown():
        return state.get("reviews", {}).get(state.get("on_screen"), state["review"])

    def prepare(page, listing, units, who, ours):
        calls.append(("prepare", listing["seller"]))
        state["ours"] = ours
        error = state["prepare_error"]
        if error and (not isinstance(error, dict) or listing["seller"] in error):
            raise error[listing["seller"]] if isinstance(error, dict) else error
        state["on_screen"] = listing["seller"]
        again = calls.count(("prepare", listing["seller"])) > 1
        return replace(shown(), place=state["reopened_place"]) if again and "reopened_place" in state else shown()

    monkeypatch.setattr(browser, "session", fake_session)
    monkeypatch.setattr(geocode, "lookup", lambda *a: None)  # offline
    monkeypatch.setattr(geocode, "google", lambda *a: None)
    monkeypatch.setattr(session, "ensure", lambda *a: None)
    monkeypatch.setattr(checkout, "prepare", prepare)
    def select_payment(page, units, place, payment):
        if state.get("payment_error"):
            raise state["payment_error"]
        calls.append(("method", payment["method"]))
        return shown()

    monkeypatch.setattr(checkout, "select_payment", select_payment)
    monkeypatch.setattr(checkout, "read_review", lambda *a: shown())
    monkeypatch.setattr(checkout, "still_delivers_to", lambda page, place: state.get("same_address", True))
    monkeypatch.setattr(checkout, "pay", lambda page: calls.append(("pay",)))
    monkeypatch.setattr(checkout, "confirmed", lambda page, minutes: state["confirmed"])
    monkeypatch.setattr(checkout, "latest_purchase_id", lambda *a: "555")
    monkeypatch.setattr(shopify, "open_paid_orders", lambda domain: state["orders"])
    monkeypatch.setattr(shopify, "add_tag", lambda d, i, tag: calls.append(("tag+", tag)))
    monkeypatch.setattr(shopify, "remove_tag", lambda d, i, tag: calls.append(("tag-", tag)))
    monkeypatch.setattr(shopify, "append_note", lambda d, o, line: calls.append(("note", line)))
    monkeypatch.setattr(shopify, "fulfill", lambda d, i: calls.append(("fulfill",)))
    return state


def kinds(calls):
    return [c if len(c) == 1 or c[0] in ("tag+", "tag-") else c[:1] for c in calls if c[0] != "method"]


def test_auto_purchase_tags_before_paying_and_fulfils_after_confirmation(world):
    results = run_module.run("demo")
    assert results[0]["result"] == "purchased" and results[0]["purchase_id"] == "555" and results[0]["fulfilled"]
    assert kinds(world["calls"]) == [("prepare",), ("tag+", TAG_CHECK), ("pay",), ("tag+", TAG_PURCHASED),
                                     ("tag-", TAG_CHECK), ("note",), ("fulfill",)]
    assert ledger.spent_today("demo") == 11980


def test_a_compra_igual_warning_may_only_point_at_purchases_of_this_tool(world):
    ledger.append("demo", order="#1", result="purchased", total=1, purchase_id="111")
    ledger.append("demo", order="#2", result="unconfirmed", total=1)
    run_module.run("demo")
    assert world["ours"] == {"111"}


def test_unconfirmed_payment_never_fulfils_and_never_says_not_bought(world):
    world["confirmed"] = False
    results = run_module.run("demo")
    assert results[0]["result"] == "unconfirmed"
    assert kinds(world["calls"]) == [("prepare",), ("tag+", TAG_CHECK), ("pay",)]
    assert run_module.exit_code(results) == run_module.EXIT_ERROR


def test_crash_after_the_pay_click_is_unconfirmed_not_manual(world, monkeypatch):
    monkeypatch.setattr(checkout, "confirmed", lambda page, minutes: 1 / 0)
    results = run_module.run("demo")
    assert results[0]["result"] == "unconfirmed"
    assert ("tag+", TAG_MANUAL) not in world["calls"] and ("fulfill",) not in world["calls"]


def test_first_purchase_waits_then_keeps_asking_until_the_user_chooses(world):
    config.save_product("demo", PRODUCT | {"approval": {"mode": "first_purchase_pending", "first_order": None, "decided_at": None}})
    waiting = run_module.run("demo")
    assert waiting[0]["result"] == "needs_approval" and waiting[0]["first_purchase"] and waiting[0]["balance_after"] == 50000 - 11980
    assert ("pay",) not in world["calls"]
    bought = run_module.run("demo", approve="#10")
    assert bought[0]["result"] == "purchased" and bought[0]["ask_approval_mode"]
    assert config.product("demo", "scratcher")["approval"]["mode"] == "each_purchase"


def test_an_approval_does_not_cover_a_higher_total(world):
    config.save_product("demo", PRODUCT | {"approval": {"mode": "each_purchase", "first_order": "#1", "decided_at": None}})
    run_module.run("demo")
    world["review"] = Review(1, 12500, 2990, 13990, 50000, "Los Aromos 1234", None)
    assert run_module.run("demo", approve="#10")[0]["result"] == "needs_approval"
    assert run_module.run("demo", approve="#10")[0]["result"] == "purchased"


def test_fallback_listing_is_used_when_the_main_one_fails(world):
    world["prepare_error"] = {"Main Seller": ListingProblem("seller_changed", seller="Main Seller")}
    results = run_module.run("demo")
    assert results[0]["result"] == "purchased" and results[0]["seller"] == "Backup Seller"


def offers(world, **reviews):
    """Each seller's (total, shipping) for this customer; the checkout then shows the one on screen."""
    world["reviews"] = {f"{k.title()} Seller": Review(1, total, shipping, total - shipping, 50000, "Los Aromos 1234", None)
                        for k, (total, shipping) in reviews.items()}


def sellers_opened(world):
    return [c[1] for c in world["calls"] if c[0] == "prepare"]


def test_a_free_main_listing_is_bought_without_comparing(world):
    offers(world, main=(20000, 0), backup=(9000, 0))
    result = run_module.run("demo", dry_run=True)[0]
    assert result["seller"] == "Main Seller" and "compared" not in result
    assert sellers_opened(world) == ["Main Seller"]


def test_paid_delivery_compares_and_takes_the_lowest_total(world):
    offers(world, main=(27000, 7000), backup=(21000, 0))
    result = run_module.run("demo", dry_run=True)[0]
    assert result["seller"] == "Backup Seller" == world["on_screen"] and result["total"] == 21000
    assert [c["total"] for c in result["compared"]] == [21000, 27000]


def test_the_cheapest_listing_is_opened_again_before_paying(world):
    offers(world, main=(20000, 3000), backup=(25000, 0))
    result = run_module.run("demo", dry_run=True)[0]
    assert result["seller"] == "Main Seller" == world["on_screen"]
    assert sellers_opened(world) == ["Main Seller", "Backup Seller", "Main Seller"]


def test_an_address_that_changes_on_the_way_back_is_never_paid(world):
    offers(world, main=(20000, 3000), backup=(25000, 0))
    world["reopened_place"] = "Costa Los Aromos 1234"
    result = run_module.run("demo")[0]
    assert result["reason"] == "address_changed" and ("pay",) not in world["calls"]


def test_the_address_is_checked_again_just_before_paying(world):
    world["same_address"] = False
    result = run_module.run("demo")[0]
    assert result["reason"] == "review_shows_other_address"
    assert ("pay",) not in world["calls"] and ("tag+", TAG_CHECK) not in world["calls"]


def test_comparing_survives_a_broken_listing_but_not_a_possible_duplicate(world):
    offers(world, main=(20000, 3000))
    world["prepare_error"] = {"Backup Seller": RuntimeError("timeout")}
    assert run_module.run("demo", dry_run=True)[0]["seller"] == "Main Seller" == world["on_screen"]
    world["prepare_error"] = {"Backup Seller": Stop("duplicated_purchase", purchase="1")}
    assert run_module.run("demo", dry_run=True)[0]["reason"] == "duplicated_purchase"


def test_order_that_cannot_be_bought_is_flagged_and_left_unfulfilled(world):
    world["prepare_error"] = OrderProblem("address_not_found", street="Los Aromos 1234", city="Ñuñoa")
    results = run_module.run("demo")
    assert results[0]["result"] == "manual" and "Los Aromos 1234" in results[0]["text"]
    assert kinds(world["calls"]) == [("prepare",), ("tag+", TAG_MANUAL), ("note",)]


def test_a_dearer_delivery_never_blocks_a_purchase(world):
    world["review"] = Review(1, 9000 + 25000, 25000, 9000, 50000, "Los Aromos 1234", None)
    results = run_module.run("demo")
    assert results[0]["result"] == "purchased" and results[0]["items"] == 9000 and results[0]["shipping"] == 25000


def test_balance_must_cover_everything_pending_before_the_first_purchase(world):
    world["orders"] = [order("#10"), order("#11")]
    world["review"] = Review(1, 11980, 2990, 13990, 20000, "Los Aromos 1234", None)  # 11980 + estimate 12000 > 20000
    results = run_module.run("demo")
    assert [r["result"] for r in results] == ["stopped"] and results[0]["reason"] == "insufficient_balance"
    assert ("pay",) not in world["calls"]


def test_dry_run_changes_nothing(world):
    world["orders"] = [order("#10"), order("#11", lines=((1, "100", "1"), (1, "999", "9")))]
    results = run_module.run("demo", dry_run=True)
    assert {r["order"]: r["result"] for r in results} == {"#11": "manual", "#10": "dry_run"}
    assert kinds(world["calls"]) == [("prepare",)] and ledger.entries("demo") == []


def pay_by_card(kind="debit", **extra):
    store = config.store("demo")
    store["payment"] = {"method": "card", "card": "Visa Débito ****1234", "kind": kind, **extra}
    config.save_store(store)


def test_a_card_pays_even_when_the_balance_is_short(world):
    pay_by_card()
    world["review"] = Review(1, 11980, 2990, 13990, 100, "Los Aromos 1234", None)
    results = run_module.run("demo")
    assert results[0]["result"] == "purchased" and results[0]["payment"] == "Visa Débito ****1234"
    assert ("method", "card") in world["calls"]


def test_a_payment_method_that_fails_stops_the_run_without_paying_or_flagging(world):
    pay_by_card()
    world["payment_error"] = Stop("payment_method_unavailable", method="Visa Débito ****1234")
    results = run_module.run("demo")
    assert results[0]["result"] == "stopped" and results[0]["reason"] == "payment_method_unavailable"
    assert kinds(world["calls"]) == [("prepare",)]
    assert run_module.exit_code(results) == run_module.EXIT_LIMIT


def test_a_credit_card_needs_its_installments(world):
    import pytest
    with pytest.raises(config.ConfigError, match="installments"):
        pay_by_card("credit")
    pay_by_card("credit", installments=1)
    assert config.store("demo")["payment"]["installments"] == 1
