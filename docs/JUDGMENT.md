# The judgment step

Between `investbot plan` and `investbot place` there is a person. This
document is about what that person does, what they read, and how much
latitude they have. If an agent is doing the translating, this is the
document the agent should have read.

## Why it is manual

`plan` is mechanical. It runs the harvester, sizes the harvest to the loss
target, applies the sales to the portfolio, runs the rebalancer against
what is left, and sequences the results so they do not undercut each
other. It is good at this. It is also blind to a class of things that
matter:

- The rebalancer has no drift band. It will propose selling a fund that
  carries a 25% embedded gain to correct a 0.4pp overweight, every run,
  until the drift is zero.
- It allocates new money pro rata across what you already hold. If you
  are growing a new fund and winding down an old one in the same class,
  the new one receives a rounding error.
- It sizes a harvest to the annual allowance without asking whether the
  $34 of loss it found is worth a month's delay on a $9,000 buy, because
  the sale it proposes starts a wash-sale clock on the same symbol.

Every one of those happened on 2026-09-02. Each is a rule that *could* be
written into the code, and the last section of this document is about
when to do that. But the decision was that not everything should be:
the person in the loop can see the whole picture, and a rule written for
the case you have already seen is blind to the next one. So the step
stays manual, and the code's job is to put everything the person needs in
front of them.

## What the translator reads

In this order.

**1. The goals.** `investbot goals`, or the top of `investbot plan`
output. These are the standing intentions in `portfolio.toml` --
"never realise a gain to fix a drift under 1pp", "new international money
goes to the fund we are growing." Each is marked `judgment` or `code`.
The `judgment` ones are yours to apply. The `code` ones are already
applied and name where.

**2. The plan.** Every trade `plan` wants, with its reason: `harvest`,
`rebalance`, or a deferral with a date. Read the conflicts section: it
says which trades it suppressed and why.

**3. The positions.** `investbot positions` -- specifically the unrealised
P/L on anything the plan wants to sell. A sale of a position carrying a
gain realises that gain.

**4. The tax picture.** `investbot gains` for what losses are available
to absorb a gain; `investbot harvest` for the loss inventory. **Check the
date on the positions export first.** The ledger's basis snapshot does
not update itself, and every figure here is computed on it. If it
predates recent fills, re-export before trusting anything.

**5. The current dry run.** `investbot execute` shows the raw rebalance
proposals after the risk gate -- which would be refused, and why. It is
reporting only and cannot place, but it tells you what the gate thinks
before you write the file.

## What the translator does

Writes `orders.toml`. Concretely:

- **Carries over** the plan's trades that survive the goals.
- **Declines** trades that violate a `judgment` goal, and writes the
  reason into the file as a comment next to the absence. A trade that
  was declined and a trade that was forgotten look identical otherwise.
- **Redirects** where a goal says to -- reduce the buy the rebalancer
  routed to the old fund, add one for the new fund, keep the class total.
- **Adds** trades the plan cannot produce. The rebalancer will never seed
  a position in a fund you do not hold.
- **Orders** the file. `--max-orders 1` places the first line. Put the
  smallest, most boring order first the first time you arm a session.
- **Sizes by notional**, not shares. The share count is derived from a
  live quote when the file runs.
- **Names a `limit`** only when there is a reason -- a thin name where
  crossing the spread costs real money. It may only improve on the
  marketable price; the tooling refuses one that does not.

Then dry-runs it. `investbot place orders.toml` with no flags places
nothing and shows exactly what the gate would do with each line.

## What the translator does not do

- **Does not edit `risk.toml` to make an order pass.** If the gate
  refuses a trade, the question is whether the trade is right, not
  whether the gate is. Sometimes the gate is miscalibrated -- the position
  cap shipped below the largest class target -- but that is a config
  change made deliberately, with the reasoning written next to it, not a
  step in placing an order.
- **Does not size anything off a stale export.** See step 4.
- **Does not arm.** The translator produces the file and the dry run. A
  person runs `--live`. When an agent is translating, this is the line
  that does not move.
- **Does not infer a go-ahead.** "Draft the trades" is not "place them."
  The armed batch is confirmed, each time, in words.

## The record

`orders.toml` is the record of what was intended. After the run it is
also the record of what filled: the order ids go in as comments, the
placed lines come out, and the file says what is still owed and when.
Then it is cleared, because the duplicate check is same-day only.

The audit log at `~/.investbot/audit.jsonl` is the record of what the
tooling did with each line, including every refusal and its reason.

## When a soft rule should become code

A `judgment` goal graduates to `code` when all three hold:

1. **It has been applied the same way at least three times.** One
   application is a decision. Three identical ones are a rule.
2. **You can say exactly what the check is** -- which function, which
   input, which threshold -- without an "unless."
3. **A wrong application is expensive.** The cost of the rule firing when
   it should not is lower than the cost of a person forgetting it.

When it graduates: keep the goal's `id`, change `enforced_by` to `code`,
write the test or guard, and name it in `enforced_in`. The goal stays in
the list so the translator knows it is handled and where.

Goals that have not graduated, and why, as of 2026-09-02:

- `no_small_gains` -- applied once. Could become a drift band in
  `rebalance.propose`. Waiting for the third time.
- `new_intl_money_to_vsgx` -- applied once. Could become a "primary
  absorbs new money" rule. The decision was that it stays judgment: the
  right split between the old and new fund depends on the tax picture
  that quarter, which is exactly the thing a fixed rule cannot see.
