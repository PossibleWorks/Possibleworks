# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.query_builder import Order
from frappe.query_builder.functions import Sum
from frappe.utils import cint, flt, formatdate, get_link_to_form, getdate, nowdate

from erpnext.stock.doctype.item.item import get_item_defaults, get_uom_conv_factor

# Statuses a submitted indent can legitimately hold. `set_status` leaves every one
# of these alone, so the Workflow attached later owns the transitions between them
# without this controller fighting it on each save.
SUBMITTED_STATUSES = frozenset(
	{
		"Pending",
		"Partially Ordered",
		"Partially Received",
		"Ordered",
		"Issued",
		"Transferred",
		"Received",
		"Stopped",
	}
)


class PurchaseIndent(Document):
	"""Material Request, narrowed to purchasing.

	The schema is a generated clone of Material Request minus `material_request_type`
	("Purpose") -- see `_generate_from_material_request.py` alongside this file. Because
	that field is gone, this deliberately does NOT subclass erpnext's BuyingController:
	almost every validation there branches on the purpose, and the tax, currency and
	party machinery it drags along has no meaning for an indent that never names a
	supplier. The few validations that do apply are written out below.

	Deliberately absent: no write-back to the source Material Request (pulling items
	leaves its `% Ordered` and status untouched), and no duplicate-item check -- the
	same item arriving from two different requests is the normal case here, not an error.
	"""

	def validate(self):
		self.set_defaults_on_items()
		self.validate_items()
		self.validate_schedule_dates()
		self.set_total()
		self.set_status()

	def before_submit(self):
		self.validate_not_already_indented()

	def on_cancel(self):
		# `validate` does not run on cancel, and `on_cancel` fires after the row has
		# already been written, so this has to go straight to the column.
		self.db_set("status", "Cancelled")

	def validate_not_already_indented(self):
		"""Refuse to submit request lines another submitted indent already covers.

		The picker and the mapper already leave those lines out; this is the authority
		for everything else -- two drafts raised before either was submitted, a stale
		form, a direct API call. Quantities are compared in stock UOM, per request line,
		so indenting the balance of a part-indented line still works.
		"""
		claimed = {}
		for row in self.items:
			if row.material_request_item:
				claimed[row.material_request_item] = claimed.get(row.material_request_item, 0.0) + flt(
					row.stock_qty
				)
		if not claimed:
			return

		open_qty = open_request_line_qty(list(claimed), exclude_indent=self.name)
		problems = []
		for row in self.items:
			line = row.material_request_item
			if not line or line not in claimed:
				continue
			available = open_qty.get(line, 0.0)
			if claimed[line] > available + QTY_TOLERANCE:
				problems.append(
					_("Row #{0}: {1} from {2} - only {3} is left to indent; {4} is already on {5}.").format(
						row.idx,
						row.item_code,
						get_link_to_form("Material Request", row.material_request),
						_fmt_qty(available, row.conversion_factor),
						_fmt_qty(submitted_indent_qty([line], exclude_indent=self.name).get(line, 0.0), row.conversion_factor),
						", ".join(
							get_link_to_form("Purchase Indent", name)
							for name in submitted_indents_for_lines([line], exclude_indent=self.name)
						)
						or _("stock already issued"),
					)
				)
				claimed.pop(line)

		if problems:
			frappe.throw(
				"<br>".join(problems) + "<br><br>" + _("Indenting these again would order them twice."),
				title=_("Already Indented"),
			)

	def set_defaults_on_items(self):
		"""Fill row blanks from the header, then reflect the rows back up.

		`schedule_date` and `warehouse` are required per row, so without this anyone
		who filled the header once would still have to retype both on every line.
		"""
		for row in self.items:
			if not row.schedule_date:
				row.schedule_date = self.schedule_date
			if not row.warehouse:
				row.warehouse = self.set_warehouse

		# Rows carry their own dates when they arrive from several Material Requests;
		# the header then reports the earliest of them.
		if not self.schedule_date:
			row_dates = [getdate(row.schedule_date) for row in self.items if row.schedule_date]
			if row_dates:
				self.schedule_date = min(row_dates)

	def validate_items(self):
		if not self.items:
			frappe.throw(_("Add at least one item before saving."))

		for row in self.items:
			if flt(row.qty) <= 0:
				frappe.throw(_("Row #{0}: Quantity must be greater than zero.").format(row.idx))

			# `stock_uom` arrives by fetch_from on item_code. Defaulting uom to it keeps
			# the row saveable for anyone who never touches the UOM column, since both
			# uom and conversion_factor are mandatory.
			if not row.uom:
				row.uom = row.stock_uom

			if not flt(row.conversion_factor):
				factor = get_uom_conv_factor(row.uom, row.stock_uom)
				if not factor:
					frappe.throw(
						_(
							"Row #{0}: No conversion is defined from {1} to the stock UOM {2} for item {3}. "
							"Add a UOM Conversion Factor, or enter the factor on the row."
						).format(row.idx, row.uom, row.stock_uom, row.item_code)
					)
				row.conversion_factor = factor

			row.stock_qty = flt(row.qty) * flt(row.conversion_factor)
			row.amount = flt(row.qty) * flt(row.rate)

	def set_total(self):
		"""Roll the item rows' `amount` up to the header.

		The rows keep their own rate and amount -- this is purely the aggregate, and it
		exists because an approval threshold is a decision about the whole indent, and a
		Frappe Workflow transition condition can read a parent field but cannot sum a
		child table. Runs after `validate_items`, which is what sets each row's amount.
		"""
		self.total = sum(flt(row.amount) for row in self.items)

	def validate_schedule_dates(self):
		"""Nothing may be required before the indent that asks for it was raised."""
		transaction_date = getdate(self.transaction_date)

		if self.schedule_date and getdate(self.schedule_date) < transaction_date:
			frappe.throw(
				_("Required By ({0}) cannot be earlier than the Transaction Date ({1}).").format(
					formatdate(self.schedule_date), formatdate(self.transaction_date)
				)
			)

		for row in self.items:
			if row.schedule_date and getdate(row.schedule_date) < transaction_date:
				frappe.throw(
					_(
						"Row #{0}: Required By ({1}) cannot be earlier than the Transaction Date ({2})."
					).format(row.idx, formatdate(row.schedule_date), formatdate(self.transaction_date))
				)

	def set_status(self):
		"""Draft and Cancelled track docstatus; a fresh submission lands on Pending.

		A submitted indent that already carries a meaningful status is left as it is,
		so a Workflow can move it on without this resetting it on every save.
		"""
		if self.docstatus == 0:
			self.status = "Draft"
		elif self.docstatus == 1 and self.status not in SUBMITTED_STATUSES:
			self.status = "Pending"


