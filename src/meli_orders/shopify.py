"""Shopify Admin API through the Shopify CLI (`shopify store auth` / `shopify store execute`).

The CLI keeps the store's authorization, so nothing here stores a token and any terminal or agent
can run it. Orders are read and updated only through this module, never in a browser.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from . import browser
from .messages import t
from .orders import Stop

# Requested in one approval so a later feature never needs a second one. write_* includes read_*.
SCOPES = [
    "read_products", "write_orders",
    "write_merchant_managed_fulfillment_orders", "write_assigned_fulfillment_orders",
    "write_third_party_fulfillment_orders", "write_fulfillments", "write_returns", "write_order_edits",
]

ORDERS = """query($q: String!) { orders(first: 100, query: $q, sortKey: CREATED_AT) { nodes {
  id name note tags test cancelledAt phone refunds { id }
  lineItems(first: 20) { nodes { quantity title requiresShipping product { id handle } variant { id } } }
  shippingAddress { name company address1 address2 city phone } } } }"""

PRODUCTS = """{ products(first: 100, query: "status:active") { nodes {
  id title handle featuredImage { url } images(first: 6) { nodes { url } }
  variants(first: 50) { nodes { id title price } } } } }"""


class ShopifyError(Exception):
    pass


def cli():
    """The Shopify CLI as it can be launched: on Windows it is `shopify.cmd`, which only its full path runs."""
    found = shutil.which("shopify")
    if not found:
        raise ShopifyError("the Shopify CLI is not installed")
    return found


def gql(domain, query, variables=None, mutate=False):
    # query and variables travel in files: a command line would mangle their quotes and line breaks on Windows
    with tempfile.TemporaryDirectory() as folder:
        Path(folder, "query.graphql").write_text(query, encoding="utf-8")
        cmd = [cli(), "store", "execute", "--store", domain, "--json", "--query-file", str(Path(folder, "query.graphql"))]
        if variables is not None:
            Path(folder, "variables.json").write_text(json.dumps(variables), encoding="utf-8")
            cmd += ["--variable-file", str(Path(folder, "variables.json"))]
        if mutate:
            cmd.append("--allow-mutations")
        out = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout
    body = "\n".join(line for line in out.splitlines() if '"type":"progress"' not in line)
    if "{" not in body:
        raise ShopifyError(f"no answer from the Shopify CLI for {domain}")
    data = json.loads(body[body.index("{"):])
    if "error" in data or "errors" in data:
        raise ShopifyError(json.dumps(data, ensure_ascii=False)[:1500])
    return data


def _done(payload):
    if payload.get("userErrors"):
        raise ShopifyError(json.dumps(payload["userErrors"], ensure_ascii=False))
    return payload


def internal_domain(address):
    """The store's <code>.myshopify.com, from that domain or from the address customers visit.

    Every Shopify storefront publishes it at /meta.json (observed 2026-11-21); a store behind a password does not.
    """
    host = re.sub(r"^https?://", "", address.strip().lower()).split("/")[0]
    if host.endswith(".myshopify.com"):
        return host
    try:
        with urllib.request.urlopen(f"https://{host}/meta.json", timeout=15) as answer:
            return json.load(answer)["myshopify_domain"]
    except (OSError, ValueError, KeyError):
        raise Stop("store_domain_not_found", address=address) from None


def shop(domain):
    return gql(domain, "{ shop { name myshopifyDomain currencyCode } }")["shop"]


def granted_scopes(domain):
    nodes = gql(domain, "{ currentAppInstallation { accessScopes { handle } } }")["currentAppInstallation"]["accessScopes"]
    return {n["handle"] for n in nodes}


def missing_scopes(domain):
    """Scopes of SCOPES not granted; a granted write_x also covers read_x."""
    granted = granted_scopes(domain)
    return [s for s in SCOPES if s not in granted and s.replace("read_", "write_", 1) not in granted]


def authorize(domain, profile):
    """Approve the full scope list. The CLI keeps the authorization, so which browser approves does not matter later.

    The CLI has no headless mode and opens the approval page itself. On macOS it does so with
    `open <url>`, and a shim named `open` earlier in PATH sends that URL to the store's isolated
    Chrome profile. On Windows and Linux the page opens in the user's default browser (not exercised).
    """
    try:
        # never narrow what the store already grants: other tools on this computer share the CLI's authorization
        scopes = sorted(set(SCOPES) | granted_scopes(domain))
    except (ShopifyError, ValueError):
        scopes = SCOPES
    cmd = [cli(), "store", "auth", "--store", domain, "--scopes", ",".join(scopes)]
    if sys.platform != "darwin":
        done = subprocess.run(cmd)
    else:
        profile.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as shim:
            script = Path(shim, "open")
            # the two keychain flags are the ones Playwright saves this profile's cookies with
            script.write_text('#!/bin/sh\nfor url; do :; done\n'
                              f'"{browser.chrome_path()}" --user-data-dir="{profile}" '
                              '--use-mock-keychain --password-store=basic "$url" >/dev/null 2>&1 &\n')
            script.chmod(0o755)
            done = subprocess.run(cmd, env={**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"})
        browser.close_profile(profile)  # free the profile for the next automated run
    if done.returncode:
        raise ShopifyError("the Shopify authorization did not complete")


def active_products(domain):
    return gql(domain, PRODUCTS)["products"]["nodes"]


def open_paid_orders(domain):
    orders = gql(domain, ORDERS, {"q": "fulfillment_status:unfulfilled financial_status:paid status:open"})["orders"]["nodes"]
    for order in orders:
        drop_tips(order)
    return orders


def drop_tips(order):
    """A tip is a line with no product and nothing to ship; it is not a second product of the order."""
    items = order["lineItems"]
    items["nodes"] = [line for line in items["nodes"] if line.get("product") or line.get("requiresShipping", True)]
    return order


def _tags(domain, order_id, mutation, tag):
    query = f"mutation($id: ID!, $tags: [String!]!) {{ {mutation}(id: $id, tags: $tags) {{ userErrors {{ message }} }} }}"
    _done(gql(domain, query, {"id": order_id, "tags": [tag]}, mutate=True)[mutation])


def add_tag(domain, order_id, tag):
    _tags(domain, order_id, "tagsAdd", tag)


def remove_tag(domain, order_id, tag):
    _tags(domain, order_id, "tagsRemove", tag)


def append_note(domain, order, line):
    note = "\n".join(filter(None, [order.get("note"), line]))
    query = "mutation($input: OrderInput!) { orderUpdate(input: $input) { userErrors { message } } }"
    _done(gql(domain, query, {"input": {"id": order["id"], "note": note}}, mutate=True)["orderUpdate"])
    order["note"] = note


def update_shipping_address(domain, order, address1, address2, city=None):
    """Replace the street lines (and the commune) of the order's shipping address; its note keeps the old one."""
    # the whole address is sent back so no field is left empty by the update
    fields = "firstName lastName company address1 address2 city provinceCode countryCode zip phone"
    full = gql(domain, f"query($id: ID!) {{ order(id: $id) {{ shippingAddress {{ {fields} }} }} }}",
               {"id": order["id"]})["order"]["shippingAddress"] or {}
    ship = order.get("shippingAddress") or {}
    before = ", ".join(filter(None, [full.get("address1"), full.get("address2"), full.get("city")]))
    new = {"address1": address1, "address2": address2 or "", **({"city": city} if city else {})}
    address = {k: v for k, v in {**full, **new}.items() if v is not None}
    query = "mutation($input: OrderInput!) { orderUpdate(input: $input) { userErrors { message } } }"
    _done(gql(domain, query, {"input": {"id": order["id"], "shippingAddress": address}}, mutate=True)["orderUpdate"])
    order["shippingAddress"] = {**ship, **new}
    after = ", ".join(filter(None, [address.get("address1"), address.get("address2"), address.get("city")]))
    append_note(domain, order, t("note.address_corrected", before=before, after=after))


def fulfill(domain, order_id):
    """Mark the order fulfilled; Shopify emails the shipping confirmation. Call only after a confirmed purchase."""
    query = "query($id: ID!) { order(id: $id) { fulfillmentOrders(first: 10) { nodes { id status } } } }"
    nodes = gql(domain, query, {"id": order_id})["order"]["fulfillmentOrders"]["nodes"]
    # IN_PROGRESS: another line of the order was already fulfilled (a mixed order, observed 2026-12-16)
    lines = [{"fulfillmentOrderId": n["id"]} for n in nodes if n["status"] in ("OPEN", "IN_PROGRESS")]
    query = "mutation($f: FulfillmentInput!) { fulfillmentCreate(fulfillment: $f) { userErrors { message } } }"
    _done(gql(domain, query, {"f": {"lineItemsByFulfillmentOrder": lines, "notifyCustomer": True}}, mutate=True)["fulfillmentCreate"])
