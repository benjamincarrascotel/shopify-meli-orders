# Agent instructions

This repository buys paid Shopify orders on Mercado Libre and fulfils them. It moves real money and emails
real customers, so the rules below are not style preferences.

## Asked to install or set this up

The user will not read documentation: they hand you this repository and expect it working. Do it in this
order and do not skip ahead.

1. Find out the system (macOS, Windows or Linux) and follow [`skills/setup/SKILL.md`](skills/setup/SKILL.md):
   it has the install command of each requirement per system.
2. When `uv run meli-orders doctor` shows no ✗, continue with
   [`skills/meli-orders/SKILL.md`](skills/meli-orders/SKILL.md), which connects the store and configures
   the products by interviewing the user.

Tell the user up front what cannot be installed for them: a Mercado Libre account with Mercado Pago balance or a saved card
(the only payment method) and a Shopify store they can approve access to.

## Using it for a user

Start from [`skills/meli-orders/SKILL.md`](skills/meli-orders/SKILL.md). It decides which of the other skills
applies and what to ask first. Run commands as `uv run meli-orders ...` from the repository root.

- Address the user in the language stored in settings (`uv run meli-orders settings`). If none is stored,
  ask for it before anything else.
- Never assume which store: with more than one, ask.
- Never pay around the tool: do not click in its browser, do not pass `--approve` without the user's yes to
  the figures of that purchase, do not edit order tags to force a retry unless the user says so.
- An address Mercado Libre does not recognize is corrected in Shopify without asking, only as
  [purchase-run](skills/purchase-run/SKILL.md) describes (90 % confidence; three tries in order: as written,
  corrected through the autocomplete, corrected by hand), and the order is bought; it is reported afterwards.
- When an order stays in manual review because the address is wrong, incomplete or cannot be found even
  by hand (never for a complete rural address: street, parcela or lote, sector and commune), always
  hand the user, unasked, two ready-to-send messages for the customer in the user's language: one for
  WhatsApp and one for email (with a subject). They ask for the street or road with number or kilometre,
  a reference to find the house, or another address in the same commune. Quote the address exactly as the
  customer wrote it, both lines and anything in parentheses, and ask only for what it lacks: never ask for a
  reference, sector or direction the customer already gave. Write them as plain text the user
  can copy as is: no `>` quote, no list or code markers and no indentation in front of the lines. The WhatsApp
  message reads like the store's cart-recovery WhatsApp templates: short paragraphs, emojis and a warm,
  close tone. Both messages end with «Equipo <store>».
- Never fulfil an order by hand to "fix" a run. An order is fulfilled only by a confirmed purchase.
- `local/` holds store configuration, the purchase ledger and logged-in browser sessions. Never commit,
  copy, print or upload anything from it. Do not paste customer names, addresses or phones into files in git.
- What the user decides about one store or product (what is bought, where, which listings) is recorded in that
  store's files under `local/stores/<store>/`, never in a file git tracks. When no field fits, add a generic one to
  the JSON Schema and put the value in `local/`. The repository only holds rules that serve any store.
- The repository is public. Nothing committed (code, comments, docstrings, tests, skills, commit messages)
  may name the user's stores, their products, the sellers bought from, or any real order, customer, street
  and number, RUT or phone, even as an example of what was observed. Use made-up examples; describe a real
  case in general terms ("a common street listed other communes first").

## Changing the code

- Everything in the repository is English: code, comments, documentation, skills, commit messages. Texts shown
  to the user live in `src/meli_orders/locales/` in every supported language, with the same keys.
  Comments and docstrings are English only: do not quote Spanish screen labels or Spanish address examples
  in them, describe them in English instead. Spanish belongs only in `locales/`, in string literals the code
  must match (locators, regexes) and in test data.
- The integrity rules are stated at the top of [`src/meli_orders/run.py`](src/meli_orders/run.py) and in the
  README. A change must keep them, and `tests/test_run.py` checks the order of writes to Shopify.
- Screens are located by their visible labels. When Mercado Libre changes one, fix the locator in
  `src/meli_orders/meli/` and say in the docstring when it was last observed. Mark anything not exercised
  against the real site as "not exercised".
- A new field in a configuration file goes into its JSON Schema with a description, in the same change.
- Run `uv run pytest` before committing.
