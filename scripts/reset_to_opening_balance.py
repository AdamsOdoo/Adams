#!/usr/bin/env python3
"""Reset an Odoo 19 database to its opening balance.

Deletes every transaction (accounting entries, payments, bank lines, reconciliations,
fixed assets, POS, sales, purchases, manufacturing, inventory moves, on-hand
quantities and lots) and keeps master data and settings. The one entry of the
journal with code OB is kept and set back to draft. Numbering restarts at 1.

The deletion runs inside the database as one temporary server action, so it is a
single transaction: if anything fails, nothing changes. The temporary action is
removed afterwards.

Runbook and the staging run of 2026-12-10: docs/operations/reset-to-opening-balance.md

Usage (credentials come from the environment, never from the command line):

    export ODOO_LOGIN=...  ODOO_PASSWORD=...
    python3 scripts/reset_to_opening_balance.py --url https://<host> --db <db> survey
    python3 scripts/reset_to_opening_balance.py --url https://<host> --db <db> dry-run
    python3 scripts/reset_to_opening_balance.py --url https://<host> --db <db> execute --confirm-db <db>

survey   read-only counts of what would be deleted
dry-run  runs the full deletion, reports, then rolls everything back
execute  runs it for real (take a backup first on production)
"""
import argparse
import json
import os
import sys

import requests

OB_JOURNAL_CODE = "OB"

