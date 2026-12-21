# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Maps a template or contract doc to the inputs of render.render (the only place that does).

Works on any doc with parties / roles / fields / field_access, so contracts reuse it.
"""

from possibleworks.contracts.types import FieldAcc


def field_access_for(doc, role_key: str | None) -> dict[str, FieldAcc]:
	"""Access map for one role; a field with no row is not listed, and render treats it as readable."""
	if not role_key:
		return {}
	return {a.field_key: a.access.lower() for a in doc.field_access if a.role_key == role_key and a.access}


def build_render_inputs(doc, *, as_role: str | None = None, values: dict | None = None) -> dict:
	"""Keyword arguments for render(); `values` defaults to empty (a template has none)."""
	return {
		"fields": {f.field_key: {"label": f.label, "fieldtype": f.fieldtype, "options": f.options} for f in doc.fields},
		"values": values or {},
		"parties": [{"referred_as": p.label} for p in doc.parties],
		"signers": [{"label": r.label} for r in sorted(doc.roles, key=lambda r: r.sign_order or 0) if r.is_signer],
		"access": field_access_for(doc, as_role),
		"logo_url": None,  # shortcut: no company-logo helper yet; wire one here when it exists
	}
