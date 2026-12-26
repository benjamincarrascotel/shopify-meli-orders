"""Drive a Mercado Libre listing to the review screen, and pay from there.

Screens are located by their Spanish labels and a few stable attributes, as observed on
mercadolibre.cl on 2026-11-20. What has never run against the real site says "not exercised".
"""
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from ..geocode import ABBREVIATIONS, ROAD_TYPES
from ..orders import KM, ListingProblem, OrderProblem, Stop, norm

UNAVAILABLE = re.compile(r"Este producto no está disponible|Publicación pausada|Publicación finalizada")  # the last two not exercised
AMOUNT = r"\$\s*([\d.]+(?:,\d+)?)"


@dataclass
class Review:
    """What the review screen shows just before paying."""
    units: int
    total: float
    shipping: float | None
    product_amount: float | None
    balance: float | None
    place: str | None
    delivery: str | None


def money(text):
    """'13.990' -> 13990, '1.234,50' -> 1234.5 (dot groups thousands on every supported site)."""
    value = float(text.replace(".", "").replace(",", "."))
    return int(value) if value.is_integer() else value


def parse_review(text):
    """(product amount, shipping, total, balance) from the review screen's text; None where a row is missing."""
    start = text.rfind("Resumen de compra")
    summary = text[start:] if start >= 0 else text
    summary = summary.split("Pagar y finalizar")[0]

    def row(label, until):
        found = re.search(rf"{label}(.*?)(?={until}|$)", summary, re.S)
        return found.group(1) if found else ""

    product = re.findall(AMOUNT, row(r"Productos?", "Descuento|Envío"))
    shipping_row = row("Envío", "Ingresar|Total")
    shipping_amounts = re.findall(AMOUNT, shipping_row)
    shipping = 0 if "Gratis" in shipping_row else money(shipping_amounts[-1]) if shipping_amounts else None
    total = re.search(rf"Total((?:\s*{AMOUNT})+)", summary)  # the first amount is the crossed-out price
    balance = re.search(rf"Saldo:\s*{AMOUNT}", text)
    return (money(product[0]) if product else None, shipping,
            money(re.findall(AMOUNT, total.group(1))[-1]) if total else None,
            money(balance.group(1)) if balance else None)


def without_symbols(text):
    """«O'Higgins 450» -> «OHiggins 450»: Mercado Libre's address form refuses symbols in the street."""
    return " ".join(re.sub(r"[^\w\s]", "", text).split())


def bare(text):
    """Lowercase, without accents or symbols: «O'Higgins 450» -> «ohiggins 450»."""
    return without_symbols(norm(text))


def untyped(text):
    """Normalized, without road types: the autocomplete offered a street with its road type and the map label
    under it left the road type out (observed 2026-12-08)."""
    return " ".join(w for w in norm(text).split() if w not in ROAD_TYPES)


PARTICLES = {"de", "del", "la", "las", "los", "el", "y"}


def same_street(one, other):
    """Whether two «street number» texts name one street: the same number, and every word of each name in the
    other, spelling slips aside. Road types and particles do not count. One more word is another street: a
    commune can have «Avenida X» and «Avenida Costa X» kilometres apart (observed 2026-12-21)."""
    def words(text):
        found = [norm(ABBREVIATIONS.get(w, w)) for w in bare(text).split()]
        return [w for w in found if w not in ROAD_TYPES | PARTICLES and not w.isdigit()]
    def within(some, others):
        return all(any(SequenceMatcher(None, w, o).ratio() >= 0.75 for o in others) for w in some)
    a, b = words(one), words(other)
    return (re.findall(r"\d+", one)[-1:] == re.findall(r"\d+", other)[-1:]
            and ("".join(a) == "".join(b) or within(a, b) and within(b, a)))


def line_starts(body, text):
    """Whether a line of the page starts with the text, road types aside: found inside a line, «X 24» would
    also be read in «Costa X 24»."""
    return any(untyped(line).startswith(untyped(text)) for line in body.splitlines())


