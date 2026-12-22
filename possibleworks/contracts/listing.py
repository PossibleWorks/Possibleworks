# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The contract list and the home summary, as one staff user may see them. Reads only: every query goes through
frappe.get_list (the permission hooks), and who sees what is decided in access.py."""

import re

import frappe
from frappe import _
from frappe.utils import cint, get_fullname

from possibleworks.contracts.access import (
	ACTIVITY,
	CONTRACT,
	PARTICIPANT,
	SPACE,
	TASK,
	contract_can,
	field_access,
	reaches_as_staff,
)
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Actor

PARTY = "Possibleworks Contract Party"
FIELD_VALUE = "Possibleworks Contract Field Value"
FIELD_ACCESS = "Possibleworks Contract Field Access"
FIELD_PREFIX = "field:"
FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{0,139}$")
# Contract columns a filter may use (plus party and field:<key>).
FILTER_COLUMNS = ("status", "owner", "sent_on", "completed_on", "expires_on")
OPERATORS = {"equals": "=", "contains": "like", "before": "<", "after": ">"}
TEXT_OPERATORS = ("equals", "contains")
# Columns a caller may add (plus field:<key>); every row always carries ROW_KEYS.
COLUMNS = ("parties",)
ROW_KEYS = ["name", "title", "status", "space", "owner", "modified", "sent_on", "completed_on", "expires_on", "source_pdf"]
MAX_PAGE_SIZE = 100
MAX_VALUE = 140
RECENT = 8


# ---- Input checks ----

def _field_key(name: str) -> str | None:
	if not name.startswith(FIELD_PREFIX):
		return None
	key = name[len(FIELD_PREFIX):]
	if not FIELD_KEY.match(key):
		frappe.throw(_("Unknown field {0}.").format(key))
	return key


def _check_filter(f) -> tuple[str, str, str]:
	if not isinstance(f, dict):
		frappe.throw(_("Each filter must be an object."))
	field, op, value = f.get("field"), f.get("op"), f.get("value")
	if not isinstance(field, str) or not (field in FILTER_COLUMNS or field == "party" or field.startswith(FIELD_PREFIX)):
		frappe.throw(_("Cannot filter on {0}.").format(field))
	if op not in OPERATORS or (field == "party" and op not in TEXT_OPERATORS):
		frappe.throw(_("Cannot filter {0} with {1}.").format(field, op))
	if not isinstance(value, str | int | float) or isinstance(value, bool) or not str(value).strip() or len(str(value)) > MAX_VALUE:
		frappe.throw(_("A filter needs a value of at most {0} characters.").format(MAX_VALUE))
	return field, op, str(value).strip()


def _check_columns(columns) -> list[str]:
	if not isinstance(columns, list) or not all(isinstance(c, str) for c in columns):
		frappe.throw(_("columns must be a list of names."))
	for c in columns:
		if c not in COLUMNS and not _field_key(c):
			frappe.throw(_("Unknown column {0}.").format(c))
	return columns


# ---- Building the query ----

def _like(value: str) -> str:
	return f"%{value}%"


def _condition(op: str, value: str) -> list:
	return [OPERATORS[op], _like(value) if op == "contains" else value]


def _party_names(op: str, value: str) -> list[str]:
	"""Contracts with a party whose legal name matches (any contract: the page query still applies permissions)."""
	return frappe.get_all(PARTY, filters={"parenttype": CONTRACT, "legal_name": _condition(op, value)}, pluck="parent",
		distinct=True)


def _field_names(key: str, op: str, value: str, user: str) -> list[str]:
	"""Contracts whose field `key` matches and is not hidden from `user`, so a filter never reveals a hidden value.
	Dates are stored as ISO text, so before/after compare as text; a number value compares as a number."""
	column = "value"
	try:
		float(value)
		if op in ("before", "after"):
			column = "cast(value as decimal(30, 6))"
	except ValueError:
		pass
	arg = _like(value) if op == "contains" else value
	names = [r[0] for r in frappe.db.sql(
		f"""select distinct parent from `tab{FIELD_VALUE}` where parenttype = %s and field_key = %s
		and coalesce(value, '') != '' and {column} {OPERATORS[op]} %s""", (CONTRACT, key, arg))]
	return _visible_field(names, key, user)


def _visible_field(names: list[str], key: str, user: str) -> list[str]:
	if not names:
		return []
	rows = frappe.get_all(CONTRACT, filters={"name": ["in", names]}, fields=["name", "owner", "space"])
	staff = reaches_as_staff(rows, user)
	others = load_rows([r.name for r in rows if r.name not in staff])
	return [*staff, *(n for n, doc in others.items() if field_access(doc, Actor(user=user)).get(key, "hidden") != "hidden")]


def _filters(space: str | None, filters: list, user: str) -> list | None:
	"""get_list filters, or None when a name set is already empty (nothing can match)."""
	if not isinstance(filters, list):
		frappe.throw(_("filters must be a list."))
	out = []
	if space:
		lft, rgt = frappe.db.get_value(SPACE, space, ["lft", "rgt"]) or (None, None)
		if lft is None:
			frappe.throw(_("Space {0} not found.").format(space), frappe.DoesNotExistError)
		out.append(["space", "in", frappe.get_all(SPACE, filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name")])
	for f in filters:
		field, op, value = _check_filter(f)
		if field == "party" or (key := _field_key(field)):
			names = _party_names(op, value) if field == "party" else _field_names(key, op, value, user)
			if not names:
				return None
			out.append(["name", "in", names])
		else:
			out.append([field, *_condition(op, value)])
	return out


def _search(search: str | None) -> list | None:
	"""Title, number, owner (email or name) or a party's legal name contains the text."""
	text = (search or "").strip()[:MAX_VALUE]
	if not text:
		return None
	like = ["like", _like(text)]
	ors = [["title", *like], ["name", *like], ["owner", *like]]
	for names, column in ((_party_names("contains", text), "name"),
			(frappe.get_all("User", filters={"full_name": like}, pluck="name"), "owner")):
		if names:
			ors.append([column, "in", names])
	return ors


