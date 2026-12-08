# SmartBiz Source Update

## Language

All edited interface text is English. The Settings page's Roman Urdu note was replaced with English.

## Included source updates

- Sales keyboard flow: Enter in product search selects an exact match or a single result, then focuses Quantity. Enter moves from Quantity to Discount and from Discount to Add to Cart.
- A shared keyboard-navigation handler moves through ordinary form fields with Enter and submits at the end of the form. Page-specific handlers can override it.
- Checkout captures customer name, phone, email, and address and synchronizes those details with the existing Customers directory.
- Sales receipts always show Paid and Due, including fully unpaid invoices.
- Purchase entry now accepts a Paid Amount, calculates Due Amount, and saves payment status.
- Supplier payment history is recorded, and the Supplier Ledger detail page can receive additional payments against an outstanding purchase.
- Staff records support phone, address, designation, and joining date.
- Added a Staff Payroll page for monthly salary setup and salary, advance, and deduction records. Salary and advance transactions automatically create Expenses entries.
- Refund processing validates remaining return quantity, respects line discounts, restores returned stock, adjusts the sale's remaining total and balance, and records cash refunds in payment history.
- Profit & Loss reduces cost of goods sold for returned items. Sales, Daily Summary, and Reports use the adjusted sale totals for refunds processed after this update.
- Product numeric inputs no longer display prefilled zeroes.
- Tenant backups include supplier payment and payroll records. Restore remains compatible with the previous version-1 backup structure.

## Required database migration

Before starting the updated application, open pgAdmin, connect to the `smartBiz` database, open Query Tool, and execute:

`database/smartbiz_finance_payroll_migration.sql`

This is an additive migration. It creates the new supplier payment and payroll tables and adds the required staff/customer/refund columns. It does not drop existing tables.

## Important verification boundary

The uploaded ZIP did not include a database dump or the server traceback for the Users & Staff HTTP 500. Python syntax and Jinja template parsing passed, but the application could not be run against PostgreSQL in this environment. Therefore, the Users & Staff HTTP 500, login flow, database migration, payment transactions, refund accounting, and backup/restore must still be tested against a copy of the actual `smartBiz` database before this update is used in production.

If Users & Staff still returns HTTP 500 after applying the migration, copy the full traceback from the terminal where `python smartBiz.py` is running. The last 15-30 lines are usually enough to identify the exact failing SQL statement or template line.

## Security

The source archive supplied for review contained a `.env` file inside its `venv` directory. This update package intentionally excludes virtual environments and `.env` files. Do not share `.env` files in future ZIP uploads. Rotate any database password or application secret that was included in the earlier archive.

Install dependencies from `requirements.txt` in your own virtual environment and keep your existing local `.env` file outside shared source archives.