def street_of(suggestion):
    """The street and number of an autocomplete entry. A street with an alias comes as «alias - name»:
    «Dona Ines - Doña Inés 275, Pudahuel, Santiago» (observed 2026-12-04)."""
    return suggestion.split(",")[0].split(" - ")[-1].strip()


PROVINCES = {"santiago", "marga marga"}


def commune_of(suggestion):
    """The commune of an autocomplete entry: the last part, or the one before a trailing province
    («…, Pudahuel, Santiago», observed 2026-12-04; «…, Marga Marga», observed 2026-12-20). «X, Santiago» alone
    is the commune of Santiago.
    shortcut: only the provinces in PROVINCES have been seen appended; add others when they show up."""
    parts = suggestion.split(",")
    return parts[-2] if len(parts) > 2 and norm(parts[-1]) in PROVINCES else parts[-1]


def label_shows(text, place, commune=None):
    """Whether a line of the map's label (or of the review, without commune) is the place: same number and
    commune, and a street at least 80 % alike,
    as the autocomplete accepts. A street typed by hand with OpenStreetMap's name came back with a particle the
    map adds («Street De Name 190» for «Street Name 190», observed 2026-12-16). A name can come inverted,
    «Name, Kind 31, Commune» for «Kind Name 31» (observed 2026-12-17)."""
    for line in text.splitlines():
        parts = [p.strip(" .") for p in line.split(",")]
        readings = [parts]
        inverted = len(parts) > 1 and re.fullmatch(r"(\D+?)\s*(\d+)", parts[1])
        if inverted:
            readings.append([f"{inverted[1]} {parts[0]} {inverted[2]}", *parts[2:]])
        for parts in readings:
            if ((commune is None or len(parts) > 1 and untyped(parts[1]) == untyped(commune))
                    and re.findall(r"\d+", parts[0])[-1:] == re.findall(r"\d+", place)[-1:]
                    and SequenceMatcher(None, bare(parts[0]), bare(place)).ratio() >= 0.8
                    and same_street(parts[0], place)):
                return True
    return False


def pick_suggestion(texts, street, city, numbered=True):
    """The autocomplete entry for this street and number in this city; None when it is missing or ambiguous.

    The house number must be the same (numbered=False: a street without number, matched by name only). The
    street name may differ by a spelling slip or a symbol («Ohiggins» for «O'Higgins»): the closest name wins
    when it is close enough and clearly ahead. The same street offered with and without a sector of the commune
    («Avenida Las Acacias 450, Lo Prado» and «…, Villa Azul, Lo Prado», observed 2026-11-29) is one street: the
    entry without the sector wins.
    """
    # without number, the digits must be the name's own (a road code such as «H-800»), never an added house number
    digits = (lambda text: re.findall(r"\d+", text)[-1:]) if numbered else (lambda text: re.findall(r"\d+", text))
    in_city = [t for t in dict.fromkeys(texts)
               if "\n" not in t and "," in t and norm(commune_of(t)) == norm(city)
               and digits(street_of(t)) == digits(street) and same_street(street_of(t), street)]
    def alike(text):
        """The names compared whole, or without the road type when one of them has none: the list can offer
        «Name 24» for «Avenida Name 24» (observed 2026-12-21)."""
        a, b = bare(street_of(text)), bare(street)
        if any(not ROAD_TYPES & set(x.split()) for x in (a, b)):
            a, b = untyped(a), untyped(b)
        return SequenceMatcher(None, a, b).ratio()
    scored = sorted(((SequenceMatcher(None, bare(street_of(t)), bare(street)).ratio(), -t.count(","), t)
                     for t in in_city if alike(t) >= 0.8), reverse=True)
    if not scored:
        return None
    best = scored[0][2]
    rivals = [s for s in scored[1:] if bare(street_of(s[2])) != bare(street_of(best))]
    if rivals and rivals[0][0] > scored[0][0] - 0.05:
        return None
    return best


