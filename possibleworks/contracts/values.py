# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Writing contract field values. set_field_values is the service; check_value_changes runs in the
contract's validate on every save, so a raw desk/REST save follows exactly the same rules."""

import json
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime

from possibleworks.contracts.access import CONTRACT, can_fill_new_field, field_access, is_frozen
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


def _value(row) -> str | None:
	v = row.value if row else None
	return None if v is None or v == "" else str(v)


def _deny() -> None:
	# One message for unknown, hidden and read-only keys, so a reply never reveals that a hidden field exists.
	frappe.throw(_("You cannot change this field"), frappe.PermissionError)


def set_field_values(name: str, actor: Actor, values: dict[str, Any]) -> None:
	"""Set values by field key on contract `name` and save. Loads the contract itself, so only value rows can change."""
	if not isinstance(values, dict):
		frappe.throw(_("values must be an object."))
	doc = frappe.get_doc(CONTRACT, name)
	rows = {f.field_key: f for f in doc.fields}
	for key, value in values.items():
		if key not in rows:
			_deny()
		rows[key].value = _to_text(value)
	doc.flags.contract_actor = actor
	# Per-field access (check_value_changes, in validate) is the access check here. The contract-level
	# write permission would wrongly refuse Fill participants and outsiders, who may fill their own fields.
	doc.save(ignore_permissions=True)


def _check_write(before, actor: Actor, changed, old) -> None:
	if is_frozen(before):
		frappe.throw(_("Values are locked because someone has signed"), ContractFrozenError)
	access = field_access(before, actor)
	for key in changed:
		if not (access.get(key) == "write" if key in old else can_fill_new_field(before, actor)):
			_deny()


def check_value_changes(doc) -> None:
	"""Runs in the contract's validate on every save, insert included. A changed value (a dropped row counts as cleared)
	needs write access judged on the stored contract, and a valid type; it is stamped with filled_by / filled_on.
	Unchanged rows keep their stored stamps, so a client cannot forge them."""
	before = None if doc.is_new() else doc.get_doc_before_save()
	actor = doc.flags.contract_actor or Actor(user=frappe.session.user)
	old = {f.field_key: f for f in before.fields} if before else {}
	new = {f.field_key: f for f in doc.fields}
	for key, row in new.items():
		prev = old.get(key)
		row.filled_by, row.filled_on = (prev.filled_by, prev.filled_on) if prev else (None, None)
	changed = [k for k in old.keys() | new.keys() if _value(old.get(k)) != _value(new.get(k))]
	if not changed:
		return
	if before:
		_check_write(before, actor, changed, old)
	filled_by, filled_on = _filler(before or doc, actor), now_datetime()
	for key in changed:
		if row := new.get(key):
			if _value(row):
				validate_field_value(row.label, row.fieldtype, row.options, _value(row))
			row.filled_by, row.filled_on = filled_by, filled_on
