# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""A Purchase Receipt is approved by whoever asked for the goods, not by everyone who
holds the approver role.

The role on the workflow transition says who MAY approve receipts in general; it cannot
say who should approve THIS one, because a Frappe workflow routes by role only. So the
person is worked out when the receipt is sent for approval and stored on the receipt
(`receipt_approvers`), and two things read it:

- `guard_receipt_approval` (validate) refuses the approval step from anyone else, so the
  rule holds in the desk and over the API, not only in the PossibleWorks card.
- `workflow_service.get_workflow_position` returns it as `assigned_to`, and pw-server
  sends the approval card to those users instead of to every role holder.

Who it is, for each Material Request the receipt traces back to:
  1. the user who raised the Material Request (falling back to the Purchase Indent's
     author when there is no request behind it);
  2. their reporting manager instead, if that user raised the receipt themselves (nobody
     signs off their own receipt), is disabled, or does not hold the approver role.
Several requests from different people give several approvers, any one of whom may act.
When nobody qualifies the field stays empty and the step falls back to plain role-based
approval, exactly as before this existed.

The approval step is the workflow's final one: every transition out of a state from
which some transition submits the document (Approve, and its sibling Reject). Read from
the workflow itself, so state names and role names are not hard-coded here.
"""

import frappe
from frappe import _
from frappe.model.workflow import get_workflow_name

from possibleworks.finance.queries import _PURPOSE_LINK_DOCTYPES, _PURPOSE_SOURCES

DOCTYPE = "Purchase Receipt"
APPROVERS_FIELD = "receipt_approvers"
_MAX_DEPTH = 6


def guard_receipt_approval(doc, method=None):
	"""Store the approvers when the receipt enters the approval step, and allow only them
	to move it out of that step."""
	if doc.doctype != DOCTYPE or doc.is_new() or not doc.meta.has_field(APPROVERS_FIELD):
		return

	gate = _approval_gate(doc.doctype)
	if not gate:
		return
	state_field, gated_states, roles = gate

	old_state = frappe.db.get_value(doc.doctype, doc.name, state_field)
	new_state = doc.get(state_field)
	if old_state == new_state:
		return

	if new_state in gated_states and doc.docstatus == 0:
		doc.set(APPROVERS_FIELD, "\n".join(resolve_receipt_approvers(doc, roles)))
		return

	if old_state in gated_states:
		allowed = split_users(frappe.db.get_value(doc.doctype, doc.name, APPROVERS_FIELD))
		user = frappe.session.user
		if allowed and user not in allowed and user != "Administrator":
			names = ", ".join(frappe.utils.get_fullname(u) for u in allowed)
			frappe.throw(
				_("Only {0} can approve or reject this Purchase Receipt.").format(names),
				frappe.PermissionError,
				title=_("Not the receipt approver"),
			)


def assigned_approvers(doc, current_state):
	"""Users the current workflow step is restricted to, or [] when it is open to every
	role holder. Used by get_workflow_position to route the approval card."""
	if doc.doctype != DOCTYPE or not doc.meta.has_field(APPROVERS_FIELD):
		return []
	gate = _approval_gate(doc.doctype)
	if not gate or current_state not in gate[1]:
		return []
	return split_users(doc.get(APPROVERS_FIELD))


def resolve_receipt_approvers(doc, roles):
	raiser = doc.owner
	approvers = []
	for requester in _requesters(doc):
		approver = requester
		if requester == raiser or not _can_approve(requester, roles):
			manager = _manager_of(requester)
			approver = manager if manager and manager != raiser and _can_approve(manager, roles) else None
		if approver and approver not in approvers:
			approvers.append(approver)
	return approvers


def split_users(value):
	return [u.strip() for u in (value or "").replace(",", "\n").splitlines() if u.strip()]


def _approval_gate(doctype):
	"""(state field, states the approval step leaves from, roles allowed to act there)."""
	workflow_name = get_workflow_name(doctype)
	if not workflow_name:
		return None
	workflow = frappe.get_cached_doc("Workflow", workflow_name)
	submitted = {s.state for s in workflow.states if str(s.doc_status) == "1"}
	gated_states = {t.state for t in workflow.transitions if t.next_state in submitted}
	if not gated_states:
		return None
	roles = {t.allowed for t in workflow.transitions if t.state in gated_states and t.allowed}
	return workflow.workflow_state_field, gated_states, roles


def _requesters(doc):
	"""Users who raised the Material Requests behind the receipt, in item order. Falls back
	to the Purchase Indents' authors when no Material Request is reachable."""
	queue, seen = [], set()

	def push(doctype, name):
		if name and (doctype, name) not in seen:
			seen.add((doctype, name))
			queue.append((doctype, name))

	_, link_fields = _PURPOSE_SOURCES[DOCTYPE]
	for row in doc.get("items") or []:
		for field in link_fields:
			push(_PURPOSE_LINK_DOCTYPES[field], row.get(field))

	requests, indents = [], []
	depth = 0
	while queue and depth < _MAX_DEPTH:
		depth += 1
		current, queue = queue, []
		for doctype, name in current:
			if doctype == "Material Request":
				requests.append(name)
				continue
			if doctype == "Purchase Indent":
				indents.append(name)
			if doctype not in _PURPOSE_SOURCES:
				continue
			child, fields = _PURPOSE_SOURCES[doctype]
			fields = [f for f in fields if frappe.get_meta(child).has_field(f)]
			if not fields:
				continue
			for row in frappe.get_all(child, filters={"parent": name, "parenttype": doctype}, fields=fields):
				for field in fields:
					push(_PURPOSE_LINK_DOCTYPES[field], row.get(field))

	sources = [("Material Request", n) for n in requests] or [("Purchase Indent", n) for n in indents]
	users = []
	for doctype, name in sources:
		owner = frappe.db.get_value(doctype, name, "owner")
		if owner and owner not in users:
			users.append(owner)
	return users


def _can_approve(user, roles):
	if not user or user in ("Administrator", "Guest"):
		return False
	if not frappe.db.get_value("User", user, "enabled"):
		return False
	return bool(set(frappe.get_roles(user)) & roles)


def _manager_of(user):
	reports_to = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "reports_to")
	if not reports_to:
		return None
	return frappe.db.get_value("Employee", reports_to, "user_id")