def region_option(options, place):
    """The region in the form's list that the map's full address names: «La Araucanía» for «…, Victoria,
    Provincia de Malleco, Región de la Araucanía, Chile». None when no option, or more than one, is named."""
    squash = lambda text: re.sub(r"\W", "", norm(text))
    named = [o for o in options if squash(o) and squash(o) in squash(place)]
    return named[0] if len(named) == 1 else None


def commune_option(options, city):
    """The commune in the form's list for the order's city. The list can use a shorter name than the customer
    (the list's two-word name for a commune whose full name has four, observed 2026-12-14): then the one option
    the city's name starts with. None when none, or more than one, fits."""
    exact = [o for o in options if norm(o) == norm(city)]
    if exact:
        return exact[0]
    shorter = [o for o in options if norm(o) and norm(city).startswith(norm(o) + " ")]
    return shorter[0] if len(shorter) == 1 else None


def enter_manually(page, box, place, city, map_place):
    """Type the street as written and choose region and commune from the form's lists, for a street a map
    confirmed in the commune but the autocomplete does not know. The autocomplete then offers only «Ingresar
    dirección manualmente»; the street box keeps the text and the region and commune become dropdowns
    (observed 2026-12-10). The confirmation after «Guardar» is handled in deliver_to; the payment after it is not exercised."""
    page.get_by_text("Ingresar dirección manualmente").click()
    box.fill(place)
    # by its label: a draft of an earlier attempt leaves a region chosen and the placeholder gone (observed 2026-12-10)
    page.get_by_label("Región", exact=True).first.click()
    region = region_option(page.get_by_role("option").all_inner_texts(), map_place)
    if not region:
        raise OrderProblem("address_not_found", street=place, city=city)
    page.get_by_role("option", name=region, exact=True).click()
    page.get_by_label("Comuna").first.click()
    commune = commune_option(page.get_by_role("option").all_inner_texts(), city)
    if not commune:
        raise OrderProblem("address_not_found", street=place, city=city)
    page.get_by_role("option", name=commune, exact=True).click()
    # the list can stay open after the choice and hide the rest of the form from its roles (observed 2026-12-14)
    try:
        page.get_by_role("option").first.wait_for(state="hidden", timeout=2000)
    except Exception:
        page.get_by_text(re.compile("^(Nuevo|Editar) domicilio$")).first.click()  # the second when an address is edited (observed 2026-12-21)
    return commune


def selected_variations(page):
    """{'Color': 'Marrón'}: the options selected in the listing's pickers. The description is ignored on purpose."""
    titles = page.locator(".ui-pdp-outside_variations__picker p, .ui-pdp-variations__picker p").all_inner_texts()
    return {name.strip(): value.strip() for name, _, value in (title.partition(":") for title in titles) if value.strip()}


def choose_quantity(page, units):
    selector = page.locator("#quantity-selector")
    selector.click()
    option = page.locator(f'[data-testid="quantity-selector-item-{units}"]')
    try:
        option.wait_for(timeout=5000)  # the list renders after the click
    except Exception:  # it stops at the stock, or at "more than 6" which is not automated
        raise ListingProblem("quantity_unavailable", units=units)
    option.click()
    try:  # the selector repaints a moment after the click
        selector.filter(has_text=re.compile(rf"\b{units} unidades")).wait_for(timeout=5000)
    except Exception:
        raise ListingProblem("quantity_unavailable", units=units)


def address_form(page, add, recipient):
    """Open the form for the recipient's address and return its street box: a new address, or, when the account
    cannot add more («Tuvimos un problema», code ADR04, observed 2026-12-16), the preselected address edited.
    The edit form is the new-address form filled with the old address, whose apartment field is cleared.
    recipient["address_limit"] goes straight to the edit, and is set when the limit shows up."""
    box = page.get_by_role("textbox", name="Calle y número")
    if not recipient.get("address_limit"):
        add.click()
        failed = page.get_by_text("Tuvimos un problema")
        box.or_(failed).first.wait_for(timeout=60000)
        if box.is_visible():
            return box
        recipient["address_limit"] = True  # the run records it in the store, so later runs skip this try
        page.go_back()
    page.get_by_text("Editar dirección").first.click(timeout=60000)
    box.wait_for(timeout=60000)
    page.get_by_role("textbox", name=re.compile("Departamento")).first.fill("")
    return box


