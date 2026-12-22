# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract tasks: approval, review, renewal reminder. The only writer of task rows (status.py only reopens them)."""

from typing import Literal

import frappe
from frappe import _
from frappe.utils import cint

from possibleworks.contracts import activity, sharing, status
from possibleworks.contracts.access import CONTRACT, TASK, contract_access, require_contract_permission
from possibleworks.contracts.creation import participant_row
from possibleworks.contracts.types import Actor

Decision = Literal["Approve", "Reject", "Done"]
# Decision -> new task status, per task type.
DECISIONS = {
	"Approval": {"Approve": "Approved", "Reject": "Rejected"},
	"Review": {"Done": "Done"},
	"Renewal reminder": {"Done": "Done"},
}


def _write(task):
	task.flags.via_writer = True
	return task.save(ignore_permissions=True)


def add_task(name: str, task_type: str, assignee: str, due_on=None, blocks_signing=0, remind_days_before=None,
		*, actor: Actor) -> dict:
	"""Edit or Full on the contract. An assignee without access gets View, so they can open the contract.
	Only an approval can block signing, and approvals are added only before sending."""
	require_contract_permission(name, "write", actor.user)
	if task_type not in DECISIONS:
		frappe.throw(_("Unknown task type {0}.").format(task_type))
	doc = frappe.get_doc(CONTRACT, name)
	if task_type == "Approval" and doc.status in status.FINAL:
		frappe.throw(_("Approvals can only be added before the contract is sent."))
	if remind_days_before is not None and cint(remind_days_before) < 0:
		frappe.throw(_("Remind days before cannot be negative."))
	if not contract_access(doc, assignee):
		sharing.grant(doc, [participant_row({"user": assignee, "access": "View"}, {})], actor)
	task = _write(frappe.get_doc({
		"doctype": TASK, "possibleworks_contract": name, "task_type": task_type, "assignee": assignee,
		"due_on": due_on or None, "blocks_signing": cint(blocks_signing) if task_type == "Approval" else 0,
		"remind_days_before": None if remind_days_before is None else cint(remind_days_before),
	}))
	status.recompute(doc)
	# A draft asks its approvers on submit_for_approval; a submitted one asks a new approver now.
	asked = task_type == "Approval" and doc.status != "Draft"
	return {"task": task.name, "notify": status.request_approval(doc, [task], actor) if asked else []}


def decide_task(task: str, decision: Decision, comment: str | None = None, *, actor: Actor) -> dict:
	"""Only the assignee decides, once. Approval: Approve or Reject (not after sending); Review, Renewal reminder: Done."""
	row = frappe.get_doc(TASK, task, for_update=True)
	if row.assignee != actor.user:
		frappe.throw(_("Only the assignee can decide this task."), frappe.PermissionError)
	new = DECISIONS[row.task_type].get(decision)
	if not new:
		frappe.throw(_("{0} is not a decision for a {1} task.").format(decision, row.task_type))
	if row.status != "Open":
		frappe.throw(_("This task has already been decided."))
	doc = frappe.get_doc(CONTRACT, row.possibleworks_contract)
	if row.task_type == "Approval" and doc.status in status.FINAL:
		frappe.throw(_("This contract has already been sent."))
	row.status, row.comment = new, comment
	_write(row)
	if row.task_type == "Approval":
		activity.log(doc.name, new, actor, {"task": row.name})
	status.recompute(doc)
	return {"status": new, "notify": []}
