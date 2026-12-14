"""The order's street checked against OpenStreetMap (Nominatim) before it is typed into Mercado Libre.

Customers write the neighbourhood after the number («Los Aromos 1234 villa los pinos»), which Mercado
Libre's autocomplete refuses. Nominatim returns the street, number and commune separately (observed
2026-11-27). A lookup only ever corrects the street: no answer, or one that disagrees, leaves the address as
the customer wrote it. When OpenStreetMap knows the street but not the house number, the street takes its
name and keeps the customer's number («Las Acacias 450 Lo Prado» -> «Avenida Las Acacias 450», observed
2026-11-29). Nominatim's order of equal answers changes between calls, and the commune may appear only in
`display_name` (town «Villa Azul» inside Lo Prado), so the first answer in the commune wins.

When OpenStreetMap does not correct the street, Google Maps is asked in the run's own Chrome. An address it
knows opens a place whose URL spells it out («/maps/place/Sta.+Rosa+912,+3930333+Bulnes,+Ñuble,+Chile/@…»,
observed 2026-11-30). It also answers a near miss with another street («Las Acacias 450, Lo Prado» opened
«Alcaldía 450»), so its answer counts only with the customer's street name, number and commune.
"""
import json
import re
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

from .orders import KM, norm

URL = "https://nominatim.openstreetmap.org/search"
MAPS = "https://www.google.com/maps/search/?api=1&query="
COMMUNE_FIELDS = ("suburb", "city", "town", "village", "municipality", "city_district")
# words customers put before the name that the maps leave out («Calle Santa Rosa» is «Santa Rosa»)
ROAD_TYPES = {"calle", "avenida", "av", "avda", "pasaje", "pje", "camino"}
# Google Maps abbreviates names («Sta. María», observed 2026-11-30); Mercado Libre's autocomplete spells them out
ABBREVIATIONS = {"sta": "Santa", "sto": "Santo", "av": "Avenida", "avda": "Avenida", "pje": "Pasaje", "gral": "General", "pdte": "Presidente"}


def _until_number(street):
    """«los aromos 1234 villa los pinos» -> («los aromos 1234», «villa los pinos»)."""
    last = list(re.finditer(r"\d+", street))[-1]
    return street[:last.end()].strip(), street[last.end():].strip(" ,.-#")


def _communes(found):
    return {norm(found[k]) for k in COMMUNE_FIELDS if found.get(k)} | {norm(p) for p in found.get("display_name", "").split(",")}


def _same_road(name, road):
    """«Las Acacias» is «Avenida Las Acacias»; a spelling slip passes too."""
    words = [w for w in norm(name).split() if w not in ROAD_TYPES]
    return bool(words) and (all(w in norm(road).split() for w in words) or SequenceMatcher(None, " ".join(words), norm(road)).ratio() >= 0.8)


def _name(street):
    """«Calle Santa Rosa 912 depto 2» -> «Calle Santa Rosa»."""
    street = _until_number(street)[0]
    return street[:street.rfind(re.findall(r"\d+", street)[-1])].strip(" ,.#")


def lookup(street, city, country):
    """Nominatim's address for this street and number in this city, or None. Never raises."""
    query = urllib.parse.urlencode({"format": "jsonv2", "addressdetails": 1, "limit": 5, "countrycodes": country,
                                    "street": _until_number(street)[0], "city": city})
    # its policy asks for an identifying User-Agent and at most one request a second; a run does one per
    # order, and each checkout takes far longer than a second
    request = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": "meli-orders"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            found = json.load(answer)
    except Exception:
        return None
    answers = [{**r.get("address", {}), "display_name": r.get("display_name", "")} for r in found]
    return next((a for a in answers if norm(city) in _communes(a)), answers[0] if answers else None)


def commune(city, country):
    """OpenStreetMap's full address of the commune itself, which names its region; "" when unknown. Never raises."""
    query = urllib.parse.urlencode({"format": "jsonv2", "addressdetails": 1, "limit": 5, "countrycodes": country, "city": city})
    request = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": "meli-orders"})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            found = json.load(answer)
    except Exception:
        return ""
    return next((r["display_name"] for r in found if norm(city) in _communes({**r.get("address", {}), "display_name": r["display_name"]})), "")


def corrected(who, found):
    """The recipient with the street as OpenStreetMap knows it, in the same commune: with the same house
    number, or a street of the same name when OpenStreetMap has no number there. A kilometre is not a number."""
    if not found or not found.get("road") or KM.search(who["street"]):
        return who
    street, after = _until_number(who["street"])
    number = re.findall(r"\d+", street)[-1]
    if norm(who["city"]) not in _communes(found):
        return who
    if found.get("house_number"):
        if found["house_number"] != number:
            return who
    elif not _same_road(_name(who["street"]), found["road"]):
        return who
    notes = ", ".join(part for part in (after, who.get("notes")) if part)
    # «map»: the map's full address, which confirms the street in the commune and names its region
    return {**who, "street": f"{found['road']} {number}", "notes": notes, "map": found.get("display_name", "")}


def from_google(url):
    """The address in a Google Maps place URL, shaped like a Nominatim answer; None when no place opened."""
    found = re.search(r"/maps/place/([^/@]+)", url)
    if not found:
        return None
    parts = [p.strip() for p in urllib.parse.unquote_plus(found.group(1)).split(",")]
    first = re.sub(r"\b(\w+)\.", lambda w: ABBREVIATIONS.get(norm(w[1]), w[0]), parts[0])
    numbered = re.fullmatch(r"(.*\D)\s+(\d+)", first)
    road, number = numbered.groups() if numbered else (first, None)
    # «3930333 Bulnes»: the postal code goes before the commune
    return {"road": road.strip(), "house_number": number, "display_name": ", ".join(re.sub(r"^\d+\s*", "", p) for p in parts[1:])}


def google(page, street, city, country):
    """Google Maps' address for this street and number, read in a tab of the run's Chrome, or None. Never raises."""
    tab = page.context.new_page()
    try:
        tab.goto(MAPS + urllib.parse.quote(f"{_until_number(street)[0]}, {city}, {country}"))
        tab.wait_for_url("**/maps/place/**", timeout=10000)  # an unknown address stays on /maps/search/
        return from_google(tab.url)
    except Exception:
        return None
    finally:
        tab.close()


def check(who, site, page=None):
    """The recipient with the street OpenStreetMap, or else Google Maps, knows; unchanged when neither does."""
    if who.get("no_number"):  # the maps correct a street by its number; without one it goes as the customer wrote it
        return who
    fixed = corrected(who, lookup(who["street"], who["city"], site["tld"].split(".")[-1]))
    if fixed is not who or page is None or KM.search(who["street"]):
        return fixed
    found = google(page, who["street"], who["city"], site["country"])
    if not found or not _same_road(_name(who["street"]), found["road"]):
        return who
    return corrected(who, found)
