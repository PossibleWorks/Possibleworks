# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Field-type rules: definitions (field library, template and contract rows) and the values they accept."""

import json
import math
import re
from datetime import date

import frappe
from frappe import _

FIELD_TYPES = ("Text", "Number", "Date", "Select", "Check", "Table")
TABLE_COLUMN_TYPES = ("Text", "Number", "Date")
FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,59}$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_field_key(key: str) -> None:
	if not FIELD_KEY_RE.match(key or ""):
		frappe.throw(_("Field key must be 2-60 characters: lowercase letters, digits and underscores, starting with a letter."))


def validate_field_definition(fieldtype: str, options: str | None) -> None:
	"""Throw frappe.ValidationError unless `options` suits `fieldtype`."""
	if fieldtype not in FIELD_TYPES:
		frappe.throw(_("Unknown field type {0}.").format(frappe.bold(fieldtype)))
	if fieldtype == "Select":
		if not _select_options(options):
			frappe.throw(_("A Select field needs options, one per line."))
	elif fieldtype == "Table":
		_validate_table_columns(options)


def _select_options(options: str | None) -> list[str]:
	return [o.strip() for o in (options or "").split("\n") if o.strip()]


def _is_number(value: str) -> bool:
	try:
		return math.isfinite(float(value))
	except (TypeError, ValueError):
		return False


def _is_iso_date(value: str) -> bool:
	if not ISO_DATE_RE.match(value):
		return False
	try:
		date.fromisoformat(value)
		return True
	except ValueError:
		return False


def _is_table(options: str | None, value: str) -> bool:
	"""A JSON list of objects using only the table's column keys (options were checked when the field was defined)."""
	try:
		rows = json.loads(value)
	except (TypeError, ValueError):
		return False
	columns = {c["key"] for c in json.loads(options or "[]")}
	return isinstance(rows, list) and all(isinstance(r, dict) and r.keys() <= columns for r in rows)


def validate_field_value(label: str, fieldtype: str, options: str | None, value: str) -> None:
	"""Throw frappe.ValidationError unless the stored text `value` suits the field's type. Text takes anything."""
	ok = {
		"Number": _is_number,
		"Date": _is_iso_date,
		"Select": lambda v: v in _select_options(options),
		"Check": lambda v: v in ("0", "1"),
		"Table": lambda v: _is_table(options, v),
	}.get(fieldtype, lambda v: True)(str(value))
	if not ok:
		frappe.throw(_("{0} needs a valid {1} value.").format(frappe.bold(label), fieldtype))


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