def deliver_to(page, recipient):
    """Select the recipient's address in the checkout, adding it to the account when it is new. Returns the street shown."""
    street = recipient["street"]
    # the delivery block loads after the rest of the review; a slow connection took more than 20 s (observed 2026-12-07)
    page.get_by_text("Cambiar dirección").click(timeout=60000)
    add = page.get_by_text("Agregar nueva dirección")
    add.wait_for()
    # a run stopped after saving the address leaves it in the account: reuse it instead of piling up copies.
    # It was saved without symbols, so «O'Higgins 450» on the order is «OHiggins 450» there.
    saved = page.get_by_role("radio", name=re.compile(
        rf"(?<!\w ){re.escape(without_symbols(street))}\b.*{re.escape(recipient['name'])}", re.I | re.S))
    if saved.count():
        saved.first.check()
        page.get_by_text("Continuar", exact=True).click()
        place = without_symbols(street)
    else:
        box = address_form(page, add, recipient)
        box.click()

        def offered(text, shown):
            # fill("") also clears the draft of an attempt that stopped before saving (observed 2026-11-21)
            box.fill("")
            box.press_sequentially(text, delay=80)
            page.wait_for_timeout(2500)
            return page.get_by_text(shown).all_inner_texts()

        city = recipient["city"]
        km = recipient.get("km")
        sn = recipient.get("no_number")
        if sn:
            # the customer wrote that the street has no number: find it by name in its commune and tick the no-number box (observed 2026-12-08)
            in_city = re.compile(re.escape(city), re.I)
            pick = (pick_suggestion(offered(street, in_city), street, city, numbered=False)
                    or pick_suggestion(offered(f"{street}, {city}", in_city), street, city, numbered=False))
        else:
            number = re.compile(re.findall(r"\d+", street)[-1])
            pick = pick_suggestion(offered(street, number), street, city)
        if not pick and not sn:
            # a common street can list five other communes before the customer's; typing the street
            # followed by the commune found it (observed 2026-11-30)
            pick = pick_suggestion(offered(f"{street}, {city}", number), street, city)
        if sn:
            km = None
        elif not pick and km:
            # a road the autocomplete does not know at that kilometre: the road alone, «La calle no tiene
            # número», and the kilometre in the apartment field (observed 2026-11-29: shown as «<road> SN, km N»)
            road = KM.sub("", street).strip(" ,.-")
            pick = pick_suggestion(offered(road, re.compile(re.escape(road), re.I)), road, city, numbered=False)
        else:
            km = None  # the kilometre was taken as the number
        by_hand, commune = False, city
        if pick:
            # the list item, not its text: clicking the text copies it without selecting the place (observed 2026-11-21)
            page.get_by_text(pick, exact=True).first.locator("xpath=ancestor::li[1]").click()
            # its own suggestion can be «O'Higgins 450», which the same form then refuses: «Evita incluir símbolos».
            # Removing the symbols keeps the chosen place and its pin (observed 2026-11-21). The box takes the
            # suggestion a moment after the click.
            chosen = street_of(pick)  # not exercised with an alias: the box is assumed to take the name after « - »
            for _ in range(20):
                if box.input_value() == chosen:
                    break
                page.wait_for_timeout(250)
            # on a slow connection the region and commune fill seconds after the street; «Guardar» before that is
            # refused with «Debes seleccionar una opción» (observed 2026-12-07). An edited address keeps the previous
            # recipient's commune until then, and would be saved with it (observed 2026-12-21)
            commune_box = page.get_by_role("combobox", name="Comuna")
            for _ in range(60):
                if listed := commune_option(commune_box.all_inner_texts(), city):
                    # the map's label names the commune as the form's list does, which can be shorter than the
                    # order's: one word for a hyphenated two-word commune (observed 2026-12-22)
                    commune = listed
                    break
                page.wait_for_timeout(250)
            place = without_symbols(chosen)
            if place != chosen:
                box.fill(place)
        elif recipient.get("by_hand") and recipient.get("map"):
            # the user chose to send the order's own text when no search finds it (paid this way 2026-12-14)
            place, by_hand = without_symbols(street), True
            commune = enter_manually(page, box, place, city, recipient["map"])
        elif recipient.get("map") and not km and not sn:
            # only a street a map confirmed in this commune is typed without a suggestion. Not a road by its
            # kilometre: typed by hand, the pin falls on the commune's centre, kilometres away (observed 2026-12-12)
            place, by_hand = without_symbols(street), True
            commune = enter_manually(page, box, place, city, recipient["map"])
        else:
            raise OrderProblem("address_not_found", street=street, city=city)
        no_number = page.get_by_role("checkbox", name="La calle no tiene número")
        if km or sn:
            no_number.check()
        if km:
            page.get_by_role("textbox", name=re.compile("Departamento|Depto|Piso", re.I)).first.fill(km)
        elif no_number.count() and no_number.is_checked():  # left checked by a draft, it saves the number as «SN»
            no_number.uncheck()
        page.get_by_role("textbox", name="Nombre y apellido").fill(recipient["name"])
        page.get_by_role("textbox", name="Teléfono").fill(recipient["phone"])
        page.get_by_text("Guardar", exact=True).first.click()

        # a field the form refuses shows red helper text under it (observed 2026-11-21)
        review = page.get_by_text("Revisa la dirección")
        refused = page.locator("#address-form .andes-ui-typography--color-negative")
        # a slow connection took more than the default 20 s to open the map after «Guardar» (observed 2026-12-07)
        review.or_(refused).first.wait_for(timeout=60000)
        if not review.is_visible():
            message = " ".join(refused.all_inner_texts())
            # the seller does not ship to this address; another listing may (observed 2026-12-26)
            if "zona de entrega" in message:
                raise ListingProblem("outside_delivery_zone")
            raise OrderProblem("address_form_refused", message=message)
        # an edited street opens «Verifica que los datos de tu dirección sean correctos» over the map, with
        # street and number split (observed 2026-11-21)
        split = page.locator("form.csn-container")
        try:
            # it opened after more than 5 s and then covered «Guardar dirección» (observed 2026-12-17)
            split.wait_for(timeout=15000)
        except Exception:
            split = None  # an address taken as suggested goes straight to the map
        if split:
            number = re.findall(r"\d+", place)[-1] if not (km or sn) else None
            if number and by_hand and not split.locator("#streetNumber").input_value().strip():
                # a hand-typed street comes back whole («Street 123, Commune») with the number empty (observed 2026-12-10)
                split.locator("#streetName").fill(place[:place.rindex(number)].strip())
                split.locator("#streetNumber").fill(number)
            if number and split.locator("#streetNumber").input_value().strip() != number:
                raise OrderProblem("map_shows_other_address")
            if sn:  # the dialog asks for a number again, with its own no-number box (observed 2026-12-08)
                split.get_by_role("checkbox").first.check(force=True)
            split.get_by_text("Continuar", exact=True).click()
            split.wait_for(state="hidden")
        # without a number the label may add «S/N» between street and commune (observed 2026-11-29)
        # by hand, the label names the commune as the form's list does, which can be shorter than the order's
        shown = place if km or sn else f"{place}, {commune}"
        for _ in range(20):  # the label under the map settles after the confirmation
            body = page.inner_text("body")
            # the label can show the street's full name, as on the order, when the map and the autocomplete use a
            # shorter one (observed 2026-12-20)
            if (line_starts(body, shown) and untyped(commune) in untyped(body)) or (not (km or sn) and any(label_shows(body, s, commune) for s in (place, recipient["written"]))):
                break
            page.wait_for_timeout(250)
        else:
            raise OrderProblem("map_shows_other_address")
        page.get_by_text("Guardar dirección", exact=True).first.click()

    page.get_by_text(re.compile("Cuéntanos más sobre tu dirección|Finaliza tu compra")).first.wait_for()
    if "extra-info" in page.url:
        # the place type is mandatory to save; a company name on the order (not a RUT) means a workplace
        kind = "Un lugar de trabajo" if recipient["workplace"] else "Una vivienda"
        place_kind = page.get_by_role("radio", name=re.compile(kind))  # the input covers its label text
        # the delivery notes field refuses symbols such as <> @ [ ] # $ and the middle dot (observed 2026-11-21)
        notes = " ".join(re.sub(r"[^\w\s.,-]", " ", recipient["notes"] or "").split())[:255]
        box = page.get_by_placeholder(re.compile("Entre calles"))
        # both confirmed: on a slow connection the page re-rendered and dropped the place type (observed 2026-12-07)
        # and the delivery notes (observed 2026-12-08)
        for _ in range(5):
            place_kind.check()
            if notes and box.input_value() != notes:
                box.fill(notes)
            page.wait_for_timeout(1000)
            if place_kind.is_checked() and box.input_value() == notes:
                break
        page.get_by_text("Guardar", exact=True).first.click()
        done = page.get_by_text("Finaliza tu compra")
        refused = page.locator(".andes-ui-typography--color-negative")
        done.or_(refused).first.wait_for()
        if not done.is_visible():
            raise OrderProblem("address_form_refused", message=" ".join(refused.all_inner_texts()))
    # the review drops accents and «ñ»: «Ñuñoa 100» shows as «Nunoa 100» (observed 2026-11-26)
    page.get_by_text("Finaliza tu compra").first.wait_for()
    for _ in range(20):
        body = page.inner_text("body")
        if line_starts(body, place) or re.search(r"\d", place) and any(label_shows(body, s) for s in (place, recipient["written"])):
            break
        page.wait_for_timeout(250)
    else:
        raise OrderProblem("review_shows_other_address")
    # whatever way the address was chosen, the last word is the customer's own street; a road by its kilometre
    # or without number has its own checks above
    if not (recipient.get("km") or recipient.get("no_number")) and not any(same_street(place, s) for s in (street, recipient["written"])):
        raise OrderProblem("review_shows_other_address")
    return place


