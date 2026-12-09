---
name: deploying-cash
description: Use when new money has arrived or is arriving in an account -- a transfer, a contribution, a large dividend -- and it needs to be invested to the policy, drafted as orders and possibly placed.
---

# Deploying cash

## Overview

New money is bought to the class deficits, through the judgment step in
`docs/JUDGMENT.md`, into `orders.toml`, dry-run, and placed only after
the user confirms that exact dry run in words. Read `docs/JUDGMENT.md`
and `CLAUDE.local.md` first.

## Sequence

1. **See the cash.** `investbot balances`. With `allow_margin = false`
   the gate refuses buys beyond the cash balance, so a deployment drafted
   before the wire lands is refused line by line rather than filled as a
   debit; check first anyway, because a refused dry run is a wasted
   session. If the cash balance is below the amount, draft, say so, and stop
   before the dry run is called ready.
2. **Freshness.** `investbot doctor`, then `investbot sync`. A stale
   positions export does not block a buys-only deployment, but any
   harvest `plan` folds in is sized on it; decline those.
3. **Read.** `goals`, `drift`, `positions`, `plan`, `orders`. Note every
   quarantine and deferred decision in `CLAUDE.local.md`.
4. **Size.** Deficit per class against the post-deposit total, then
   within a class by the goals: the primary or the fund being grown takes
   new money, a quarantined symbol takes none until its date, a hold_only
   symbol never. Respect `max_order_value` (split, or leave a remainder)
   and `max_orders_per_day`. Mutual funds go by hand; say which and how much.
5. **Write `orders.toml`.** Smallest, most boring order first. Every
   trade declined from `plan` as a comment with its reason. `account` on
   any line not for the default account. A `limit` only with a reason.
6. **Dry run.** `investbot place orders.toml`. Fix anything `REFUSED` by
   changing the order, never `risk.toml`.
7. **Present.** The dry-run table, the declined list, the cash check
   result, and one sentence: what confirming would place.

## Execution gate

Placing requires all of: the cash visible; `execution_enabled` set by
the user; the user confirming **this dry run** in words after seeing it.
A go-ahead given before the dry run existed does not count; ask again.

Once confirmed, you run `investbot place orders.toml --live --max-orders 1`
yourself, report the fill, and ask again before the rest. An `ABORTED`
result stops the session: run `investbot audit --reconcile` and report
before anything else.

## Afterwards

`investbot sync` settles the fills and clears them from `orders.toml`.
Write the order ids and the residual into `CLAUDE.local.md` § Standing
state, including anything still owed and its date.

## Common mistakes

- Sizing against today's balance instead of the post-deposit total.
- Routing new international money pro rata when a goal names the fund.
- Buying a symbol that sits on an unrealised loss you may want to
  harvest within 30 days: it is flagged, not blocked. Read the flag.
- Splitting a symbol over `max_order_value` into several lines works
  within one run; a second run the same day refuses the repeat as a
  duplicate. Put every line for a symbol in the same run, or spread them
  across days and write the remainder down as owed.