# The buying documents that can be raised straight off a Material Request. A row in one
# of these whose `purchase_indent` is blank means someone went direct, bypassing the
# indent -- and that request must not then be indented as well, or the same line gets
# ordered twice. A row WITH `purchase_indent` set came through the sanctioned route and
# is fine: a part-ordered request has to stay available for the balance.
DIRECT_BUYING_CHILD_TABLES = (
	"Purchase Order Item",
	"Request for Quotation Item",
	"Supplier Quotation Item",
)

QTY_TOLERANCE = 0.0001


# ------------------------------------------------------------------ duplicate indents
#
# A request line is "open" for indenting by what is left of it once submitted indents
# and stock already issued against it are taken off -- all in stock UOM, per line, so a
# part-indented line can still have its balance indented. Draft indents do not close a
# line: the user is warned about them instead (see get_draft_indents_for_requests).


def _sum_by_line(child_doctype, qty_field, lines, exclude_indent=None):
	if not lines:
		return {}
	child = frappe.qb.DocType(child_doctype)
	query = (
		frappe.qb.from_(child)
		.select(child.material_request_item, Sum(qty_field(child)))
		.where(child.material_request_item.isin(lines) & (child.docstatus == 1))
		.groupby(child.material_request_item)
	)
	if exclude_indent:
		query = query.where(child.parent != exclude_indent)
	return {line: flt(qty) for line, qty in query.run()}


def submitted_indent_qty(lines, exclude_indent=None):
	"""Stock-UOM quantity of each request line on submitted indents."""
	return _sum_by_line("Purchase Indent Item", lambda c: c.stock_qty, lines, exclude_indent)


def submitted_indents_for_lines(lines, exclude_indent=None):
	if not lines:
		return []
	indent_item = frappe.qb.DocType("Purchase Indent Item")
	query = (
		frappe.qb.from_(indent_item)
		.select(indent_item.parent)
		.distinct()
		.where(indent_item.material_request_item.isin(lines) & (indent_item.docstatus == 1))
	)
	if exclude_indent:
		query = query.where(indent_item.parent != exclude_indent)
	return [name for (name,) in query.run()]