def still_delivers_to(page, place):
    """Whether the payment screen shows the checked address: read again just before paying."""
    body = page.inner_text("body")
    return line_starts(body, place) or bool(re.search(r"\d", place)) and label_shows(body, place)


def prefer_free_delivery(page):
    """Take a free home-delivery option whenever there is one."""
    # not exercised: on the only real purchase so far every option was free and the default was kept
    free = page.locator('li:has(input[name^="shipping-options-"]:not([disabled]))').filter(has_text="Gratis")
    if free.count() and not free.locator("input:checked").count():
        free.first.locator("input").check()
        page.wait_for_timeout(3000)  # the total reloads with the new option


def read_review(page, units, place):
    text = page.inner_text("body")
    product_amount, shipping, total, balance = parse_review(text)
    if total is None:
        raise Stop("review_unreadable")
    if units > 1 and not re.search(rf"Cantidad:?\s*{units}\b|\b{units}\s*(?:unidades|u\.)", text):
        raise ListingProblem("quantity_not_confirmed", units=units)
    chosen = page.locator('li:has(input[name^="shipping-options-"]:checked) label')
    delivery = chosen.first.inner_text().splitlines()[0] if chosen.count() else None
    return Review(units, total, shipping, product_amount, balance, place, delivery)


def duplicate_of(url):
    """The earlier purchase named by «Hiciste una compra igual hace un momento», or None on any other page."""
    found = re.search(r"/checkout/duplicated_purchase\?(?:.*&)?purchase_id=(\d+)", url)
    return found.group(1) if found else None


