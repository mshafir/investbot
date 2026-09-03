---
name: onboarding-investbot
description: Use when setting up investbot on a fresh checkout or for a new user or brokerage -- configuring .env, portfolio.toml, risk.toml, the tax ledger, or asking which broker connector to use or build.
---

# Onboarding investbot

## Overview

Setup is an interview that ends in three private files and a doctor run.
The files are `portfolio.toml` (intent), `risk.toml` (authorisation) and
`CLAUDE.local.md` (the operating notes the code cannot hold: tax facts,
priorities, standing state). Every answer lands in one of them. Read
`CLAUDE.md`, `docs/SAFETY.md` and `docs/CONNECTORS.md` before starting.

## Sequence

1. **Broker.** Ask which brokerage and which accounts. Then one of:
   - Schwab: `uv sync`, `uv run investbot init`, fill `SCHWAB_APP_KEY`,
     `SCHWAB_APP_SECRET`, `INVESTBOT_EDGAR_CONTACT` in `.env`, then
     `investbot auth` (`--manual` over SSH). `investbot positions` proves it.
   - Another brokerage **with** an API that reads positions, quotes, orders
     and transactions and places orders: build a connector. Follow
     `docs/CONNECTORS.md` step by step with TDD; it is done when
     `tests/brokers/test_conformance.py` passes with the new entry and
     `BROKER=<name>` is in `.env`. Budget it as a project, not a setup step.
   - A brokerage **without** such an API: say so plainly. Offer the offline
     half (backtest, lookthrough, overlap, substitutes) and stop there.
     `BROKER=fake` is a test double, never a stand-in for real data.
2. **Intent interview.** Ask the questions in `questions.md` § Portfolio,
   in order, one topic at a time. Translate answers into `portfolio.toml`:
   `[classes]` summing to 1, `[symbols]` with the primary listed first,
   `[accounts]` by last-4, `cash_equivalents` + `[cash_yields]`,
   `hold_only`, `[single_asset]`, `candidates`, and every stated priority
   as a `[[goals]]` entry with `enforced_by = "judgment"`.
3. **Tax interview.** Ask `questions.md` § Tax. The code has one tax
   constant (the $3,000 allowance); everything else is judgment, so the
   answers go into `CLAUDE.local.md` under the template in `questions.md`,
   and drive `--min-loss`, `--loss-target`, DRIP changes and the
   harvest appetite described there.
4. **Authorisation.** `risk.toml`: allowlist only the symbols the user
   named as tradable (empty permits nothing); `max_order_value` above the
   largest intended order; `max_position_pct` at or above the largest
   class target; `execution_enabled = false` until the first supervised
   order. Record every deliberate absence as a comment with its reason
   and, for a quarantine, `until YYYY-MM-DD` so `doctor` tracks it.
5. **Ledger.** For Schwab: export transactions, positions, realized
   gains and per-holding lot details from the website; run the four
   `import-*` commands; then `investbot sync`. Explain that the positions
   export is what every tax figure is computed on and must be refreshed
   after fills.
6. **Prove it.** `uv run investbot doctor` must pass. Hand off with the
   `briefing-portfolio` skill's first brief.

## Output shape

Each interview topic: the question, the user's answer, the config line it
became. End with the doctor output and the three files' paths.

## Common mistakes

- Asking about funds and weights but not why: the goals are the product.
- Turning `execution_enabled` on during setup. It is turned on the day of
  the first supervised order, by the user.
- Editing `risk.toml` to make `doctor` pass instead of fixing the intent.
- Recording a full account number anywhere. Last-4 only, everywhere.