def open_request_line_qty(lines, exclude_indent=None):
	"""What is still left to indent on each request line, in stock UOM."""
	if not lines:
		return {}
	request_item = frappe.qb.DocType("Material Request Item")
	requested = {
		name: flt(qty)
		for name, qty in frappe.qb.from_(request_item)
		.select(request_item.name, request_item.stock_qty)
		.where(request_item.name.isin(lines))
		.run()
	}
	indented = submitted_indent_qty(lines, exclude_indent)
	issued = _sum_by_line("Stock Entry Detail", lambda c: c.transfer_qty, lines)
	return {
		line: max(qty - indented.get(line, 0.0) - issued.get(line, 0.0), 0.0)
		for line, qty in requested.items()
	}


def _fmt_qty(stock_qty, conversion_factor):
	qty = flt(stock_qty) / (flt(conversion_factor) or 1.0)
	return ("%.3f" % qty).rstrip("0").rstrip(".")


def _fully_covered_requests(company):
	"""Submitted requests in `company` with nothing left to indent on any line.

	Only requests that already have a submitted indent or an issue are considered, which
	keeps this to the handful that could be covered instead of every request on the site.
	"""
	return frappe.db.sql_list(
		"""
		select mri.parent
		from `tabMaterial Request Item` mri
		join `tabMaterial Request` mr on mr.name = mri.parent
		left join (
			select material_request_item, sum(stock_qty) qty
			from `tabPurchase Indent Item` where docstatus = 1 and ifnull(material_request_item, '') != ''
			group by material_request_item
		) pi on pi.material_request_item = mri.name
		left join (
			select material_request_item, sum(transfer_qty) qty
			from `tabStock Entry Detail` where docstatus = 1 and ifnull(material_request_item, '') != ''
			group by material_request_item
		) se on se.material_request_item = mri.name
		where mr.company = %(company)s and mr.docstatus = 1
			and mri.parent in (
				select material_request from `tabPurchase Indent Item`
				where docstatus = 1 and ifnull(material_request, '') != ''
				union
				select material_request from `tabStock Entry Detail`
				where docstatus = 1 and ifnull(material_request, '') != ''
			)
		group by mri.parent
		having sum(case when mri.stock_qty - ifnull(pi.qty, 0) - ifnull(se.qty, 0) > %(tolerance)s
			then 1 else 0 end) = 0
		""",
		{"company": company, "tolerance": QTY_TOLERANCE},
	)


@frappe.whitelist()
def get_draft_indents_for_requests(material_requests, exclude_indent=None):
	"""Draft indents that already carry lines of these requests, for a warning before
	the user adds them to another indent. Drafts are a claim the user may knowingly
	override (an abandoned draft, say), so this informs rather than blocks."""
	if not frappe.has_permission("Purchase Indent", "read"):
		return []
	names = frappe.parse_json(material_requests) if isinstance(material_requests, str) else material_requests
	if not names:
		return []
	indent_item = frappe.qb.DocType("Purchase Indent Item")
	query = (
		frappe.qb.from_(indent_item)
		.select(indent_item.material_request, indent_item.parent)
		.distinct()
		.where(indent_item.material_request.isin(list(names)) & (indent_item.docstatus == 0))
	)
	if exclude_indent:
		query = query.where(indent_item.parent != exclude_indent)
	return [{"material_request": mr, "indent": indent} for mr, indent in query.run()]


def served_directly(material_request):
	"""Buying documents raised straight from this Material Request, bypassing an indent."""
	served = []

	for child_table in DIRECT_BUYING_CHILD_TABLES:
		child = frappe.qb.DocType(child_table)
		served.extend(
			frappe.qb.from_(child)
			.select(child.parent, child.parenttype)
			.distinct()
			.where(
				(child.material_request == material_request)
				& (child.docstatus < 2)
				& (child.purchase_indent.isnull() | (child.purchase_indent == ""))
			)
			.run(as_dict=True)
		)

	return served