def purchase_id_of(url):
    """Purchase number in the confirmation page's address, or None."""
    found = re.search(r"/congrats\?(?:.*&)?purchaseId=(\d+)", url)
    return found.group(1) if found else None


def purchase_id_in(html):
    """Purchase number in the confirmation page's embedded data (observed 2026-12-17), or None."""
    found = re.search(r'"purchaseId":(\d+)', html)
    return found.group(1) if found else None


def wait_for_human(page, minutes=5):
    """Wait for a person to pass «Por seguridad, completa este paso» in the visible window.

    Mercado Libre sends the browser to /captcha/wall/logged?go_url=<listing> with a reCAPTCHA (seen
    2026-11-29, every listing of a run). The tool never solves it: it waits for the user to tick it, and
    stops the run if nobody does, since every other listing would hit the same wall.
    """
    for _ in range(minutes * 30):
        if "/captcha/" not in page.url:
            return
        page.wait_for_timeout(2000)
    raise Stop("captcha")


def prepare(page, listing, units, recipient=None, ours=frozenset()):
    """Reach the review screen for `units` of `listing`.

    With a recipient the purchase is addressed to them; without one it keeps the account's default
    address, which is how a listing is measured without touching any customer data.

    When the same listing was bought minutes before, «Comprar ahora» leads to
    /gz/checkout/duplicated_purchase?purchase_id=<earlier> instead of the checkout (seen 2026-11-24, two
    orders of one product in one run). It continues only when that earlier purchase is in `ours`, the
    purchases this tool recorded for other orders; any other earlier purchase could be this very order
    bought by hand, so it stops. The «Continuar compra» click is not exercised against the real site.
    """
    page.goto(listing["url"], wait_until="domcontentloaded")
    wait_for_human(page)
    buy = page.get_by_role("button", name="Comprar ahora").first
    try:  # an unavailable listing says so and has no button: go to the next one at once (observed 2026-12-21)
        buy.or_(page.get_by_text(UNAVAILABLE)).first.wait_for()
    except Exception:
        raise ListingProblem("not_buyable")
    if not buy.is_visible():
        raise ListingProblem("not_buyable")
    # shown but greyed out when the seller does not ship to the account's location (observed 2026-12-15)
    if buy.is_disabled():
        raise ListingProblem("not_buyable")
    body = page.inner_text("body")
    if listing["seller"] not in body:
        raise ListingProblem("seller_changed", seller=listing["seller"])
    variation = listing["variation"]
    if variation and selected_variations(page).get(variation["name"]) != variation["value"]:
        raise ListingProblem("variation_changed", variation=f"{variation['name']}: {variation['value']}")
    if units > 1:
        choose_quantity(page, units)
    # «Comprar ahora» and not the cart: the cart may hold other products of the account
    buy.click()
    review = page.get_by_text("Finaliza tu compra")
    again = page.get_by_text("Continuar compra", exact=True)
    try:
        review.or_(again).first.wait_for()
    except Exception:
        raise Stop("session_expired") if "login" in page.url else ListingProblem("checkout_not_reached")
    earlier = duplicate_of(page.url)
    if earlier:
        if earlier not in ours:
            raise Stop("duplicated_purchase", purchase=earlier)  # not a listing problem: a fallback would buy it again
        again.click()
        try:
            review.wait_for()
        except Exception:
            raise ListingProblem("checkout_not_reached")
    place = deliver_to(page, recipient) if recipient else None
    page.wait_for_timeout(3000)  # the delivery block reloads after an address change and the total with it
    prefer_free_delivery(page)
    return read_review(page, units, place)


