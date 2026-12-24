"""Split a bank statement line across several vouchers, and share one voucher across several
lines, at amounts the user typed.

ERPNext's reconcile_vouchers always takes as much as it can from each voucher, one voucher at a
time, so it can't link a line to a ₹5,000 + ₹3,000 + ₹2,000 split the user chose. Here the
amounts are set in a single save of the Bank Transaction: either every part of the line is
linked or none is. A voucher is marked cleared only once bank lines have taken all of it, the
same rule ERPNext uses, so a voucher shared by several lines clears with the last of them.
"""

import frappe
from erpnext.accounts.doctype.bank_transaction.bank_transaction import (
	get_doctypes_for_bank_reconciliation,
	get_related_bank_gl_entries,
	get_total_allocated_amount,
)
from frappe import _
from frappe.utils import cstr, flt, getdate

MAX_VOUCHERS = 200
MAX_PARTS = 50


@frappe.whitelist(methods=["POST"])
def get_voucher_open_amounts(bank_account, vouchers):
	"""For each voucher ({voucher_type, voucher_name}) return how much of what it posted to this
	bank account is not yet linked to any bank line: {voucher_type, voucher_name, amount,
	allocated, open, direction, error}. direction is "in" for money into the bank, "out" for
	money out."""
	vouchers = frappe.parse_json(vouchers) or []
	if not isinstance(vouchers, list):
		frappe.throw(_("vouchers must be a list"))
	if len(vouchers) > MAX_VOUCHERS:
		frappe.throw(_("At most {0} vouchers can be read at once").format(MAX_VOUCHERS))

	frappe.has_permission("Bank Account", "read", bank_account, throw=True)
	gl_account, company = _bank_account_details(bank_account)
	doctypes = set(get_doctypes_for_bank_reconciliation())

	keys = []
	for v in vouchers:
		key = (cstr((v or {}).get("voucher_type")), cstr((v or {}).get("voucher_name")))
		if key[0] and key[1] and key not in keys:
			keys.append(key)

	readable = [k for k in keys if k[0] in doctypes and frappe.has_permission(k[0], "read", doc=k[1])]
	gl = get_related_bank_gl_entries(readable)
	allocations = get_total_allocated_amount(readable)
	signed = _signed_bank_amounts(readable, gl_account)

	result = []
	for key in keys:
		row = {"voucher_type": key[0], "voucher_name": key[1]}
		if key not in readable:
			row["error"] = _("{0} {1} can't be read").format(*key)
			result.append(row)
			continue
		details = frappe.db.get_value(key[0], key[1], ["company", "docstatus"], as_dict=True)
		amount = flt((gl.get(key) or {}).get(gl_account))
		if not details or details.docstatus != 1 or details.company != company or not amount:
			row["error"] = _("{0} {1} did not move money through {2}").format(key[0], key[1], gl_account)
			result.append(row)
			continue
		allocated = flt(((allocations.get(key) or {}).get(gl_account) or {}).get("total"))
		row.update(
			amount=amount,
			allocated=allocated,
			open=max(flt(amount - allocated, 2), 0.0),
			direction="in" if signed.get(key, 0) > 0 else "out",
		)
		result.append(row)
	return result