def _not_served_directly(query, material_request):
	"""Add one NOT IN per direct-buying table to a Material Request query.

	`material_request.notnull()` inside each subquery is load-bearing, not defensive:
	`NOT IN` against a set containing NULL evaluates to NULL for every row, so a single
	unlinked row would silently empty the whole picker.
	"""
	for child_table in DIRECT_BUYING_CHILD_TABLES:
		child = frappe.qb.DocType(child_table)
		subquery = (
			frappe.qb.from_(child)
			.select(child.material_request)
			.distinct()
			.where(
				child.material_request.notnull()
				& (child.material_request != "")
				& (child.docstatus < 2)
				& (child.purchase_indent.isnull() | (child.purchase_indent == ""))
			)
		)
		query = query.where(material_request.name.notin(subquery))

	return query


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_indentable_material_requests(doctype, txt, searchfield, start, page_len, filters):
	"""Material Requests the picker on a Purchase Indent may offer.

	A plain `get_query_filters` cannot express "has no buying document raised directly
	against it", which is why this is a custom query rather than a filter dict. Purpose
	is deliberately unfiltered -- an indent may be raised against a request of any type.
	"""
	material_request = frappe.qb.DocType("Material Request")

	query = (
		frappe.qb.from_(material_request)
		.select(material_request.name, material_request.schedule_date)
		.where(
			(material_request.docstatus == 1)
			& (material_request.status != "Stopped")
			& (material_request.company == filters.get("company"))
		)
		.orderby(material_request.transaction_date, order=Order.desc)
		.limit(cint(page_len))
		.offset(cint(start))
	)

	query = _not_served_directly(query, material_request)

	covered = _fully_covered_requests(filters.get("company"))
	if covered:
		query = query.where(material_request.name.notin(covered))

	if txt:
		query = query.where(material_request.name.like(f"%{txt}%"))

	if filters.get("schedule_date"):
		query = query.where(material_request.schedule_date == filters.get("schedule_date"))

	return query.run(as_dict=True)


@frappe.whitelist()
def make_purchase_indent(source_name, target_doc=None, args=None):
	"""Map one Material Request onto a Purchase Indent.

	`erpnext.utils.map_current_doc` calls this once per ticked Material Request and
	threads the in-progress indent back in through `target_doc`. That is what lets
	several requests accumulate into one indent instead of replacing each other.

	`args["filtered_children"]` is populated only when the picker was used to tick
	individual item rows instead of whole requests. `args["qty_overrides"]` maps a
	Material Request Item name to the quantity to indent for it -- the Stores Manager
	card sends the shortage there, so the indent covers only what stock cannot.

	The picker already hides ineligible requests; this repeats the check because the
	picker is a convenience and this is the authority -- the method is whitelisted, so a
	stale form or a direct call must not be able to double-order a request either.
	"""
	served = served_directly(source_name)
	if served:
		frappe.throw(
			_(
				"{0} cannot be added to a Purchase Indent because {1} was raised directly "
				"against it. Indenting it as well would order the same lines twice."
			).format(
				get_link_to_form("Material Request", source_name),
				", ".join(get_link_to_form(row.parenttype, row.parent) for row in served),
			),
			title=_("Already Ordered Directly"),
		)

	args = frappe.parse_json(args) if args else {}
	filtered_children = args.get("filtered_children") or []
	qty_overrides = args.get("qty_overrides") or {}

	# What other submitted indents and issues have not yet covered, per line. Lines the
	# indent being built already holds are left out, so adding the same request twice
	# into one indent cannot double it either.
	existing = frappe.parse_json(target_doc) if isinstance(target_doc, str) else (target_doc or {})
	# frappe._dict answers every attribute (as None), so check for a real Document
	if isinstance(existing, Document):
		existing = existing.as_dict()
	existing_name = existing.get("name")
	already_here = {row.get("material_request_item") for row in existing.get("items") or []}
	source_lines = frappe.get_all("Material Request Item", filters={"parent": source_name}, pluck="name")
	open_qty = open_request_line_qty(source_lines, exclude_indent=existing_name)
	selected, already_indented = [], []

	def select_item(source_row):
		if source_row.name in already_here:
			return False
		if open_qty.get(source_row.name, 0.0) <= QTY_TOLERANCE:
			already_indented.append(source_row.name)
			return False
		# An override of zero means stock covers the line in full, so there is nothing
		# to indent and the row is dropped rather than mapped at qty 0.
		if source_row.name in qty_overrides and flt(qty_overrides[source_row.name]) <= 0:
			return False
		# Empty means whole requests were ticked, so every row maps. Non-empty means
		# the user drilled into the grid, and only what they chose may come through.
		if filtered_children and source_row.name not in filtered_children:
			return False
		selected.append(source_row.name)
		return True

	def override_qty(source_row, target_row, source_parent):
		factor = flt(source_row.conversion_factor) or 1.0
		wanted = flt(qty_overrides[source_row.name]) if source_row.name in qty_overrides else flt(source_row.qty)
		# Never more than is left, so a part-indented line maps only its balance.
		target_row.qty = min(wanted, open_qty.get(source_row.name, 0.0) / factor)
		target_row.stock_qty = target_row.qty * factor

	def postprocess(source, target):
		if not selected and already_indented:
			indents = submitted_indents_for_lines(already_indented, exclude_indent=existing_name)
			frappe.throw(
				_("{0} is already fully indented on {1}. Indenting it again would order it twice.").format(
					get_link_to_form("Material Request", source.name),
					", ".join(get_link_to_form("Purchase Indent", name) for name in indents)
					or _("earlier indents and issues"),
				),
				title=_("Already Indented"),
			)

		# Only fires when nothing at all mapped -- accumulating a second request into an
		# existing indent leaves the first request's rows in place, so a source that
		# contributes nothing is a silent no-op rather than an error that would discard
		# what is already there.
		if not target.items:
			frappe.throw(
				_("There is nothing left to indent on {0}.").format(
					get_link_to_form("Material Request", source.name)
				),
				title=_("Nothing to Indent"),
			)

		# `map_doc` copies each source row's idx verbatim, so pulling a second Material
		# Request would otherwise hand the grid a table with duplicate idx values.
		for position, row in enumerate(target.items, start=1):
			row.idx = position

	return get_mapped_doc(
		"Material Request",
		source_name,
		{
			"Material Request": {
				"doctype": "Purchase Indent",
				# Only the submitted state is enforced. Purpose is deliberately not
				# filtered: an indent may be raised against a request of any type.
				"validation": {"docstatus": ["=", 1]},
				"field_map": {
					"custom_department": "department",
					"custom_requested_by": "requested_by",
					"custom_purpose_note": "purpose_note",
				},
			},
			"Material Request Item": {
				"doctype": "Purchase Indent Item",
				"field_map": {
					"name": "material_request_item",
					"parent": "material_request",
					"custom_mis": "mis",
					"custom_area_of_application": "area_of_application",
					"custom_additional_details": "additional_details",
				},
				"postprocess": override_qty,
				"condition": select_item,
			},
		},
		target_doc,
		postprocess,
	)