# Server action body. Runs in Odoo's safe_eval: env, UserError and log are available.
ACTION = r'''
DRY = __DRY__
OB_CODE = __OB_CODE__
rep = []
company_locks = env['res.company'].search([]).read(['fiscalyear_lock_date', 'tax_lock_date', 'sale_lock_date', 'purchase_lock_date', 'hard_lock_date'])
for c in company_locks:
    if any(c[k] for k in c if k != 'id'):
        raise UserError('safety stop: a lock date is set on company %s; clear it first' % c['id'])
ob_moves = env['account.move'].search([('journal_id.code', '=', OB_CODE), ('state', '!=', 'cancel')])
if len(ob_moves) != 1:
    raise UserError('safety stop: expected exactly one entry in journal %s, found %s' % (OB_CODE, len(ob_moves)))
ob = ob_moves
if ob.inalterable_hash:
    raise UserError('safety stop: the opening entry is hash-locked and cannot be reset to draft')
OB_ID = ob.id
targets = ['account_partial_reconcile', 'account_full_reconcile', 'pos_payment', 'pos_order_line', 'pos_order',
           'account_payment', 'account_bank_statement_line', 'account_bank_statement', 'account_move_line',
           'account_move', 'account_asset', 'pos_session', 'stock_valuation_adjustment_lines',
           'stock_landed_cost_lines', 'stock_landed_cost', 'stock_scrap', 'mrp_unbuild', 'stock_move_line',
           'stock_quant', 'stock_move', 'stock_picking', 'mrp_workorder', 'mrp_production', 'sale_order_line',
           'sale_order', 'purchase_order_line', 'purchase_order', 'stock_lot', 'stock_package', 'stock_reference']
env.cr.execute("select relname from pg_class where relkind = 'r' and relname = any(%s)", (targets,))
present = set(r[0] for r in env.cr.fetchall())
targets = [t for t in targets if t in present]
where = {'account_move_line': 'move_id <> %d' % OB_ID, 'account_move': 'id <> %d' % OB_ID,
         'account_asset': "state <> 'model'"}

# Snapshot of every link from a kept table into a target table, to report side effects.
env.cr.execute("""select s.relname, a.attname, d.relname, c.confdeltype
 from pg_constraint c join pg_attribute a on a.attrelid = c.conrelid and a.attnum = c.conkey[1]
 join pg_class s on s.oid = c.conrelid join pg_class d on d.oid = c.confrelid
 where c.contype = 'f' and d.relname = any(%s) and not (s.relname = any(%s))""", (targets, targets))
fks = env.cr.fetchall()
def snap():
    d = {}
    for src, col, dst, typ in fks:
        if typ == 'c':
            env.cr.execute('select count(*) from "%s"' % src)
        else:
            env.cr.execute('select count(*) from "%s" where "%s" is not null' % (src, col))
        d[(src, col, dst, typ)] = env.cr.fetchone()[0]
    return d
before = snap()

# 1. Opening entry: undo its matchings, back to draft.
ob_lines = ob.line_ids.filtered(lambda l: l.matched_debit_ids or l.matched_credit_ids)
rep.append('opening entry %s (id %s): lines unmatched %s' % (ob.name, OB_ID, len(ob_lines)))
ob_lines.remove_move_reconcile()
if ob.state == 'posted':
    ob.button_draft()
env.flush_all()

# 2. Delete transactions, children first.
for t in targets:
    env.cr.execute('delete from "%s"%s' % (t, (' where ' + where[t]) if t in where else ''))
    rep.append('deleted %-34s %s' % (t, env.cr.rowcount))
env.invalidate_all()

# 3. Chatter, followers, activities, attachments and Documents files of deleted records.
models = ['account.move', 'account.payment', 'account.bank.statement', 'account.bank.statement.line',
          'account.asset', 'pos.order', 'pos.session', 'stock.landed.cost', 'stock.scrap', 'mrp.unbuild',
          'stock.picking', 'mrp.production', 'mrp.workorder', 'sale.order', 'purchase.order', 'stock.lot',
          'stock.quant', 'stock.move']
models = [m for m in models if m in env]
if 'documents.document' in env:
    docs = env['documents.document'].sudo().with_context(active_test=False).search([('res_model', 'in', models), ('type', '!=', 'folder')])
    orphans = docs.filtered(lambda d: not env[d.res_model].browse(d.res_id).exists())
    n = len(orphans)
    orphans.unlink()
    rep.append('deleted Documents files of deleted records: %s' % n)
env.cr.execute("select 1 from information_schema.columns where table_name = 'documents_document' and column_name = 'attachment_id'")
has_docs = bool(env.cr.fetchone())
att_ids = []
for m in models:
    tab = env[m]._table
    for t2, mcol in (('mail_message', 'model'), ('mail_followers', 'res_model'), ('mail_activity', 'res_model')):
        env.cr.execute('delete from %s where %s = %%s and res_id is not null and res_id not in (select id from "%s")' % (t2, mcol, tab), (m,))
        if env.cr.rowcount:
            rep.append('deleted %s of %s: %s' % (t2, m, env.cr.rowcount))
    q = 'select id from ir_attachment where res_model = %%s and res_id is not null and res_id <> 0 and res_id not in (select id from "%s")' % tab
    if has_docs:
        q += ' and id not in (select attachment_id from documents_document where attachment_id is not null)'
    env.cr.execute(q, (m,))
    att_ids += [r[0] for r in env.cr.fetchall()]
env['ir.attachment'].sudo().browse(att_ids).unlink()
rep.append('deleted attachments of deleted records: %s' % len(att_ids))

# 4. Restart numbering (journal entry numbers restart by themselves).
seqs = env['ir.sequence'].with_context(active_test=False).search([('code', 'in', [
    'sale.order', 'purchase.order', 'mrp.production', 'mrp.unbuild', 'stock.scrap', 'stock.landed.cost',
    'pos.order', 'pos.session', 'stock.lot.serial'])])
seqs |= env['stock.picking.type'].with_context(active_test=False).search([]).mapped('sequence_id')
if 'pos.config' in env:
    pc = env['pos.config'].with_context(active_test=False).search([])
    for f in ('sequence_id', 'sequence_line_id'):
        if f in pc._fields:
            seqs |= pc.mapped(f)
seqs.write({'number_next': 1})
seqs.mapped('date_range_ids').write({'number_next': 1})
rep.append('sequences restarted: %s' % len(seqs))
env.flush_all()

# 5. Side effects on kept tables (expected: only link rows of deleted records).
after = snap()
for k in sorted(before):
    if before[k] != after[k]:
        rep.append('link rows removed %s.%s -> %s: %s -> %s' % (k[0], k[1], k[2], before[k], after[k]))

# 6. Verification.
for t in targets:
    env.cr.execute('select count(*) from "%s"' % t)
    rep.append('left %-34s %s' % (t, env.cr.fetchone()[0]))
ob.invalidate_recordset()
rep.append('opening entry: %s state=%s lines=%s balanced=%s' % (
    ob.name, ob.state, len(ob.line_ids),
    env.company.currency_id.is_zero(sum(ob.line_ids.mapped('debit')) - sum(ob.line_ids.mapped('credit')))))
if DRY:
    raise UserError('DRY RUN (rolled back)\n' + '\n'.join(rep))
log('\n'.join(rep), level='info')
action = {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {'message': '\n'.join(rep), 'sticky': True}}
'''