@frappe.whitelist(methods=["POST"])
def allocate_bank_transaction(bank_transaction, allocations):
	"""Link the bank line to every voucher in allocations ({voucher_type, voucher_name, amount,
	new}) at exactly those amounts. The amounts must add up to what is open on the line, and no
	voucher may be given more than it still has open. new marks a voucher created for this line."""
	bank_transaction = cstr(bank_transaction)
	allocations = frappe.parse_json(allocations) or []
	if not isinstance(allocations, list) or not allocations:
		frappe.throw(_("allocations must be a non-empty list"))
	if len(allocations) > MAX_PARTS:
		frappe.throw(_("A bank line can be split into at most {0} parts").format(MAX_PARTS))
	if not bank_transaction or not frappe.has_permission("Bank Transaction", "write", doc=bank_transaction):
		frappe.throw(_("Not permitted to reconcile {0}").format(bank_transaction), frappe.PermissionError)

	# Locked so two approvals of the same line, or of two lines sharing a voucher, can't both
	# pass the open-amount checks below.
	frappe.db.get_value("Bank Transaction", bank_transaction, "name", for_update=True)
	bt = frappe.get_doc("Bank Transaction", bank_transaction)
	precision = bt.precision("unallocated_amount")
	if bt.docstatus != 1:
		frappe.throw(_("Bank Transaction {0} is not submitted").format(bt.name))
	if flt(bt.unallocated_amount, precision) <= 0:
		frappe.throw(_("Bank Transaction {0} is already fully reconciled").format(bt.name))

	gl_account, company = _bank_account_details(bt.bank_account)
	is_deposit = flt(bt.deposit) > 0
	doctypes = set(get_doctypes_for_bank_reconciliation())
	already_linked = {(p.payment_document, p.payment_entry) for p in bt.payment_entries}

	parts = []
	for a in allocations:
		a = a or {}
		key = (cstr(a.get("voucher_type")), cstr(a.get("voucher_name")))
		amount = flt(a.get("amount"), precision)
		if key[0] not in doctypes:
			frappe.throw(_("{0} cannot be reconciled against a Bank Transaction").format(key[0] or _("(none)")))
		if not key[1]:
			frappe.throw(_("Every part needs a voucher"))
		if amount <= 0:
			frappe.throw(_("{0} {1}: the amount must be more than zero").format(*key))
		if key in already_linked or any(p["key"] == key for p in parts):
			frappe.throw(_("{0} {1} is used twice on this bank line").format(*key))
		if not frappe.has_permission(key[0], "write", doc=key[1]):
			frappe.throw(_("Not permitted to reconcile {0} {1}").format(*key), frappe.PermissionError)
		parts.append({"key": key, "amount": amount, "new": bool(a.get("new"))})

	total = flt(sum(p["amount"] for p in parts), precision)
	open_on_line = flt(bt.unallocated_amount, precision)
	if total != open_on_line:
		frappe.throw(
			_("The parts add up to {0}, but {1} is open on this bank line. They must be equal.").format(
				frappe.format(total, {"fieldtype": "Currency", "options": bt.currency}),
				frappe.format(open_on_line, {"fieldtype": "Currency", "options": bt.currency}),
			)
		)

	keys = [p["key"] for p in parts]
	# Same lock order everywhere, so two lines sharing vouchers can't deadlock each other.
	for key in sorted(keys):
		details = frappe.db.get_value(key[0], key[1], ["company", "docstatus"], as_dict=True, for_update=True)
		if not details:
			frappe.throw(_("{0} {1} not found").format(*key))
		if details.docstatus != 1:
			frappe.throw(_("{0} {1} is not submitted").format(*key))
		if details.company != company:
			frappe.throw(_("{0} {1} belongs to {2}, not {3}").format(key[0], key[1], details.company, company))

	gl = get_related_bank_gl_entries(keys)
	allocated = _locked_allocations(keys)
	signed = _signed_bank_amounts(keys, gl_account)
	for p in parts:
		key = p["key"]
		amount = flt((gl.get(key) or {}).get(gl_account))
		if not amount:
			frappe.throw(_("{0} {1} did not move money through {2}").format(key[0], key[1], gl_account))
		if is_deposit != (signed.get(key, 0) > 0):
			frappe.throw(
				_("{0} {1} is money {2} the bank, but this bank line is money {3}").format(
					key[0],
					key[1],
					_("into") if signed.get(key, 0) > 0 else _("out of"),
					_("coming in") if is_deposit else _("going out"),
				)
			)
		open_amount = flt(amount - flt(((allocated.get(key) or {}).get(gl_account) or {}).get("total")), precision)
		if p["amount"] > open_amount:
			frappe.throw(
				_("Only {0} is still open on {1} {2}; {3} was asked for").format(
					frappe.format(open_amount, {"fieldtype": "Currency", "options": bt.currency}),
					key[0],
					key[1],
					frappe.format(p["amount"], {"fieldtype": "Currency", "options": bt.currency}),
				)
			)

	for p in parts:
		bt.append(
			"payment_entries",
			{
				"payment_document": p["key"][0],
				"payment_entry": p["key"][1],
				# A non-zero amount is kept as it is by ERPNext's allocate_payment_entries
				"allocated_amount": p["amount"],
				"reconciliation_type": "Voucher Created" if p["new"] else "Matched",
			},
		)
	bt.save()

	# Clear each voucher once bank lines have taken everything it posted to the bank.
	allocated = _locked_allocations(keys)
	cleared = []
	for row in bt.payment_entries:
		key = (row.payment_document, row.payment_entry)
		if key not in keys:
			continue
		bank_entries = gl.get(key) or {}
		taken = allocated.get(key) or {}
		if bank_entries and all(
			abs(flt(amount) - flt((taken.get(account) or {}).get("total"))) < 0.005
			for account, amount in bank_entries.items()
		):
			bt.clear_linked_payment_entry(row, clearance_date=(taken.get(gl_account) or {}).get("latest_date") or bt.date)
			cleared.append({"voucher_type": key[0], "voucher_name": key[1]})

	return {
		"bank_transaction": bt.name,
		"status": bt.status,
		"unallocated_amount": bt.unallocated_amount,
		"links": [
			{"voucher_type": r.payment_document, "voucher_name": r.payment_entry, "allocated": r.allocated_amount}
			for r in bt.payment_entries
		],
		"cleared": cleared,
	}


