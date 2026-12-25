# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Field-definition rules shared by the company field library and template/contract rows."""

import json
import re

import frappe
from frappe import _

FIELD_TYPES = ("Text", "Number", "Date", "Select", "Check", "Table")
TABLE_COLUMN_TYPES = ("Text", "Number", "Date")
FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")


def validate_field_key(key: str) -> None:
	if not FIELD_KEY_RE.match(key or ""):
		frappe.throw(_("Field key must be 2-60 characters: lowercase letters, digits and underscores, starting with a letter."))


def validate_field_definition(fieldtype: str, options: str | None) -> None:
	"""Throw frappe.ValidationError unless `options` suits `fieldtype`."""
	if fieldtype not in FIELD_TYPES:
		frappe.throw(_("Unknown field type {0}.").format(frappe.bold(fieldtype)))
	if fieldtype == "Select":
		if not [o for o in (options or "").split("\n") if o.strip()]:
			frappe.throw(_("A Select field needs options, one per line."))
	elif fieldtype == "Table":
		_validate_table_columns(options)


def _validate_table_columns(options: str | None) -> None:
	try:
		columns = json.loads(options or "")
	except ValueError:
		frappe.throw(_("Table options must be valid JSON."))
	if not isinstance(columns, list) or not columns:
		frappe.throw(_("Table options must be a non-empty list of columns."))
	seen = set()
	for i, col in enumerate(columns, 1):
		if not isinstance(col, dict) or not all(isinstance(col.get(k), str) and col[k].strip() for k in ("key", "label", "type")):
			frappe.throw(_("Table column {0} needs a key, a label and a type.").format(i))
		if col["type"] not in TABLE_COLUMN_TYPES:
			frappe.throw(_("Table column {0}: type must be one of {1}.").format(i, ", ".join(TABLE_COLUMN_TYPES)))
		if col["key"] in seen:
			frappe.throw(_("Table column key {0} is repeated.").format(frappe.bold(col["key"])))
		seen.add(col["key"])
