---
name: briefing-portfolio
description: Use when asked where the portfolio stands, for a status report or brief, or what to do next; also at the start of any trading session before drafting orders.
---

# Briefing the portfolio

## Overview

A brief is the same read every time so a change stands out. Read
`CLAUDE.local.md` first: it holds the standing state the commands cannot
show (quarantine dates, deferred decisions, what is owed to whom).

## Sequence

Run in this order. Only `sync` writes, and only to the local ledger.

```
investbot token
investbot doctor
investbot sync                # pulls fills, settles placements, clears orders.toml
investbot positions
investbot balances
investbot drift
investbot orders
investbot goals
investbot harvest             # add --stale-ok only if doctor failed positions_export_age
investbot gains
investbot plan
investbot audit
```

If `doctor` fails `positions_export_age`, every tax figure below is on
stale share counts: say so in the first line of the tax section, and make
re-exporting positions and `import-positions` the first item in *Do next*.

## Output shape

1. **Status table**: token expiry, household value, cash and drag per
   account, largest drift, orders filled since the last brief.
2. **Standing state**: each note in `CLAUDE.local.md` checked against the
   commands. A note that is now wrong is fixed in the file and called out.
3. **Tax picture**: realised YTD, allowance left, usable losses and what
   blocks each (wash window, DRIP, hold_only), with the export date.
4. **Plan, read through the goals**: each trade `plan` wants, kept or
   declined with the goal it meets or breaks. A brief with nothing to
   trade says so in one sentence.
5. **Do next**, ordered: data freshness, then anything armed or owed, then
   trades worth drafting, then calendar items with dates.
6. **Coming up**: token renewal, quarantine clear dates, deferred
   decisions, and the date the oldest unsynced fills leave the broker's
   60-day window.

## Rules

- Nothing here drafts or places. Drafting is `deploying-cash` or
  `rebalancing-and-harvesting`.
- A brief never proposes a trade sized off a stale export.
- The Roth reading 100% one fund is by design when the notes say so; do
  not report it as drift.