def _bank_account_details(bank_account):
	details = frappe.db.get_value("Bank Account", bank_account, ["account", "company"], as_dict=True)
	if not details or not details.account:
		frappe.throw(_("Bank Account {0} has no ledger account").format(bank_account))
	return details.account, details.company


def _locked_allocations(keys):
	"""What submitted bank lines have taken from each voucher, per bank ledger account, with the
	latest such line's date: the shape of ERPNext's get_total_allocated_amount.

	A locking read, so it sees lines another request committed after this transaction's first
	read. With the vouchers already locked FOR UPDATE, two lines sharing a voucher are checked
	one after the other against what the other actually took."""
	if not keys:
		return {}
	rows = frappe.db.sql(
		"""
		SELECT btp.payment_document, btp.payment_entry, btp.allocated_amount, bt.date, ba.account AS gl_account
		FROM `tabBank Transaction Payments` btp
		JOIN `tabBank Transaction` bt ON bt.name = btp.parent
		JOIN `tabBank Account` ba ON ba.name = bt.bank_account
		WHERE (btp.payment_document, btp.payment_entry) IN %(keys)s AND bt.docstatus = 1
		LOCK IN SHARE MODE
		""",
		{"keys": keys},
		as_dict=True,
	)
	result = {}
	for r in rows:
		entry = result.setdefault((r.payment_document, r.payment_entry), {}).setdefault(
			r.gl_account, {"total": 0.0, "latest_date": None}
		)
		entry["total"] = flt(entry["total"] + flt(r.allocated_amount), 9)
		if r.date and (entry["latest_date"] is None or getdate(r.date) > entry["latest_date"]):
			entry["latest_date"] = getdate(r.date)
	return result


def _signed_bank_amounts(keys, gl_account):
	"""Money into the bank account (positive) or out of it (negative), per voucher."""
	if not keys:
		return {}
	rows = frappe.db.sql(
		"""
		SELECT voucher_type, voucher_no,
			SUM(debit_in_account_currency - credit_in_account_currency) AS amount
		FROM `tabGL Entry`
		WHERE account = %(account)s AND is_cancelled = 0 AND (voucher_type, voucher_no) IN %(keys)s
		GROUP BY voucher_type, voucher_no
		""",
		{"account": gl_account, "keys": keys},
		as_dict=True,
	)
	return {(r.voucher_type, r.voucher_no): flt(r.amount) for r in rows}
