# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Stores Manager leg of the procurement flow.

Once the Principal approves a Material Request it lands with the Stores Manager, who
decides per line how much can be issued from stock and how much has to be bought. This
module supplies the two things that decision needs: the live stock picture, and a
Material Issue mapper.

Why a mapper of our own rather than erpnext's `make_stock_entry`: that one does
`target.purpose = source.material_request_type` and then
`target.stock_entry_type = target.purpose` (material_request.py:776-790). These requests
are raised as `Purchase`, so it would produce `stock_entry_type = "Purchase"` -- not a
valid Stock Entry purpose -- and fail validation.

Keeping the requests as `Purchase` is deliberate. `MaterialRequest.update_completed_qty`
returns early for that type, so the Stock Entry rows this creates cannot fight the
Purchase Order raised through the indent, which writes the same `ordered_qty` column via
Purchase Order's `status_updater`. With type `Material Issue` both would write it and a
split line (some issued, some ordered) would flip between the two figures.
`StockEntry.validate_with_material_request` only checks `item_code`, never the request's
type, so a Material Issue against a Purchase request is perfectly legal.
"""

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, nowdate, nowtime

MATERIAL_ISSUE = "Material Issue"
MATERIAL_RECEIPT = "Material Receipt"


def _consumed_stock_qty(child_doctype, qty_field, material_request_item):
	"""Stock-UOM quantity already committed against one request row.

	Drafts count for indents but not for issues: a draft Purchase Indent is a live claim
	on the shortage that the Stores Manager should not indent twice, whereas an unsubmitted
	Stock Entry has moved nothing.
	"""
	child = frappe.qb.DocType(child_doctype)
	docstatus_filter = child.docstatus == 1 if child_doctype == "Stock Entry Detail" else child.docstatus < 2

	result = (
		frappe.qb.from_(child)
		.select(Sum(qty_field(child)))
		.where((child.material_request_item == material_request_item) & docstatus_filter)
		.run()
	)
	return flt(result[0][0]) if result and result[0] else 0.0


def _available_stock_qty(row):
	"""Live stock at the warehouse the row names, in stock UOM."""
	return flt(
		frappe.db.get_value(
			"Bin", {"item_code": row.item_code, "warehouse": row.warehouse}, "actual_qty"
		)
	)


def _indent_row_by_order_row(indent_rows):
	"""Submitted Purchase Order rows that buy against the given indent rows.

	An order row names its indent row directly only when it was raised straight from the
	indent. Through a quotation the link stays behind on the earlier rows: a Supplier
	Quotation row keeps erpnext's `request_for_quotation_item`, an order row its
	`supplier_quotation_item`, and the vendor's quotation does not carry the indent fields
	forward. So the indent row is taken from whichever of the order row, its quotation
	row or that quotation's RFQ row has it, in that order.
	"""
	po_item = frappe.qb.DocType("Purchase Order Item")
	sq_item = frappe.qb.DocType("Supplier Quotation Item")
	rfq_item = frappe.qb.DocType("Request for Quotation Item")

	rows = (
		frappe.qb.from_(po_item)
		.left_join(sq_item)
		.on(po_item.supplier_quotation_item == sq_item.name)
		.left_join(rfq_item)
		.on(sq_item.request_for_quotation_item == rfq_item.name)
		.select(
			po_item.name,
			po_item.purchase_indent_item,
			sq_item.purchase_indent_item,
			rfq_item.purchase_indent_item,
		)
		.where(
			(po_item.docstatus == 1)
			& (
				po_item.purchase_indent_item.isin(indent_rows)
				| sq_item.purchase_indent_item.isin(indent_rows)
				| rfq_item.purchase_indent_item.isin(indent_rows)
			)
		)
		.run()
	)

	wanted = set(indent_rows)
	by_order_row = {}
	for order_row, *candidates in rows:
		indent_row = next((c for c in candidates if c), None)
		if indent_row in wanted:
			by_order_row[order_row] = indent_row
	return by_order_row


def _received_stock_qty_by_indent_row(indent_rows):
	"""Stock-UOM quantity taken into stock against each Purchase Indent row.

	Receipt rows carry no link to the indent, only to the Purchase Order row
	(`purchase_order_item`; `po_detail` on an invoice), so this goes through the order
	row (see `_indent_row_by_order_row`). A Purchase Invoice that updates stock receives
	goods the same way a Purchase Receipt does, so it counts too; one that does not is
	only a bill. Returns carry a negative `stock_qty` and net off.
	"""
	if not indent_rows:
		return {}

	# A local purchase receives against the indent row directly (local_purchase.py).
	from possibleworks.finance.local_purchase import received_qty_by_indent_row

	received = dict(received_qty_by_indent_row(indent_rows))

	by_order_row = _indent_row_by_order_row(indent_rows)
	if not by_order_row:
		return received
	order_rows = list(by_order_row)

	pr_item = frappe.qb.DocType("Purchase Receipt Item")
	pi_item = frappe.qb.DocType("Purchase Invoice Item")
	invoice = frappe.qb.DocType("Purchase Invoice")

	by_receipt = (
		frappe.qb.from_(pr_item)
		.select(pr_item.purchase_order_item, Sum(pr_item.stock_qty))
		.where(pr_item.purchase_order_item.isin(order_rows) & (pr_item.docstatus == 1))
		.groupby(pr_item.purchase_order_item)
		.run()
	)
	by_invoice = (
		frappe.qb.from_(pi_item)
		.join(invoice)
		.on(pi_item.parent == invoice.name)
		.select(pi_item.po_detail, Sum(pi_item.stock_qty))
		.where(
			pi_item.po_detail.isin(order_rows)
			& (invoice.docstatus == 1)
			& (invoice.update_stock == 1)
		)
		.groupby(pi_item.po_detail)
		.run()
	)

	for order_row, qty in (*by_receipt, *by_invoice):
		indent_row = by_order_row[order_row]
		received[indent_row] = received.get(indent_row, 0.0) + flt(qty)
	return received


def _pending_indent_stock_qty_by_request_row(request_rows):
	"""What indents have claimed on each request row but not yet received, in stock UOM.

	An indent is a claim on the shortage only until its goods arrive. Once they are in
	the store they are stock this request is owed, so they stop counting against it --
	otherwise a fully indented line could never be issued, however much was received.
	Capped per indent row, so an over-delivery on one indent cannot release another
	indent's claim. Drafts count (as in `_consumed_stock_qty`) and have received nothing.
	"""
	indent_item = frappe.qb.DocType("Purchase Indent Item")
	rows = (
		frappe.qb.from_(indent_item)
		.select(indent_item.name, indent_item.material_request_item, indent_item.stock_qty)
		.where(indent_item.material_request_item.isin(request_rows) & (indent_item.docstatus < 2))
		.run()
	)
	received = _received_stock_qty_by_indent_row([name for name, _request_row, _qty in rows])

	pending = {}
	for name, request_row, qty in rows:
		pending[request_row] = pending.get(request_row, 0.0) + max(flt(qty) - flt(received.get(name)), 0.0)
	return pending


def _pending_indent_stock_qty(material_request_item):
	return _pending_indent_stock_qty_by_request_row([material_request_item]).get(material_request_item, 0.0)


def _outstanding_stock_qty(row):
	"""What is still uncovered on a request row, in stock UOM.

	Derived from actual Stock Entry and Purchase Indent consumption rather than the row's
	`ordered_qty`. That column is inert here by design: these requests are `Purchase`
	type, for which `MaterialRequest.update_completed_qty` returns early, so it never
	reflects an issue. Reading it would report a covered line as fully outstanding.

	Only the part of an indent still awaiting delivery is held back (see
	`_pending_indent_stock_qty`); what it has received is owed to the requester again and
	becomes issuable as the store's stock allows.
	"""
	issued = _consumed_stock_qty("Stock Entry Detail", lambda c: c.transfer_qty, row.name)
	pending_indent = _pending_indent_stock_qty(row.name)
	return max(flt(row.stock_qty) - issued - pending_indent, 0.0)


def _stock_lines_by_request(filters):
	"""Stock item lines of the submitted requests the user may see, newest request first.

	Each line carries `outstanding` and `available`, the figures `_outstanding_stock_qty` and
	`_available_stock_qty` give for one row, read here for all rows at once so a picker does
	not run several queries per line.
	"""
	requests = frappe.get_list(
		"Material Request",
		filters={"docstatus": 1, "status": ["not in", ["Stopped", "Cancelled"]], **filters},
		order_by="transaction_date desc, creation desc",
		limit_page_length=0,
		pluck="name",
	)
	if not requests:
		return {}

	request_item = frappe.qb.DocType("Material Request Item")
	item = frappe.qb.DocType("Item")
	lines = (
		frappe.qb.from_(request_item)
		.join(item)
		.on(request_item.item_code == item.name)
		.select(
			request_item.name,
			request_item.parent,
			request_item.item_code,
			request_item.warehouse,
			request_item.stock_qty,
		)
		.where(request_item.parent.isin(requests) & (item.is_stock_item == 1))
		.run(as_dict=True)
	)
	if not lines:
		return {}
	names = [line.name for line in lines]

	entry_item = frappe.qb.DocType("Stock Entry Detail")
	issued = dict(
		frappe.qb.from_(entry_item)
		.select(entry_item.material_request_item, Sum(entry_item.transfer_qty))
		.where(entry_item.material_request_item.isin(names) & (entry_item.docstatus == 1))
		.groupby(entry_item.material_request_item)
		.run()
	)
	pending_indent = _pending_indent_stock_qty_by_request_row(names)

	bin_ = frappe.qb.DocType("Bin")
	stock = {
		(item_code, warehouse): flt(qty)
		for item_code, warehouse, qty in frappe.qb.from_(bin_)
		.select(bin_.item_code, bin_.warehouse, bin_.actual_qty)
		.where(bin_.item_code.isin(list({line.item_code for line in lines})))
		.run()
	}

	by_request = {name: [] for name in requests}
	for line in lines:
		line.outstanding = max(
			flt(line.stock_qty) - flt(issued.get(line.name)) - flt(pending_indent.get(line.name)), 0.0
		)
		line.available = stock.get((line.item_code, line.warehouse), 0.0)
		by_request[line.parent].append(line)
	return by_request


def search_page(names, txt, start, page_len):
	"""One page of a search method's results, matched on the document name."""
	txt = (txt or "").lower()
	matches = [name for name in names if txt in name.lower()]
	return [{"name": name} for name in matches[cint(start) : cint(start) + cint(page_len)]]


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_issuable_material_requests(doctype, txt, searchfield, start, page_len, filters):
	"""Requests with at least one line that stock can cover now, so `make_material_issue`
	never answers "No Stock to Issue" for one the picker offered."""
	requests = _stock_lines_by_request({"company": filters.get("company")} if filters.get("company") else {})
	issuable = [
		name
		for name, lines in requests.items()
		if any(min(line.available, line.outstanding) > 0 for line in lines)
	]
	return search_page(issuable, txt, start, page_len)


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_receivable_material_requests(doctype, txt, searchfield, start, page_len, filters):
	"""Purchase requests with a shortage left to receive, so `make_material_receipt` never
	answers "Nothing to Receive" for one the picker offered."""
	conditions = {"material_request_type": "Purchase"}
	if filters.get("company"):
		conditions["company"] = filters.get("company")
	receivable = [
		name
		for name, lines in _stock_lines_by_request(conditions).items()
		if any(line.outstanding - line.available > 0 for line in lines)
	]
	return search_page(receivable, txt, start, page_len)


