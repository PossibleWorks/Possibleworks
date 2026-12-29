# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The contract list and the home summary, as one staff user may see them. Reads only: every query goes through
frappe.get_list (the permission hooks), and who sees what is decided in access.py."""

import re

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_fullname, get_year_start, getdate, today

from possibleworks.contracts.access import (
	ACTIVITY,
	CONTRACT,
	PARTICIPANT,
	SPACE,
	TASK,
	cached_space_reads,
	contract_can,
	contract_query_conditions,
	field_access,
	reaches_as_staff,
)
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Actor

PARTY = "Possibleworks Contract Party"
FIELD_VALUE = "Possibleworks Contract Field Value"
FIELD_ACCESS = "Possibleworks Contract Field Access"
DATA_FIELD = "Contract Data Field"
FIELD_PREFIX = "field:"
FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{0,139}$")
# Contract columns a filter may use (plus party and field:<key>).
FILTER_COLUMNS = ("status", "owner", "sent_on", "completed_on", "expires_on")
OPERATORS = {"equals": "=", "contains": "like", "before": "<", "after": ">"}
TEXT_OPERATORS = ("equals", "contains")
DATE_OPERATORS = ("equals", "before", "after")
DATE_COLUMNS = ("expires_on",)
DATETIME_COLUMNS = ("sent_on", "completed_on")
# Party and owner-name lookups start at this many characters (one letter matches nearly everything).
MIN_NAME_SEARCH = 2
# Columns a caller may add (plus field:<key>); every row always carries ROW_KEYS.
COLUMNS = ("parties",)
ROW_KEYS = ["name", "title", "status", "space", "owner", "modified", "sent_on", "completed_on", "expires_on", "source_pdf"]
MAX_PAGE_SIZE = 100
MAX_VALUE = 140
RECENT = 8
EXPIRING_WITHIN_DAYS = 7


# ---- Input checks ----

def _field_key(name: str) -> str | None:
	if not name.startswith(FIELD_PREFIX):
		return None
	key = name[len(FIELD_PREFIX):]
	if not FIELD_KEY.match(key) or not _known_field(key):
		frappe.throw(_("Unknown field {0}.").format(key))
	return key


def _known_field(key: str) -> bool:
	"""In the field library, or on some contract (a contract keeps its fields after a library field is removed)."""
	return bool(frappe.db.exists(DATA_FIELD, {"field_key": key})
		or frappe.db.exists(FIELD_VALUE, {"parenttype": CONTRACT, "field_key": key}))


def _check_filter(f) -> tuple[str, str, str]:
	if not isinstance(f, dict):
		frappe.throw(_("Each filter must be an object."))
	field, op, value = f.get("field"), f.get("op"), f.get("value")
	if not isinstance(field, str) or not (field in FILTER_COLUMNS or field == "party" or field.startswith(FIELD_PREFIX)):
		frappe.throw(_("Cannot filter on {0}.").format(field))
	dated = field in DATE_COLUMNS + DATETIME_COLUMNS
	if op not in OPERATORS or (field == "party" and op not in TEXT_OPERATORS) or (dated and op not in DATE_OPERATORS):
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
	"""A LIKE pattern for "contains": the user's own % and _ match only themselves."""
	return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _condition(op: str, value: str) -> list:
	return [OPERATORS[op], _like(value) if op == "contains" else value]


def _date_conditions(field: str, op: str, value: str) -> list[list]:
	"""A date filter on a Date or Datetime column: equals is the whole day, after is after that day, before is before it."""
	try:
		day = getdate(value)
	except Exception:
		day = None
	if not day:
		frappe.throw(_("{0} needs a date, not {1}.").format(field, value))
	# Frappe compares an unset date as the earliest one, so "before" would match every contract without one.
	is_set = [field, "is", "set"]
	if field in DATE_COLUMNS:
		return [[field, OPERATORS[op], day], is_set]
	start, end = f"{day} 00:00:00", f"{day} 23:59:59.999999"
	return {"equals": [[field, ">=", start], [field, "<=", end]], "after": [[field, ">", end]],
		"before": [[field, "<", start], is_set]}[op]


def _readable_parents(child: str, where: str, args: tuple, user: str) -> list[str]:
	"""Contracts the user can read with a `child` row matching `where`: the permission conditions are in the same
	query, so the result is never larger than what the user could list anyway."""
	cond = contract_query_conditions(user)
	return [r[0] for r in frappe.db.sql(
		f"""select distinct child.parent from `tab{child}` child join `tab{CONTRACT}` on `tab{CONTRACT}`.name = child.parent
		where child.parenttype = %s and ({where}){f" and {cond}" if cond else ""}""", (CONTRACT, *args))]


def _party_names(op: str, value: str, user: str) -> list[str]:
	arg = _like(value) if op == "contains" else value
	return _readable_parents(PARTY, f"child.legal_name {OPERATORS[op]} %s", (arg,), user)


