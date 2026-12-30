# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The chain of documents a finance document belongs to, for the Document Flow section on the
app's forms: everything it was raised from, everything raised from it, the status of each and
what each one is waiting for.

Documents are matched line by line, not just document by document. One quotation can cover the
indents of two departments; an order for one of them must not show the other's request. A line
often names only the document before it (a quotation line its RFQ, not the indent), so the item
is what tells the lines of that document apart.
"""

from typing import NamedTuple

import frappe
from frappe import _

from possibleworks.finance.attachment_carry_forward import STAGES, link_fields
from possibleworks.observer.workflow_service import workflow_position

# Each in flow order. Payments end all three, so a payment's own links decide which it is in.
FLOWS = (
	STAGES,
	("Quotation", "Sales Order", "Delivery Note", "Sales Invoice", "Payment Request", "Payment Entry"),
	("Expense Claim", "Payment Entry"),
)

# Steps every purchase or sale goes through, listed as still to come. The rest (RFQ, Supplier
# Quotation, Stock Entry, ...) are only shown once they exist.
MAIN_STEPS = {
	"Material Request",
	"Purchase Indent",
	"Purchase Order",
	"Purchase Receipt",
	"Purchase Invoice",
	"Sales Order",
	"Delivery Note",
	"Sales Invoice",
	"Payment Entry",
}

# Links that do not say what a document was raised from.
IGNORED_TABLES = {"tax_withholding_entries", "advances", "doc_references"}

# Nothing further is expected after a document in one of these.
CLOSED_STATUSES = {
	"Stopped",
	"Closed",
	"Cancelled",
	"Issued",
	"Transferred",
	"Received",
	"Ordered",
	"Paid",
	"Completed",
	"Return",
	"Lost",
	"Expired",
}

SERVICE_LABELS = {
	"Material Request": "Service Request",
	"Purchase Indent": "Service Indent",
	"Purchase Order": "Work Order",
	"Purchase Receipt": "Service Received Note",
}

MAX_FORM_ROWS = 500


class _Row(NamedTuple):
	"""One item row: its item, and the earlier documents it links to as {doctype: {names}}."""

	item: str | None
	links: dict


@frappe.whitelist()
def get_document_flow(doctype, name=None, links=None):
	"""The flow around one document.

	name: the saved document; omitted for a new one.
	links: what an editable form links to right now, so a document pulled in with Get Items
	shows before the save. One {"item": item code, "links": [[doctype, name], ...]} per row.
	"""
	flows = [flow for flow in FLOWS if doctype in flow]
	if not flows:
		return None
	if name:
		frappe.get_doc(doctype, name).check_permission("read")
	links = frappe.parse_json(links) if links else None

	for flow in flows:
		reader = _LinkReader(flow)
		rows = reader.rows(doctype, [name]).get(name, []) if name else []
		if links is not None:
			rows = _form_rows(links, flow[: flow.index(doctype)], rows)
		earlier = _earlier_documents(rows, reader)
		if earlier:
			break
	else:
		flow, reader, earlier = flows[0], _LinkReader(flows[0]), {}

	found = {**earlier, doctype: {name} if name else set()}
	if name:
		found.update(_later_documents(doctype, name, earlier, reader))
	return _describe(flow, found, doctype, name)


class _LinkReader:
	"""Reads documents' links to earlier stages of a flow, each document once."""

	def __init__(self, flow):
		self.flow = flow
		self._rows = {}
		self._fields = {}
		self._items = {}

	def items(self, doctype, name):
		"""Item codes on a document."""
		if (doctype, name) not in self._items:
			table = frappe.get_meta(doctype).get_field("items")
			has_items = table and frappe.get_meta(table.options).has_field("item_code")
			self._items[(doctype, name)] = (
				set(
					frappe.get_all(
						table.options,
						filters={"parent": name, "parenttype": doctype, "item_code": ["is", "set"]},
						pluck="item_code",
						distinct=True,
					)
				)
				if has_items
				else set()
			)
		return self._items[(doctype, name)]

	def fields(self, doctype):
		if doctype not in self._fields:
			self._fields[doctype] = [
				entry for entry in link_fields(doctype, self.flow) if entry[0] not in IGNORED_TABLES
			]
		return self._fields[doctype]

	def rows(self, doctype, names):
		"""{name: [_Row, ...]} of the rows with a link. A link on the document itself applies to
		all of them."""
		missing = [name for name in names if (doctype, name) not in self._rows]
		if missing:
			header = {name: {} for name in missing}
			lines = {name: [] for name in missing}
			for table, table_doctype, fields in self.fields(doctype):
				for row in self._read(doctype, table, table_doctype, fields, missing):
					linked = self._linked(doctype, row, fields)
					if not linked:
						continue
					if table is None:
						_merge(header[row.document], linked)
					else:
						line = _Row(row.get("item_code"), linked)
						if line not in lines[row.document]:
							lines[row.document].append(line)
			for name in missing:
				for line in lines[name]:
					for linked_doctype, linked_names in header[name].items():
						line.links.setdefault(linked_doctype, linked_names)
				self._rows[(doctype, name)] = lines[name] or ([_Row(None, header[name])] if header[name] else [])
		return {name: self._rows[(doctype, name)] for name in names}

	def linking_to(self, doctype, found):
		"""Names of `doctype` documents, not cancelled, with a link to any document in `found`."""
		names = set()
		for table, table_doctype, fields in self.fields(doctype):
			for df in fields:
				dynamic = df.fieldtype != "Link"
				for linked_doctype, linked_names in found.items():
					if not linked_names or (not dynamic and df.options != linked_doctype):
						continue
					filters = {df.fieldname: ["in", list(linked_names)], "docstatus": ["<", 2]}
					if dynamic:
						filters[df.options] = linked_doctype
					if table:
						filters.update({"parenttype": doctype, "parentfield": table})
					names.update(
						frappe.get_all(
							table_doctype, filters=filters, pluck="parent" if table else "name", distinct=True
						)
					)
		return names

	def _read(self, doctype, table, table_doctype, fields, names):
		columns = {df.fieldname for df in fields} | {df.options for df in fields if df.fieldtype != "Link"}
		if table and frappe.get_meta(table_doctype).has_field("item_code"):
			columns.add("item_code")
		owner = "parent" if table else "name"
		filters = {owner: ["in", names]}
		if table:
			filters.update({"parenttype": doctype, "parentfield": table})
		return frappe.get_all(
			table_doctype, filters=filters, fields=[f"{owner} as document", *columns], distinct=True
		)

	def _linked(self, doctype, row, fields):
		earlier = self.flow[: self.flow.index(doctype)]
		linked = {}
		for df in fields:
			linked_doctype = df.options if df.fieldtype == "Link" else row.get(df.options)
			if linked_doctype in earlier and row.get(df.fieldname):
				linked.setdefault(linked_doctype, set()).add(row.get(df.fieldname))
		return linked


