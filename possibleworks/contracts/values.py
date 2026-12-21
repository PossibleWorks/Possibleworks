# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Writing contract field values. set_field_values is the service; check_value_changes runs in the
contract's validate on every save, so a raw desk/REST save follows exactly the same rules."""

import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from possibleworks.contracts.access import field_access, is_frozen
from possibleworks.contracts.fields import validate_field_value
from possibleworks.contracts.types import Actor, ContractFrozenError


def _to_text(value: Any) -> str | None:
	"""Values are stored as text: Check as 0/1, Table as JSON, empty as None."""
	if value is None or value == "":
		return None
	if isinstance(value, bool):
		return "1" if value else "0"
	if isinstance(value, list | dict):
		return json.dumps(value)
	return str(value)


def _filler(doc, actor: Actor) -> str | None:
	if actor.participant:
		row = next((p for p in doc.participants if p.name == actor.participant), None)
		return row and (row.email or row.user)
	return actor.user


def set_field_values(doc, actor: Actor, values: dict[str, Any]) -> None:
	"""Set values by field key and save. `doc` must be freshly loaded: only its value rows may differ from the database."""
	if not isinstance(values, dict):
		frappe.throw(_("values must be an object."))
	rows = {f.field_key: f for f in doc.fields}
	for key, value in values.items():
		if key not in rows:
			frappe.throw(_("Unknown field {0}.").format(frappe.bold(key)))
		rows[key].value = _to_text(value)
	doc.flags.contract_actor = actor
	# Per-field access (check_value_changes, in validate) is the access check here. The contract-level
	# write permission would wrongly refuse Fill participants and outsiders, who may fill their own fields.
	doc.save(ignore_permissions=True)


def check_value_changes(doc) -> None:
	"""Every changed value needs write access (judged on the stored contract) and a valid type, and is stamped
	with filled_by / filled_on. Unchanged rows keep their stored stamps, so a client cannot forge them."""
	before = doc.get_doc_before_save()
	if not before:
		return
	old = {f.field_key: f for f in before.fields}
	changed = []
	for row in doc.fields:
		prev = old.get(row.field_key)
		row.filled_by, row.filled_on = (prev.filled_by, prev.filled_on) if prev else (None, None)
		if (row.value or None) != (prev and prev.value or None):
			changed.append(row)
	if not changed:
		return
	if is_frozen(before):
		frappe.throw(_("Values are locked because someone has signed"), ContractFrozenError)
	actor = doc.flags.contract_actor or Actor(user=frappe.session.user)
	access = field_access(before, actor)
	filled_by, filled_on = _filler(before, actor), now_datetime()
	for row in changed:
		if access.get(row.field_key) != "write":
			frappe.throw(_("You cannot change {0}.").format(frappe.bold(row.label)), frappe.PermissionError)
		if row.value:
			validate_field_value(row.label, row.fieldtype, row.options, row.value)
		row.filled_by, row.filled_on = filled_by, filled_on
