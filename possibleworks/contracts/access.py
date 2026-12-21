# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt
"""Single home for Contracts access rules (space level now; contract/field level later)."""

import frappe

from possibleworks.contracts.render_inputs import field_access_for
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Access, Actor, FieldAcc

SPACE_RANK = {"View": 1, "Manage contracts": 2, "Link": 3, "Manage space": 4}
ADMIN_ROLES = {"Contract Admin", "System Manager"}
MEMBER = "Contract Space Member"
SPACE = "Contract Space"


def is_contract_admin(user: str) -> bool:
	return user == "Administrator" or bool(ADMIN_ROLES & set(frappe.get_roles(user)))


def _grants(user: str) -> list[tuple[int, int, str]]:
	"""(lft, rgt, access) of every space the user is a direct member of."""
	return frappe.db.sql(
		f"""select s.lft, s.rgt, m.access from `tab{MEMBER}` m
		join `tab{SPACE}` s on s.name = m.parent
		where m.parenttype = %s and m.user = %s""",
		(SPACE, user),
	)


def _level(lft: int, rgt: int, grants) -> str | None:
	levels = [a for gl, gr, a in grants if gl <= lft and rgt <= gr and a in SPACE_RANK]
	return max(levels, key=SPACE_RANK.__getitem__, default=None)


def space_access(space: str, user: str) -> str | None:
	"""Highest level granted on this space or any ancestor, or None."""
	if is_contract_admin(user):
		return "Manage space"
	lft, rgt = frappe.db.get_value(SPACE, space, ["lft", "rgt"]) or (None, None)
	if lft is None:
		return None
	return _level(lft, rgt, _grants(user))


def space_access_many(rows, user: str) -> dict[str, str | None]:
	"""space_access for many rows carrying name/lft/rgt, with a single grants query."""
	if is_contract_admin(user):
		return {r.name: "Manage space" for r in rows}
	grants = _grants(user)
	return {r.name: _level(r.lft, r.rgt, grants) for r in rows}


def require_contract_admin(user: str | None = None) -> None:
	if not is_contract_admin(user or frappe.session.user):
		frappe.throw(frappe._("Only a Contract Admin can do this."), frappe.PermissionError)


def can_create_contracts(user: str) -> bool:
	"""Admins, or Contract Users with Manage contracts (or higher) on some Contracts space."""
	if is_contract_admin(user):
		return True
	if "Contract User" not in frappe.get_roles(user):
		return False
	levels = tuple(a for a, rank in SPACE_RANK.items() if rank >= SPACE_RANK["Manage contracts"])
	return bool(frappe.db.sql(
		f"""select 1 from `tab{MEMBER}` m join `tab{SPACE}` s on s.name = m.parent
		where m.parenttype = %s and m.user = %s and m.access in %s and s.space_for = 'Contracts' limit 1""",
		(SPACE, user, levels),
	))


