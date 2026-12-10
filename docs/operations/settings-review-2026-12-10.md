# Settings review before go-live (2026-12-10)

Read-only review of the staging database (a copy of production) after the reset to the opening balance. The findings apply to production too, because the settings are the same. How Odoo 19 posts stock accounting was checked in the Odoo 19 source (`stock_account`, `mrp_account`), not from memory.

How this database posts (Odoo 19, "Perpetual (at invoicing)", AVCO, continental):

- **Vendor bills** for storable products post to **132100 Inventory Stock Valuation**. Bills for other products post to the category's **expense account**.
- **Customer invoices and POS sessions** post the cost of goods sold: debit the category's expense account (400028), credit 132100.
- **Stock moves** post an entry only when a location has a valuation account. Here only "Inventory adjustment" has one (103019), so inventory adjustments and scraps post entries; receipts, deliveries and manufacturing do not.
- **Stock closing** (manual here) posts the difference between the stock value and the 132100 balance to the **variation account** of 132100.

## Fix before go-live

1. **Service and expense products are expensed to Cost of Goods Sold.** About 60 product categories for services and expenses still have the default expense account **400028 Cost of Goods Sold**. Their bills land in COGS instead of the matching expense account. This covers accounting fees, Odoo, marketing, printing, licences, manufacturing services and transport. Only 8 categories point to their own account, for example 400122 for Bosta shipping. Set each category's expense account (Inventory → Configuration → Product Categories). Also, the **Purchases (BILL)** journal's default account is 400028, which bill lines without a product use. The **Untax** and **Vendo** purchase journals have no default account.
   **Applied on staging 2026-12-10** (39 service/expense categories; goods categories stay on 400028, which is right for Anglo-Saxon). Category IDs are the same on production because staging is a copy of it; on production check each category still uses 400028 before changing it.

   | Expense account | Category IDs |
   |---|---|
   | 400029 | 114 |
   | 400073 | 119 |
   | 400107 | 118 |
   | 400110 | 157 |
   | 400111 | 156 |
   | 400118 | 142 |
   | 400127 | 137 |
   | 400133 | 138 |
   | 400136 | 2, 158 |
   | 400143 | 135 |
   | 400145 | 145 |
   | 400168 | 152 |
   | 400169 | 151 |
   | 400174 | 147 |
   | 400176 | 134 |
   | 400177 | 112 |
   | 400181 | 113 |
   | 400186 | 159 |
   | 400214 | 143 |
   | 400215 | 121, 122, 123, 124, 125, 126, 127, 128, 129, 130, 175, 176 |
   | 400216 | 131, 132, 133 |
   | 400217 | 140 |
   | 400218 | 144 |
   | 400219 | 139 |
   | 400222 | 164 |

   Still to decide (left on 400028): fixed-asset-like categories 115, 136, 141, 149, 165 and the molds in 116 (capitalise to an asset account, or expense?), 120 (raw-material analysis), 150 (manufacturing supervision), 166 (gifts in kind: customer gifts 400131 or staff benefits 400152), and 146 (sales discounts: its *income* account should probably be 500018). Shira manufacturing and packaging services (400215/400216) are expensed when billed separately; to put them into the finished-goods cost instead, bill them on the subcontracting purchase order.
2. **Half the manufacturing components aren't tracked in stock.** 79 products are consumables, not tracked in inventory, mostly in Materials and Oils. They make up 212 of the 424 bill-of-materials lines. As a result:
   - their stock can't be loaded as opening stock and isn't valued;
   - their bills go straight to the expense account;
   - finished-goods costs leave them out.

   If they are raw materials you keep in stock, set them to **Track Inventory** now, before loading opening stock.
