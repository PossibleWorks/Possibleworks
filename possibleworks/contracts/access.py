# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt
"""Single home for Contracts access rules (space level now; contract/field level later)."""

import contextlib

import frappe
from frappe.utils import cint, get_datetime

from possibleworks.contracts.people import CONTRACT_ROLES
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Access, Actor, FieldAcc

SPACE_RANK = {"View": 1, "Manage contracts": 2, "Link": 3, "Manage space": 4}
ADMIN_ROLES = {"Contract Admin"}
MEMBER = "Contract Space Member"
SPACE = "Contract Space"


def is_contract_admin(user: str) -> bool:
	return user == "Administrator" or bool(ADMIN_ROLES & set(frappe.get_roles(user)))


@contextlib.contextmanager
def cached_space_reads():
	"""For a read-only request (the contract list, the home summary): each user's grants and each space's lft/rgt are
	read once instead of once per row. Only inside this block, which writes nothing, so nothing can go stale."""
	if getattr(frappe.local, "contract_space_cache", None) is not None:
		yield  # already inside one
		return
	frappe.local.contract_space_cache = {}
	try:
		yield
	finally:
		frappe.local.contract_space_cache = None


def _cached(key: tuple, read):
	cache = getattr(frappe.local, "contract_space_cache", None)
	if cache is None:
		return read()
	if key not in cache:
		cache[key] = read()
	return cache[key]


def _grant_rows(user: str | None = None) -> list[tuple]:
	"""(lft, rgt, access, user, space) of every direct membership, of one user or of everyone."""
	return frappe.db.sql(
		f"""select s.lft, s.rgt, m.access, m.user, s.name from `tab{MEMBER}` m
		join `tab{SPACE}` s on s.name = m.parent
		where m.parenttype = %s {"and m.user = %s" if user else ""}""",
		(SPACE, user) if user else (SPACE,),
	)


def _grants(user: str) -> list[tuple[int, int, str]]:
	"""(lft, rgt, access) of every space the user is a direct member of; none without a Contracts role (removing the
	role removes space access; participant rows still work)."""
	return _cached(("grants", user), lambda: [g[:3] for g in _grant_rows(user)] if has_contracts_role(user) else [])


def _level(lft: int, rgt: int, grants) -> str | None:
	levels = [a for gl, gr, a in grants if gl <= lft and rgt <= gr and a in SPACE_RANK]
	return max(levels, key=SPACE_RANK.__getitem__, default=None)


def space_access(space: str, user: str) -> str | None:
	"""Highest level granted on this space or any ancestor, or None."""
	if is_contract_admin(user):
		return "Manage space"
	lft, rgt = _cached(("range", space), lambda: frappe.db.get_value(SPACE, space, ["lft", "rgt"])) or (None, None)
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


def has_contracts_role(user: str) -> bool:
	return is_contract_admin(user) or bool(set(CONTRACT_ROLES) & set(frappe.get_roles(user)))


def require_contracts_role(user: str | None = None) -> None:
	if not has_contracts_role(user or frappe.session.user):
		frappe.throw(frappe._("Not permitted."), frappe.PermissionError)


def _report_people(users) -> dict[str, bool]:
	"""Enabled members holding a Contracts role, each mapped to whether they are a Contract Admin."""
	enabled = set(frappe.get_all("User", filters={"name": ["in", list(users)], "enabled": 1}, pluck="name")) if users else set()
	held = frappe.get_all("Has Role", filters={"parenttype": "User", "parent": ["in", list(enabled)],
		"role": ["in", CONTRACT_ROLES]}, fields=["parent", "role"]) if enabled else []
	roles: dict[str, set] = {}
	for h in held:
		roles.setdefault(h.parent, set()).add(h.role)
	return {u: u == "Administrator" or bool(ADMIN_ROLES & roles.get(u, set()))
		for u in enabled if u == "Administrator" or u in roles}


