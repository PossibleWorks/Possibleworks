# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Local purchases (LPV) recorded as a Stock Entry of purpose Material Receipt.

A local purchase has no supplier and no GST, so it stays a Stock Entry, but it carries
what a Purchase Receipt carries: document details, accepted and rejected quantities, a
rate with an additional discount, totals and terms (fields from
patches/v1_23/create_local_purchase_fields).

How the numbers map onto Stock Entry
	custom_rate    the rate entered, per unit of the row's UOM (Purchase Receipt's `rate`)
	custom_amount  qty x custom_rate
	basic_rate     what stock is valued at, per stock UOM: custom_rate less the discount,
	               divided by the conversion factor -- so the stock value is what was paid
	basic_amount   ERPNext's own qty x basic_rate, the row's net amount after discount

Rejected quantity is booked the way Purchase Receipt books it: into the rejected
warehouse, at the accepted rate when Buying Settings "Set Valuation Rate for Rejected
Materials" is on and at zero otherwise. Stock Entry has no rejected quantity of its
own, so each save rebuilds one extra line per rejecting row (`custom_is_rejected_row`).
Those lines move stock only: they carry no request or indent link and stay out of the
totals.

Items can be fetched from a Material Request (stores_action.make_material_receipt) or a
Purchase Indent (make_material_receipt_from_indent below). A receipt against an indent
counts towards the indent's ordered quantity exactly like a Purchase Order does, so the
indent's status, its remaining budget commitment and the Purchase Order mapper all see
it. Submit refuses a receipt that would take a request or indent line past what is left.
"""

from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import Sum
from frappe.utils import flt, get_link_to_form, nowdate, nowtime

MATERIAL_RECEIPT = "Material Receipt"
QTY_TOLERANCE = 0.0001
INDENT_CLOSED_STATUSES = ("Stopped", "Cancelled")


def is_local_purchase(doc):
	return doc.get("purpose") == MATERIAL_RECEIPT or doc.get("stock_entry_type") == MATERIAL_RECEIPT


def _has_lpv_fields():
	return frappe.get_meta("Stock Entry Detail").has_field("custom_is_rejected_row")


def _discount_factor(doc):
	pct = flt(doc.get("custom_additional_discount_percentage"))
	if pct < 0 or pct > 100:
		frappe.throw(_("Additional Discount Percentage must be between 0 and 100."))
	return 1 - pct / 100


def _purchase_rows(doc):
	return [row for row in doc.get("items") or [] if not row.get("custom_is_rejected_row")]


def _value_rejected_stock():
	return bool(frappe.db.get_single_value("Buying Settings", "set_valuation_rate_for_rejected_materials"))


def _apply_rates(doc, factor):
	"""Entered rate -> stock valuation rate, per row. Returns True when any rate moved."""
	changed = False
	for row in _purchase_rows(doc):
		cf = flt(row.conversion_factor) or 1.0
		# A row entered in Frappe Desk, or fetched before the rate was known, carries only
		# ERPNext's own basic_rate. Treat that as the entered rate.
		if not flt(row.get("custom_rate")) and flt(row.basic_rate):
			row.custom_rate = flt(row.basic_rate) * cf
		if flt(row.get("custom_rate")):
			target = flt(row.custom_rate) * factor / cf
			if abs(flt(row.basic_rate) - target) > 1e-9:
				row.basic_rate = target
				changed = True
		row.custom_amount = flt(flt(row.qty) * flt(row.custom_rate), row.precision("custom_amount"))
	return changed


def _rebuild_rejected_rows(doc):
	"""Drop last save's rejected-stock lines and add one per row that rejects something."""
	doc.set("items", [row for row in doc.get("items") or [] if not row.get("custom_is_rejected_row")])
	for idx, row in enumerate(doc.items, start=1):
		row.idx = idx

	valued = _value_rejected_stock()
	for row in list(doc.items):
		rejected = flt(row.get("custom_rejected_qty"))
		if rejected < 0:
			frappe.throw(_("Row #{0}: Rejected Qty cannot be negative.").format(row.idx))
		if not rejected:
			continue

		label = _("Row #{0} ({1})").format(row.idx, row.item_code)
		if not row.get("custom_rejected_warehouse"):
			frappe.throw(_("{0}: Rejected Warehouse is required when Rejected Qty is set.").format(label))
		if row.custom_rejected_warehouse == row.t_warehouse:
			frappe.throw(_("{0}: Rejected Warehouse cannot be the same as the Accepted Warehouse.").format(label))
		has_serial, has_batch = frappe.get_cached_value("Item", row.item_code, ["has_serial_no", "has_batch_no"])
		if has_serial or has_batch:
			frappe.throw(
				_("{0}: Rejected Qty is not supported for serial or batch items. Receive the rejected units on their own line into the rejected warehouse.").format(label)
			)

		cf = flt(row.conversion_factor) or 1.0
		doc.append(
			"items",
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"uom": row.uom,
				"stock_uom": row.stock_uom,
				"conversion_factor": cf,
				"qty": rejected,
				"transfer_qty": rejected * cf,
				"s_warehouse": None,
				"t_warehouse": row.custom_rejected_warehouse,
				"expense_account": row.expense_account,
				"cost_center": row.cost_center,
				"project": row.get("project"),
				"basic_rate": flt(row.basic_rate) if valued else 0.0,
				"allow_zero_valuation_rate": 0 if valued else 1,
				"custom_rate": 0,
				"custom_amount": 0,
				"custom_is_rejected_row": 1,
				"custom_rejected_for_idx": row.idx,
			},
		)