@frappe.whitelist()
def get_material_request_stock_position(material_request):
	"""Per-line requested / available / issuable / shortage for one Material Request.

	All arithmetic is done in stock UOM -- `Bin.actual_qty`, `Stock Entry Detail.transfer_qty`
	and `Purchase Indent Item.stock_qty` are all stock-UOM figures, while the row's own
	`qty` is in its transaction UOM. The issuable and shortage numbers are converted back
	to the row's UOM on the way out, because that is what the card displays and what the
	mappers expect in `qty_overrides`.

	Live from `Bin` on purpose: `Material Request Item.actual_qty` is a snapshot written
	when the row was entered and is routinely stale by the time stores sees it.
	"""
	request = frappe.get_doc("Material Request", material_request)
	request.check_permission("read")

	lines = []
	for row in request.items:
		factor = flt(row.conversion_factor) or 1.0

		available = _available_stock_qty(row)
		issued = _consumed_stock_qty("Stock Entry Detail", lambda c: c.transfer_qty, row.name)
		indented = _consumed_stock_qty("Purchase Indent Item", lambda c: c.stock_qty, row.name)

		outstanding = _outstanding_stock_qty(row)
		issuable = max(min(available, outstanding), 0.0)
		shortage = max(outstanding - available, 0.0)

		lines.append(
			{
				"idx": row.idx,
				"material_request_item": row.name,
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"warehouse": row.warehouse,
				"uom": row.uom,
				"stock_uom": row.stock_uom,
				"conversion_factor": factor,
				"schedule_date": row.schedule_date,
				"rate": flt(row.rate),
				# Display figures, in the row's own UOM.
				"requested_qty": flt(row.qty),
				"available_qty": available / factor,
				"issued_qty": issued / factor,
				"indented_qty": indented / factor,
				"outstanding_qty": outstanding / factor,
				"issuable_qty": issuable / factor,
				"shortage_qty": shortage / factor,
			}
		)

	return {
		"material_request": request.name,
		"company": request.company,
		"workflow_state": request.get("workflow_state"),
		"transaction_date": request.transaction_date,
		"schedule_date": request.schedule_date,
		"requested_by": request.get("custom_requested_by") or request.owner,
		"department": request.get("custom_department"),
		"purpose_note": request.get("custom_purpose_note"),
		"items": lines,
		"has_shortage": any(line["shortage_qty"] > 0 for line in lines),
		"has_issuable": any(line["issuable_qty"] > 0 for line in lines),
	}