def space_access_report() -> list[dict]:
	"""Contract Admin only: every member's level on every space (both trees), granted on the space itself (direct) or
	on an ancestor (inherited); a direct grant that is the highest level counts as direct. Members who are disabled or
	hold no Contracts role are left out (they reach nothing); a Contract Admin member shows as "Admin" (they reach
	every space through the role, so admins who are no space's member are not listed)."""
	require_contract_admin()
	spaces = frappe.get_all(SPACE, fields=["name", "space_name", "parent_contract_space", "space_for", "lft", "rgt"],
		order_by="lft asc")
	names = {s.name: s for s in spaces}
	by_user: dict[str, list] = {}
	direct: dict[tuple[str, str], list] = {}
	for lft, rgt, level, user, space in _grant_rows():
		by_user.setdefault(user, []).append((lft, rgt, level))
		direct.setdefault((user, space), []).append((lft, rgt, level))
	people = _report_people(by_user)

	def path(s) -> str:
		parts = []
		while s:
			parts.append(s.space_name or s.name)
			s = names.get(s.parent_contract_space)
		return " / ".join(reversed(parts))

	report = []
	for s in spaces:
		where = path(s)
		for user, grants in sorted(by_user.items()):
			level = _level(s.lft, s.rgt, grants)
			if not level or user not in people:
				continue
			own = _level(s.lft, s.rgt, direct.get((user, s.name), []))
			report.append({"space": s.name, "path": where, "tree": s.space_for, "user": user,
				"access": "Admin" if people[user] else level, "via": "direct" if own == level else "inherited"})
	return report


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


def visible_spaces(user: str, min_level: str = "View") -> list[str]:
	"""Spaces the user is a member of at `min_level` or higher, plus all descendants (one range query per grant)."""
	return _cached(("visible", user, min_level), lambda: _visible_spaces(user, min_level))


def _visible_spaces(user: str, min_level: str) -> list[str]:
	spaces: set[str] = set()
	for lft, rgt, a in _grants(user):
		if SPACE_RANK.get(a, 0) < SPACE_RANK[min_level]:
			continue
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


def _in_visible_spaces(doctype: str, column: str, user: str | None, min_level: str = "View") -> str:
	"""SQL condition limiting `column` of `doctype` to the user's visible spaces (shared by spaces, templates, contracts)."""
	user = user or frappe.session.user
	if is_contract_admin(user):
		return ""
	names = visible_spaces(user, min_level)
	if not names:
		return "1=0"
	return f"`tab{doctype}`.`{column}` in ({', '.join(frappe.db.escape(n) for n in names)})"


def space_query_conditions(user=None) -> str:
	return _in_visible_spaces(SPACE, "name", user)


TEMPLATE = "Possibleworks Contract Template"
CONTRACT = "Possibleworks Contract"
PARTICIPANT = "Possibleworks Contract Participant"
VERSION = "Possibleworks Contract Version"
ACTIVITY = "Possibleworks Contract Activity"
TASK = "Possibleworks Contract Task"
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
PARTICIPANT_KEYS = ("user", "email", "access", "role_key", "is_signer", "sign_order", "signature_method")
FIELD_ACCESS_KEYS = ("field_key", "role_key", "access")
# Set only by server flows (send, sign, remind), which save with ignore_permissions; a client save never changes them.
LOCKED_CONTRACT_KEYS = ("status", "sent_on", "expires_on", "completed_on", "content_hash", "signed_pdf", "pdf_hash",
	"source_pdf", "completed_notice_sent_on")
LOCKED_PARTICIPANT_KEYS = ("status", "signed_on", "signed_ip", "user_agent", "signature_file", "signed_content_hash",
	"token_hash", "token_expires_on", "replaced_token_hash", "link_sent_on", "last_reminded_on", "otp_hash",
	"otp_expires_on", "otp_attempts", "otp_window_start", "otp_send_count")


def stored_state(doc) -> frappe._dict:
	"""Owner, space, locked columns, participants and field_access as saved. A client-sent doc is never trusted for access to an existing contract."""
	if doc.is_new():
		return frappe._dict(owner=doc.owner, space=doc.get("space"), participants=doc.get("participants") or [],
			field_access=doc.get("field_access") or [])
	rows = lambda dt, keys: frappe.get_all(dt, filters={"parent": doc.name, "parenttype": CONTRACT}, fields=list(keys), order_by="idx")
	return frappe._dict(frappe.db.get_value(CONTRACT, doc.name, ["owner", "space", *LOCKED_CONTRACT_KEYS], as_dict=True),
		participants=rows(PARTICIPANT, ("name", *PARTICIPANT_KEYS, "full_name", "mobile", *LOCKED_PARTICIPANT_KEYS)),
		field_access=rows("Possibleworks Contract Field Access", FIELD_ACCESS_KEYS))


