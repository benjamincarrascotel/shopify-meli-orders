---
name: store-connect
description: >-
  Connects one Shopify store and the Mercado Libre account that will buy for it: authorizes the store,
  opens the store's isolated browser for the Mercado Libre login, and records the daily spending cap. Use
  for the first store, for an additional store, when a session expired, or to change the daily cap.
---

# Connect a store

Each store gets its own isolated Chrome profile under `local/stores/<store>/browser-profile/`. The
Mercado Libre login always happens in that window. The Shopify approval happens there on macOS, and in the
user's default browser on Windows and Linux; say which one before it opens.

## Ask first

1. The store's web address, the one its customers visit (for example `mystore.com`). `store add` finds the
   internal `.myshopify.com` domain from it. Never build that domain from the store's name or offer a
   guess: it is usually a random code such as `ab12cd-3e.myshopify.com`. Only if `store add` cannot find
   it, tell the user where it is: Shopify admin → Settings → Domains, the entry ending in `.myshopify.com`.
2. A short name for it (lowercase, digits and hyphens), used in every command.
3. The Mercado Libre country. Only Chile (`MLC`) has been run; say so if they pick another.
4. Whether they want a daily spending cap for this store, and how much. It is optional: it protects
   against a mistake that would trigger many purchases.

## Steps

1. **Shopify.** `uv run meli-orders store add <store> <domain> --site MLC`. If the store is not yet
   authorized a window opens: the user logs in to Shopify there and approves the access. The approval asks
   for everything the tool will ever need, so it happens once.
2. **Mercado Libre.** `uv run meli-orders store login <store>`. The user logs in to the account that will
   buy. The command saves the account name; every later run refuses to continue under another account.
   If Mercado Libre answers «Alcanzaste el límite de intentos» (seen 2026-11-21 after several logins from
   new browser profiles), it is blocking logins to that account for a while, for how long is not known.
   Stop, tell the user it is Mercado Libre's block and not a fault of the setup, and repeat this step
   later. Do not retry in a loop, and never delete `browser-profile/` to "start clean": each new profile
   is a new device to Mercado Libre.
3. **Payment.** Run `uv run meli-orders store payment <store> --list --json`. It opens a checkout and pays
   nothing. Show the user the methods it lists and ask which one every purchase should use. Only `kind`
   `account_money`, `debit`, `credit` and `other` can be chosen. `not_automated` (a new card, a bank
   transfer) needs a person at each purchase. If the card they want is missing, they first save it in their
   Mercado Libre account, then list again.
   - Balance: `store payment <store> --balance`. It must have funds before a run, and a run checks it
     against everything pending.
   - Card: `store payment <store> --card '<label exactly as listed>'`. For a `credit` card, ask how many
     cuotas and add `--installments N`. That number is used on every purchase until they change it.
     Tell them: if Mercado Libre asks for the card's security code, the run waits about 5 minutes for them to
     type it in the window, and the code is never stored.
4. **Daily cap.** `uv run meli-orders store limits <store> --daily-cap <amount>` or `--daily-cap none`.
5. **Verify.** `uv run meli-orders doctor`: the store's `shopify access` and `mercado libre account` pass.

Then continue with [product-config](../product-config/SKILL.md).

## Later

- "The session expired" or `wrong_account` in a run: repeat step 2.
- A store's `shopify access` check fails: repeat step 1.
