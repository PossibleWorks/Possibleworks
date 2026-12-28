# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract tasks: approval, review, renewal reminder. The only writer of task rows.
Every write locks the contract row first, the same lock a contract save takes, so a decision never
interleaves with a content change or another decision on the same contract."""

from typing import Literal

import frappe
from frappe import _
from frappe.utils import cint, get_fullname

from possibleworks.contracts import activity, notify, sharing, status
from possibleworks.contracts.access import CONTRACT, TASK, contract_access, require_contract_permission
from possibleworks.contracts.creation import participant_row
from possibleworks.contracts.participants import require_staff_user
from possibleworks.contracts.types import Actor

Decision = Literal["Approve", "Reject", "Done"]
# Decision -> new task status, per task type.
DECISIONS = {
	"Approval": {"Approve": "Approved", "Reject": "Rejected"},
	"Review": {"Done": "Done"},
	"Renewal reminder": {"Done": "Done"},
}
LIST_FIELDS = ["name", "task_type", "assignee", "status", "due_on", "blocks_signing", "comment"]


def _write(task):
	task.flags.via_writer = True
	return task.save(ignore_permissions=True)


def reopen(rows) -> None:
	"""Ask these tasks again (content changed, resubmitted). Callers hold the contract lock."""
	for r in rows:
		task = frappe.get_doc(TASK, r.name)
		task.status = "Open"
		_write(task)


def mark_alerted(task, on) -> None:
	"""A renewal reminder's alert went out (the daily job, which holds the contract lock)."""
	task.last_alerted_on = on
	_write(task)


def _assigned_notice(doc, task, actor: Actor) -> list[dict]:
	if task.task_type == "Approval":
		# A draft asks its approvers on submit_for_approval; a submitted one asks a new approver now.
		return status.request_approval(doc, [task], actor) if doc.status != "Draft" else []
	extra = {"renewal_date": task.due_on} if task.task_type == "Renewal reminder" else {}
	return notify.to_staff(task.assignee, "task_assigned", doc, actor.user, reason=task.task_type, **extra)


def add_task(name: str, task_type: str, assignee: str, due_on=None, blocks_signing=0, remind_days_before=None,
		*, actor: Actor) -> dict:
	"""Edit or Full on the contract. The assignee must be enabled staff; without access they get View, so they can
	open the contract. Only an approval can block signing, and approvals are added only before sending."""
	doc = frappe.get_doc(CONTRACT, name, for_update=True)
	require_contract_permission(name, "write", actor.user)
	if task_type not in DECISIONS:
		frappe.throw(_("Unknown task type {0}.").format(task_type))
	if task_type == "Approval" and doc.status in status.FINAL:
		frappe.throw(_("Approvals can only be added before the contract is sent."))
	if remind_days_before is not None and cint(remind_days_before) < 0:
		frappe.throw(_("Remind days before cannot be negative."))
	require_staff_user(assignee)
	if not contract_access(doc, assignee):
		sharing.grant(doc, [participant_row({"user": assignee, "access": "View"}, {})], actor)
	task = _write(frappe.get_doc({
		"doctype": TASK, "possibleworks_contract": name, "task_type": task_type, "assignee": assignee,
		"due_on": due_on or None, "blocks_signing": cint(blocks_signing) if task_type == "Approval" else 0,
		"remind_days_before": None if remind_days_before is None else cint(remind_days_before),
	}))
	status.recompute(doc)
	return {"task": task.name, "notify": _assigned_notice(doc, task, actor)}


def decide_task(task: str, decision: Decision, comment: str | None = None, *, actor: Actor) -> dict:
	"""Only the assignee, while they can read the contract, decides, once. Approval: Approve or Reject (not after
	sending; the owner is told); Review, Renewal reminder: Done."""
	contract = frappe.db.get_value(TASK, task, "possibleworks_contract")
	if not contract:
		frappe.throw(_("Task {0} not found.").format(task), frappe.DoesNotExistError)
	doc = frappe.get_doc(CONTRACT, contract, for_update=True)
	row = frappe.get_doc(TASK, task, for_update=True)
	if row.assignee != actor.user:
		frappe.throw(_("Only the assignee can decide this task."), frappe.PermissionError)
	require_contract_permission(contract, "read", actor.user)
	new = DECISIONS[row.task_type].get(decision)
	if not new:
		frappe.throw(_("{0} is not a decision for a {1} task.").format(decision, row.task_type))
	if row.status != "Open":
		frappe.throw(_("This task has already been decided."))
	if row.task_type == "Approval" and doc.status in status.FINAL:
		frappe.throw(_("This contract has already been sent."))
	row.status, row.comment = new, comment
	_write(row)
	status.recompute(doc)
	if row.task_type != "Approval":
		return {"status": new, "notify": []}
	activity.log(doc.name, new, actor, {"task": row.name})
	# The approver's own comment, never a field value.
	reason = f"Rejected: {comment}" if new == "Rejected" and comment else new
	return {"status": new, "notify": notify.to_staff(doc.owner, "approval_decided", doc, actor.user, reason=reason)}


def list_tasks(name: str, user: str) -> list[dict]:
	"""Oldest first; needs read on the contract (rows are filtered by the same rule)."""
	require_contract_permission(name, "read", user)
	rows = frappe.get_list(TASK, filters={"possibleworks_contract": name}, user=user, fields=LIST_FIELDS,
		order_by="creation asc", limit_page_length=0)
	return [frappe._dict(r, assignee_name=get_fullname(r.assignee)) for r in rows]
