# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Backfills biometric attendance for employees whose Employee record was created after
they started work (e.g. onboarding finished on the 10th, DOJ the 7th).

Only onboarding syncs automatically, since no one is at the Employee form to ask. Form edits
(Device ID set or changed, DOJ moved earlier) prompt the user instead (employee_attendance_sync.js),
and bulk imports never sync: HR uses the Attendance Reprocess page for those.

Calls the same reprocess server as the Attendance Reprocess page. That server posts the
day's punches and rebuilds each day's Attendance, replacing any Absent HRMS marked meanwhile.
"""

import json
import time

import frappe
from frappe import _
from frappe.utils import format_date, getdate, today
from frappe.utils.background_jobs import get_redis_conn

from possibleworks.branding.page.attendance_reprocess.attendance_reprocess import (
	SyncServiceBusyError,
	trigger_attendance_reprocess,
)

# Dates listed in the "attendance before new DOJ" warning; the rest are counted.
MAX_LISTED_DATES = 10
# A sync service busy with the same client (HTTP 409) is retried by
# enqueue_due_attendance_sync_retries (cron, every 5 min) for about an hour.
BUSY_RETRY_DELAY_SECONDS = 5 * 60
BUSY_MAX_ATTEMPTS = 12


def is_enabled() -> bool:
	"""Per-site switch: Policy Configuration > Enable Employee Attendance Sync (off by default)."""
	return bool(frappe.get_single("Policy Configuration").get("enable_employee_attendance_sync"))


def sync_attendance(employee: str, from_date=None, to_date=None) -> dict:
	"""Triggers a reprocess for `employee`; the range defaults to Date of Joining → today.
	HRMS rejects Attendance before DOJ, so the range may not start earlier."""
	doj, company = frappe.db.get_value("Employee", employee, ["date_of_joining", "company"])
	if not doj:
		frappe.throw(_("Set Date of Joining on {0} first.").format(employee))

	from_date, to_date = getdate(from_date or doj), getdate(to_date or today())
	if from_date > getdate(today()) or to_date > getdate(today()):
		frappe.throw(_("Dates cannot be in the future."))
	if from_date < getdate(doj):
		frappe.throw(_("From Date cannot be before Date of Joining ({0}).").format(format_date(doj)))
	if from_date > to_date:
		frappe.throw(_("From Date must be on or before To Date."))

	return trigger_attendance_reprocess([company], [employee], str(from_date), str(to_date))


def _queue_sync(employee: str, from_date, to_date, reason: str, attempt: int = 1):
	if frappe.flags.in_import:
		return
	frappe.enqueue(
		"possibleworks.employee_attendance_sync.run_attendance_sync",
		employee=employee,
		from_date=str(getdate(from_date)),
		to_date=str(getdate(to_date)),
		reason=reason,
		attempt=attempt,
		job_id=f"attendance_sync::{employee}::{from_date}::{to_date}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def run_attendance_sync(employee: str, from_date: str, to_date: str, reason: str, attempt: int = 1):
	employee_doc = frappe.get_doc("Employee", employee)
	period = f"{format_date(from_date)} - {format_date(to_date)}"
	try:
		result = sync_attendance(employee, from_date, to_date)
	except SyncServiceBusyError:
		if attempt < BUSY_MAX_ATTEMPTS:
			_schedule_busy_retry(employee_doc, from_date, to_date, reason, attempt, period)
			return
		employee_doc.add_comment(
			"Comment",
			_("Automatic attendance sync ({0}, {1}) gave up: the sync service stayed busy for about an hour. Use Sync Attendance to retry.").format(
				reason, period
			),
		)
		return
	except Exception:
		frappe.log_error(title=f"Attendance sync failed for {employee}")
		employee_doc.add_comment(
			"Comment",
			_("Automatic attendance sync ({0}, {1}) failed. Use Sync Attendance to retry.").format(
				reason, period
			),
		)
		return
	employee_doc.add_comment(
		"Comment",
		_("Attendance sync ({0}, {1}) started: {2}").format(reason, period, (result or {}).get("message", "")),
	)


def _retry_key() -> str:
	# Queue Redis (where RQ keeps jobs), not the cache Redis, which can evict keys.
	return f"{frappe.local.site}:possibleworks:attendance_sync_retries"


def _schedule_busy_retry(employee_doc, from_date, to_date, reason, attempt, period):
	payload = {"employee": employee_doc.name, "from_date": from_date, "to_date": to_date, "reason": reason, "attempt": attempt + 1}
	try:
		get_redis_conn().zadd(_retry_key(), {json.dumps(payload, sort_keys=True): time.time() + BUSY_RETRY_DELAY_SECONDS})
	except Exception:
		frappe.log_error(title=f"Could not schedule attendance sync retry for {employee_doc.name}")
		employee_doc.add_comment(
			"Comment",
			_("Automatic attendance sync ({0}, {1}) failed: the sync service was busy. Use Sync Attendance to retry.").format(
				reason, period
			),
		)
		return
	if attempt == 1:
		employee_doc.add_comment(
			"Comment",
			_("Attendance sync ({0}, {1}) is waiting: the sync service is busy with this client. It will retry automatically every 5 minutes for up to an hour.").format(
				reason, period
			),
		)


def enqueue_due_attendance_sync_retries():
	"""Cron (every 5 min): re-queue syncs deferred because the sync service was busy."""
	conn, key = get_redis_conn(), _retry_key()
	for member in conn.zrangebyscore(key, "-inf", time.time()):
		# ZREM returns 1 for exactly one caller, so overlapping runs can't queue a retry twice.
		if conn.zrem(key, member):
			_queue_sync(**json.loads(member))


def queue_onboarding_attendance_sync(applicant, employee: str) -> None:
	"""Onboarding post-step: sync DOJ -> today when the new Employee already has a Device ID."""
	if not is_enabled():
		return
	device_id, doj = frappe.db.get_value("Employee", employee, ["attendance_device_id", "date_of_joining"])
	if device_id and doj and getdate(doj) < getdate(today()):
		_queue_sync(employee, doj, today(), _("Onboarded"))


def handle_employee_update(doc, method=None):
	"""Employee on_update: records Device ID changes and flags attendance left before a later DOJ.
	Syncing after a form edit is offered by a prompt in employee_attendance_sync.js."""
	before = doc.get_doc_before_save()
	if not before or not is_enabled():
		return

	if before.attendance_device_id and doc.attendance_device_id != before.attendance_device_id:
		doc.add_comment(
			"Comment",
			_("Attendance Device ID changed from {0} to {1}.").format(
				before.attendance_device_id, doc.attendance_device_id or "-"
			),
		)

	if before.date_of_joining and doc.date_of_joining and getdate(doc.date_of_joining) > getdate(before.date_of_joining):
		_warn_attendance_before_doj(doc, getdate(doc.date_of_joining))


def _warn_attendance_before_doj(doc, new_doj):
	dates = frappe.get_all(
		"Attendance",
		filters={"employee": doc.name, "attendance_date": ("<", new_doj), "docstatus": ("<", 2)},
		pluck="attendance_date",
		order_by="attendance_date",
	)
	if not dates:
		return
	listed = ", ".join(format_date(d) for d in dates[:MAX_LISTED_DATES])
	if len(dates) > MAX_LISTED_DATES:
		listed += _(" and {0} more").format(len(dates) - MAX_LISTED_DATES)
	message = _(
		"{0} has {1} attendance record(s) before the new Date of Joining ({2}): {3}. Cancel them if they are wrong."
	).format(doc.employee_name or doc.name, len(dates), format_date(new_doj), listed)
	doc.add_comment("Comment", message)
	frappe.msgprint(message, title=_("Attendance before Date of Joining"), indicator="orange")


@frappe.whitelist()
def sync_employee_attendance(employee: str, from_date: str | None = None, to_date: str | None = None) -> dict:
	frappe.has_permission("Employee", "write", doc=employee, throw=True)
	if not is_enabled():
		frappe.throw(_("Employee Attendance Sync is turned off in Policy Configuration."))
	return sync_attendance(employee, from_date, to_date)


@frappe.whitelist()
def get_sync_enabled() -> bool:
	return is_enabled()
