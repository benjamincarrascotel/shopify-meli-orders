"""Pure logic: addresses, order plans, the review screen's text, configuration, texts."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from conftest import PRODUCT, order
from meli_orders import config, geocode, ledger, messages
from meli_orders.meli.checkout import duplicate_of, money, parse_review, pick_suggestion, purchase_id_of, purchase_id_in, region_option, commune_option, label_shows
from meli_orders.meli.site import site
from meli_orders.orders import OrderProblem, Stop, TAG_CHECK, TAG_MANUAL, TAG_PURCHASED, estimate, local_phone, plan, recipient, split_address
from meli_orders.run import EXIT_APPROVAL, EXIT_ERROR, EXIT_LIMIT, EXIT_MANUAL, EXIT_OK, exit_code

ROOT = Path(__file__).parents[1]
CL = site("MLC")


def test_address_lines_are_swapped_by_customers():
    assert split_address("Casa", "Los Aromos 1234") == ("Los Aromos 1234", "Casa")
    assert split_address("Av. Matta 123", "Depto 45") == ("Av. Matta 123", "Depto 45")
    assert split_address("Los Olmos 9", None) == ("Los Olmos 9", "")
    with pytest.raises(OrderProblem):
        split_address("Casa", None)


def test_phone_loses_the_country_prefix():
    assert local_phone("+56912345678", CL) == "912345678"
    assert local_phone("9 1234 5678", CL) == "912345678"
    with pytest.raises(OrderProblem):
        local_phone("123", CL)


def test_store_domain_is_taken_as_given_or_reported_missing(monkeypatch):
    from meli_orders import shopify
    assert shopify.internal_domain("https://AB12-3c.myshopify.com/admin") == "ab12-3c.myshopify.com"
    monkeypatch.setattr(shopify.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    with pytest.raises(Stop):
        shopify.internal_domain("shop.example")


def test_recipient_from_order():
    assert recipient(order(), CL) == {"name": "Ana Soto", "phone": "912345678", "street": "Los Aromos 1234", "written": "Los Aromos 1234",
                                      "city": "Ñuñoa", "notes": "Casa", "km": None, "no_number": False, "workplace": False}


def test_a_rut_in_the_company_field_is_not_a_workplace():
    def with_company(company):
        o = order()
        o["shippingAddress"]["company"] = company
        return recipient(o, CL)["workplace"]
    assert not with_company("11222333")
    assert not with_company("12.345.678-K")
    assert not with_company("9876543-2")
    assert with_company("Constructora Andes SpA")


def test_purchase_numbers_are_read_from_the_address():
    # addresses as Mercado Libre showed them on 2026-11-24
    base = "https://www.mercadolibre.cl"
    assert duplicate_of(f"{base}/gz/checkout/duplicated_purchase?session_id=abc&purchase_id=2000000000000001&channel=marketplace") == "2000000000000001"
    assert duplicate_of(f"{base}/checkout/review/onestep?session_id=abc&channel=marketplace") is None
    assert purchase_id_of(f"{base}/checkout/finisher/congrats?session_id=abc&purchaseId=2000000000000002") == "2000000000000002"
    assert purchase_id_of(f"{base}/checkout/finisher?session_id=abc&loading_mode=none") is None
    assert purchase_id_in('{"step":"congrats_step","purchaseId":2000000000000003}') == "2000000000000003"
    assert purchase_id_in("<html></html>") is None


def test_plan_buys_units_and_packs():
    assert plan(order(lines=((3, "100", "1"),)), [PRODUCT]) | {"product": None} == {
        "action": "buy", "product": None, "units": 3}
    assert plan(order(lines=((2, "100", "2"),)), [PRODUCT])["units"] == 4


def test_plan_leaves_other_orders_alone():
    assert plan(order(lines=((1, "999", "9"),)), [PRODUCT]) == {"action": "ignore", "reason": "unconfigured_product"}
    assert plan(order(test=True), [PRODUCT]) == {"action": "ignore"}
    assert plan(order(tags=[TAG_PURCHASED]), [PRODUCT]) == {"action": "ignore"}
    assert plan(order(refunds=[{"id": "r"}]), [PRODUCT]) == {"action": "ignore"}


def test_plan_sends_doubtful_orders_to_the_user():
    assert plan(order(lines=((1, "100", "1"), (1, "999", "9"))), [PRODUCT]) == {"action": "manual", "reason": "mixed_products"}
    mixed = plan(order(lines=((1, "100", "1"), (1, "999", "9"))), [PRODUCT], only_configured=True)
    assert mixed["action"] == "buy" and mixed["units"] == 1
    assert plan(order(lines=((1, "100", "7"),)), [PRODUCT]) == {"action": "manual", "reason": "unknown_variant"}
    deleted = order()
    deleted["lineItems"]["nodes"][0]["variant"] = None
    assert plan(deleted, [PRODUCT]) == {"action": "manual", "reason": "unknown_variant"}  # 1 or 2 units: unknown
    single = PRODUCT | {"shopify": PRODUCT["shopify"] | {"variants": PRODUCT["shopify"]["variants"][:1]}}
    assert plan(deleted, [single])["units"] == 1
    assert plan(order(tags=[TAG_CHECK]), [PRODUCT]) == {"action": "skip", "reason": "unconfirmed_payment"}
    assert plan(order(tags=[TAG_MANUAL]), [PRODUCT]) == {"action": "skip", "reason": "waiting_manual_review"}
    assert plan(order(tags=[TAG_MANUAL]), [PRODUCT], retry_manual=True)["action"] == "buy"
    assert plan(order(), [PRODUCT | {"status": "paused"}]) == {"action": "skip", "reason": "product_paused"}


def test_a_tip_is_not_a_second_product():
    from meli_orders.shopify import drop_tips
    tipped = order()
    tipped["lineItems"]["nodes"].append({"quantity": 1, "title": "Tip", "requiresShipping": False, "product": None, "variant": None})
    assert plan(drop_tips(tipped), [PRODUCT])["action"] == "buy"


def test_estimate_uses_the_verified_checkout():
    assert estimate(PRODUCT, 2) == 2 * 9000 + 3000
    never_checked = PRODUCT | {"listings": [PRODUCT["listings"][1]]}
    assert estimate(never_checked, 2) == 0


REVIEW = """Finaliza tu compra
Forma de entrega
Envío
$ 2.990
Medios de pago
Dinero disponible
Saldo:
$
2.035.586
Resumen de compra
Producto
$
13.990
Descuento del producto
-
$
5.000
Envío
{shipping}
Ingresar código de cupón
Total
$
16.980
$
{total}
Ahorraste
$
5.000
Pagar y finalizar"""


def test_review_screen_text():
    assert parse_review(REVIEW.format(shipping="$\n2.990", total="11.980")) == (13990, 2990, 11980, 2035586)
    assert parse_review(REVIEW.format(shipping="$\n2.990\nGratis", total="8.990")) == (13990, 0, 8990, 2035586)
    assert parse_review("nothing here") == (None, None, None, None)
    assert money("1.234,50") == 1234.5


def test_address_suggestion_must_be_in_the_city():
    seen = ["Los Aromos 1234, Santiago, Ñuñoa", "Ernesto Los Aromos 1234, Puente Alto", "Los Aromos 1234"]
    assert pick_suggestion(seen, "los aromos 1234", "Nunoa") == seen[0]
    assert pick_suggestion(seen, "Los Aromos 1234", "Santiago") is None


def test_extras_after_the_number_go_to_the_notes():
    assert split_address("Ohiggins 450 Tercer Piso", "Oficina B 2") == ("Ohiggins 450", "Tercer Piso, Oficina B 2")
    assert split_address("Los Aromos 1234, depto 502", None) == ("Los Aromos 1234", "depto 502")
    assert split_address("Avenida 21 de Mayo 550 Of. 3", None) == ("Avenida 21 de Mayo 550", "Of. 3")
    assert split_address("Pedro de Valdivia 88 4to piso", None) == ("Pedro de Valdivia 88", "4to piso")
    assert split_address("Camino La Torre 456", "Casa") == ("Camino La Torre 456", "Casa")
    # «sin número» names the street even when the other line has digits
    assert split_address("Los Castaños sin número sector Norte", "a 200 metros del cruce") == (
        "Los Castaños", "sector Norte, a 200 metros del cruce")
    assert split_address("Los Robles S/N", None) == ("Los Robles", "")
    road = recipient(order(shippingAddress={"name": "Ana Soto", "company": None, "address1": "Ruta K-210 S/N",
                                            "address2": "Parcela 4", "city": "Molina", "phone": "+56912345678"}), CL)
    assert (road["street"], road["notes"], road["no_number"]) == ("Ruta K-210", "Parcela 4", True)


def test_suggestion_tolerates_symbols_and_spelling_but_not_another_number():
    seen = ["O'Higgins 450, Rancagua", "O'Higgins 4500, Rancagua", "Ohiggins 450, Santiago, La Florida"]
    assert pick_suggestion(seen, "Ohiggins 450", "Rancagua") == seen[0]
    assert pick_suggestion(["Los Aromos 1234, Ñuñoa"], "Los Aromo 1234", "Ñuñoa") == "Los Aromos 1234, Ñuñoa"
    assert pick_suggestion(["Los Aromos 1235, Ñuñoa"], "Los Aromos 1234", "Ñuñoa") is None
    assert pick_suggestion(["Pasaje Uno 12, Ñuñoa"], "Los Aromos 12", "Ñuñoa") is None


def test_a_street_with_one_more_word_is_another_street():
    from meli_orders.meli.checkout import line_starts, same_street
    other = "Avenida Costa Ejemplo 24, Las Rocas"
    assert pick_suggestion([other], "Avenida Ejemplo 24", "Las Rocas") is None
    assert pick_suggestion([other, "Avenida Ejemplo 24, Las Rocas"], "Avenida Ejemplo 24", "Las Rocas") == "Avenida Ejemplo 24, Las Rocas"
    assert pick_suggestion([other, "Ejemplo 24, Provincia, Las Rocas"], "Avenida Ejemplo 24", "Las Rocas") == "Ejemplo 24, Provincia, Las Rocas"
    assert pick_suggestion(["Avenida Ejemplo 24, Las Rocas"], "Avenida Costa Ejemplo 24", "Las Rocas") is None
    assert not label_shows(other, "Avenida Ejemplo 24", "Las Rocas") and not line_starts(other, "Ejemplo 24, Las Rocas")
    assert line_starts("Finaliza\nAvenida Ejemplo 24, Las Rocas, Región", "Ejemplo 24, Las Rocas")
    assert same_street("Gral. Prueba 24", "Avenida General Prueba 24") and not same_street("Ejemplo 24", "Ejemplo 25")


def test_config_round_trip_and_validation(home):
    assert config.stores() == ["demo"]
    saved = config.product("demo", "scratcher")
    assert saved["schema_version"] == 1 and saved["created_at"] and saved["listings"][0]["seller"] == "Main Seller"
    with pytest.raises(config.ConfigError):
        config.save_product("demo", PRODUCT | {"limits": {"max_shipping": 4000}})  # no such thing as a cap per product
    with pytest.raises(config.ConfigError):
        config.save_settings({"language": "fr"})
    assert config.save_settings({"language": "es"})["language"] == "es"


def test_ledger_daily_total(home):
    ledger.append("demo", order="#1", result="purchased", total=9000)
    ledger.append("demo", order="#2", result="needs_approval", total=5000)
    ledger.append("demo", order="#3", result="purchased", total=1000)
    assert ledger.spent_today("demo") == 10000
    assert ledger.last("demo", "#2", "needs_approval")["total"] == 5000
    assert ledger.last("demo", "#2", "purchased") is None


def test_exit_codes():
    assert exit_code([]) == EXIT_OK
    assert exit_code([{"result": "purchased", "fulfilled": True}, {"result": "skipped"}]) == EXIT_OK
    assert exit_code([{"result": "purchased"}, {"result": "manual"}]) == EXIT_MANUAL
    assert exit_code([{"result": "manual"}, {"result": "needs_approval"}]) == EXIT_APPROVAL
    assert exit_code([{"result": "stopped"}]) == EXIT_LIMIT
    assert exit_code([{"result": "unconfirmed"}, {"result": "needs_approval"}]) == EXIT_ERROR
    assert exit_code([{"result": "purchased", "fulfilled": False}]) == EXIT_ERROR


def test_both_languages_have_the_same_texts():
    en, es = messages.catalog("en"), messages.catalog("es")
    assert en.keys() == es.keys()
    for key in en:
        assert set(re.findall(r"{(\w+)}", en[key])) == set(re.findall(r"{(\w+)}", es[key])), key


def test_every_reason_and_fix_used_in_the_code_has_a_text():
    source = "".join(p.read_text(encoding="utf-8") for p in (ROOT / "src/meli_orders").rglob("*.py"))
    used = set(re.findall(r'(?:Stop|OrderProblem|ListingProblem|_stopped\(order,)\s*\(?"(\w+)"', source))
    used |= set(re.findall(r'"reason": "(\w+)"', source))
    missing = {f"reason.{code}" for code in used} - messages.catalog("en").keys()
    assert used and not missing, missing
    fixes = set(re.findall(r'add\([^\n]*?, "(\w+)"(?:, \w+=\w+)*\)', (ROOT / "src/meli_orders/doctor.py").read_text(encoding="utf-8")))
    fixes |= {f"{tool}_{system}" for tool in ("chrome", "shopify") for system in ("darwin", "win32", "linux")}
    assert len(fixes) > 6 and not {f"fix.{f}" for f in fixes} - messages.catalog("en").keys()


def test_schemas_are_valid_json_schema():
    from jsonschema import Draft202012Validator
    for path in (ROOT / "src/meli_orders/schemas").glob("*.json"):
        Draft202012Validator.check_schema(json.loads(path.read_text(encoding="utf-8")))


def test_nothing_under_local_is_tracked_by_git():
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "local"], capture_output=True, text=True).stdout
    assert tracked.strip() == ""


def test_openstreetmap_corrects_the_street_only_with_the_same_number_in_the_same_commune():
    who = {"street": "Los Aromos 1234 villa los pinos", "city": "Ñuñoa", "notes": "Casa"}
    found = {"house_number": "1234", "road": "Los Aromos", "neighbourhood": "Villa Los Pinos", "suburb": "Ñuñoa", "city": "Santiago"}
    assert geocode.corrected(who, found) == {"street": "Los Aromos 1234", "city": "Ñuñoa", "notes": "villa los pinos, Casa", "map": ""}
    assert geocode.corrected(who, {**found, "house_number": "1235"}) == who
    assert geocode.corrected(who, {**found, "suburb": "Macul"}) == who
    assert geocode.corrected(who, None) == who


def test_captcha_wall_waits_for_a_person_then_stops():
    import pytest
    from meli_orders.meli.checkout import wait_for_human
    from meli_orders.orders import Stop

    class Page:
        def __init__(self, urls):
            self.urls = urls
        @property
        def url(self):
            return self.urls[0]
        def wait_for_timeout(self, ms):
            if len(self.urls) > 1:
                self.urls.pop(0)

    wait_for_human(Page(["https://x/captcha/wall/logged", "https://x/p/MLC1"]))  # ticked: goes on
    with pytest.raises(Stop) as stop:
        wait_for_human(Page(["https://x/captcha/wall/logged"]), minutes=1)
    assert stop.value.code == "captcha"


def test_openstreetmap_keeps_the_customers_number_on_a_street_it_knows_without_numbers():
    who = {"street": "Las Acacias 450 Lo Prado", "city": "Lo Prado", "notes": ""}
    road = {"road": "Avenida Las Acacias", "town": "Villa Azul", "display_name": "Avenida Las Acacias, Villa Azul, Lo Prado, Chile"}
    assert geocode.corrected(who, road) == {"street": "Avenida Las Acacias 450", "city": "Lo Prado", "notes": "Lo Prado",
                                            "map": road["display_name"]}
    assert geocode.corrected(who, {**road, "road": "Avenida Las Salinas"}) == who
    assert geocode.corrected({**who, "street": "450"}, road) == {**who, "street": "450"}
    rural = {"street": "Las Vertientes km 12", "city": "Pirque", "notes": ""}
    assert geocode.corrected(rural, {"road": "Las Vertientes", "village": "Pirque"}) == rural


def test_google_maps_counts_only_with_the_customers_street_number_and_commune(monkeypatch):
    url = "https://www.google.com/maps/place/Sta.+Rosa+912,+3930333+Bulnes,+%C3%91uble,+Chile/@-36.74,-72.29,17z"
    found = geocode.from_google(url)
    assert found == {"road": "Santa Rosa", "house_number": "912", "display_name": "Bulnes, Ñuble, Chile"}
    assert geocode.from_google("https://www.google.com/maps/search/Calle+Inventada+999/@-36.7,-72.2,11z") is None
    who = {"street": "Calle Santa RosÁ 912", "city": "Bulnes", "notes": "205"}
    monkeypatch.setattr(geocode, "lookup", lambda *a: None)
    monkeypatch.setattr(geocode, "google", lambda *a: found)
    assert geocode.check(who, site("MLC"), page=object()) == {**who, "street": "Santa Rosa 912", "map": "Bulnes, Ñuble, Chile"}
    assert geocode.check(who, site("MLC")) == who  # no browser, no Google
    sn = {"street": "Los Castaños", "city": "Molina", "notes": "", "no_number": True}
    assert geocode.check(sn, site("MLC"), page=object()) is sn  # no number to look up
    other = geocode.from_google("https://www.google.com/maps/place/Alcald%C3%ADa+450,+8990524+Santiago,+Lo+Prado,+Regi%C3%B3n+Metropolitana,+Chile/@-33.4,-70.7,17z")
    monkeypatch.setattr(geocode, "google", lambda *a: other)
    acacias = {"street": "Las Acacias 450", "city": "Lo Prado", "notes": ""}
    assert geocode.check(acacias, site("MLC"), page=object()) == acacias  # another street is not a correction


def test_a_kilometre_is_kept_apart_and_a_road_without_number_is_matched_by_name():
    def at(address1, address2=None):
        base = order()
        return {**base, "shippingAddress": {**base["shippingAddress"], "address1": address1, "address2": address2}}
    who = recipient(at("Las Vertientes km 12", "parcela 3"), site("MLC"))
    assert who["street"] == "Las Vertientes km 12" and who["km"] == "km 12" and who["notes"] == "parcela 3"
    assert recipient(at("Los Olmos 9"), site("MLC"))["km"] is None
    seen = ["Las Vertientes, Pirque", "Las Vertientes 12, Pirque", "Las Vertientes, Talca"]
    assert pick_suggestion(seen, "Las Vertientes", "Pirque", numbered=False) == "Las Vertientes, Pirque"
    assert pick_suggestion(["Vertientez, Pirque", "Vertientos, Pirque"], "Las Vertientes", "Pirque", numbered=False) is None
    roads = ["J-60 60, Los Robles, Pirque", "J-60, Pirque"]
    assert pick_suggestion(roads, "J-60", "Pirque", numbered=False) == "J-60, Pirque"


def test_the_same_street_offered_with_and_without_a_sector_is_one_street():
    seen = ["Avenida Las Acacias 450, Lo Prado", "Calle Las Acacias 450, Valparaíso", "Avenida Las Acacias 450, Villa Azul, Lo Prado"]
    assert pick_suggestion(seen, "Avenida Las Acacias 450", "Lo Prado") == seen[0]
    assert pick_suggestion(["Avenida Las Acacias 450, Lo Prado", "Calle Las Acacias 450, Lo Prado"], "Las Acacias 450", "Lo Prado") is None


def test_a_street_with_an_alias_in_the_province_of_santiago():
    seen = ["Dona Ines - Doña Inés 275, Pudahuel, Santiago", "Doña Inés 275, San Vicente de Tagua Tagua",
            "Condominio Doña Inés 275, San Miguel", "Doña Inés 275, Curacaví"]
    assert pick_suggestion(seen, "Doña Inés 275", "Pudahuel") == seen[0]
    assert pick_suggestion(seen, "Doña Inés 275", "Santiago") is None
    assert pick_suggestion(["Doña Inés 275, Santiago"], "Doña Inés 275", "Santiago") == "Doña Inés 275, Santiago"
    other_province = "Avenida Las Acacias 450, Quilpué, Marga Marga"
    assert pick_suggestion([other_province], "Avenida Las Acacias 450", "Quilpué") == other_province


def test_payment_options_are_told_apart_by_id_and_label():
    from meli_orders.meli.checkout import method_kind
    assert method_kind("account_money", "Dinero disponible") == "account_money"
    assert method_kind("new_debit_card", "Nueva tarjeta de débito") == "not_automated"
    assert method_kind("fintoc", "Transferencia con tu banco") == "not_automated"
    assert method_kind("3141", "Visa Débito ****1234") == "debit"
    assert method_kind("2718", "Mastercard Crédito ****9876") == "credit"
    assert method_kind("1618", "Tarjeta Cencosud ****1111") == "other"


def test_untyped_ignores_the_road_type():
    from meli_orders.meli.checkout import untyped
    assert untyped("Avenida Las Acacias 450, Lo Prado") in untyped("Las Acacias 450, Lo Prado, Región Metropolitana")


def test_a_street_typed_by_hand_takes_the_region_the_map_names():
    regions = ["Bío-Bío", "Valparaíso", "Libertador General Bernardo O'Higgins", "La Araucanía", "Los Lagos", "Los Ríos",
               "Ñuble", "Región Metropolitana de Santiago"]
    assert region_option(regions, "Calle Uno, Villa Sur, Lautaro, Provincia de Cautín, Región de la Araucanía, Chile") == "La Araucanía"
    assert region_option(regions, "Bulnes, Ñuble, Chile") == "Ñuble"
    assert region_option(regions, "Calle Dos, Los Ángeles, Provincia de Biobío, Región del Biobío, Chile") == "Bío-Bío"
    assert region_option(regions, "Pasaje Tres, Ñuñoa, Región Metropolitana de Santiago, Chile") == "Región Metropolitana de Santiago"
    assert region_option(regions, "Calle Cuatro, Rancagua, Región del Libertador General Bernardo O'Higgins, Chile") == "Libertador General Bernardo O'Higgins"
    assert region_option(regions, "Calle Cinco, Chile") is None


def test_an_address_entered_by_hand_takes_the_region_from_its_commune(monkeypatch):
    import io
    answer = [{"display_name": "Molina, Provincia de Curicó, Región del Maule, Chile", "address": {"town": "Molina"}}]
    monkeypatch.setattr(geocode.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(answer).encode()))
    place = geocode.commune("Molina", "cl")
    assert region_option(["Maule", "Ñuble"], place) == "Maule"
    monkeypatch.setattr(geocode.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert geocode.commune("Molina", "cl") == ""


def test_the_commune_list_can_use_a_shorter_name():
    communes = ["Chépica", "San Fernando", "Villa Norte", "Villa Norte Alto"]
    assert commune_option(communes, "Chepica") == "Chépica"
    assert commune_option(communes, "Villa Norte de los Ríos") == "Villa Norte"
    assert commune_option(communes, "Villa") is None
    assert commune_option(["Villa Norte", "Chépica"], "Villa-Norte") == "Villa Norte"
    assert commune_option(["Villa", "Chépica"], "Villa-Norte") == "Villa"
    assert pick_suggestion(["Avenida Las Acacias 450, Villa Norte"], "Avenida Las Acacias 450", "Villa-Norte")


def test_label_shows_the_same_place_with_a_particle():
    label = "Revisa la dirección\nCalle Del Ejemplo De Prueba 190, Las Rocas, Región Inventada.\nEditar"
    assert label_shows(label, "Calle Del Ejemplo Prueba 190", "Las Rocas")
    assert not label_shows(label, "Calle Del Ejemplo Prueba 191", "Las Rocas")
    # a map's short name is not enough; the order's own street, kept through the map correction, is
    full = "Avenida Juan Ejemplo Prueba 190, Las Rocas, Valparaíso."
    who = geocode.corrected({"street": "Avenida Juan Ejemplo Prueba 190", "written": "Avenida Juan Ejemplo Prueba 190", "city": "Las Rocas"},
                            {"road": "Avenida Ejemplo", "house_number": "190", "town": "Las Rocas"})
    assert who["street"] == "Avenida Ejemplo 190" and not label_shows(full, who["street"], "Las Rocas")
    assert label_shows(full, who["written"], "Las Rocas")
    assert not label_shows(label, "Calle Del Ejemplo Prueba 190", "Otra Comuna")
    assert not label_shows(label, "Avenida Muy Distinta 190", "Las Rocas")
    assert label_shows("Finaliza tu compra\nCalle Del Ejemplo De Prueba 190\nCambiar dirección", "Calle Del Ejemplo Prueba 190")
    inverted = "Cuatro, Pasaje 12, Las Rocas, Región Ejemplo."
    assert label_shows(inverted, "Pasaje Cuatro 12", "Las Rocas")
    assert not label_shows(inverted, "Pasaje Cuatro 13", "Las Rocas")
    assert label_shows("Finaliza tu compra\nCuatro, Pasaje 12\nCambiar dirección", "Pasaje Cuatro 12")


def test_status_sets_apart_products_bought_elsewhere(monkeypatch):
    from types import SimpleNamespace
    from meli_orders import cli
    store = {"slug": "shop", "shopify": {"domain": "d"}, "meli": {"account": "A"}, "limits": {}}
    product = {**PRODUCT, "shopify": {**PRODUCT["shopify"], "handle": "ours"}}
    line = lambda handle: {"title": handle, "product": {"id": "gid://shopify/Product/999", "handle": handle}}
    orders = [{"name": n, "lineItems": {"nodes": [line(h)]}} for n, h in (("#1", "other"), ("#2", "ours"))]
    monkeypatch.setattr(cli.config, "store", lambda slug: store)
    monkeypatch.setattr(cli.config, "products", lambda slug: [product])
    monkeypatch.setattr(cli.shopify, "open_paid_orders", lambda domain: orders)
    monkeypatch.setattr(cli.ledger, "spent_today", lambda slug: 0)
    seen = []
    monkeypatch.setattr(cli, "show", seen.append)
    cli.cmd_status(SimpleNamespace(store="shop"))
    store["others_bought_elsewhere"] = True
    cli.cmd_status(SimpleNamespace(store="shop"))
    names = [[[u["order"] for u in s[k]] for k in ("unconfigured", "bought_elsewhere")] for s in seen]
    assert names == [[["#1", "#2"], []], [["#2"], ["#1"]]]  # #2 is ours, recreated: still reported


def test_an_unavailable_listing_is_left_without_waiting_for_the_buy_button():
    import pytest
    from meli_orders.meli.checkout import prepare
    from meli_orders.orders import ListingProblem

    class Page:
        """A listing that shows only the unavailable notice; it stands for its own locators."""
        url = "https://x/up/MLCU1"
        first = property(lambda self: self)
        def goto(self, url, **kw): pass
        def get_by_role(self, *a, **kw): return self
        def get_by_text(self, pattern):
            assert pattern.search("Este producto no está disponible. Elige otra variante.")
            return self
        def or_(self, other): return self
        def wait_for(self): pass  # the notice is there at once
        def is_visible(self): return False

    with pytest.raises(ListingProblem) as problem:
        prepare(Page(), {"url": Page.url, "seller": "Seller"}, 1)
    assert problem.value.code == "not_buyable"