def _merge(target, linked):
	for doctype, names in linked.items():
		target.setdefault(doctype, set()).update(names)


def _form_rows(links, earlier, saved_rows):
	"""Rows sent by the form. Links are client input, so a document is only followed when the
	saved document already links to it or the user may read it."""
	allowed = {(doctype, name): True for row in saved_rows for doctype in row.links for name in row.links[doctype]}

	def is_allowed(doctype, name):
		if (doctype, name) not in allowed:
			allowed[(doctype, name)] = bool(
				frappe.db.exists(doctype, name) and frappe.has_permission(doctype, "read", name)
			)
		return allowed[(doctype, name)]

	rows = []
	for form_row in (links if isinstance(links, list) else [])[:MAX_FORM_ROWS]:
		if not isinstance(form_row, dict) or not isinstance(form_row.get("links"), list):
			continue
		linked = {}
		for pair in form_row["links"]:
			if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(p, str) for p in pair):
				continue
			if pair[0] in earlier and is_allowed(*pair):
				linked.setdefault(pair[0], set()).add(pair[1])
		item = form_row.get("item")
		row = _Row(item if isinstance(item, str) else None, linked)
		if linked and row not in rows:
			rows.append(row)
	return rows


def _agrees(row, known):
	"""False when a row names a different document than the ones already known for a stage."""
	return all(row.links[doctype] & known[doctype] for doctype in row.links if known.get(doctype))