# ---- Rows ----

def load_rows(names: list[str]) -> dict[str, frappe._dict]:
	"""Contracts as plain rows with the children access needs (participants, fields, field access): four queries
	for the whole page instead of one get_doc per contract. Enough for access.field_access and contract_can."""
	if not names:
		return {}
	docs = {r.name: frappe._dict(r, participants=[], fields=[], field_access=[])
		for r in frappe.get_all(CONTRACT, filters={"name": ["in", names]}, fields=ROW_KEYS)}
	children = (
		("participants", PARTICIPANT, ["name", "user", "access", "role_key", "is_signer", "sign_order", "status"]),
		("fields", FIELD_VALUE, ["field_key", "value"]),
		("field_access", FIELD_ACCESS, ["field_key", "role_key", "access"]),
	)
	for table, doctype, keys in children:
		for r in frappe.get_all(doctype, filters={"parenttype": CONTRACT, "parent": ["in", names]},
				fields=["parent", *keys], order_by="idx asc"):
			docs[r.pop("parent")][table].append(r)
	return docs


def _parties(names: list[str]) -> dict[str, str]:
	out: dict[str, list[str]] = {}
	for r in frappe.get_all(PARTY, filters={"parenttype": CONTRACT, "parent": ["in", names]},
			fields=["parent", "legal_name"], order_by="idx asc"):
		if r.legal_name:
			out.setdefault(r.parent, []).append(r.legal_name)
	return {k: ", ".join(v) for k, v in out.items()}


def _space_names(spaces) -> dict[str, str]:
	return dict(frappe.get_all(SPACE, filters={"name": ["in", list(spaces)]}, fields=["name", "space_name"], as_list=True))


def _row(doc, user: str, columns: list[str], parties: dict, spaces: dict) -> dict:
	access = field_access(doc, Actor(user=user))
	values = {f.field_key: f.value for f in doc.fields}
	row = {k: doc[k] for k in ROW_KEYS}
	row.update(owner_name=get_fullname(doc.owner), space_name=spaces.get(doc.space),
		can=contract_can(doc, user, stored=doc))
	for c in columns:
		if c == "parties":
			row[c] = parties.get(doc.name, "")
		else:  # field:<key>, blank when hidden from this user or not on this contract
			key = _field_key(c)
			row[c] = values.get(key) if access.get(key, "hidden") != "hidden" else None
	return row


