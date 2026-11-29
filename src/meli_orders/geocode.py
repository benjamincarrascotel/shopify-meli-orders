"""The order's street checked against OpenStreetMap (Nominatim) before it is typed into Mercado Libre.

Customers write the neighbourhood after the number («Los Aromos 1234 villa los pinos»), which Mercado
Libre's autocomplete refuses. Nominatim returns the street, number and commune separately (observed
2026-11-27). A lookup only ever corrects the street: no answer, or one that disagrees, leaves the address as
the customer wrote it. When OpenStreetMap knows the street but not the house number, the street takes its
name and keeps the customer's number («Las Acacias 450 Lo Prado» -> «Avenida Las Acacias 450», observed
2026-11-29). Nominatim's order of equal answers changes between calls, and the commune may appear only in
`display_name` (town «Villa Azul» inside Lo Prado), so the first answer in the commune wins.
"""
import json
import re
import urllib.parse
import urllib.request
from difflib import SequenceMatcher

from .orders import KM, norm

URL = "https://nominatim.openstreetmap.org/search"
COMMUNE_FIELDS = ("suburb", "city", "town", "village", "municipality", "city_district")


def _until_number(street):
    """«los aromos 1234 villa los pinos» -> («los aromos 1234», «villa los pinos»)."""
    last = list(re.finditer(r"\d+", street))[-1]
    return street[:last.end()].strip(), street[last.end():].strip(" ,.-#")


def _communes(found):
    return {norm(found[k]) for k in COMMUNE_FIELDS if found.get(k)} | {norm(p) for p in found.get("display_name", "").split(",")}


def _same_road(name, road):
    """«Las Acacias» is «Avenida Las Acacias»; a spelling slip passes too."""
    words = norm(name).split()
    return bool(words) and (all(w in norm(road).split() for w in words) or SequenceMatcher(None, norm(name), norm(road)).ratio() >= 0.8)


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
    elif not _same_road(street[:street.rfind(number)].strip(" ,.#"), found["road"]):
        return who
    notes = ", ".join(part for part in (after, who.get("notes")) if part)
    return {**who, "street": f"{found['road']} {number}", "notes": notes}


def check(who, site):
    return corrected(who, lookup(who["street"], who["city"], site["tld"].split(".")[-1]))
