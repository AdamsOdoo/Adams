#!/usr/bin/env python3
"""Load the opening stock as draft counts (Inventory > Physical Inventory), not applied.

Reads the owner's opening-stock workbook (kept private, never committed: this
repository is public) and creates one counted quantity per product and location,
with the accounting date of the opening entry (journal OB). Nothing is applied:
a user checks the counts and clicks "Apply All", which posts the stock value
against the inventory adjustment account.

Before creating the counts it, in the same transaction:
  - uses the active product when the sheet names an archived one that has an
    active copy with the same internal reference (and moves the bills of
    materials lines from the archived copy to the active one);
  - turns the kit bill of materials of the products given in --manufacture into
    a manufacturing one, so they are stocked as themselves;
  - loads any other kit (phantom bill of materials) as its components;
  - makes the products "Track Inventory" where they are not;
  - switches lot tracking off for every lot-tracked product (owner decision:
    opening stock by quantity only);
  - sets each product's cost to the sheet cost.

It stops if any stock or draft count already exists, if a location is not an
internal location, or if the sheet gives two costs for one product.

Usage (credentials from the environment):

    export ODOO_LOGIN=...  ODOO_PASSWORD=...
    python3 scripts/load_opening_stock.py --url https://<host> --db <db> --xlsx <file> --manufacture FP00009 dry-run
    python3 scripts/load_opening_stock.py --url https://<host> --db <db> --xlsx <file> --manufacture FP00009 execute --confirm-db <db>

Sheet columns used: id (product external ID), location id (location external
ID), qty_available, Cost / k.g. Default sheet: "Copy of Copy of Sheet1 1".
"""
import argparse
import os
import sys

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reset_to_opening_balance import Odoo  # noqa: E402

ACTION = r'''
DRY = __DRY__
DATA = __DATA__
MANUFACTURE = __MANUFACTURE__
rep = []
rows = []
for line in DATA.split("\n"):
    p, l, q, c = line.split("|")
    rows.append((p, l, float(q), float(c)))

# Stock must be empty.
if env['stock.quant'].search_count([('location_id.usage', '=', 'internal'), '|', ('quantity', '!=', 0), ('inventory_quantity_set', '=', True)]):
    raise UserError('safety stop: stock or draft counts already exist')
ob = env['account.move'].search([('journal_id.code', '=', 'OB'), ('state', '!=', 'cancel')])
if len(ob) != 1:
    raise UserError('safety stop: expected one entry in journal OB, found %s' % len(ob))
acc_date = ob.date

Product = env['product.product'].with_context(active_test=False)

# 0. Kits that are really stocked finished goods: their kit BoM becomes a manufacturing BoM.
for code in [c for c in MANUFACTURE.split(",") if c]:
    boms = env['mrp.bom'].search([('product_tmpl_id.default_code', '=', code), ('type', '=', 'phantom')])
    if not boms:
        raise UserError('safety stop: no kit bill of materials for %s' % code)
    boms.write({'type': 'normal'})
    rep.append('kit -> manufacturing BoM: %s (components: %s)' % (code, ', '.join(boms.bom_line_ids.mapped('product_id.display_name'))))

def ref(xid, model):
    rec = env.ref(xid, raise_if_not_found=False)
    if not rec or rec._name != model:
        raise UserError('safety stop: %s is not a %s' % (xid, model))
    return rec

# 1. Resolve products: archived -> active copy with the same reference.
target = dict()
replaced = dict()
for p, l, q, c in rows:
    if p in target:
        continue
    prod = ref(p, 'product.product').with_context(active_test=False)
    if not prod.active and prod.default_code:
        twin = Product.search([('default_code', '=', prod.default_code), ('active', '=', True), ('id', '!=', prod.id)])
        if len(twin) == 1:
            replaced[prod.id] = twin.id
            prod = twin
    target[p] = prod.id

# 2. Expand kits into components, aggregate per product and location.
cost = dict()
qty = dict()
kits = []
for p, l, q, c in rows:
    loc = ref(l, 'stock.location')
    if loc.usage != 'internal' or not loc.active:
        raise UserError('safety stop: %s is not an active internal location' % loc.complete_name)
    prod = Product.browse(target[p])
    bom = env['mrp.bom'].search([('product_tmpl_id', '=', prod.product_tmpl_id.id), ('type', '=', 'phantom')], limit=1)
    if bom:
        kits.append('%s x %s in %s' % (prod.display_name, q, loc.complete_name))
        for bl in bom.bom_line_ids:
            cq = bl.product_uom_id._compute_quantity(bl.product_qty * q / bom.product_qty, bl.product_id.uom_id)
            key = (bl.product_id.id, loc.id)
            qty[key] = qty.get(key, 0.0) + cq
        continue
    if prod.id in cost and abs(cost[prod.id] - c) > 0.0001:
        raise UserError('safety stop: two costs for %s in the sheet' % prod.display_name)
    cost[prod.id] = c
    key = (prod.id, loc.id)
    qty[key] = qty.get(key, 0.0) + q
rep.append('sheet rows %s -> counts %s (products %s); archived replaced by active copy: %s; kits loaded as components: %s' % (
    len(rows), len(qty), len(set(k[0] for k in qty)), len(replaced), '; '.join(kits) or '-'))

# 3. Bills of materials lines from archived copies to the active ones.
for old, new in replaced.items():
    lines = env['mrp.bom.line'].search([('product_id', '=', old)])
    if lines:
        lines.write({'product_id': new})
        rep.append('BoM lines moved %s -> %s: %s' % (Product.browse(old).display_name, Product.browse(new).display_name, len(lines)))

# 4. Track inventory, lot tracking off, costs.
prods = Product.browse(sorted(set(k[0] for k in qty)))
for pr in prods.filtered(lambda x: not x.active):
    raise UserError('safety stop: %s is archived and has no active copy' % pr.display_name)
to_store = prods.product_tmpl_id.filtered(lambda t: not t.is_storable)
to_store.write({'is_storable': True})
rep.append('set to Track Inventory: %s' % len(to_store))
lot_tmpls = env['product.template'].with_context(active_test=False).search([('tracking', '!=', 'none')])
lot_tmpls.write({'tracking': 'none'})
rep.append('lot tracking switched off: %s' % len(lot_tmpls))
changed = 0
for pid, c in cost.items():
    pr = Product.browse(pid)
    if abs(pr.standard_price - c) > 0.0001:
        pr.write({'standard_price': c})
        changed += 1
rep.append('costs set from the sheet: %s changed of %s' % (changed, len(cost)))
missing_cost = prods.filtered(lambda x: x.id not in cost)
if missing_cost:
    rep.append('kit components without their own sheet row keep their cost: %s' % ', '.join(missing_cost.mapped('display_name')))

# 5. Draft counts.
Quant = env['stock.quant'].with_context(inventory_mode=True)
value = 0.0
n = 0
for (pid, lid), q in sorted(qty.items()):
    pr = Product.browse(pid)
    Quant.create({'product_id': pid, 'location_id': lid, 'inventory_quantity': q, 'accounting_date': acc_date})
    value += q * pr.standard_price
    n += 1
env.flush_all()
drafts = env['stock.quant'].search([('inventory_quantity_set', '=', True)])
rep.append('draft counts created: %s (found %s); accounting date %s; value at cost %.2f' % (n, len(drafts), acc_date, value))
rep.append('applied stock now: %s' % env['stock.quant'].search_count([('location_id.usage', '=', 'internal'), ('quantity', '!=', 0)]))
if DRY:
    raise UserError('DRY RUN (rolled back)\n' + '\n'.join(rep))
action = {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'message': '\n'.join(rep), 'sticky': True}}
'''