SURVEY_MODELS = [
    "account.move", "account.move.line", "account.payment", "account.bank.statement.line",
    "account.partial.reconcile", "account.asset", "pos.order", "pos.session", "sale.order",
    "purchase.order", "mrp.production", "mrp.unbuild", "stock.picking", "stock.move",
    "stock.move.line", "stock.quant", "stock.lot", "stock.scrap", "stock.landed.cost",
]


class Odoo:
    def __init__(self, url, db):
        self.url, self.db, self.s = url.rstrip("/"), db, requests.Session()

    def _post(self, path, params):
        r = self.s.post(self.url + path, json={"jsonrpc": "2.0", "method": "call", "params": params}, timeout=900)
        r.raise_for_status()
        d = r.json()
        if "error" in d:
            data = d["error"].get("data") or {}
            raise RuntimeError(data.get("message") or json.dumps(d["error"])[:4000])
        return d["result"]

    def login(self, login, password):
        info = self._post("/web/session/authenticate", {"db": self.db, "login": login, "password": password})
        if not info.get("uid"):
            sys.exit("login failed")
        return info

    def call(self, model, method, *args, **kw):
        return self._post("/web/dataset/call_kw/%s/%s" % (model, method),
                          {"model": model, "method": method, "args": list(args), "kwargs": kw})


def run_action(odoo, dry):
    code = ACTION.replace("__DRY__", "True" if dry else "False").replace("__OB_CODE__", repr(OB_JOURNAL_CODE))
    model_id = odoo.call("ir.model", "search", [["model", "=", "res.company"]])[0]
    aid = odoo.call("ir.actions.server", "create", {
        "name": "Temporary: reset to opening balance", "model_id": model_id, "state": "code", "code": code})
    try:
        res = odoo.call("ir.actions.server", "run", [aid])
        return res["params"]["message"] if isinstance(res, dict) else str(res)
    except RuntimeError as e:
        return str(e)
    finally:
        odoo.call("ir.actions.server", "unlink", [aid])


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", required=True)
    p.add_argument("--db", required=True)
    p.add_argument("mode", choices=["survey", "dry-run", "execute"])
    p.add_argument("--confirm-db", help="must equal --db for execute")
    a = p.parse_args()
    if a.mode == "execute" and a.confirm_db != a.db:
        sys.exit("execute needs --confirm-db %s" % a.db)
    odoo = Odoo(a.url, a.db)
    info = odoo.login(os.environ["ODOO_LOGIN"], os.environ["ODOO_PASSWORD"])
    if not info.get("is_system"):
        sys.exit("the user must be an administrator")
    if a.mode == "survey":
        for m in SURVEY_MODELS:
            try:
                print("%-30s %s" % (m, odoo.call(m, "search_count", [])))
            except RuntimeError:
                print("%-30s (not installed)" % m)
        ob = odoo.call("account.move", "search_read", [["journal_id.code", "=", OB_JOURNAL_CODE]],
                       fields=["name", "date", "state"])
        print("opening entry (kept):", ob)
        return
    print(run_action(odoo, dry=(a.mode == "dry-run")))


if __name__ == "__main__":
    main()