@frappe.whitelist()
def make_material_issue(source_name, target_doc=None, args=None):
	"""Material Request -> Stock Entry (Material Issue).

	`args["qty_overrides"]` maps a Material Request Item name to the quantity to issue,
	in that row's UOM -- the Stores Manager card sends what stock can actually cover. With
	no override a row falls back to its outstanding quantity, matching erpnext's own
	mapper.
	"""
	args = frappe.parse_json(args) if args else {}
	qty_overrides = args.get("qty_overrides") or {}
	filtered_children = args.get("filtered_children") or []

	def issue_qty(source_row):
		"""How much to issue for a row, in that row's UOM.

		With no override this is what stock can actually cover of what is still
		uncovered -- the same figure `get_material_request_stock_position` reports as
		`issuable_qty`, so the card and a direct call can never disagree.
		"""
		factor = flt(source_row.conversion_factor) or 1.0
		if source_row.name in qty_overrides:
			return flt(qty_overrides[source_row.name])
		issuable = min(_available_stock_qty(source_row), _outstanding_stock_qty(source_row))
		return max(issuable, 0.0) / factor

	def select_item(source_row):
		# A row stock cannot cover at all is dropped rather than issued at qty 0, which
		# Stock Entry would reject anyway.
		if issue_qty(source_row) <= 0:
			return False
		return source_row.name in filtered_children if filtered_children else True

	def update_item(source_row, target_row, source_parent):
		factor = flt(source_row.conversion_factor) or 1.0
		target_row.qty = issue_qty(source_row)
		target_row.conversion_factor = factor
		target_row.transfer_qty = target_row.qty * factor
		# Issuing moves stock OUT of the store the request names, so it is the source
		# warehouse here. Only a transfer or a receipt would populate t_warehouse.
		target_row.s_warehouse = source_row.warehouse
		target_row.t_warehouse = None

	def postprocess(source, target):
		target.purpose = MATERIAL_ISSUE
		target.stock_entry_type = MATERIAL_ISSUE
		target.from_warehouse = source.set_warehouse
		target.to_warehouse = None

		# Load-bearing, not defensive. The client hands `map_docs` a partial target doc
		# built from its form config, which carries `posting_date` but no `posting_time`
		# -- and `frappe.get_doc` on a dict applies no field defaults, so it stays None.
		# `set_actual_qty` below feeds both into `get_combine_datetime`
		# (stock/utils.py:248), which then raises
		# "combine() argument 2 must be datetime.time, not None". The mapper has to
		# return a valid document whatever partial target it is handed.
		if not target.posting_date:
			target.posting_date = nowdate()
		if not target.posting_time:
			target.posting_time = nowtime()

		if not target.items:
			frappe.throw(
				_("Nothing on {0} can be issued from stock right now.").format(
					frappe.utils.get_link_to_form("Material Request", source.name)
				),
				title=_("No Stock to Issue"),
			)

		target.set_transfer_qty()
		target.set_actual_qty()
		target.calculate_rate_and_amount(raise_error_if_no_rate=False)

	return get_mapped_doc(
		"Material Request",
		source_name,
		{
			"Material Request": {
				"doctype": "Stock Entry",
				"validation": {"docstatus": ["=", 1]},
			},
			"Material Request Item": {
				"doctype": "Stock Entry Detail",
				"field_map": {
					"name": "material_request_item",
					"parent": "material_request",
					"uom": "uom",
				},
				"postprocess": update_item,
				"condition": select_item,
			},
		},
		target_doc,
		postprocess,
	)


