"""Which existing voucher each bank-statement line would be linked to, worked out
before the line is saved as a Bank Transaction.

The statement upload shows this so the user sees the link before approving. It
runs ERPNext's own matching (check_matching, the query behind
get_linked_payments for a saved line) on an unsaved, in-memory Bank Transaction,
then subtracts what earlier bank lines already took from each voucher, exactly as
get_linked_payments does. Only Payment Entries and Journal Entries are returned:
those are the vouchers a statement line is linked to.
"""

import frappe
from erpnext.accounts.doctype.bank_reconciliation_tool.bank_reconciliation_tool import (
	check_matching,
	subtract_allocations,
)
from frappe import _
from frappe.utils import add_days, flt, getdate

DOCUMENT_TYPES = ["payment_entry", "journal_entry"]
# Same window the statement import uses when it links a saved line.
WINDOW_DAYS = 60
MAX_LINES = 500
MAX_CANDIDATES = 10


@frappe.whitelist(methods=["POST"])
def preview_bank_line_matches(bank_account, lines):
	"""For each line ({row_id, date, deposit, withdrawal, reference_number,
	party_type, party}) return {row_id, candidates, error}. A candidate is
	{voucher_type, voucher_name, party_type, party, open_amount, posting_date,
	reference_no, rank, match}; match is "exact" (the voucher's amount equals the
	line) or "remaining" (a same-party voucher whose amount still open equals the
	line, e.g. the last part of a split payment)."""
	lines = frappe.parse_json(lines) or []
	if not isinstance(lines, list):
		frappe.throw(_("lines must be a list"))
	if len(lines) > MAX_LINES:
		frappe.throw(_("At most {0} lines can be matched at once").format(MAX_LINES))

	frappe.has_permission("Bank Account", "read", bank_account, throw=True)
	frappe.has_permission("Bank Transaction", "read", throw=True)

	gl_account, company = frappe.db.get_value("Bank Account", bank_account, ["account", "company"]) or (
		None,
		None,
	)
	if not gl_account:
		frappe.throw(_("Bank Account {0} has no ledger account").format(bank_account))
	currency = frappe.get_cached_value("Account", gl_account, "account_currency")

	return [_line_matches(line or {}, bank_account, gl_account, company, currency) for line in lines]


def _line_matches(line, bank_account, gl_account, company, currency):
	row_id = line.get("row_id")
	deposit = flt(line.get("deposit"), 2)
	withdrawal = flt(line.get("withdrawal"), 2)
	if deposit < 0 or withdrawal < 0 or (deposit > 0) == (withdrawal > 0):
		return {"row_id": row_id, "candidates": [], "error": _("Line needs exactly one of deposit or withdrawal")}
	# getdate("") / getdate(None) return today, so an empty date must be caught first.
	date = None
	if line.get("date"):
		try:
			date = getdate(line.get("date"))
		except Exception:
			date = None
	if not date:
		return {"row_id": row_id, "candidates": [], "error": _("Line has no valid date")}

	amount = deposit or withdrawal
	party_type = line.get("party_type") or None
	party = line.get("party") or None
	if not (party_type and party):
		party_type = party = None

	transaction = frappe.get_doc(
		{
			"doctype": "Bank Transaction",
			"date": date,
			"bank_account": bank_account,
			"company": company,
			"currency": currency,
			"deposit": deposit,
			"withdrawal": withdrawal,
			"unallocated_amount": amount,
			"reference_number": line.get("reference_number") or None,
			"party_type": party_type,
			"party": party,
		}
	)
	from_date, to_date = add_days(date, -WINDOW_DAYS), add_days(date, WINDOW_DAYS)

	candidates = [
		_candidate(v, "exact") for v in _match(transaction, gl_account, company, from_date, to_date, True)
	]

	# ERPNext's exact match compares the voucher's full amount, so the last part of a payment
	# split across several bank lines never matches. With a party, a same-party voucher whose
	# open amount equals the line counts too.
	if party and not any(c["party"] == party for c in candidates):
		seen = {(c["voucher_type"], c["voucher_name"]) for c in candidates}
		for v in _match(transaction, gl_account, company, from_date, to_date, False):
			if (
				v.get("party") == party
				and flt(v.get("paid_amount"), 2) == amount
				and (v.get("doctype"), v.get("name")) not in seen
			):
				candidates.append(_candidate(v, "remaining"))

	candidates = [c for c in candidates if c["open_amount"] > 0]
	candidates.sort(key=lambda c: (-c["rank"], abs((getdate(c["posting_date"]) - date).days) if c["posting_date"] else 10**6))
	return {"row_id": row_id, "candidates": candidates[:MAX_CANDIDATES], "error": None}


def _match(transaction, gl_account, company, from_date, to_date, exact):
	document_types = DOCUMENT_TYPES + (["exact_match"] if exact else [])
	vouchers = check_matching(gl_account, company, transaction, document_types, from_date, to_date)
	return [
		v
		for v in subtract_allocations(gl_account, vouchers)
		if v.get("doctype") in ("Payment Entry", "Journal Entry")
	]


def _candidate(v, match):
	return {
		"voucher_type": v.get("doctype"),
		"voucher_name": v.get("name"),
		"party_type": v.get("party_type") or None,
		"party": v.get("party") or None,
		"open_amount": flt(v.get("paid_amount"), 2),
		"posting_date": str(v.get("posting_date")) if v.get("posting_date") else None,
		"reference_no": v.get("reference_no") or None,
		"rank": int(v.get("rank") or 0),
		"match": match,
	}