def _sync_rejected_rates(doc):
	"""Valued rejected lines follow their row's final (discounted) rate."""
	if not _value_rejected_stock():
		return False
	rate_by_idx = {row.idx: flt(row.basic_rate) for row in _purchase_rows(doc)}
	changed = False
	for row in doc.get("items") or []:
		if row.get("custom_is_rejected_row"):
			rate = rate_by_idx.get(row.custom_rejected_for_idx, 0.0)
			if abs(flt(row.basic_rate) - rate) > 1e-9:
				row.basic_rate = rate
				changed = True
	return changed


def _set_totals(doc):
	rows = _purchase_rows(doc)
	net_total = sum(flt(row.custom_amount) for row in rows)
	grand_total = sum(flt(row.basic_amount) for row in rows)
	doc.custom_total_qty = sum(flt(row.qty) for row in rows)
	doc.custom_net_total = flt(net_total, doc.precision("custom_net_total"))
	doc.custom_grand_total = flt(grand_total, doc.precision("custom_grand_total"))
	doc.custom_discount_amount = flt(net_total - grand_total, doc.precision("custom_discount_amount"))
	doc.custom_rounded_total = float(Decimal(str(doc.custom_grand_total)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
	if not doc.get("custom_apply_discount_on"):
		doc.custom_apply_discount_on = "Grand Total"


# --------------------------------------------------------------------------- doc events


def before_validate(doc, method=None):
	if not is_local_purchase(doc) or not _has_lpv_fields():
		return
	_apply_rates(doc, _discount_factor(doc))
	_rebuild_rejected_rows(doc)


def validate(doc, method=None):
	"""After ERPNext's own validate: settle rates it filled in, then the totals."""
	if not is_local_purchase(doc) or not _has_lpv_fields():
		return
	changed = _apply_rates(doc, _discount_factor(doc))
	changed = _sync_rejected_rates(doc) or changed
	if changed:
		doc.calculate_rate_and_amount()
	_restore_target_warehouse(doc)
	_set_totals(doc)


def _restore_target_warehouse(doc):
	"""ERPNext clears the header Target Warehouse when item lines go to more than one
	warehouse (`reset_default_field_value`). The rejected-stock lines always do, so judge
	by the accepted lines only: when they all share one warehouse, that is the header."""
	if doc.get("to_warehouse"):
		return
	accepted = {row.t_warehouse for row in _purchase_rows(doc)}
	if len(accepted) == 1 and None not in accepted and "" not in accepted:
		doc.to_warehouse = accepted.pop()


def before_submit(doc, method=None):
	if not is_local_purchase(doc) or not _has_lpv_fields():
		return
	problems = _indent_overreceipts(doc) + _request_overreceipts(doc)
	if problems:
		frappe.throw(
			"<br>".join(problems) + "<br><br>" + _("Receiving more would buy these items twice."),
			title=_("More Than Is Left"),
		)


def on_submit_or_cancel(doc, method=None):
	if not is_local_purchase(doc) or not _has_lpv_fields():
		return
	from possibleworks.finance.purchase_indent_status import update_ordered_qty

	for indent in sorted({row.get("custom_purchase_indent") for row in _purchase_rows(doc)} - {None, ""}):
		update_ordered_qty(indent)


# --------------------------------------------------------------------------- quantities


def received_qty_by_indent_row(indent_rows, exclude_entry=None):
	"""Stock-UOM quantity accepted into stock by submitted local purchases, per indent row."""
	if not indent_rows or not _has_lpv_fields():
		return {}
	sed = frappe.qb.DocType("Stock Entry Detail")
	query = (
		frappe.qb.from_(sed)
		.select(sed.custom_purchase_indent_item, Sum(sed.transfer_qty))
		.where(
			sed.custom_purchase_indent_item.isin(list(indent_rows))
			& (sed.docstatus == 1)
			& (sed.custom_is_rejected_row == 0)
		)
		.groupby(sed.custom_purchase_indent_item)
	)
	if exclude_entry:
		query = query.where(sed.parent != exclude_entry)
	return {row: flt(qty) for row, qty in query.run()}


def received_qty_by_indent(indent, exclude_entry=None):
	if not _has_lpv_fields():
		return {}
	sed = frappe.qb.DocType("Stock Entry Detail")
	query = (
		frappe.qb.from_(sed)
		.select(sed.custom_purchase_indent_item, Sum(sed.transfer_qty))
		.where(
			(sed.custom_purchase_indent == indent)
			& (sed.docstatus == 1)
			& (sed.custom_is_rejected_row == 0)
		)
		.groupby(sed.custom_purchase_indent_item)
	)
	if exclude_entry:
		query = query.where(sed.parent != exclude_entry)
	return {row: flt(qty) for row, qty in query.run()}


def _po_ordered_by_indent_row(indent_rows):
	po_item = frappe.qb.DocType("Purchase Order Item")
	return {
		row: flt(qty)
		for row, qty in (
			frappe.qb.from_(po_item)
			.select(po_item.purchase_indent_item, Sum(po_item.stock_qty))
			.where(po_item.purchase_indent_item.isin(list(indent_rows)) & (po_item.docstatus == 1))
			.groupby(po_item.purchase_indent_item)
			.run()
		)
	}


def _fmt(qty):
	return frappe.format(flt(qty, 3), {"fieldtype": "Float"})


def _claims(doc, link_field):
	claims = {}
	for row in _purchase_rows(doc):
		key = row.get(link_field)
		if key:
			claims.setdefault(key, {"qty": 0.0, "row": row})
			claims[key]["qty"] += flt(row.transfer_qty) or flt(row.qty) * (flt(row.conversion_factor) or 1.0)
	return claims


def _indent_overreceipts(doc):
	claims = _claims(doc, "custom_purchase_indent_item")
	if not claims:
		return []

	indent_rows = {
		r.name: r
		for r in frappe.get_all(
			"Purchase Indent Item",
			filters={"name": ["in", list(claims)]},
			fields=["name", "parent", "stock_qty", "conversion_factor", "item_code"],
		)
	}
	statuses = {
		i.name: i
		for i in frappe.get_all(
			"Purchase Indent",
			filters={"name": ["in", list({r.parent for r in indent_rows.values()})]},
			fields=["name", "status", "docstatus"],
		)
	}
	ordered = _po_ordered_by_indent_row(claims)
	received = received_qty_by_indent_row(claims, exclude_entry=doc.name)

	problems = []
	for key, claim in claims.items():
		row = claim["row"]
		indent_row = indent_rows.get(key)
		if not indent_row:
			problems.append(_("Row #{0}: the Purchase Indent line it was fetched from no longer exists.").format(row.idx))
			continue
		indent = statuses.get(indent_row.parent)
		if not indent or indent.docstatus != 1 or indent.status in INDENT_CLOSED_STATUSES:
			problems.append(
				_("Row #{0}: {1} is {2}.").format(
					row.idx, get_link_to_form("Purchase Indent", indent_row.parent), _(indent.status if indent else "missing")
				)
			)
			continue
		left = flt(indent_row.stock_qty) - ordered.get(key, 0.0) - received.get(key, 0.0)
		if claim["qty"] > left + QTY_TOLERANCE:
			cf = flt(indent_row.conversion_factor) or 1.0
			problems.append(
				_("Row #{0}: {1} from {2} - only {3} is left to receive, this entry receives {4}.").format(
					row.idx,
					frappe.bold(row.item_code),
					get_link_to_form("Purchase Indent", indent_row.parent),
					_fmt(max(left, 0) / cf),
					_fmt(claim["qty"] / cf),
				)
			)
	return problems


def _request_overreceipts(doc):
	from possibleworks.finance.stores_action import _outstanding_stock_qty

	claims = _claims(doc, "material_request_item")
	problems = []
	for key, claim in claims.items():
		row = claim["row"]
		request_row = frappe.db.get_value(
			"Material Request Item",
			key,
			["name", "parent", "stock_qty", "conversion_factor", "item_code", "warehouse"],
			as_dict=True,
		)
		if not request_row:
			continue
		left = _outstanding_stock_qty(request_row)
		if claim["qty"] > left + QTY_TOLERANCE:
			cf = flt(request_row.conversion_factor) or 1.0
			problems.append(
				_("Row #{0}: {1} from {2} - only {3} is left on the request, this entry receives {4}.").format(
					row.idx,
					frappe.bold(row.item_code),
					get_link_to_form("Material Request", request_row.parent),
					_fmt(max(left, 0) / cf),
					_fmt(claim["qty"] / cf),
				)
			)
	return problems


# --------------------------------------------------------------------------- mapper


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_receivable_purchase_indents(doctype, txt, searchfield, start, page_len, filters):
	"""Purchase indents with a stock line left to receive, so make_material_receipt_from_indent
	never answers "Nothing to Receive" for one the picker offered."""
	from possibleworks.finance.stores_action import search_page

	conditions = {
		"docstatus": 1,
		# Indents from before the type was recorded have none
		"material_request_type": ["in", ["Purchase", ""]],
		"status": ["not in", list(INDENT_CLOSED_STATUSES)],
	}
	if filters.get("company"):
		conditions["company"] = filters.get("company")
	indents = frappe.get_list(
		"Purchase Indent",
		filters=conditions,
		order_by="transaction_date desc, creation desc",
		limit_page_length=0,
		pluck="name",
	)
	if not indents:
		return []

	indent_item = frappe.qb.DocType("Purchase Indent Item")
	item = frappe.qb.DocType("Item")
	lines = (
		frappe.qb.from_(indent_item)
		.join(item)
		.on(indent_item.item_code == item.name)
		.select(indent_item.name, indent_item.parent, indent_item.stock_qty)
		.where(indent_item.parent.isin(indents) & (item.is_stock_item == 1))
		.run()
	)
	names = [name for name, _indent, _qty in lines]
	ordered = _po_ordered_by_indent_row(names) if names else {}
	received = received_qty_by_indent_row(names) if names else {}
	receivable = {
		indent
		for name, indent, qty in lines
		if flt(qty) - ordered.get(name, 0.0) - received.get(name, 0.0) > QTY_TOLERANCE
	}
	return search_page([name for name in indents if name in receivable], txt, start, page_len)


@frappe.whitelist()
def make_material_receipt_from_indent(source_name, target_doc=None, args=None):
	"""Purchase Indent -> Stock Entry (Material Receipt): the indent bought locally.

	Brings each stock line's remaining quantity -- the indent quantity less what Purchase
	Orders and earlier local purchases already cover, and less what the form being filled
	already holds from this indent. Service and other non-stock lines cannot be taken into
	stock and are left out.

	Rows are built field by field rather than with `get_mapped_doc`: that copies every
	same-named field, and Purchase Indent shares Work Order, Job Card, BOM and request
	links with Stock Entry that must not ride along onto a receipt.
	"""
	indent = frappe.get_doc("Purchase Indent", source_name)
	indent.check_permission("read")
	if indent.docstatus != 1 or indent.status in INDENT_CLOSED_STATUSES:
		frappe.throw(
			_("{0} is {1}.").format(
				get_link_to_form("Purchase Indent", source_name), _(indent.status or "not submitted")
			)
		)

	if isinstance(target_doc, str):
		target_doc = frappe.parse_json(target_doc)
	if isinstance(target_doc, Document):
		target = target_doc
	elif target_doc:
		target = frappe.get_doc({**target_doc, "doctype": "Stock Entry"})
	else:
		target = frappe.new_doc("Stock Entry")

	already_here = {}
	for row in target.get("items") or []:
		key = row.get("custom_purchase_indent_item")
		if key and not row.get("custom_is_rejected_row"):
			cf = flt(row.get("conversion_factor")) or 1.0
			already_here[key] = already_here.get(key, 0.0) + (
				flt(row.get("transfer_qty")) or flt(row.get("qty")) * cf
			)

	received = received_qty_by_indent(source_name, exclude_entry=target.get("name"))
	ordered = _po_ordered_by_indent_row([row.name for row in indent.items])

	added = 0
	for source_row in indent.items:
		if not frappe.get_cached_value("Item", source_row.item_code, "is_stock_item"):
			continue
		open_qty = (
			flt(source_row.stock_qty)
			- ordered.get(source_row.name, 0.0)
			- received.get(source_row.name, 0.0)
			- already_here.get(source_row.name, 0.0)
		)
		if open_qty <= QTY_TOLERANCE:
			continue

		cf = flt(source_row.conversion_factor) or 1.0
		target.append(
			"items",
			{
				"item_code": source_row.item_code,
				"item_name": source_row.item_name,
				"description": source_row.description,
				"uom": source_row.uom,
				"stock_uom": source_row.stock_uom,
				"conversion_factor": cf,
				"qty": open_qty / cf,
				"transfer_qty": open_qty,
				"s_warehouse": None,
				"t_warehouse": source_row.warehouse or indent.set_warehouse,
				"custom_rate": flt(source_row.rate),
				"basic_rate": flt(source_row.rate) / cf,
				"cost_center": source_row.cost_center,
				"project": source_row.project,
				# The request line stays with the indent, as on a Purchase Order, so the
				# Stores Manager still issues these goods to the requester once in stock.
				# The indent's expense account is its budget head; on a receipt that column
				# is the account credited for the stock, so it is left to the company default.
				"custom_purchase_indent": indent.name,
				"custom_purchase_indent_item": source_row.name,
			},
		)
		added += 1

	if not added:
		frappe.throw(
			_("Nothing on {0} is left to receive.").format(get_link_to_form("Purchase Indent", source_name)),
			title=_("Nothing to Receive"),
		)

	target.company = target.get("company") or indent.company
	target.purpose = MATERIAL_RECEIPT
	target.stock_entry_type = MATERIAL_RECEIPT
	target.from_warehouse = None
	if not target.get("to_warehouse"):
		target.to_warehouse = indent.set_warehouse
	if not target.get("custom_department") and indent.get("department"):
		target.custom_department = indent.department
	if not target.posting_date:
		target.posting_date = nowdate()
	if not target.posting_time:
		target.posting_time = nowtime()

	target.set_transfer_qty()
	target.calculate_rate_and_amount(raise_error_if_no_rate=False)
	return target