def _earlier_documents(rows, reader):
	"""Everything the rows were raised from. Walks each row back on its own, from the latest
	stage to the first; what the nearer document says wins over what a further one says."""
	found = {}
	for row in rows:
		known = {doctype: set(names) for doctype, names in row.links.items()}
		items = {row.item} if row.item else set()
		for doctype in reversed(reader.flow):
			if not known.get(doctype):
				continue
			learned, source_items = {}, set()
			for source_rows in reader.rows(doctype, sorted(known[doctype])).values():
				matching = [r for r in source_rows if _agrees(r, known)] or source_rows
				# The item can differ, e.g. when a supplier quoted an alternative.
				matching = [r for r in matching if r.item in items] or matching
				for source_row in matching:
					_merge(learned, source_row.links)
					source_items.add(source_row.item)
			for linked_doctype, names in learned.items():
				known.setdefault(linked_doctype, names)
			# A payment line has no item: it stands for the items of the invoice it pays.
			items = items or source_items - {None}
		_merge(found, known)
	return found


def _later_documents(doctype, name, earlier, reader):
	"""Everything raised from this document, however many steps on."""
	known = {**earlier, doctype: {name}}
	reached = {doctype: {name}}

	def belongs(row):
		if not _agrees(row, known):
			return False
		sources = [(d, n) for d in row.links for n in row.links[d] & reached.get(d, set())]
		if (doctype, name) in sources:
			return True
		# Reached through a document that also covers other requests: skip a line that is there
		# for one of those.
		return any(
			not row.item
			or row.item in reader.items(doctype, name)
			or row.item not in reader.items(source_doctype, source)
			for source_doctype, source in sources
		)

	for later_doctype in reader.flow[reader.flow.index(doctype) + 1 :]:
		candidates = sorted(reader.linking_to(later_doctype, reached))
		names = {
			candidate
			for candidate, rows in reader.rows(later_doctype, candidates).items()
			if any(belongs(row) for row in rows)
		}
		if names:
			reached[later_doctype] = names
	del reached[doctype]
	return reached


def _describe(flow, found, current_doctype, current_name):
	documents = {doctype: _read_documents(doctype, found[doctype]) for doctype in flow if found.get(doctype)}
	if not current_name:
		documents[current_doctype] = [frappe._dict(name=None, docstatus=0, status=_("Not saved"))]

	stages, pending = [], None
	for doctype in flow:
		if doctype not in documents:
			continue
		following = flow[flow.index(doctype) + 1 :]
		later = {d: documents[d] for d in following if d in documents}
		described = []
		for doc in documents[doctype]:
			waiting = _("Not saved yet") if not doc.name else _waiting_for(doctype, doc, later)
			label = _label(doctype, doc)
			if waiting:
				# The furthest open step is where the flow stands, so later stages overwrite.
				if not pending or pending["doctype"] != doctype:
					pending = {"doctype": doctype, "label": label, "name": doc.name, "text": waiting, "others": 0}
				else:
					pending["others"] += 1
			described.append(
				{
					"name": doc.name,
					"label": label,
					"detail": doc.get("purpose"),
					"status": _status(doc),
					"date": doc.get("date"),
					"waiting": waiting,
					"current": doctype == current_doctype and doc.name == current_name,
					"can_open": bool(doc.name) and frappe.has_permission(doctype, "read", doc.name),
				}
			)
		stages.append({"doctype": doctype, "label": described[0]["label"], "documents": described})

	return {"stages": stages, "upcoming": _upcoming(flow, documents), "pending": pending}


def _read_documents(doctype, names):
	meta = frappe.get_meta(doctype)
	fields = ["name", "docstatus", "owner"]
	fields += [f for f in ("status", "workflow_state", "material_request_type") if meta.has_field(f)]
	if doctype == "Stock Entry":
		fields.append("purpose")
	date = next((f for f in ("transaction_date", "posting_date") if meta.has_field(f)), None)
	if date:
		fields.append(f"{date} as date")
	return frappe.get_all(
		doctype, filters={"name": ["in", list(names)]}, fields=fields, order_by="creation asc"
	)


def _label(doctype, doc):
	if doc.get("material_request_type") == "Service":
		return _(SERVICE_LABELS.get(doctype, doctype))
	return _(doctype)


def _status(doc):
	if doc.docstatus == 2:
		return "Cancelled"
	if doc.docstatus == 0:
		return doc.get("workflow_state") or doc.get("status") or "Draft"
	# ERPNext calls an approved request or indent nobody has ordered from yet "Pending", which
	# reads as if the approval were still missing.
	if doc.get("status") == "Pending":
		return "Approved"
	return doc.get("status") or "Submitted"