@frappe.whitelist()
def make_material_receipt(source_name, target_doc=None, args=None):
	"""Material Request -> Stock Entry (Material Receipt).

	The Stores Manager's other option for a line stock cannot cover: receipt the
	shortage straight into stock (e.g. it is already on hand elsewhere) instead of
	raising a Purchase Indent for it. `args["qty_overrides"]` maps a Material Request
	Item name to the quantity to receipt, in that row's UOM -- the card sends the same
	shortage figure it offers `make_purchase_indent`, so a line is covered by one path
	or the other, never silently by both.
	"""
	args = frappe.parse_json(args) if args else {}
	qty_overrides = args.get("qty_overrides") or {}
	filtered_children = args.get("filtered_children") or []

	def receipt_qty(source_row):
		"""How much to receipt for a row, in that row's UOM.

		With no override this is the shortage -- what stock cannot presently cover --
		the same figure `get_material_request_stock_position` reports as
		`shortage_qty`, so the card and a direct call can never disagree.
		"""
		factor = flt(source_row.conversion_factor) or 1.0
		if source_row.name in qty_overrides:
			return flt(qty_overrides[source_row.name])
		outstanding = _outstanding_stock_qty(source_row)
		available = _available_stock_qty(source_row)
		return max(outstanding - available, 0.0) / factor

	def select_item(source_row):
		# Services cannot be taken into stock; Stock Entry refuses the whole receipt over one.
		if not frappe.get_cached_value("Item", source_row.item_code, "is_stock_item"):
			return False
		if receipt_qty(source_row) <= 0:
			return False
		return source_row.name in filtered_children if filtered_children else True

	def update_item(source_row, target_row, source_parent):
		factor = flt(source_row.conversion_factor) or 1.0
		target_row.qty = receipt_qty(source_row)
		target_row.conversion_factor = factor
		target_row.transfer_qty = target_row.qty * factor
		target_row.s_warehouse = None
		target_row.t_warehouse = source_row.warehouse

	def postprocess(source, target):
		target.purpose = MATERIAL_RECEIPT
		target.stock_entry_type = MATERIAL_RECEIPT
		target.from_warehouse = None
		target.to_warehouse = source.set_warehouse

		if not target.posting_date:
			target.posting_date = nowdate()
		if not target.posting_time:
			target.posting_time = nowtime()

		if not target.items:
			frappe.throw(
				_("Nothing on {0} needs to be received right now.").format(
					frappe.utils.get_link_to_form("Material Request", source.name)
				),
				title=_("Nothing to Receive"),
			)

		target.set_transfer_qty()
		target.set_actual_qty()
		target.calculate_rate_and_amount(raise_error_if_no_rate=False)

		# The receipt form shows the rate per unit of the row's UOM (local_purchase.py).
		if frappe.get_meta("Stock Entry Detail").has_field("custom_rate"):
			for row in target.items:
				if not flt(row.get("custom_rate")):
					row.custom_rate = flt(row.basic_rate) * (flt(row.conversion_factor) or 1.0)
				row.custom_amount = flt(row.qty) * flt(row.custom_rate)

	return get_mapped_doc(
		"Material Request",
		source_name,
		{
			"Material Request": {
				"doctype": "Stock Entry",
				"validation": {"docstatus": ["=", 1]},
			},
			"Material Request Item": {
				"doctype": "Stock Entry Detail",
				"field_map": {
					"name": "material_request_item",
					"parent": "material_request",
					"uom": "uom",
				},
				"postprocess": update_item,
				"condition": select_item,
			},
		},
		target_doc,
		postprocess,
	)


