# Bank statements and Blinkit invoices: reconciliation

These are supervised imports. Preview first and explicitly confirm writes.
There is no override for failed arithmetic, missing identity, or ambiguous
payment matches. None of the checks make two remote services transactional.

## Bank statements

1. `statement_import(path=..., account=...)` stages a Federal Bank PDF or parsed
   CSV; it does not post to Firefly.
2. `statement_review` / `statement_resolve` handle unknown counterparties and
   transaction types.
3. `statement_status` reports stored reconciliation and recomputed posting
   readiness; `statement_commit(confirm=false)` also checks live payments.
4. Only `statement_commit(confirm=true)` posts or adopts payments.

Commit rechecks the staged rows, not just the saved reconciliation flag:

- Opening/closing balances and every running balance must be present/finite.
- Exactly one positive debit or credit per row; no negative or non-finite amounts.
- Dates must be ordered within the statement period, all balances must follow
  `previous + deposits - withdrawals`, and totals must match the staged statement.
- Every row must be proposed, resolved, or committed with a direction-compatible
  action. Unresolved and skipped rows block the whole statement, since silently
  omitting a financial row would invalidate balance reconciliation.
- Parse warnings or missing intermediate balances prevent reconciliation.
- Existing external references are adopted only when amount, currency, date,
  action and both accounts match; collisions are errors, not evidence of payment.
- The source account currency must match the configured statement currency.
- Opening balance is set only on a zero-balance account with no transaction
  history. No opening balance or account creation occurs before preflight passes.

CSV opening balance is derived from the first transaction's balance. Its checks
establish internal consistency, not independent proof that the first/last rows
or the entire original bank document were supplied. Re-import corrected source
data and review again rather than manually flipping the reconciliation flag.

## Blinkit invoices

`invoice_preview(path=...)` checks invoice identity, printed totals and payment
matching. `invoice_post(path=..., confirm=false)` additionally previews product
and stock mappings; `confirm=true` performs the writes.

Every seller invoice must have a unique invoice number, the same order ID/date,
positive quantities/total, finite non-negative amounts, and goods + fees equal
to its printed total (within INR 0.01). A missing total is not inferred from the
lines. Unmapped products or missing pack quantities also block stock posting.

## Avoiding double-counting in either order

- **Bank first:** invoice posting can reuse a bank withdrawal matching the
  configured source account, currency, Blinkit identity, amount (within 0.01)
  and date window.
- **Invoice first:** bank commit can adopt a payment with a `blinkit:<order-id>`
  reference (or the legacy `blinkit-invoice` tag with Blinkit merchant evidence).
  Only a bank withdrawal identified as Blinkit is eligible; credits/transfers
  and unrelated merchants cannot adopt it.
- One payment may cover only one invoice/bank row. Multiple candidates, repeated
  external references, and matching split transaction groups block automatic
  posting. Whole-statement ambiguity checks run even with a posting `limit`.
- An exact order reference with conflicting amount/account/currency/date blocks
  posting rather than creating another expense. Another order's invoice payment
  is never adopted merely because it cost the same amount.
- Pagination must complete. Missing/repeated journal IDs or hitting the scan cap
  are errors, never a silent "no existing payment".

New default matching windows are two days: `match_days` in invoice configuration
and `invoice_match_days` in statement account configuration. Values 0–31 are
allowed. Existing user configuration is not overwritten (an older invoice
configuration may still contain seven days); align both deliberately.

## Partial failures and limitations

Before stock is added, the invoice source account is checked and the order/
matched payment is reserved in the local invoice database. A crash or error
leaves that reservation in place. A second attempt is blocked so it cannot
blindly add stock twice. The preview labels an uncertain attempt as blocked.
Only successful completion records the order as posted and clears its active
reservation. A previously posted order with a changed total is flagged.

This reservation is a safety stop, not automatic recovery or rollback. Inspect
Grocy stock history and Firefly to establish which steps completed before any
operator repair; do not delete state to bypass the guard. Preserve the invoice
and statement data directories between restarts.

The two pipelines still need to be run **sequentially**, sharing the same local
state. Concurrent independent imports across services/hosts are not covered by
a distributed lock. Different document layouts, OCR/scanned PDFs, payment
splits, partial payments, refunds and multi-currency conversions need explicit
review; this is not an unattended universal invoice/bank parser.

Regression tests use synthetic statements, invoice tables and in-memory remote
services. Real PDFs and live posting must still be reviewed against the source.
