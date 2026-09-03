---
name: rebalancing-and-harvesting
description: Use when asked to rebalance toward targets, harvest tax losses, trim an overweight, or act on drift -- anything that sells a holding or realises a gain or loss.
---

# Rebalancing and harvesting

## Overview

Selling realises tax, so this is `docs/JUDGMENT.md` applied at full
strength: `plan` sequences harvest and rebalance mechanically, the goals
decide which of its trades survive, and the result is placed only after
the user confirms the exact dry run in words. Read `docs/JUDGMENT.md`
and `CLAUDE.local.md` first.

## Sequence

1. **Freshness is mandatory.** `investbot doctor`, `investbot sync`. If
   `positions_export_age` fails, stop: ask for a fresh positions export
   and `import-positions`. Every loss and gain figure is computed on it.
2. **Read.** `goals`, `positions` (unrealised P/L on anything to be
   sold), `harvest`, `gains`, `plan`, `drift`, `orders`.
3. **Harvest judgment.** The loss target nets against what is banked;
   past the allowance a loss only carries forward while the sale empties
   a sleeve. For each candidate: inside a wash window (31 days) or blocked
   by a recent buy or reinvestment, decline; DRIP still on, decline until
   switched to cash; a substitute needed, run `substitutes` and heed the
   overlap caveat. A harvest that delays a larger buy of the same symbol
   is usually not worth it.
4. **Rebalance judgment.** Decline any sale that realises a gain to fix a
   drift under the `no_small_gains` threshold. Decline sales of a fund a
   goal says to hold or grow. Keep buys that a declined sale was funding
   only if there is cash for them.
5. **Write `orders.toml`.** Sells before the buys they fund; smallest,
   most boring line first. Every declined trade as a comment with its
   reason. `account` where it is not the default. Never edit `risk.toml`
   to make a line pass.
6. **Dry run.** `investbot place orders.toml`.
7. **Present.** Kept and declined, each with its goal, the realised gain
   or loss the batch would book, and one sentence on what confirming places.

## Execution gate

Placing requires: fresh positions export; `execution_enabled` set by the
user; the user confirming **this dry run** in words after seeing it. A
go-ahead given before the dry run existed does not count; ask again.

Once confirmed, you run `investbot place orders.toml --live --max-orders 1`
yourself, report the fill, and ask again before the rest. An `ABORTED`
result stops the session: run `investbot audit --reconcile` and report
before anything else.

## Afterwards

`investbot sync`. For every harvested symbol, remove it from the
`risk.toml` allowlist with a comment `until YYYY-MM-DD` set 31 days out
so `doctor` tracks the quarantine, and record the amount owed back into
it in `CLAUDE.local.md`. Re-export positions and `import-positions`.

## Common mistakes

- Treating the $3,000 allowance as the target when gains are already
  banked, or when losses already exceed it.
- Day 30 is inside the window. The first clear day is day 31.
- Reporting a zero-trade session as a failure. On target with the
  allowance spent, zero is the right count.