def method_kind(option_id, label):
    """What a payment option is, from its radio id and label. Only the balance and saved cards are automated:
    a new card would need its number typed, a bank transfer a login at the bank."""
    if option_id == "account_money":
        return "account_money"
    if option_id.startswith("new_") or option_id == "fintoc":
        return "not_automated"
    plain = norm(label)
    return "debit" if "debito" in plain else "credit" if "credito" in plain else "other"


def payment_methods(page):
    """[{label, kind}] of every option in «Elige cómo pagar», reached from the review with «Mostrar todos».

    Observed 2026-11-29 on an account without saved cards: radios `account_money`, `fintoc` (transfer),
    `new_debit_card`, `new_credit_card`, each labelled by its row. How a saved card is listed is not exercised.
    """
    page.get_by_text("Mostrar todos", exact=True).first.click()
    page.get_by_text("Elige cómo pagar").first.wait_for()
    found = []
    for radio in page.locator("input.andes-radio__input[type=radio]").all():
        option_id = (radio.get_attribute("id") or "").split("-_")[0]
        labelled = radio.get_attribute("aria-labelledby")
        label = page.locator(f"[id='{labelled}']").inner_text().splitlines()[0] if labelled else option_id
        label = re.sub(r"\s+-\s+(No )?Seleccionado$", "", label).strip()  # the radio's state, read aloud
        found.append({"label": label, "kind": method_kind(option_id, label)})
    return found