def _staff_access(user: str, stored) -> Access | None:
	"""Owner (Full) or the space level, leaving admins and participant rows out."""
	if stored.owner == user:
		return "Full"
	space_level = space_access(stored.space, user) if stored.space else None
	return SPACE_TO_CONTRACT.get(space_level)


def _row_access(user: str, stored) -> list:
	return [p.get("access") for p in stored.participants if p.get("user") == user]


def contract_access(doc, user: str, stored=None) -> Access | None:
	"""Highest of: admin or owner (Full), the user's participant rows, and the space level (all as stored)."""
	if is_contract_admin(user):
		return "Full"
	stored = stored or stored_state(doc)
	return _max_access([_staff_access(user, stored), *_row_access(user, stored)])


def row_signature(rows, keys) -> list[tuple]:
	return sorted(tuple(str(r.get(k) or "") for k in keys) for r in rows)


def _locked(row, doctype: str, keys, blank_status: str) -> tuple:
	"""Locked columns normalised so a DB row and a client-sent row compare equal (dates as datetimes, 0 and the default status as blank)."""
	meta, out = frappe.get_meta(doctype), []
	for k in keys:
		v, ft = row.get(k), meta.get_field(k).fieldtype
		if ft in ("Date", "Datetime"):
			v = get_datetime(v) if v else None
		elif ft == "Int":
			v = cint(v)
		out.append("" if not v or (k == "status" and v == blank_status) else str(v))
	return tuple(out)


def _check_locked_columns(doc, stored) -> None:
	"""Status, sending and signing columns: unchanged on a client save, blank on a client insert or a new row, and a row holding any is never removed."""
	blank = lambda keys: ("",) * len(keys)
	before = _locked(stored, CONTRACT, LOCKED_CONTRACT_KEYS, "Draft") if stored else blank(LOCKED_CONTRACT_KEYS)
	old_rows = {p.name: _locked(p, PARTICIPANT, LOCKED_PARTICIPANT_KEYS, "Pending") for p in stored.participants} if stored else {}
	new_rows = {p.name: _locked(p, PARTICIPANT, LOCKED_PARTICIPANT_KEYS, "Pending") for p in doc.participants}
	changed = before != _locked(doc, CONTRACT, LOCKED_CONTRACT_KEYS, "Draft") or any(
		new_rows.get(n, blank(LOCKED_PARTICIPANT_KEYS)) != old_rows.get(n, blank(LOCKED_PARTICIPANT_KEYS))
		for n in old_rows.keys() | new_rows.keys())
	if changed:
		frappe.throw(frappe._("Status, sending and signing details change only through their own actions."), frappe.PermissionError)


# Who a participant row is; fixed once that person has started signing (viewed, signed or declined), and for every
# signer once the contract is sent (their link and code already went to that email and mobile).
SIGNING_PERSON_KEYS = ("user", "email", "full_name", "mobile", "role_key")


def _check_signing_people(doc, stored) -> None:
	"""A row whose stored status is past Pending, or a signer of a sent contract, keeps its person, so a signature
	never moves to someone else."""
	sent = bool(stored) and stored.status not in EDITABLE_STATUSES
	started = {p.name: p for p in (stored.participants if stored else [])
		if (p.get("status") or "Pending") != "Pending" or (sent and cint(p.get("is_signer")))}
	for row in doc.participants:
		old = started.get(row.name)
		if old and any((row.get(k) or "") != (old.get(k) or "") for k in SIGNING_PERSON_KEYS):
			frappe.throw(frappe._("{0} has started signing, so who they are can't change.").format(
				old.get("full_name") or old.get("email") or old.get("user")), frappe.PermissionError)