def list_contracts(user: str, space: str | None = None, filters: list | None = None, search: str | None = None,
		columns: list | None = None, page: int = 0, page_size: int = 50) -> dict:
	"""{rows, total}: newest change first. Rows and total come from the same permission-filtered query."""
	columns = _check_columns(columns or [])
	page, page_size = max(cint(page), 0), cint(page_size)
	if not 1 <= page_size <= MAX_PAGE_SIZE:
		frappe.throw(_("page_size must be between 1 and {0}.").format(MAX_PAGE_SIZE))
	conditions = _filters(space, filters or [], user)
	if conditions is None:
		return {"rows": [], "total": 0}
	query = {"filters": conditions, "or_filters": _search(search), "user": user}
	total = frappe.get_list(CONTRACT, fields=[{"COUNT": "*", "as": "total"}], **query)[0].total
	names = frappe.get_list(CONTRACT, fields=["name"], order_by="modified desc, name desc", limit_start=page * page_size,
		limit_page_length=page_size, pluck="name", **query)
	# shortcut: contract_can and field_access cost a few small queries per row (space level, link, tasks); fine for
	# a page of at most 100. Batch space levels here if pages grow.
	docs = load_rows(names)
	parties = _parties(names) if "parties" in columns else {}
	spaces = _space_names({d.space for d in docs.values()})
	return {"rows": [_row(docs[n], user, columns, parties, spaces) for n in names if n in docs], "total": total}


# ---- Home ----

def _brief(names: list[str], user: str) -> dict[str, dict]:
	"""name -> {name, title, status} for the contracts the user can read, newest change first."""
	if not names:
		return {}
	return {r.name: r for r in frappe.get_list(CONTRACT, filters={"name": ["in", names]}, user=user,
		fields=["name", "title", "status", "sent_on", "expires_on"], order_by="modified desc", limit_page_length=0)}


def _to_sign(user: str) -> list[dict]:
	"""Sent contracts where the user owns a signer row in the current turn."""
	mine = frappe.get_all(PARTICIPANT, filters={"parenttype": CONTRACT, "user": user, "is_signer": 1,
		"status": ["!=", "Signed"]}, pluck="parent", distinct=True)
	sent = {n: r for n, r in _brief(mine, user).items() if r.status == "Sent"}
	docs = load_rows(list(sent))
	return [sent[n] for n in sent if any(p.user == user for p in current_turn(docs[n]))]


def _my_tasks(user: str) -> list[dict]:
	tasks = frappe.get_list(TASK, filters={"assignee": user, "status": "Open"}, user=user, limit_page_length=0,
		fields=["name", "task_type", "possibleworks_contract", "due_on"], order_by="creation asc")
	titles = _brief(list({t.possibleworks_contract for t in tasks}), user)
	return [{**t, "title": titles[t.possibleworks_contract].title} for t in tasks if t.possibleworks_contract in titles]


def _recent(user: str) -> list[dict]:
	"""The contracts the user last opened (their own Viewed entries), still readable, latest first."""
	viewed = frappe.get_all(ACTIVITY, filters={"user": user, "action": "Viewed", "participant": ["is", "not set"]},
		fields=["possibleworks_contract", {"MAX": "occurred_on", "as": "last_viewed"}],
		group_by="possibleworks_contract", order_by="last_viewed desc", limit_page_length=RECENT * 2)
	names = [r.possibleworks_contract for r in viewed]
	readable = _brief(names, user)
	return [readable[n] for n in names if n in readable][:RECENT]


def home_summary(user: str) -> dict:
	"""{to_sign, my_tasks, counts, recent}: counts per status over the contracts the user can open."""
	counts = frappe.get_list(CONTRACT, fields=["status", {"COUNT": "*", "as": "count"}], group_by="status", user=user)
	return {"to_sign": _to_sign(user), "my_tasks": _my_tasks(user), "counts": {r.status: r.count for r in counts},
		"recent": _recent(user)}
