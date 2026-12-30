# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Carries attachments forward through the purchase flow, from the Material Request to the
payment.

A document gets the files of every earlier document it was raised from, however many steps
back, on the save that first links them. Later saves copy nothing for the same documents, so
a file the user removes stays removed. Each copy is its own File row sharing the original's
bytes on disk: deleting one leaves the others alone.

Copies are kept in their own File Manager folder. That is how an RFQ tells them from the
files a buyer attached to it, because an RFQ mails its attachments to suppliers
(overrides/request_for_quotation.py).
"""

import frappe

# In flow order. A document only takes files from doctypes before its own, so links that point
# back (an invoice's advances, a return's original) are ignored, and nothing from the order
# onwards, such as the AI quotation comparison, can reach an RFQ or Supplier Quotation.
STAGES = (
	"Material Request",
	"Purchase Indent",
	"Request for Quotation",
	"Supplier Quotation",
	"Purchase Order",
	"Purchase Receipt",
	"Stock Entry",
	"Purchase Invoice",
	"Landed Cost Voucher",
	"Payment Request",
	"Payment Entry",
)

FOLDER_NAME = "Carried Forward Attachments"
FOLDER = f"Home/{FOLDER_NAME}"


def link_fields(doctype, stages=STAGES):
	"""(table fieldname or None for the header, doctype holding the fields, fields that can
	link to an earlier stage)."""
	earlier = stages[: stages.index(doctype)]
	meta = frappe.get_meta(doctype)
	tables = [(None, meta)] + [(df.fieldname, frappe.get_meta(df.options)) for df in meta.get_table_fields()]
	for table, table_meta in tables:
		if table_meta.get("is_virtual"):
			continue
		fields = [
			df
			for df in table_meta.fields
			if not df.get("is_virtual")
			and ((df.fieldtype == "Link" and df.options in earlier) or df.fieldtype == "Dynamic Link")
		]
		if fields:
			yield table, table_meta.name, fields


def _links_in(row, fields, earlier):
	for df in fields:
		linked_doctype = df.options if df.fieldtype == "Link" else row.get(df.options)
		if linked_doctype in earlier and row.get(df.fieldname):
			yield linked_doctype, row.get(df.fieldname)


def _direct_sources(doc):
	"""Earlier documents this one links to, as {(doctype, name)}."""
	earlier = STAGES[: STAGES.index(doc.doctype)]
	return {
		link
		for table, _doctype, fields in link_fields(doc.doctype)
		for row in ([doc] if table is None else doc.get(table) or [])
		for link in _links_in(row, fields, earlier)
	}


def _all_sources(direct):
	"""`direct` plus everything those documents were raised from. Links only point to earlier
	stages, so one pass from the last stage to the first finds them all."""
	found = {doctype: set() for doctype in STAGES}
	for doctype, name in direct:
		found[doctype].add(name)

	for doctype in reversed(STAGES):
		names = list(found[doctype])
		if not names:
			continue
		earlier = STAGES[: STAGES.index(doctype)]
		for table, table_doctype, fields in link_fields(doctype):
			columns = {df.fieldname for df in fields} | {df.options for df in fields if df.fieldtype != "Link"}
			filters = (
				{"name": ["in", names]}
				if table is None
				else {"parent": ["in", names], "parenttype": doctype, "parentfield": table}
			)
			for row in frappe.get_all(table_doctype, filters=filters, fields=list(columns), distinct=True):
				for linked_doctype, name in _links_in(row, fields, earlier):
					found[linked_doctype].add(name)

	return {(doctype, name) for doctype, names in found.items() for name in names}


def _files_of(sources):
	"""Files attached to these documents, in flow order; a file attached to several of them is
	returned once. Documents the user cannot read are left out: links are client input, so
	naming a document must not be a way to get at its files."""
	files, readable = {}, {}
	for doctype in STAGES:
		names = [name for source_doctype, name in sources if source_doctype == doctype]
		if not names:
			continue
		for file in frappe.get_all(
			"File",
			filters={
				"attached_to_doctype": doctype,
				"attached_to_name": ["in", names],
				"is_folder": 0,
				"file_url": ["is", "set"],
			},
			fields=["name", "file_name", "file_url", "file_size", "attached_to_name"],
			order_by="creation asc",
		):
			if file.file_url in files:
				continue
			key = (doctype, file.attached_to_name)
			if key not in readable:
				readable[key] = frappe.has_permission(doctype, "read", file.attached_to_name)
			if readable[key]:
				files[file.file_url] = file
	return list(files.values())


def _ensure_folder():
	if not frappe.db.exists("File", FOLDER):
		frappe.get_doc({"doctype": "File", "file_name": FOLDER_NAME, "is_folder": 1, "folder": "Home"}).insert(
			ignore_permissions=True, ignore_if_duplicate=True
		)


def carry_forward(doc, method=None):
	"""on_update of every stage after Material Request. Never raises: a problem with an
	attachment must not stop a document being saved."""
	messages = list(frappe.local.message_log)
	frappe.db.savepoint("pw_carry_forward")
	try:
		_carry_forward(doc)
	except Exception:
		frappe.db.rollback(save_point="pw_carry_forward")
		frappe.local.message_log = messages
		frappe.log_error(title=f"Attachment carry-forward to {doc.name} failed")


def _carry_forward(doc):
	direct = _direct_sources(doc)
	if not direct:
		return

	before = doc.get_doc_before_save()
	# Frappe has already copied the cancelled document's own attachments onto an amendment.
	if not before and doc.get("amended_from"):
		before = frappe.get_doc(doc.doctype, doc.amended_from)
	direct_before = _direct_sources(before) if before else set()
	if direct <= direct_before:
		return

	files = _files_of(_all_sources(direct) - _all_sources(direct_before))
	if not files:
		return

	attached = set(
		frappe.get_all(
			"File",
			filters={"attached_to_doctype": doc.doctype, "attached_to_name": doc.name},
			pluck="file_url",
		)
	)
	_ensure_folder()
	for file in files:
		if file.file_url in attached:
			continue
		messages = list(frappe.local.message_log)
		frappe.db.savepoint("pw_carry_forward_file")
		try:
			copy = frappe.get_doc("File", file.name).create_attachment_copy(
				doc.doctype, doc.name, ignore_permissions=True
			)
			copy.db_set("folder", FOLDER, update_modified=False)
		except Exception:
			# e.g. the file is missing from disk; the others still go across
			frappe.db.rollback(save_point="pw_carry_forward_file")
			frappe.local.message_log = messages
			frappe.log_error(title=f"Attachment carry-forward to {doc.name} failed: {file.name}")


@frappe.whitelist()
def get_pending_attachments(sources):
	"""Files a new document gets on its first save, so the form can list them before that
	save. sources: [[doctype, name], ...], the earlier documents the form links to."""
	direct = {
		(source[0], source[1])
		for source in frappe.parse_json(sources) or []
		if isinstance(source, list | tuple)
		and len(source) == 2
		and source[0] in STAGES
		and isinstance(source[1], str)
	}
	return _files_of(_all_sources(direct))