# --------------------------------------------------------------------------- payment leg
#
# The chain a purchase actually travels is
#   Material Request -> Purchase Indent -> Purchase Order -> Purchase Receipt
#                    -> Purchase Invoice -> Payment Entry
# and only at the end of it are the goods both in the store and paid for. The Stores
# Manager is then the one who still owes the original requester their items, so the
# Payment Entry is where the request finally closes -- by issuing what was asked for.
#
# The issue is mapped from the MATERIAL REQUEST, not from the payment: a Payment Entry
# carries money, not items, and the request is the only document in the chain that knows
# what is still outstanding. Reusing `make_material_issue` also means the quantities come
# out of the same live-stock calculation the Stores Manager card uses, so the two can
# never disagree.


def _payment_reference_names(payment_entry, reference_doctype):
	"""Names of one reference doctype on a Payment Entry, in row order."""
	rows = frappe.get_all(
		"Payment Entry Reference",
		filters={"parent": payment_entry, "reference_doctype": reference_doctype},
		fields=["reference_name"],
		order_by="idx",
	)
	names = []
	for row in rows:
		if row["reference_name"] and row["reference_name"] not in names:
			names.append(row["reference_name"])
	return names


def _child_links(child_doctype, parents, fieldname):
	"""Distinct non-empty values of one field across several parents' child rows."""
	if not parents:
		return []
	rows = frappe.get_all(
		child_doctype,
		filters={"parent": ["in", parents], fieldname: ["is", "set"]},
		fields=[fieldname],
		order_by="parent, idx",
	)
	values = []
	for row in rows:
		value = row[fieldname]
		if value and value not in values:
			values.append(value)
	return values


