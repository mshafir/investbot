# Onboarding questions

Ask one topic at a time. Record answers where the right column says.

## Portfolio

| Ask | Why | Lands in |
|---|---|---|
| What is this money for and on what horizon? | Sets how much drift and how much tax cost are tolerable. | `CLAUDE.local.md` § Priorities |
| Rank: minimise tax, track targets tightly, keep costs low, ESG or exclusions. | Every later trade decision is a trade-off among these. | `[[goals]]`, one per stated priority |
| Which accounts, last-4 and registration (taxable, roth, traditional_ira)? | Wash-sale and realisation rules differ; undeclared defaults to taxable. | `[accounts]` |
| Asset classes and target weights? | Must sum to 1. | `[classes]` |
| Which fund expresses each class, and which is primary? | Primary receives new money into an empty class. | `[symbols]`, first listed |
| Any fund you are growing or winding down inside a class? | The rebalancer allocates pro rata and cannot know. | `[[goals]]` routing rule |
| Below what drift is a correction not worth a taxable sale? | The rebalancer has no band. | `[[goals]]` `no_small_gains` with the number |
| Money market or stable-NAV holdings and their current yield? | Their return is distributions; every price source shows 0%. | `cash_equivalents`, `[cash_yields]` |
| Anything held but never traded (Treasury CUSIPs, legacy positions)? | Counted toward weight, excluded from trades. | `hold_only` |
| Commodity or currency trusts? | They file no N-PORT; declare what they hold. | `[single_asset]` |
| Funds to consider as substitutes? | The substitute search needs a declared universe. | `candidates` |
| Which symbols may be traded now? | Authorisation is separate from measurement. | `risk.toml` `allowed_symbols` |

## Tax

| Ask | Why | Lands in |
|---|---|---|
| Filing status and federal marginal bracket? | Short-term losses offset ordinary income at this rate; long-term at the capital-gains rate. Married-filing-separately halves the $3,000 allowance, which the code does not model. | `CLAUDE.local.md` § Tax |
| State of residence and state rate? | Changes the value of every harvested dollar. | § Tax |
| Realised gains and losses so far this year, and any carryforward? | The loss target nets against what is banked. | `import-realized`; § Tax for carryforward |
| Expected income change next year? | A loss is worth more in a higher-bracket year; deferral may beat harvesting. | § Tax |
| Do any holdings reinvest dividends? | The most common accidental wash sale. Switch to cash before any harvest. | § Standing state, with the symbols |
| Does an IRA hold anything the taxable account holds? | An IRA repurchase disallows the loss permanently. | § Tax |
| How aggressively to harvest: to the allowance, to offset planned gains, or not below a threshold? | Sets `--min-loss` and when `--loss-target` is used. | § Tax, as the numbers to pass |
| Any planned large sale or conversion? | A harvest is worth most when a gain is coming. | § Standing state, with a date |

## CLAUDE.local.md template

```markdown
# investbot -- local operating notes (gitignored)

## Accounts
- **XXXX** -- taxable. <role>
- **YYYY** -- roth. <role>

## Priorities
1. ...

## Tax
- Filing: ... Federal bracket: ...%. State: ... (...%).
- Realised YTD: ... Carryforward: ...
- Harvest appetite: `--min-loss <n>`; use `--loss-target` when ...
- DRIP: <symbols> switched to cash on <date> / still on

## Standing state (as of YYYY-MM-DD)
- Quarantines: <symbol> until <date>
- Deferred decisions: ...

## How this user works
- Confirms each armed batch in words after seeing the dry run.
```