def _waiting_for(doctype, doc, later):
	"""What this document is held up by, or None."""
	if doc.docstatus == 0:
		return _waiting_for_approval(doctype, doc)
	if doc.docstatus == 1:
		return _waiting_for_next_step(doctype, doc, later)
	return None


def _waiting_for_approval(doctype, doc):
	raised_by = frappe.get_cached_value("User", doc.owner, "full_name") or doc.owner
	if not doc.get("workflow_state"):
		return _("Not submitted yet, with {0}").format(raised_by)
	position = workflow_position(frappe.get_doc(doctype, doc.name))
	if position["is_initial_state"]:
		return _("Not sent for approval yet, with {0}").format(raised_by)
	if position["current_state"] == "Rejected":
		return _("Rejected, back with {0}").format(raised_by)
	approvers = [
		frappe.get_cached_value("User", user, "full_name") or user for user in position.get("assigned_to") or []
	] or list(dict.fromkeys(role for t in position["transitions"] for role in t["allowed_roles"]))
	if not approvers:
		return _("Waiting for approval")
	return _("Pending with {0}").format(_(" or ").join(approvers))


def _waiting_for_next_step(doctype, doc, later):
	status = doc.get("status")
	service = doc.get("material_request_type") == "Service"

	def missing(next_doctype):
		label = SERVICE_LABELS.get(next_doctype, next_doctype) if service else next_doctype
		return _("{0} not created yet").format(_(label))

	if doctype == "Material Request" and status == "Pending" and not later:
		if doc.get("material_request_type") in ("Purchase", "Service"):
			return missing("Purchase Indent")
		return missing("Stock Entry")
	if doctype == "Purchase Indent":
		if status == "Pending" and not later:
			return _("No RFQ or {0} created yet").format(_("Work Order") if service else _("Purchase Order"))
		if status == "Partially Ordered":
			return _("Some items not ordered yet")
	if doctype == "Request for Quotation" and not later:
		return missing("Supplier Quotation")
	if doctype == "Supplier Quotation" and status not in CLOSED_STATUSES and "Purchase Order" not in later:
		return missing("Purchase Order")
	if doctype == "Purchase Order":
		if status in ("To Receive and Bill", "To Receive"):
			receipts = later.get("Purchase Receipt")
			if not receipts:
				return _("Service not received yet") if service else _("Goods not received yet")
			if all(receipt.docstatus == 1 for receipt in receipts):
				return _("Some items not received yet")
		if status == "To Bill" and "Purchase Invoice" not in later:
			return missing("Purchase Invoice")
	if doctype == "Purchase Receipt" and status in ("To Bill", "Partly Billed"):
		if "Purchase Invoice" not in later:
			return missing("Purchase Invoice")
	if doctype == "Quotation" and status == "Open" and not later:
		return missing("Sales Order")
	if doctype == "Sales Order":
		if status in ("To Deliver and Bill", "To Deliver") and "Delivery Note" not in later:
			return _("Goods not delivered yet")
		if status == "To Bill" and "Sales Invoice" not in later:
			return missing("Sales Invoice")
	if doctype == "Delivery Note" and status == "To Bill" and "Sales Invoice" not in later:
		return missing("Sales Invoice")
	if doctype in ("Purchase Invoice", "Sales Invoice", "Expense Claim", "Payment Request"):
		# A payment that is itself still a draft says what it is waiting for.
		if any(payment.docstatus == 0 for payment in later.get("Payment Entry", [])):
			return None
		if status in ("Partly Paid", "Partially Paid"):
			return _("Balance not paid yet")
		if status in ("Unpaid", "Overdue", "Requested", "Initiated"):
			return _("Payment not received yet") if doctype == "Sales Invoice" else _("Payment not made yet")
	return None


def _upcoming(flow, documents):
	"""Main steps still to come after the furthest one reached."""
	last = [doctype for doctype in flow if doctype in documents][-1]
	if last == "Stock Entry" or all(
		doc.docstatus == 2 or doc.get("status") in CLOSED_STATUSES for doc in documents[last]
	):
		return []
	service = any(doc.get("material_request_type") == "Service" for docs in documents.values() for doc in docs)
	return [
		_(SERVICE_LABELS.get(doctype, doctype) if service else doctype)
		for doctype in flow[flow.index(last) + 1 :]
		if doctype in MAIN_STEPS
	]