def _material_requests_behind_payment(payment_entry):
	"""Walk a Payment Entry back to the Material Request(s) that started it.

	Payment Entry -> Purchase Invoice -> Purchase Receipt -> Material Request, which is
	all standard erpnext link fields. The Purchase Order route is tried as well because a
	Purchase Invoice can be raised straight off the order with no receipt in between, and
	from an order the request is reachable either directly (erpnext's own
	`material_request` on the order line) or through our Purchase Indent.

	Returns the receipts alongside the requests so a caller can fall back to what
	physically arrived when no request is in the chain -- a Purchase Order raised on its
	own, with nobody having requested anything.
	"""
	invoices = _payment_reference_names(payment_entry, "Purchase Invoice")
	receipts = _child_links("Purchase Invoice Item", invoices, "purchase_receipt")
	orders = _child_links("Purchase Invoice Item", invoices, "purchase_order")

	requests = _child_links("Purchase Receipt Item", receipts, "material_request")
	if not requests:
		requests = _child_links("Purchase Order Item", orders, "material_request")
	if not requests:
		indents = _child_links("Purchase Order Item", orders, "purchase_indent")
		requests = _child_links("Purchase Indent Item", indents, "material_request")

	return requests, receipts


def _unissued_stock_qty(row):
	"""What a request row still owes its requester, in stock UOM.

	Deliberately NOT `_outstanding_stock_qty`. That one also holds back whatever an
	indent has claimed but not yet received, which is right while the claim is pending --
	it stops the Stores Manager indenting or issuing the same shortage twice. By the time
	a payment has been made, though, that claim has been fulfilled -- the indent became a
	Purchase Order and the goods were bought -- so nothing is held back here.

	Only issues are subtracted, so a line part-issued from existing stock at approval
	time correctly owes just the remainder.
	"""
	issued = _consumed_stock_qty("Stock Entry Detail", lambda c: c.transfer_qty, row.name)
	return max(flt(row.stock_qty) - issued, 0.0)


def _material_issue_for_requests(requests, target_doc=None):
	"""Build one Material Issue covering every request behind a payment.

	One Stock Entry rather than one per request: a payment settles invoices that can draw
	on several requests, and the store issues the goods once. Rows carry their
	`material_request` / `material_request_item` back-links so
	`StockEntry.validate_with_material_request` is satisfied and the request's own
	consumption arithmetic sees the issue.

	Quantities come from the same `_available_stock_qty` / `_consumed_stock_qty`
	primitives the Stores Manager card uses, so the two can never report different stock.
	"""
	target = frappe.get_doc(frappe.parse_json(target_doc)) if target_doc else frappe.new_doc("Stock Entry")
	target.purpose = MATERIAL_ISSUE
	target.stock_entry_type = MATERIAL_ISSUE

	company = None
	for request_name in requests:
		request = frappe.get_doc("Material Request", request_name)
		if request.docstatus != 1:
			continue
		company = company or request.company
		for row in request.items:
			factor = flt(row.conversion_factor) or 1.0
			issuable = min(_available_stock_qty(row), _unissued_stock_qty(row))
			if issuable <= 0:
				continue
			target.append("items", {
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"qty": issuable / factor,
				"uom": row.uom,
				"stock_uom": row.stock_uom,
				"conversion_factor": factor,
				# Issuing moves stock OUT of the store the request names.
				"s_warehouse": row.warehouse,
				"t_warehouse": None,
				"material_request": request_name,
				"material_request_item": row.name,
			})

	if not target.get("items"):
		frappe.throw(
			_("Nothing left to issue against {0} -- either it has all been issued already, or the stock is no longer on hand.").format(
				", ".join(requests)
			),
			title=_("Nothing to Issue"),
		)

	_apply_stock_entry_defaults(target, company)
	return target