def visible_spaces(user: str) -> list[str]:
	"""Spaces the user is a member of, plus all descendants (one range query per grant)."""
	spaces: set[str] = set()
	for lft, rgt, _a in _grants(user):
		spaces.update(frappe.get_all(SPACE, filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name"))
	return sorted(spaces)


def space_has_permission(doc, ptype=None, user=None) -> bool:
	user = user or frappe.session.user
	if is_contract_admin(user):
		return True
	# A new space is judged by its parent; a top-level space needs an admin role.
	target = doc.name if not doc.is_new() else doc.get("parent_contract_space")
	level = space_access(target, user) if target else None
	needed = "View" if ptype in (None, "read", "select") else "Manage space"
	return bool(level) and SPACE_RANK[level] >= SPACE_RANK[needed]


def check_space_move(doc, user=None) -> None:
	"""Re-parenting an existing space needs Manage space on the new parent; top level needs admin."""
	user = user or frappe.session.user
	if doc.is_new() or doc.flags.ignore_permissions or not doc.has_value_changed("parent_contract_space"):
		return
	new_parent = doc.parent_contract_space
	if is_contract_admin(user):
		return
	if not new_parent or space_access(new_parent, user) != "Manage space":
		frappe.throw(frappe._("Not permitted to move this space there."), frappe.PermissionError)


def _in_visible_spaces(doctype: str, column: str, user: str | None) -> str:
	"""SQL condition limiting `column` of `doctype` to the user's visible spaces (shared by spaces, templates, contracts)."""
	user = user or frappe.session.user
	if is_contract_admin(user):
		return ""
	names = visible_spaces(user)
	if not names:
		return "1=0"
	return f"`tab{doctype}`.`{column}` in ({', '.join(frappe.db.escape(n) for n in names)})"


def space_query_conditions(user=None) -> str:
	return _in_visible_spaces(SPACE, "name", user)


TEMPLATE = "Possibleworks Contract Template"
CONTRACT = "Possibleworks Contract"
PARTICIPANT = "Possibleworks Contract Participant"
PREVIEWABLE = (TEMPLATE, CONTRACT)
ACCESS_RANK = {"View": 1, "Fill": 2, "Edit": 3, "Full": 4}
# What each space level grants on the contracts inside that space.
SPACE_TO_CONTRACT = {"View": "View", "Manage contracts": "Edit", "Link": "Edit", "Manage space": "Full"}


def template_has_permission(doc, ptype=None, user=None) -> bool:
	"""Read needs View on the template's space; anything else needs Manage contracts (old space too on a move)."""
	user = user or frappe.session.user
	if is_contract_admin(user):
		return True
	needed = "View" if ptype in (None, "read", "select") else "Manage contracts"
	spaces = {doc.get("space")}
	if not doc.is_new() and needed != "View":
		spaces.add(frappe.db.get_value(TEMPLATE, doc.name, "space"))
	return all(s and (lv := space_access(s, user)) and SPACE_RANK[lv] >= SPACE_RANK[needed] for s in spaces)


def template_query_conditions(user=None) -> str:
	return _in_visible_spaces(TEMPLATE, "space", user)


def _max_access(levels) -> str | None:
	return max((a for a in levels if a in ACCESS_RANK), key=ACCESS_RANK.__getitem__, default=None)


# Participant columns that decide who can do what; changing any of them needs Full.
PARTICIPANT_KEYS = ("user", "email", "access", "role_key", "is_signer", "sign_order")


FIELD_ACCESS_KEYS = ("field_key", "role_key", "access")


def stored_state(doc) -> frappe._dict:
	"""Owner, space, participants and field_access as saved. A client-sent doc is never trusted for access to an existing contract."""
	if doc.is_new():
		return frappe._dict(owner=doc.owner, space=doc.get("space"), participants=doc.get("participants") or [],
			field_access=doc.get("field_access") or [])
	owner, space = frappe.db.get_value(CONTRACT, doc.name, ["owner", "space"])
	rows = lambda dt, keys: frappe.get_all(dt, filters={"parent": doc.name, "parenttype": CONTRACT}, fields=list(keys), order_by="idx")
	return frappe._dict(owner=owner, space=space, participants=rows(PARTICIPANT, PARTICIPANT_KEYS),
		field_access=rows("Possibleworks Contract Field Access", FIELD_ACCESS_KEYS))


def _staff_access(user: str, stored) -> Access | None:
	"""Access from being admin or owner (Full) or a space member, leaving participant rows out."""
	if is_contract_admin(user) or stored.owner == user:
		return "Full"
	space_level = space_access(stored.space, user) if stored.space else None
	return SPACE_TO_CONTRACT.get(space_level)


def contract_access(doc, user: str, stored=None) -> Access | None:
	"""Highest of: admin or owner (Full), the user's participant rows, and the space level (all as stored)."""
	if is_contract_admin(user):
		return "Full"
	stored = stored or stored_state(doc)
	return _max_access([_staff_access(user, stored)] + [p.get("access") for p in stored.participants if p.get("user") == user])


def _signature(rows, keys) -> list[tuple]:
	return sorted(tuple(str(r.get(k) or "") for k in keys) for r in rows)


def check_contract_changes(doc, stored, user: str | None = None) -> None:
	"""Called first in validate with the stored state: only admins change the owner; only Full changes who has access or field access."""
	user = user or frappe.session.user
	if doc.is_new() or doc.flags.ignore_permissions or is_contract_admin(user):
		return
	if doc.owner != stored.owner:
		frappe.throw(frappe._("Only a Contract Admin can change the owner."), frappe.PermissionError)
	changed = (_signature(doc.participants, PARTICIPANT_KEYS) != _signature(stored.participants, PARTICIPANT_KEYS)
		or _signature(doc.field_access, FIELD_ACCESS_KEYS) != _signature(stored.field_access, FIELD_ACCESS_KEYS))
	if changed and contract_access(doc, user, stored) != "Full":
		frappe.throw(frappe._("Only someone with Full access can change who has access."), frappe.PermissionError)


def reject_standalone_child_save(doc) -> None:
	"""Call from every contract child's validate. Frappe runs a child's validate only on a standalone save
	(Document.update_child_table just db_updates rows during a parent save), so this blocks the
	/api/resource and frappe.client.save routes that would skip the parent's access checks."""
	if not doc.flags.ignore_permissions:
		frappe.throw(frappe._("Save the contract itself, not its rows."), frappe.PermissionError)


FIELD_RANK = {"hidden": 0, "read": 1, "write": 2}


def is_frozen(doc) -> bool:
	"""Values lock once anyone has signed, so a later fill never changes what an earlier signer saw."""
	return any(p.status == "Signed" for p in doc.participants)


def _staff_field_access(doc, user: str | None) -> FieldAcc:
	"""Edit or Full: write in Draft, read after. Any other staff access (e.g. space View): read."""
	if not user:
		return "hidden"
	stored = stored_state(doc)
	if contract_access(doc, user, stored) in ("Edit", "Full"):
		return "write" if doc.status == "Draft" else "read"
	return "read" if _staff_access(user, stored) else "hidden"


def _participant_field_access(doc, row, keys) -> dict[str, FieldAcc]:
	"""A role's grid row (no row = read), with write only in Draft or on their turn once Sent.
	Without a role (shared): read, but hidden wherever any role is hidden."""
	if not row.role_key:
		hidden = {a.field_key for a in doc.field_access if a.access == "Hidden"}
		return {k: "hidden" if k in hidden else "read" for k in keys}
	may_write = doc.status == "Draft" or (doc.status == "Sent" and row.name in {p.name for p in current_turn(doc)})
	grid = field_access_for(doc, row.role_key)
	return {k: "read" if grid.get(k, "read") == "write" and not may_write else grid.get(k, "read") for k in keys}


def field_access(doc, actor: Actor) -> dict[str, FieldAcc]:
	"""Hidden / read / write per field for one actor: the best of their staff access and each of their participant rows.
	Judged on the doc's own status and rows, so pass a contract loaded from the database, never a client-sent one."""
	keys = [f.field_key for f in doc.fields]
	if actor.participant:
		base, rows = "hidden", [p for p in doc.participants if p.name == actor.participant]
	else:
		base, rows = _staff_field_access(doc, actor.user), [p for p in doc.participants if actor.user and p.user == actor.user]
	result = dict.fromkeys(keys, base)
	for row in rows:
		for k, acc in _participant_field_access(doc, row, keys).items():
			result[k] = max(result[k], acc, key=FIELD_RANK.__getitem__)
	if is_frozen(doc):
		return {k: "read" if acc == "write" else acc for k, acc in result.items()}
	return result


def _manages_contracts(space: str | None, user: str) -> bool:
	level = space_access(space, user) if space else None
	return bool(level) and SPACE_RANK[level] >= SPACE_RANK["Manage contracts"]


def contract_has_permission(doc, ptype=None, user=None) -> bool:
	"""Create needs Manage contracts on the space; read View; write Edit; the rest Full. A move needs Manage contracts on both spaces."""
	user = user or frappe.session.user
	if is_contract_admin(user):
		return True
	if doc.is_new():
		return _manages_contracts(doc.get("space"), user)
	needed = {None: "View", "read": "View", "select": "View", "print": "View", "write": "Edit"}.get(ptype, "Full")
	level = contract_access(doc, user)
	if not level or ACCESS_RANK[level] < ACCESS_RANK[needed]:
		return False
	if needed == "View":
		return True
	old_space = frappe.db.get_value(CONTRACT, doc.name, "space")
	return old_space == doc.get("space") or (_manages_contracts(old_space, user) and _manages_contracts(doc.get("space"), user))


def contract_query_conditions(user=None) -> str:
	"""Owner, or in a visible space, or a participant row for the user; admins see all."""
	user = user or frappe.session.user
	in_space = _in_visible_spaces(CONTRACT, "space", user)
	if not in_space:
		return ""
	parts = [
		f"`tab{CONTRACT}`.`owner` = {frappe.db.escape(user)}",
		f"exists (select 1 from `tab{PARTICIPANT}` p where p.parent = `tab{CONTRACT}`.`name` "
		f"and p.parenttype = {frappe.db.escape(CONTRACT)} and p.user = {frappe.db.escape(user)})",
	]
	if in_space != "1=0":
		parts.append(in_space)
	return "(" + " or ".join(parts) + ")"