def _check_body_lock(doc, stored) -> None:
	"""Sending locks the text for every save, server flows included; withdrawing (back to Draft) unlocks it."""
	before = doc.get_doc_before_save() if stored else None
	if before and stored.status not in EDITABLE_STATUSES and (before.body_html or "") != (doc.body_html or ""):
		frappe.throw(frappe._("The text of a sent contract can't change. Withdraw it first."), frappe.PermissionError)


def _keep_private_note(doc, stored, user: str) -> None:
	"""Only the owner reads or writes the private note. Other users' forms never hold it (it's not readable to them),
	so their client save would write it back empty: keep the stored note instead."""
	if stored and user != stored.owner:
		doc.private_note = frappe.db.get_value(CONTRACT, doc.name, "private_note")


def check_contract_changes(doc, stored, user: str | None = None) -> None:
	"""Called first in validate with the stored state (None for a new contract). On every save the sent text stays locked.
	On every client save: locked columns
	never change; only admins change the owner; only Full changes who has access or field access."""
	user = user or frappe.session.user
	_check_body_lock(doc, stored)
	if doc.flags.ignore_permissions:
		return
	_check_locked_columns(doc, stored)
	_check_signing_people(doc, stored)
	_keep_private_note(doc, stored, user)
	if doc.is_new() or is_contract_admin(user):
		return
	if doc.owner != stored.owner:
		frappe.throw(frappe._("Only a Contract Admin can change the owner."), frappe.PermissionError)
	changed = (row_signature(doc.participants, PARTICIPANT_KEYS) != row_signature(stored.participants, PARTICIPANT_KEYS)
		or row_signature(doc.field_access, FIELD_ACCESS_KEYS) != row_signature(stored.field_access, FIELD_ACCESS_KEYS))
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


def unfilled_required(doc, role_keys, written: bool) -> list[str]:
	"""Labels of empty required fields that these roles may write (`written`), or that none of them may (not `written`).
	Signers fill their own Write fields on their turn, so sending checks the rest and signing checks the signer's own."""
	writes = {a.field_key for a in doc.field_access if a.access == "Write" and a.role_key in role_keys}
	return [f.label for f in doc.fields if cint(f.required) and f.value in (None, "") and (f.field_key in writes) == written]


def field_access_for(doc, role_key: str | None) -> dict[str, FieldAcc]:
	"""One role's grid row; a field with no row is not listed (readable)."""
	if not role_key:
		return {}
	return {a.field_key: a.access.lower() for a in doc.field_access if a.role_key == role_key and a.access}


def _staff_field_access(doc, user: str | None) -> FieldAcc:
	"""Edit or Full: write in Draft, read after. Any other staff access (e.g. space View): read. Uses the doc's own rows (it is stored)."""
	if not user:
		return "hidden"
	if is_contract_admin(user):
		staff = level = "Full"
	else:
		staff = _staff_access(user, doc)
		level = _max_access([staff, *_row_access(user, doc)])
	if level in ("Edit", "Full"):
		return "write" if doc.status == "Draft" else "read"
	return "read" if staff else "hidden"


def _participant_field_access(doc, row, keys) -> dict[str, FieldAcc]:
	"""A role's grid row (no row = read). Write needs a share above View, and Draft or their turn once Sent.
	Without a role (shared): read, but hidden wherever any role is hidden."""
	if not row.role_key:
		hidden = {a.field_key for a in doc.field_access if a.access == "Hidden"}
		return {k: "hidden" if k in hidden else "read" for k in keys}
	may_write = row.access != "View" and (
		doc.status == "Draft" or (doc.status == "Sent" and row.name in {p.name for p in current_turn(doc)}))
	grid = field_access_for(doc, row.role_key)
	return {k: "read" if grid.get(k, "read") == "write" and not may_write else grid.get(k, "read") for k in keys}


def field_access(doc, actor: Actor) -> dict[str, FieldAcc]:
	"""Hidden / read / write per field for one actor: the best of their staff access and each of their participant rows.
	Judged on the doc's own owner, status and rows, so pass a contract loaded from the database, never a client-sent one."""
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


