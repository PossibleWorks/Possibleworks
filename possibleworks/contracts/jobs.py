# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""The daily sweep. pw-server's tick calls it once a day through the broker and delivers what it returns: overdue
contracts expire, signers are reminded, renewal reminders alert, and a signed copy that came late is sent.
Running it twice on one day sends nothing twice."""

from datetime import timedelta
from functools import partial

import frappe
from frappe.utils import add_days, cint, date_diff, get_datetime, getdate, now_datetime

from possibleworks.contracts import activity, notify, sending, signing, tasks
from possibleworks.contracts.access import CONTRACT, TASK
from possibleworks.contracts.turns import current_turn
from possibleworks.contracts.types import Actor

SAVEPOINT = "contract_daily_job"
SYSTEM = Actor()  # the job itself, in the history
# An undelivered link is sent again after this long (under a day, so a daily tick at a drifting time still resends).
RESEND_AFTER = timedelta(hours=20)


def collect_due_notifications(today: str | None = None) -> dict:
	"""`today` fixes the date or datetime (tests only). Each contract is handled under its own lock and savepoint: a
	failing one is logged and rolled back, the rest go on, and only changes that saved add notify items.
	shortcut: one transaction holds every swept contract's row lock until the request commits, blocking edits on them
	meanwhile; commit per contract if sweeps get long (safe: an undelivered link is simply sent again next day)."""
	now = get_datetime(today) if today else now_datetime()
	day = getdate(now)
	items = []
	# Each pass locks in name order, like links._lock, so it doesn't cross a link or unlink in the opposite order.
	for name in frappe.get_all(CONTRACT, filters={"status": "Sent"}, pluck="name", order_by="name asc"):
		items += _each(name, _sweep_sent, day, now)
	late = {"status": "Completed", "signed_pdf": ["is", "set"], "completed_notice_sent_on": ["is", "not set"]}
	for name in frappe.get_all(CONTRACT, filters=late, pluck="name", order_by="name asc"):
		items += _each(name, _late_copy, day, now)
	renewals = frappe.get_all(TASK, filters={"task_type": "Renewal reminder", "status": "Open", "due_on": ["is", "set"],
		"last_alerted_on": ["is", "not set"]}, fields=["name", "possibleworks_contract", "due_on", "remind_days_before"],
		order_by="possibleworks_contract asc, name asc")
	for task in renewals:
		if getdate(add_days(task.due_on, -cint(task.remind_days_before))) <= day:
			items += _each(task.possibleworks_contract, partial(_renewal, task.name), day, now)
	return {"notify": items}


def _each(name: str, step, day, now) -> list[dict]:
	frappe.db.savepoint(SAVEPOINT)
	try:
		return step(signing._locked(name), day, now)
	except Exception:
		frappe.db.rollback(save_point=SAVEPOINT)
		frappe.log_error(f"Contract daily job failed for {name}")
		return []


def _reminder_due(row, every: int, day, now) -> bool:
	"""An undelivered link (no ack) is sent again once it is RESEND_AFTER old; a delivered one every `every` days
	(0: never)."""
	if not row.link_sent_on:
		return not row.last_reminded_on or now - get_datetime(row.last_reminded_on) >= RESEND_AFTER
	return every > 0 and date_diff(day, row.last_reminded_on or row.link_sent_on) >= every


def _sweep_sent(doc, day, now) -> list[dict]:
	"""Expire it after its last day, else remind the signers whose turn it is."""
	if doc.status != "Sent":  # changed since the list was read
		return []
	if doc.expires_on and getdate(doc.expires_on) < day:
		doc.status = "Expired"
		sending._save(doc, SYSTEM)
		activity.log(doc.name, "Expired", SYSTEM)
		return notify.to_staff(doc.owner, "contract_expired", doc, None)
	every, items, reminded = cint(doc.reminder_every_days), [], []
	for row in current_turn(doc):
		if _reminder_due(row, every, day, now):
			items += sending.replace_link(doc, row, Actor(user=doc.owner), template="sign_reminder")
			row.last_reminded_on = now
			reminded.append(sending.who(row))
	if reminded:
		sending._save(doc, SYSTEM)
		activity.log(doc.name, "Reminder sent", SYSTEM, {"to": reminded})
	return items


def _late_copy(doc, day, now) -> list[dict]:
	if doc.status != "Completed" or not doc.signed_pdf or doc.completed_notice_sent_on:
		return []
	return signing.completion_notice(doc, doc.signed_pdf)


def _renewal(task_name: str, doc, day, now) -> list[dict]:
	"""Only a Completed contract is up for renewal."""
	task = frappe.get_doc(TASK, task_name, for_update=True)
	if doc.status != "Completed" or task.status != "Open" or task.last_alerted_on:
		return []
	tasks.mark_alerted(task, day)
	activity.log(doc.name, "Renewal alert", SYSTEM, {"task": task.name})
	return notify.to_staff(task.assignee, "renewal_due", doc, None, renewal_date=task.due_on)
