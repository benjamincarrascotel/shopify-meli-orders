---
name: purchase-run
description: >-
  Runs the purchases of a store: buys each paid Shopify order of a configured product on Mercado Libre,
  asks the user to approve when a purchase needs it, and reports what was bought, what was left for manual
  review and why. Use for "run today's purchases", "buy order #1234", "why was this order not bought", or
  after an approval was pending.
---

# Purchase run

## Before

`uv run meli-orders status <store>` shows, without opening a browser, each pending order and what a run
would do with it, the products and their approval mode, and what was spent today. If there
is more than one store and the user named none, ask which.

**Read `unconfigured` before saying there is nothing to buy.** It lists paid, open, unfulfilled orders whose
product is not configured, which the run leaves alone. A user asking for the day's purchases expects those
orders too, so never answer "nothing pending" while it is not empty. For each one:

- `same_handle_as` names a configured product, or the title matches one: the product was most likely
  recreated in Shopify and has a new id. Tell the user, and on their yes run
  `uv run meli-orders product relink <store> <key> --shopify-product <product_id>`. It keeps the listings,
  pack sizes and approval mode, and refuses when a variant is new (its pack size is the user's to set).
  Then run `status` again.
- Otherwise it is a product that was never configured: tell the user and offer
  [product-config](../product-config/SKILL.md). Some products are not meant to be bought on Mercado Libre;
  the user decides.

## Run

```bash
uv run meli-orders run <store> --json
```

`--order '#1234'` limits it to one order. `--dry-run` stops on the payment screen of the first order, pays
nothing and writes nothing. The output is `{store, results, exit_code}`; act on the exit code.

| Exit | What happened | What you do |
|---|---|---|
| 0 | Everything eligible was bought and fulfilled, or there was nothing | Report the results |
| 20 | A result has `"result": "needs_approval"` | Show its figures and ask; see below |
| 10 | Some results are `"manual"` | Report each order with its `text`; the order is tagged `mercadolibre-manual` and untouched otherwise |
| 30 | A result is `"stopped"` (balance or payment method) | Report its `text`; nothing more is bought until the user acts. For a payment reason see «Payment method» |
| 1 | An error, or `"unconfirmed"` | See "Unconfirmed payment" |

### Approval

A purchase waits when it is the first of its product or the product is set to ask every time. Show the user,
in their language: order, product and units, seller, recipient and address, delivery, price (`items`),
shipping, total, payment method (`payment`), and balance now and after when paying with it. Ask for a yes or no. Only on a yes:

```bash
uv run meli-orders run <store> --approve '<order>' --json
```

The order's **Company** field can be the customer's **RUT**: stores relabel it in the checkout to collect it.
Call it RUT, not company, when showing the order. A RUT there does not make the address a workplace.

The approval covers the total they saw. If the total went up, the command asks again instead of paying.

When a bought result has `"ask_approval_mode": true`, it was the product's first purchase. Ask the user
whether that product should now be bought automatically or ask before every purchase, and record it:
`uv run meli-orders product approval <store> <product> auto` or `each`.

### Payment method

Each store pays with one method (`store.json` → `payment`). A run never switches to another method on its
own. When a result stops with `payment_method_unavailable`, `installments_unavailable`, `cvv_not_entered`
or `insufficient_balance`:

1. Run `uv run meli-orders store payment <store> --list --json` and propose the other methods it lists
   (not `not_automated` ones) as alternatives.
2. Only on the user's choice, save it as in [store-connect](../store-connect/SKILL.md) step 3, asking for the
   cuotas of a credit card. Then run again.

With a card, before a run tell the user to stay near the window: a security-code request waits for them.

### Unconfirmed payment

The pay button was pressed and Mercado Libre's confirmation was not seen. The order keeps the tag
`mercadolibre-check` and no run will buy it again. Do not retry and do not fulfil it. Tell the user to open
«Mis compras» in Mercado Libre and check whether the purchase exists; they then fix the order by hand
(remove `mercadolibre-check` to let it be bought, or mark it purchased and fulfil it).

## Report

Tell the user, in their language: orders bought with total and purchase number, orders left for manual
review with the reason, anything that stopped the run and what they need to do. Do not paste customer
addresses or phones into files.

## Addresses Mercado Libre does not recognize: correct them yourself

Before an address problem is left for the user, fix it yourself. Do not ask: the user has said they
would take the same decision, and you can research it better than they can. This applies to results with
reason `address_not_found`, `map_shows_other_address`, `address_form_refused` or `address_without_number`.

The run already checks the street with OpenStreetMap before typing it, and with Google Maps in its own
Chrome when OpenStreetMap does not correct it. When a map knows the street but not the number, the street
takes the map's name and keeps the customer's number. When the autocomplete offers the number only in other
communes, the run types the street again followed by the commune. When the street
carries «km N», the run first types it as written. If the autocomplete does not offer it, the run types
the road alone, ticks «La calle no tiene número» and writes the kilometre in the apartment field. What is
still refused comes to you.

1. **OpenStreetMap first.** Query Nominatim (`https://nominatim.openstreetmap.org/search`, `format=jsonv2`,
   `addressdetails=1`, `countrycodes=<site>`, User-Agent `meli-orders`, at most one request a second)
   free-form and structured. Try variations of the name: with and without Avenida/Calle/Pasaje/Camino,
   without the words that are a lot, sector or villa, and the commune alone. The commune can appear only in
   `display_name`.
2. **Then the web.** The run has already asked Google Maps; look at what it could not settle. Search the web
   for the street and commune, and read the street's name as the map writes it. Open Google Maps through
   the Claude in Chrome extension (chrome-browser skill) only if it is connected: it is optional, and the
   run never needs it. Never use the store's browser profile for this.
3. **Work out the address:**
   - `address1`: the street as the map names it, followed by the house number from the customer's text
     («Avenida Las Acacias 450»). A number after «km» is a kilometre, not a house number: rural addresses
     are «Road km N» («Las Vertientes km 12»).
   - `address2`: everything else (lote, parcela, sector, villa, references), then the customer's original
     text. It becomes the «Indicaciones» the courier reads.
   - The commune stays the customer's, unless the map shows that street only in another commune.
   - Text in parentheses, or a direction such as "toward <place>", is a reference, not part of the street.
     When the customer put one inside the street line, the user has decided the order of tries (no
     customer email; the order's note keeps the original text exactly, which `order address` does):
     1. The customer's street without the reference, the reference moved to `address2`.
     2. If refused, the road a map shows through the sector named (look the sector up as a place), with no
        number, the plot and the references in `address2`. Only when Mercado Libre's map then shows that same road.
     3. If both are refused, the customer's street as written, minus the reference, entered by hand, with
        every reference in `address2`: add «S/N» to `address1` when it has no house number, and run with
        `--by-hand` (dry run first). The pin may fall on the commune, which the user accepts.
4. **Confidence of 90 % or more is required.** It means all of the following hold: the street exists in
   that commune in at least one map source, the number (or kilometre) comes from the customer's own text,
   and no second street of that name exists in the same commune. If so:
   ```bash
   uv run meli-orders order address <store> '<order>' --address1 '…' --address2 '…' [--city '…'] --json
   uv run meli-orders run <store> --order '<order>' --retry-manual --json
   ```
   The order's note keeps the address as it was.
5. **At most two corrections per order.** If the confidence is not reached, or two corrections were refused,
   the order stays in manual review. Report what you tried and what each map showed.
6. In the report, give each correction you made with the old and the new address.

## Other manual-review orders

They are skipped by later runs. After the user fixed the cause, run
`uv run meli-orders run <store> --retry-manual --json`.

An order with reason `mixed_products` (a configured product plus another one) is bought only when the user
says they buy the other lines themselves: `uv run meli-orders run <store> --order '<order>' --retry-manual
--only-configured --json` buys the configured product and fulfils the whole order.