def _field_names(key: str, op: str, value: str, user: str) -> list[str]:
	"""Contracts whose field `key` matches and is not hidden from `user`, so a filter never reveals a hidden value.
	Dates are stored as ISO text, so before/after compare as text; a number value compares as a number."""
	column = "child.value"
	try:
		float(value)
		if op in ("before", "after"):
			column = "cast(child.value as decimal(30, 6))"
	except ValueError:
		pass
	arg = _like(value) if op == "contains" else value
	names = _readable_parents(FIELD_VALUE, f"child.field_key = %s and coalesce(child.value, '') != '' and {column} {OPERATORS[op]} %s",
		(key, arg), user)
	return _visible_field(names, key, user)


def _visible_field(names: list[str], key: str, user: str) -> list[str]:
	"""Staff (admin, owner, space) read every field; the rest read the contract only through their own participant
	rows, so only those few contracts are loaded to check the field's access."""
	if not names:
		return []
	rows = frappe.get_all(CONTRACT, filters={"name": ["in", names]}, fields=["name", "owner", "space"])
	staff = reaches_as_staff(rows, user)
	others = [r.name for r in rows if r.name not in staff]
	if others:
		others = frappe.get_all(PARTICIPANT, filters={"parenttype": CONTRACT, "parent": ["in", others], "user": user},
			pluck="parent", distinct=True)
	loaded = load_rows(others)
	return [*staff, *(n for n, doc in loaded.items() if field_access(doc, Actor(user=user)).get(key, "hidden") != "hidden")]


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
			names = _party_names(op, value, user) if field == "party" else _field_names(key, op, value, user)
			if not names:
				return None
			out.append(["name", "in", names])
		elif field in DATE_COLUMNS + DATETIME_COLUMNS:
			out.extend(_date_conditions(field, op, value))
		else:
			out.append([field, *_condition(op, value)])
	return out


def _search(search: str | None, user: str) -> list | None:
	"""Title, number, owner (email or name) or a party's legal name contains the text."""
	text = (search or "").strip()[:MAX_VALUE]
	if not text:
		return None
	like = ["like", _like(text)]
	ors = [["title", *like], ["name", *like], ["owner", *like]]
	if len(text) >= MIN_NAME_SEARCH:
		for names, column in ((_party_names("contains", text, user), "name"),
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
	with cached_space_reads():
		return _list_contracts(user, space, filters, search, columns, page, page_size)


def _list_contracts(user, space, filters, search, columns, page, page_size) -> dict:
	columns = _check_columns(columns or [])
	page, page_size = max(cint(page), 0), cint(page_size)
	if not 1 <= page_size <= MAX_PAGE_SIZE:
		frappe.throw(_("page_size must be between 1 and {0}.").format(MAX_PAGE_SIZE))
	conditions = _filters(space, filters or [], user)
	if conditions is None:
		return {"rows": [], "total": 0}
	query = {"filters": conditions, "or_filters": _search(search, user), "user": user}
	total = frappe.get_list(CONTRACT, fields=[{"COUNT": "*", "as": "total"}], **query)[0].total
	names = frappe.get_list(CONTRACT, fields=["name"], order_by="modified desc, name desc", limit_start=page * page_size,
		limit_page_length=page_size, pluck="name", **query)
	# Space levels come from cached_space_reads; contract_can still costs a link and a task query per row (page <= 100).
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


def _expiring(user: str) -> list[dict]:
	"""Out for signature with the signing deadline within a week, soonest first."""
	return frappe.get_list(CONTRACT, filters={"status": "Sent", "expires_on": ["between", [today(), add_days(today(), EXPIRING_WITHIN_DAYS)]]},
		user=user, fields=["name", "title", "status", "sent_on", "expires_on"], order_by="expires_on asc", limit_page_length=0)


def _completed_this_year(user: str) -> int:
	return frappe.get_list(CONTRACT, fields=[{"COUNT": "*", "as": "total"}], user=user,
		filters={"status": "Completed", "completed_on": [">=", get_year_start(today())]})[0].total


def _recent(user: str) -> list[dict]:
	"""The contracts the user last opened (their own Viewed entries), still readable, latest first."""
	viewed = frappe.get_all(ACTIVITY, filters={"user": user, "action": "Viewed", "participant": ["is", "not set"]},
		fields=["possibleworks_contract", {"MAX": "occurred_on", "as": "last_viewed"}],
		group_by="possibleworks_contract", order_by="last_viewed desc", limit_page_length=RECENT * 2)
	names = [r.possibleworks_contract for r in viewed]
	readable = _brief(names, user)
	return [readable[n] for n in names if n in readable][:RECENT]


def home_summary(user: str) -> dict:
	"""{to_sign, my_tasks, expiring, completed_this_year, counts, recent}: counts per status over the contracts the user can open."""
	with cached_space_reads():
		return _home_summary(user)


def _home_summary(user: str) -> dict:
	counts = frappe.get_list(CONTRACT, fields=["status", {"COUNT": "*", "as": "count"}], group_by="status", user=user)
	return {"to_sign": _to_sign(user), "my_tasks": _my_tasks(user), "expiring": _expiring(user),
		"completed_this_year": _completed_this_year(user), "counts": {r.status: r.count for r in counts},
		"recent": _recent(user)}