def can_fill_new_field(doc, actor: Actor) -> bool:
	"""A field added in the same save: only staff who may write every field (Edit or Full, Draft, nobody signed)."""
	return not actor.participant and not is_frozen(doc) and _staff_field_access(doc, actor.user) == "write"


def _manages_contracts(space: str | None, user: str) -> bool:
	level = space_access(space, user) if space else None
	return bool(level) and SPACE_RANK[level] >= SPACE_RANK["Manage contracts"]


def can_link(name: str, user: str) -> bool:
	"""Spec 4.3: linking needs Link on the contract's space, or being its owner or a Full participant (admins always)."""
	if is_contract_admin(user):
		return True
	row = frappe.db.get_value(CONTRACT, name, ["owner", "space"], as_dict=True)
	if not row:
		return False
	if row.owner == user or frappe.db.exists(PARTICIPANT, {"parent": name, "parenttype": CONTRACT, "user": user, "access": "Full"}):
		return True
	level = space_access(row.space, user) if row.space else None
	return bool(level) and SPACE_RANK[level] >= SPACE_RANK["Link"]


def contract_has_permission(doc, ptype=None, user=None) -> bool:
	"""Create needs Manage contracts on the space; read View; write Edit; the rest Full. A move needs Manage contracts on both spaces.
	Never Frappe's own share: participant rows are the only way to share a contract."""
	user = user or frappe.session.user
	if ptype == "share":
		return False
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


def contract_query_conditions(user=None, min_access: Access = "View") -> str:
	"""Owner, or in a visible space, or a participant row for the user; admins see all. `min_access` narrows
	the participant rows and spaces to those granting at least that contract level (the owner is always Full)."""
	user = user or frappe.session.user
	levels = tuple(a for a, rank in ACCESS_RANK.items() if rank >= ACCESS_RANK[min_access])
	min_space = min(SPACE_RANK, key=lambda s: SPACE_RANK[s] if ACCESS_RANK[SPACE_TO_CONTRACT[s]] >= ACCESS_RANK[min_access] else 99)
	in_space = _in_visible_spaces(CONTRACT, "space", user, min_space)
	if not in_space:
		return ""
	parts = [
		f"`tab{CONTRACT}`.`owner` = {frappe.db.escape(user)}",
		f"exists (select 1 from `tab{PARTICIPANT}` p where p.parent = `tab{CONTRACT}`.`name` "
		f"and p.parenttype = {frappe.db.escape(CONTRACT)} and p.user = {frappe.db.escape(user)} "
		f"and p.access in ({', '.join(frappe.db.escape(a) for a in levels)}))",
	]
	if in_space != "1=0":
		parts.append(in_space)
	return "(" + " or ".join(parts) + ")"



def refuse_contract_docshare(doc, method=None) -> None:
	"""DocShare validate (hooks.py): Frappe ORs a user's DocShares into list conditions, so none may exist for a contract."""
	if doc.share_doctype == CONTRACT:
		frappe.throw(frappe._("Share a contract from the contract itself."))


def readable_restricted(doc, user: str) -> list[tuple]:
	"""(row, fieldname, value) of the permlevel 1 columns `user` may read on a stored contract: values of fields not
	hidden from them, and the private note for its owner. The doctype JSON puts values and the note at permlevel 1
	and signing secrets (token, code, IP) at permlevel 2, with no role reading either, so Frappe's list and report
	reads never return them and a document read (the controller) puts back only these."""
	visible = field_access(doc, Actor(user=user))
	out = [(f, "value", f.value) for f in doc.fields if visible.get(f.field_key, "hidden") != "hidden"]
	if doc.owner == user:
		out.append((doc, "private_note", doc.private_note))
	return out


def data_field_has_permission(doc, ptype=None, user=None) -> bool:
	"""The field library (hooks.py): any Contracts role reads it; only a Contract Admin changes it."""
	user = user or frappe.session.user
	return has_contracts_role(user) if ptype in (None, "read", "select", "report") else is_contract_admin(user)