@frappe.whitelist()
def make_material_issue_from_payment(source_name, target_doc=None, args=None):
	"""Payment Entry -> Stock Entry (Material Issue), via the request that started it."""
	requests, receipts = _material_requests_behind_payment(source_name)

	if requests:
		return _material_issue_for_requests(requests, target_doc)

	if receipts:
		return _material_issue_from_receipts(receipts, target_doc)

	frappe.throw(
		_("Nothing to issue for Payment Entry {0}: no Purchase Receipt or Material Request is linked to the invoices it settles.").format(
			source_name
		)
	)


def _apply_stock_entry_defaults(target, company=None):
	"""Fill what a hand-built Stock Entry needs before its own validation runs.

	Same trap as `make_material_issue`: the client hands over a partial target doc and
	`frappe.get_doc` on a dict applies no field defaults, so posting_date/posting_time
	stay None and `set_actual_qty` raises out of `get_combine_datetime`.
	"""
	if not target.posting_date:
		target.posting_date = nowdate()
	if not target.posting_time:
		target.posting_time = nowtime()
	if not target.company and company:
		target.company = company

	# The rows carry s_warehouse, which is what actually posts, but the form also shows a
	# header "Source Warehouse" and erpnext's own mappers fill it. Left blank it reads as
	# a half-built document. Only set when every row agrees: a single header value for an
	# issue drawn from two warehouses would be wrong, and blank is the honest answer.
	if not target.from_warehouse:
		sources = set()
		for row in target.get("items") or []:
			sources.add(row.get("s_warehouse"))
		if len(sources) == 1:
			only = sources.pop()
			if only:
				target.from_warehouse = only

	target.set_actual_qty()
	target.calculate_rate_and_amount()


def _material_issue_from_receipts(receipts, target_doc=None):
	"""Fallback: issue what physically arrived, when no request is behind the payment.

	Built directly rather than through `get_mapped_doc` because there is no single source
	document here -- a payment can settle invoices drawn from several receipts, and the
	rows have to be gathered across all of them.
	"""
	target = frappe.get_doc(frappe.parse_json(target_doc)) if target_doc else frappe.new_doc("Stock Entry")
	target.purpose = MATERIAL_ISSUE
	target.stock_entry_type = MATERIAL_ISSUE

	rows = frappe.get_all(
		"Purchase Receipt Item",
		filters={"parent": ["in", receipts], "docstatus": 1},
		fields=["item_code", "item_name", "description", "stock_uom", "uom",
		        "conversion_factor", "stock_qty", "warehouse", "parent"],
		order_by="parent, idx",
	)
	for row in rows:
		if flt(row["stock_qty"]) <= 0:
			continue
		target.append("items", {
			"item_code": row["item_code"],
			"item_name": row["item_name"],
			"description": row["description"],
			# stock_qty, so the issue is in stock UOM and needs no conversion factor of
			# its own -- the receipt's factor applied to the purchase UOM, not this one.
			"qty": flt(row["stock_qty"]),
			"uom": row["stock_uom"],
			"stock_uom": row["stock_uom"],
			"conversion_factor": 1.0,
			"s_warehouse": row["warehouse"],
			"t_warehouse": None,
		})

	if not target.get("items"):
		frappe.throw(_("The receipts behind this payment have no quantity left to issue."))

	_apply_stock_entry_defaults(
		target, frappe.db.get_value("Purchase Receipt", receipts[0], "company")
	)
	return target