def read_rows(path, sheet):
    ws = openpyxl.load_workbook(path, data_only=True)[sheet]
    it = ws.iter_rows(values_only=True)
    hdr = next(it)
    out = []
    for r in it:
        d = dict(zip(hdr, r))
        if not d.get('id') or not d.get('qty_available'):
            continue
        if not d.get('location id'):
            sys.exit('row without location id: %s' % (d.get('name'),))
        out.append('%s|%s|%r|%r' % (d['id'], d['location id'], float(d['qty_available']), float(d['Cost / k.g'] or 0)))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    p.add_argument('--url', required=True)
    p.add_argument('--db', required=True)
    p.add_argument('--xlsx', required=True)
    p.add_argument('--sheet', default='Copy of Copy of Sheet1 1')
    p.add_argument('mode', choices=['dry-run', 'execute'])
    p.add_argument('--confirm-db')
    p.add_argument('--manufacture', default='',
                   help='comma-separated internal references whose kit BoM becomes a manufacturing BoM (e.g. FP00009)')
    a = p.parse_args()
    if a.mode == 'execute' and a.confirm_db != a.db:
        sys.exit('execute needs --confirm-db %s' % a.db)
    rows = read_rows(a.xlsx, a.sheet)
    print('rows read: %d, value at sheet cost: %.2f' % (
        len(rows), sum(float(r.split('|')[2]) * float(r.split('|')[3]) for r in rows)))
    code = ACTION.replace('__DRY__', 'True' if a.mode == 'dry-run' else 'False').replace('__DATA__', repr('\n'.join(rows))).replace('__MANUFACTURE__', repr(a.manufacture))
    odoo = Odoo(a.url, a.db)
    info = odoo.login(os.environ['ODOO_LOGIN'], os.environ['ODOO_PASSWORD'])
    if not info.get('is_system'):
        sys.exit('the user must be an administrator')
    model_id = odoo.call('ir.model', 'search', [['model', '=', 'res.company']])[0]
    aid = odoo.call('ir.actions.server', 'create', {
        'name': 'Temporary: load opening stock', 'model_id': model_id, 'state': 'code', 'code': code})
    try:
        res = odoo.call('ir.actions.server', 'run', [aid])
        print(res['params']['message'] if isinstance(res, dict) else res)
    except RuntimeError as e:
        print(e)
    finally:
        odoo.call('ir.actions.server', 'unlink', [aid])


if __name__ == '__main__':
    main()