def _wait_for_security_code(page, minutes=5):
    """A saved card may ask for its CVV. The tool never stores it: a person types it in the visible window
    (not exercised)."""
    code = page.get_by_role("textbox", name=re.compile("Código de seguridad|CVV", re.I))
    try:
        code.first.wait_for(timeout=4000)
    except Exception:
        return
    for _ in range(minutes * 30):
        if not code.first.is_visible() or len(code.first.input_value().strip()) >= 3:
            return
        page.wait_for_timeout(2000)
    raise Stop("cvv_not_entered")


def select_payment(page, units, place, payment):
    """Choose the store's payment method and read the review again: payment-method promotions change the total.

    The balance is a radio on the review itself (observed 2026-11-21). A saved card is looked for there and
    then in «Elige cómo pagar»; its installments and CVV screens are not exercised.
    """
    if payment["method"] == "account_money":
        page.get_by_role("radio", name=re.compile("Dinero disponible")).check()
        page.wait_for_timeout(3000)
        return read_review(page, units, place)
    card = page.get_by_role("radio", name=re.compile(re.escape(payment["card"]), re.I))
    if not card.count():
        more = page.get_by_text("Mostrar todos", exact=True)
        if more.count():
            more.first.click()
            page.get_by_text("Elige cómo pagar").first.wait_for()
    if not card.count():
        raise Stop("payment_method_unavailable", method=payment["card"])
    card.first.check()
    page.wait_for_timeout(2000)
    if payment.get("kind") == "credit":
        n = payment["installments"]
        option = page.get_by_text(re.compile(rf"^\s*{n}\s*cuotas?\b", re.I))
        try:
            option.first.wait_for(timeout=8000)
        except Exception:
            raise Stop("installments_unavailable", installments=n)
        option.first.click()
    _wait_for_security_code(page)
    go_on = page.get_by_role("button", name="Continuar")
    for _ in range(4):  # «Elige cómo pagar», then cuotas: each step ends with «Continuar»
        if page.get_by_text("Finaliza tu compra").count() or not go_on.count():
            break
        go_on.first.click()
        page.wait_for_timeout(2500)
        _wait_for_security_code(page)
    page.get_by_text("Finaliza tu compra").first.wait_for()
    page.wait_for_timeout(2000)
    return read_review(page, units, place)


def pay(page):
    page.get_by_role("button", name="Pagar y finalizar").click()


def confirmed(page, minutes):
    """True once Mercado Libre's confirmation page shows.

    It used to live at /checkout/finisher/congrats; it can now show «¡Compraste!» under an address without
    «congrats» (observed 2026-12-17), so its heading counts too.
    """
    for _ in range(minutes * 30):
        if page.is_closed():
            return False
        if "congrats" in page.url or page.get_by_text("¡Compraste!", exact=True).count():
            page.wait_for_timeout(3000)  # let it render before it is saved
            return True
        page.wait_for_timeout(2000)
    return False


def latest_purchase_id(page, site):
    """Purchase number of the newest purchase in «Mis compras»; None when it cannot be read."""
    # the confirmation page does not carry the number, so this trusts the list's order
    try:
        page.goto(f"https://{site['account']}/purchases/list", wait_until="domcontentloaded")
        href = page.locator('a[href*="/my-purchases/"]').first.get_attribute("href", timeout=10000)
        return re.search(r"/my-purchases/(\d+)", href).group(1)
    except Exception:
        return None
