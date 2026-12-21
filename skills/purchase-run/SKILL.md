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
  the user decides. When they say that only the configured products are bought there, set
  `"others_bought_elsewhere": true` in the store's `local/stores/<store>/store.json`, so it is never asked again.

`bought_elsewhere` lists the orders that setting covers. They are not pending: do not ask about them or offer to
configure them. Only when a title there matches a configured product, treat it as recreated, as above.

## Run

```bash
uv run meli-orders run <store> --json
```

To keep the browser off the user's main screen, set `MELI_ORDERS_WINDOW_POSITION=x,y` (the top-left corner
of the window, in Chrome's screen coordinates, e.g. `-1920,0` for a screen left of the main one).

`--order '#1234'` limits it to one order. `--dry-run` stops on the payment screen of the first order, pays
nothing and writes nothing. The output is `{store, results, exit_code}`; act on the exit code.

When the first available listing charges delivery to the customer, the run measures every listing with that
address and buys the lowest total (price plus delivery). The result's `compared` lists each one's seller,
shipping, total and delivery, cheapest first, and the ledger keeps it: show it in the report, and point out
when the cheapest one takes much longer. A free first listing is bought without comparing.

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

Before an address problem is left for the user, fix it yourself, in the three tries below. Do not ask: the user has said they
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
2. **Then the web, always.** Never stop at OpenStreetMap: it misses numbers and buildings a plain web search
   finds at once. Search the web for «street number commune» (a normal search, no extension needed). A result
   that places that number in that commune (a building, a condominium, a business) confirms the address:
   build it and buy. Read the street's name as the map writes it. Open Google Maps through
   the Claude in Chrome extension (chrome-browser skill) only if it is connected: it is optional, and the
   run never needs it. Never use the store's browser profile for this.
3. **Work out the address:**
   - `address1`: the street as the map names it, followed by the number from the customer's text
     («Avenida Las Acacias 450»). A number after «km» is a kilometre, not a house number: rural addresses
     are «Road km N» («Las Vertientes km 12»).
   - **Rural addresses:** with no house number and no kilometre, the number of the parcela, lote or sitio the
     customer gave is the number («Camino Los Pinos 12» for «Camino Los Pinos, Parcela 12»). A road code the
     customer also wrote («Ruta X-123») is the same road: the street is the name the customer used.
   - `address2`: everything else (parcela, lote, sector, villa, road code, references), then the customer's
     original text. It becomes the «Indicaciones» the courier reads.
   - The commune stays the customer's, unless the map shows that street only in another commune.
   - Text in parentheses, or a direction such as "toward <place>", is a reference, not part of the street:
     move it to `address2` (the order's note keeps the original text exactly, which `order address` does).
4. **Three tries, always in this order** (the user's standing decision; do not ask, and do not write to the
   customer before the third):
   1. **As written.** The run already typed the customer's address through the autocomplete.
   2. **Corrected, through the autocomplete.** The address worked out in step 3:
      ```bash
      uv run meli-orders order address <store> '<order>' --address1 '…' --address2 '…' [--city '…']
      uv run meli-orders run <store> --order '<order>' --retry-manual --json
      ```
   3. **Corrected, by hand.** If the second try is refused or stops on an unexpected screen, enter the same
      corrected address by hand: dry run first, check the address and total it shows, then the real run.
      Add «S/N» to `address1` only when there is truly no number, parcela, lote or kilometre. The pin may fall
      on the commune, which the user accepts. The product's approval mode applies as usual: `auto` buys.
      ```bash
      uv run meli-orders run <store> --order '<order>' --retry-manual --by-hand --dry-run --json
      uv run meli-orders run <store> --order '<order>' --retry-manual --by-hand --json
      ```
5. **What the third try needs (90 % confidence):** the street exists in that commune in at least one map
   source; the number (house, parcela, lote or kilometre) comes from the customer's own text; and the
   customer's street, sector and commune point to one place. A street of the same name in another sector of
   the commune is not ambiguity when the customer named the sector. A rural address with street, parcela,
   sector and commune is complete: never ask the customer for more.
   **The map check is flaky:** `map_shows_other_address` and `unexpected_screen` often pass on the next
   identical attempt. Run each try up to three times before counting it as refused. A unit inside a building
   or condominium (apartment, depto) is not an extra ambiguity: it goes in `address2`.
6. **Only when the third try cannot be built or is refused three times** (the street is in no map of that commune, it is
   ambiguous within the sector, or the customer gave no number, parcela, lote or kilometre), the order stays
   in manual review: report what each try did and what each map showed, and write the customer messages
   AGENTS.md asks for.
7. In the report, give each correction you made with the old and the new address.

## Address limit of the account

A Mercado Libre account can hold only so many addresses. Past that, adding one shows «Tuvimos un problema»
(code ADR04) and the address hub may fail too. The run then edits the checkout's preselected address into
the recipient's and records `"address_limit": true` under `meli` in `store.json`, so later runs edit from the
start. Nothing to do by hand; if the store's addresses are cleaned up in Mercado Libre, set it back to `false`.

## Other manual-review orders

They are skipped by later runs. After the user fixed the cause, run
`uv run meli-orders run <store> --retry-manual --json`.

An order with reason `mixed_products` (a configured product plus another one) is bought only when the user
says they buy the other lines themselves: `uv run meli-orders run <store> --order '<order>' --retry-manual
--only-configured --json` buys the configured product and fulfils the whole order.
