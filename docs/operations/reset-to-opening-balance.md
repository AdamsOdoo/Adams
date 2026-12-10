# Reset the database to the opening balance

Goal: start fresh from the opening balance. Every transaction is deleted. Master data and settings stay. The opening entry (the only entry in journal **OB**) is kept and set back to **draft**.

Script: [`scripts/reset_to_opening_balance.py`](../../scripts/reset_to_opening_balance.py). Settings to fix before go-live: [settings-review-2026-12-10.md](settings-review-2026-12-10.md).

## What is deleted and what is kept

| Deleted | Kept |
|---|---|
| All journal entries except the OB entry: invoices, bills, credit notes, payments, bank and cash lines, POS and stock valuation entries, depreciation, closing entries | The OB entry, reset to draft. Its matched lines are unmatched. |
| All reconciliations | Chart of accounts, journals, taxes, fiscal positions, payment terms |
| Fixed assets (the asset records) | Asset models |
| POS orders, payments and sessions (open ones too) | POS shops and payment methods |
| Sales orders, purchase orders | Contacts, pricelists, sales/purchase settings |
| Manufacturing orders, unbuild orders, work orders | Bills of materials, work centers |
| Transfers, stock moves, on-hand quantities (stock goes to 0), lots and serial numbers, scraps, landed costs, stock references | Products, product costs and cost history, categories, warehouses, locations, operation types, routes, reorder rules |
| Chatter, followers, activities and attachments of the deleted records, and Documents files linked to them | Other Documents files and folders, users, companies, all settings |

Numbering restarts at 1 for: sales orders, purchase orders, every operation type (receipts, deliveries, manufacturing, POS, ...), POS orders and sessions, unbuild, scrap, landed costs, and lot/serial sequences. Invoice and journal entry numbers restart by themselves, because Odoo numbers them from the last entry in each journal.

## How it works

The script creates a temporary server action and runs it, then removes it. The action runs inside Odoo as **one database transaction**, so if anything fails, nothing is changed. It:

1. stops if a lock date is set, if journal OB does not hold exactly one entry, or if that entry is hash-locked;
2. unmatches the OB entry's lines and resets the entry to draft (through the normal Odoo methods);
3. deletes the transaction tables with SQL, children first. Posted entries, done moves and closed POS orders cannot be deleted through the normal Odoo screens. Database constraints still apply, so a missed dependency stops the run instead of leaving broken data;
4. removes the chatter, attachments and Documents files of the deleted records;
5. restarts the numbering;
6. reports the side effects on other tables (expected: only link rows of deleted records), what is left, and whether the OB entry is balanced.

## Production procedure (after the users confirm)

1. Agree a time when nobody uses Odoo. Close or abandon open POS sessions; they are deleted anyway.
2. On Odoo.sh, take a **manual backup** of production (Backups tab) and wait until it completes. That backup is the only way back.
3. Clear any lock dates (Accounting → Configuration → Settings / Lock Dates).
4. Run, with an administrator account in `ODOO_LOGIN` / `ODOO_PASSWORD`:

   ```bash
   python3 scripts/reset_to_opening_balance.py --url https://<production host> --db <production db> survey
   ```

   ```bash
   python3 scripts/reset_to_opening_balance.py --url https://<production host> --db <production db> dry-run
   ```

   Check the dry-run report: every `left ...` line is 0 (account_move 1, account_move_line = the OB lines, account_asset = the asset models), the opening entry is `state=draft` and `balanced=True`, and no "link rows removed" line names a master-data table.

   ```bash
   python3 scripts/reset_to_opening_balance.py --url https://<production host> --db <production db> execute --confirm-db <production db>
   ```

5. Run `survey` again and spot-check in the screens: Accounting shows only the OB entry, Inventory shows no stock, POS has no sessions.
6. Then the go-live steps below.

## After the reset (go-live steps)

1. Review the OB entry. Its date (2026-05-17) and its reference ("from 18-5-2026") disagree: confirm the date, then post it.
2. Fix the settings in the review (at least the "Fix before go-live" items), including its "Anglo-Saxon setup" (already done on staging).
3. Load opening stock: Inventory → Physical Inventory, enter quantities (and lot numbers for lot-tracked products), Apply with **Accounting Date** = the opening date. The inventory adjustment location posts to **103019**, where the OB entry holds the stock value. After the adjustment, **103019 must be 0**. If it isn't, the quantities or costs differ from the opening balance.
4. Re-create the fixed assets still owned (Accounting → Assets, from the asset models), with the depreciation already taken before the opening date.
   Once 103019 is 0, point the "Inventory adjustment" location's valuation account to 400236 Inventory Differences (Anglo-Saxon setup, step 5).
5. Set a lock date on the day before the opening date once the OB entry and opening stock are posted.
6. Open new POS sessions (opening cash starts at 0).

## Staging run, 2026-12-10

Database `adamsmen-staging-43746112` (Odoo.sh staging, a copy of production).

- Survey, a dry run, then the real run: one transaction, about 6 seconds, every target table at 0 afterwards; the OB entry is in draft with all its lines, balanced. Side effects on other tables were only link rows of deleted records.
- Second step the same day: 175 Documents files that belonged to deleted entries were deleted (166 other Documents items kept), and the lot/serial sequences (25) were restarted. The script above includes both steps.
- Checked afterwards through the Odoo API: products, contacts, accounts and users unchanged; no product has stock; the temporary server actions are gone.
- Not done: the go-live steps above.

Caution: a new staging build or a rebuild on Odoo.sh may copy production again, which would undo the staging reset.