# ------------------------------------------------------------------ outbound mappers
#
# MR -> PI -> PO / RFQ / SQ. Every mapper below leaves `material_request` and
# `material_request_item` to copy across by name, which is the whole reason the indent
# can sit in the middle of that chain without disturbing it: Purchase Order's
# `status_updater` joins on `material_request_item` to drive the original request's
# `ordered_qty` and `per_ordered`, so the request still closes out exactly as it did
# when Purchase Orders were raised from it directly.
#
# The `purchase_indent` / `purchase_indent_item` pair going the other way is added by
# `patches/v1_6/create_purchase_indent_link_fields` and is what `purchase_indent_status`
# aggregates to keep this indent's own `% Ordered` current.


def _mapped_child(field_map=None, **extra):
	"""Child-table map shared by all three targets, with the per-target bits merged in.

	None-valued entries are dropped rather than passed through. `get_mapped_doc` tests
	`if "condition" in table_map` -- a presence check, not a truthiness one -- so a
	`condition` of None is still called, and raises TypeError instead of meaning
	"no condition".
	"""
	return {
		"field_map": {
			"name": "purchase_indent_item",
			"parent": "purchase_indent",
			**(field_map or {}),
		},
		**{key: value for key, value in extra.items() if value is not None},
	}


def _outbound_args(args):
	"""Normalise the `args` an outbound mapper can arrive with.

	Two entry points, two shapes. The `Create` buttons on a Purchase Indent go through
	`open_mapped_doc`, which stashes its args on `frappe.flags.args` and passes nothing
	positionally. The `Get Items From > Purchase Indent` pickers on the buying forms go
	through `map_docs`, which passes them as the third positional argument. Missing
	either one means a supplier choice or a row selection is silently ignored.
	"""
	return frappe.parse_json(args) if args else (frappe.flags.args or frappe._dict())


def _row_selected(filtered_children):
	"""Row filter for the pickers' `allow_child_item_selection`.

	Empty means whole indents were ticked, so every row maps; non-empty means the user
	expanded one and chose specific lines, and only those may come through.
	"""
	return lambda source_row: source_row.name in filtered_children


