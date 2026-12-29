# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Saved versions of a contract's body and values. maybe_snapshot is the only writer."""

import json
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import now_datetime

from possibleworks.contracts import activity
from possibleworks.contracts.access import CONTRACT, VERSION, require_contract_permission
from possibleworks.contracts.sanitize import sanitize
from possibleworks.contracts.types import Actor
from possibleworks.contracts.values import set_field_values

AUTOSAVE_GAP = timedelta(minutes=10)
ALWAYS = ("Before send", "Restored")


def _values(doc) -> dict:
	return {f.field_key: f.value for f in doc.fields if f.value not in (None, "")}


def _dump(values: dict) -> str:
	return json.dumps(values, sort_keys=True)


def _last(contract: str):
	return frappe.db.get_value(VERSION, {"possibleworks_contract": contract},
		["body_html", "field_values_json", "saved_by", "saved_on"], order_by="version_no desc", as_dict=True)


def maybe_snapshot(doc, user: str | None, reason: str = "Autosave") -> str | None:
	"""Save a version when body or values differ from the last saved one and either someone else saved it
	or it is over 10 minutes old; "Before send" and "Restored" always save."""
	now, values = now_datetime(), _dump(_values(doc))
	last = _last(doc.name)
	if reason not in ALWAYS and last:
		same = (last.body_html or "") == (doc.body_html or "") and last.field_values_json == values
		recent = last.saved_by == user and now - last.saved_on <= AUTOSAVE_GAP
		if same or recent:
			return None
	# FOR UPDATE makes a second writer wait for the first commit before it reads the max; the unique index on
	# (possibleworks_contract, version_no) is the backstop for the first-version case, where there is no row to lock.
	number = (frappe.db.sql(f"select max(version_no) from `tab{VERSION}` where possibleworks_contract = %s for update", doc.name)[0][0] or 0) + 1
	version = frappe.get_doc({
		"doctype": VERSION, "possibleworks_contract": doc.name, "version_no": number, "reason": reason,
		"saved_by": user, "saved_on": now, "body_html": doc.body_html, "field_values_json": values,
	})
	version.flags.via_writer = True
	return version.insert(ignore_permissions=True).name


def list_versions(name: str, user: str) -> list[dict]:
	"""Metadata only, newest first. Needs Edit on the contract: a version holds the body and every field value."""
	require_contract_permission(name, "write", user)
	return frappe.get_list(VERSION, filters={"possibleworks_contract": name}, user=user,
		fields=["name", "version_no", "reason", "saved_by", "saved_on"], order_by="version_no desc", limit_page_length=0)


def restore_version(version: str, actor: Actor) -> None:
	"""Draft only, and the caller needs Edit. Values go through set_field_values, so per-field rules still apply."""
	row = frappe.get_doc(VERSION, version)
	row.check_permission("read")
	doc = frappe.get_doc(CONTRACT, row.possibleworks_contract)
	doc.check_permission("write")
	if doc.status != "Draft":
		frappe.throw(_("Only a draft contract can be restored."))
	saved = json.loads(row.field_values_json or "{}")
	# Only differing keys are sent, so a read-only field that did not change never blocks a restore.
	diff = {f.field_key: saved.get(f.field_key) for f in doc.fields if (f.value or None) != saved.get(f.field_key)}
	frappe.flags.contract_restoring = True  # the save hook must not add its own autosave version or Edited entry
	try:
		if diff:
			set_field_values(doc.name, actor, diff)
		doc = frappe.get_doc(CONTRACT, doc.name)
		doc.body_html = sanitize(row.body_html)
		doc.save()
	finally:
		frappe.flags.contract_restoring = False
	maybe_snapshot(doc, actor.user, "Restored")
	activity.log(doc.name, "Restored", actor, {"version_no": row.version_no})