def reaches_as_staff(rows, user: str) -> set[str]:
	"""Names of contract rows (name, owner, space) the user reaches as admin, owner or through a space. Staff access
	reads every field (_staff_field_access), so only the other rows can hide a field from this user."""
	if is_contract_admin(user):
		return {r.name for r in rows}
	spaces = set(visible_spaces(user))
	return {r.name for r in rows if r.owner == user or r.space in spaces}


# Versions hold the body and every field value, so reading one needs Edit; activity holds no values, so View.
def _history_has_permission(doc, ptype, user, needed: str) -> bool:
	user = user or frappe.session.user
	if ptype not in (None, "read", "select") or not doc.get("possibleworks_contract"):
		return False
	return contract_has_permission(frappe.get_doc(CONTRACT, doc.possibleworks_contract), needed, user)


def version_has_permission(doc, ptype=None, user=None) -> bool:
	"""Versions (hooks.py): readable only with Edit or Full on their contract; never written through permissions."""
	return _history_has_permission(doc, ptype, user, "write")


def activity_has_permission(doc, ptype=None, user=None) -> bool:
	"""Activity (hooks.py): readable exactly when its contract is; never written through permissions."""
	return _history_has_permission(doc, ptype, user, "read")


def _history_conditions(doctype: str, user, min_access: Access) -> str:
	"""Rows whose contract the user can see at `min_access` (the contract's own conditions, as a subquery)."""
	cond = contract_query_conditions(user, min_access)
	return f"`tab{doctype}`.`possibleworks_contract` in (select `name` from `tab{CONTRACT}` where {cond})" if cond else ""


def task_has_permission(doc, ptype=None, user=None) -> bool:
	"""Tasks (hooks.py): readable exactly when their contract is; written only by the task services."""
	return _history_has_permission(doc, ptype, user, "read")


def version_query_conditions(user=None) -> str:
	return _history_conditions(VERSION, user, "Edit")


def activity_query_conditions(user=None) -> str:
	return _history_conditions(ACTIVITY, user, "View")


def task_query_conditions(user=None) -> str:
	return _history_conditions(TASK, user, "View")


def require_contract_permission(name: str, ptype: str, user: str) -> None:
	"""Raise PermissionError unless `user` has `ptype` on the contract (reads of its versions and activity go through here)."""
	if not frappe.get_doc(CONTRACT, name).has_permission(ptype, user=user):
		frappe.throw(frappe._("Not permitted."), frappe.PermissionError)


# Statuses in which the text and values may still change (sending locks them).
EDITABLE_STATUSES = ("Draft", "Waiting for approval", "Ready")
# Statuses a contract may be sent from (a Draft still needs every blocking approval approved).
SENDABLE_STATUSES = ("Draft", "Ready")


def contract_can(doc, user: str, stored=None) -> dict[str, bool]:
	"""What the contract page and the contract list may offer `user` (show/hide only; every action checks again on its
	own). Judged on the stored contract, so pass one loaded from the database (the list passes its rows as `stored`)."""
	level = contract_access(doc, user, stored)
	editor = ACCESS_RANK.get(level, 0) >= ACCESS_RANK["Edit"]
	manages = _manages_contracts(doc.space, user)
	return {
		"edit": editor and doc.status in EDITABLE_STATUSES,
		"rename": editor and doc.status in EDITABLE_STATUSES,
		# A copy is a new contract in the same space; a Sign-a-PDF contract's text is its PDF, which is not copied.
		"duplicate": manages and not doc.source_pdf,
		# The target space is checked on the move (Manage contracts on both, contract_has_permission).
		"move": manages,
		"delete": level == "Full" and doc.status == "Draft",
		"share": level == "Full",
		"send": editor and doc.status in SENDABLE_STATUSES,
		"sign": doc.status == "Sent" and any(p.user == user for p in current_turn(doc)),
		"withdraw": editor and doc.status == "Sent",
		"amend": editor and doc.status == "Completed",
		"link": can_link(doc.name, user),
		"versions": editor,
		"restore": editor and doc.status == "Draft",
		"submit_for_approval": editor and doc.status == "Draft" and bool(frappe.db.exists(TASK, {
			"possibleworks_contract": doc.name, "task_type": "Approval", "status": ["in", ("Open", "Rejected")]})),
		"add_task": editor,
		"attach": editor,
	}