@frappe.whitelist()
def make_purchase_order(source_name, target_doc=None, args=None):
	"""Purchase Indent -> Purchase Order.

	`default_supplier` comes from the optional prompt on the indent's own button and
	matches Material Request's behaviour: choosing a supplier keeps only the lines whose
	item defaults to them, so one indent can be split into a Purchase Order per supplier.
	"""
	args = _outbound_args(args)
	default_supplier = args.get("default_supplier")
	filtered_children = args.get("filtered_children") or []

	def select_item(source_row):
		# Lines a Purchase Order has already covered in full are never offered again.
		if flt(source_row.ordered_qty) >= flt(source_row.stock_qty):
			return False
		return _row_selected(filtered_children)(source_row) if filtered_children else True

	def update_item(source_row, target_row, source_parent):
		target_row.conversion_factor = flt(source_row.conversion_factor) or 1.0
		outstanding = flt(source_row.stock_qty) - flt(source_row.ordered_qty)
		target_row.qty = outstanding / target_row.conversion_factor
		target_row.stock_qty = outstanding

	def postprocess(source, target):
		if default_supplier:
			target.items = [
				row
				for row in target.items
				if get_item_defaults(row.item_code, target.company).get("default_supplier")
				== default_supplier
			]

		# A Purchase Order refuses a schedule date in the past, which an older indent
		# will happily still be carrying.
		if target.schedule_date and getdate(target.schedule_date) < getdate(nowdate()):
			target.schedule_date = None

		target.run_method("set_missing_values")
		target.run_method("calculate_taxes_and_totals")

	return get_mapped_doc(
		"Purchase Indent",
		source_name,
		{
			"Purchase Indent": {
				"doctype": "Purchase Order",
				"validation": {"docstatus": ["=", 1]},
			},
			"Purchase Indent Item": _mapped_child(
				doctype="Purchase Order Item",
				postprocess=update_item,
				condition=select_item,
			),
		},
		target_doc,
		postprocess,
	)


@frappe.whitelist()
def make_request_for_quotation(source_name, target_doc=None, args=None):
	"""Purchase Indent -> Request for Quotation."""
	filtered_children = _outbound_args(args).get("filtered_children") or []

	return get_mapped_doc(
		"Purchase Indent",
		source_name,
		{
			"Purchase Indent": {
				"doctype": "Request for Quotation",
				"validation": {"docstatus": ["=", 1]},
			},
			"Purchase Indent Item": _mapped_child(
				doctype="Request for Quotation Item",
				# RFQ Item calls it project_name; every other target uses `project`.
				field_map={"project": "project_name"},
				condition=_row_selected(filtered_children) if filtered_children else None,
			),
		},
		target_doc,
	)


@frappe.whitelist()
def make_supplier_quotation(source_name, target_doc=None, args=None):
	"""Purchase Indent -> Supplier Quotation."""
	filtered_children = _outbound_args(args).get("filtered_children") or []

	def postprocess(source, target):
		target.run_method("set_missing_values")
		target.run_method("calculate_taxes_and_totals")

	doclist = get_mapped_doc(
		"Purchase Indent",
		source_name,
		{
			"Purchase Indent": {
				"doctype": "Supplier Quotation",
				"validation": {"docstatus": ["=", 1]},
			},
			"Purchase Indent Item": _mapped_child(
				doctype="Supplier Quotation Item",
				condition=_row_selected(filtered_children) if filtered_children else None,
			),
		},
		target_doc,
		postprocess,
	)

	# Mirrors Material Request: the supplier is still unknown at this point, so the
	# client-side item-details refresh has nothing to price against and only clears
	# what the mapping just set.
	doclist.set_onload("load_after_mapping", False)
	return doclist


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_default_supplier_query(doctype, txt, searchfield, start, page_len, filters):
	"""Suppliers that are the default for at least one item on the given indent."""
	item_codes = frappe.get_all(
		"Purchase Indent Item", filters={"parent": filters.get("doc")}, pluck="item_code"
	)
	if not item_codes:
		return []

	supplier = frappe.qb.DocType("Supplier")
	item_default = frappe.qb.DocType("Item Default")

	query = (
		frappe.qb.from_(supplier)
		.left_join(item_default)
		.on(supplier.name == item_default.default_supplier)
		.select(item_default.default_supplier)
		.distinct()
		.where(
			item_default.parent.isin(item_codes)
			& item_default.default_supplier.notnull()
			& supplier[searchfield].like(f"%{txt}%")
		)
		.offset(start)
		.limit(page_len)
	)

	return query.run(as_dict=False)