3. **Products without a cost.** 12 tracked products have cost 0: BU000001–4, BU000007, Bulk FP00002/4/6/16, and the three 125 ml finished goods. Opening stock is valued at cost, and sales post COGS at cost, so set their costs before loading stock.
4. **4 products without a category** (PK00070, RM00043, RM000027, Gift Card). They fall back to the company default accounts. Give them a category.
5. **Deferral accounts point to the wrong accounts.** The deferred-expense account is **101004 Outstanding Receipts** and the deferred-revenue account is **201003 Credit Notes to Customers**. Use a prepaid-expense asset account and a deferred-revenue liability account (Accounting → Settings → Deferred expenses/revenues).
6. **Stock variation account is a balance-sheet account.** 132100's variation account was **132011 Stock Variation**, a current asset, and its closing expense account was 400080 Raw Materials (archived, off-balance). Together they made the stock closing post the continental "purchases vs change in stock" split, with the stock change on a balance-sheet account. **Decision (owner, 2026-12-10): work Anglo-Saxon.** Applied on staging; see "Anglo-Saxon setup" below.

## Anglo-Saxon setup (applied on staging 2026-12-10; repeat on production)

In Odoo 19 with "Perpetual (at invoicing)" the cost of goods sold is already posted at invoicing and purchases go to stock, which is the Anglo-Saxon principle. The company's "Use Anglo-Saxon accounting" flag only adds price-difference lines on bills for standard-cost products and makes invoiced POS orders deliver immediately. It is not in the Settings screens in Odoo 19. The continental part was the stock-closing configuration of 132100. Changes:

1. New account **400236 Inventory Differences** (Arabic "فروق المخزون"), type cost of revenue. 400224 was already used.
2. On **132100**: variation account **132011 → 400236**; closing expense account **400080 → empty** (turns the continental step of the closing off). Stock closing now posts only the real difference between the stock value and 132100, to 400236.
3. **132011** archived (it had no entries).
4. Company **Use Anglo-Saxon accounting = on**.
5. Still to do, **after opening stock is loaded and 103019 is 0**: set the valuation account of the "Inventory adjustment" location to **400236**, so later count differences and scraps reach profit and loss.

On production the same changes are made in the screens (Accounting → Chart of Accounts, in debug mode for the variation/expense fields on 132100) or with the same small server action, after checking that 400236 is still free there.

## Check with the accountant

7. **VAT on two accounts.** The opening entry puts input VAT on **100103 VAT Receivable**, a receivable-type account. The purchase taxes post to **104041 VAT Input**. The tax return only closes the tax accounts, so the opening VAT balance stays on 100103 unless it is moved.
8. **The notes-payable journal is a bank journal** ("أوراق دفع"). Its account **101021** is a cash-type account named as a liability, and the opening entry credits it. It shows as negative cash in bank and cash reports.
9. **Manufacturing posts no accounting entries.** There are no WIP accounts and the Production location has no valuation account. Component value moves into the finished product inside 132100, and labour or overhead is never costed. 42 bills of materials are subcontracting. The subcontractor's fee becomes part of the finished-goods cost only if it is on the subcontracting purchase order of the finished product. Separate service products are expensed (see item 1).
10. **Stock closing is set to manual.** Run the stock closing each month, or set the inventory period to monthly in the Inventory settings.
11. **Bank Suspense 201001** has a liability code but is a current-asset type. This is cosmetic.

## Housekeeping (best done now, while numbering restarts)

12. **Clean up journal codes.** The codes prefix every entry number. Several are truncated or have a trailing space ('NOON ', 'بنك ا', 'الخزي', 'أوراق', 'يومية').
13. **Too many sales and purchase journals.** There are 6 sales journals (INV, INV1, INV2, INV3, Offli, Onlin) and 3 purchase journals (BILL, Untax, Vendo). Keep the ones you'll really use, and give each a default account. POS invoices go to the Sales (INV) journal.
14. **Multi-currency is on, but automatic rate updates are off.** Turn on automatic rates if you buy in foreign currency.
15. **Set a lock date after go-live.** Once the opening entry and the opening stock are posted, lock everything before the opening date.

Already fine: sales taxes post to 201017 VAT Output and purchase taxes to 104041. Default receivable and payable accounts (102011, 201002) are the same for every contact. POS payment methods use the PoS receivable 102012. Inventory adjustments post to 103019, which clears the opening stock value when opening stock is loaded.
