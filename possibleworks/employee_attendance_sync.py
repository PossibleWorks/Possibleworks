# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Backfills biometric attendance for employees whose Employee record was created after
they started work (e.g. onboarding finished on the 10th, DOJ the 7th), and reacts to later
Date of Joining / Attendance Device ID edits.

Calls the same reprocess server as the Attendance Reprocess page. That server posts the
day's punches and rebuilds each day's Attendance, replacing any Absent HRMS marked meanwhile.
"""

import frappe
from frappe import _
from frappe.utils import add_days, format_date, getdate, today

from possibleworks.branding.page.attendance_reprocess.attendance_reprocess import (
	trigger_attendance_reprocess,
)

# Dates listed in the "attendance before new DOJ" warning; the rest are counted.
MAX_LISTED_DATES = 10


def _is_onboarded(employee: str) -> bool:
	return bool(frappe.db.exists("Onboarding Applicant", {"employee": employee}))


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


def _queue_sync(employee: str, from_date, to_date, reason: str):
	frappe.enqueue(
		"possibleworks.employee_attendance_sync.run_attendance_sync",
		employee=employee,
		from_date=str(getdate(from_date)),
		to_date=str(getdate(to_date)),
		reason=reason,
		job_id=f"attendance_sync::{employee}::{from_date}::{to_date}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def run_attendance_sync(employee: str, from_date: str, to_date: str, reason: str):
	employee_doc = frappe.get_doc("Employee", employee)
	period = f"{format_date(from_date)} - {format_date(to_date)}"
	try:
		result = sync_attendance(employee, from_date, to_date)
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


def handle_employee_update(doc, method=None):
	"""Employee on_update: keeps biometric attendance in step with Device ID and DOJ edits."""
	before = doc.get_doc_before_save()
	old_device_id = before.attendance_device_id if before else None
	old_doj = getdate(before.date_of_joining) if before and before.date_of_joining else None
	new_doj = getdate(doc.date_of_joining) if doc.date_of_joining else None
	yesterday = getdate(add_days(today(), -1))

	if old_device_id and doc.attendance_device_id != old_device_id:
		doc.add_comment(
			"Comment",
			_("Attendance Device ID changed from {0} to {1}.").format(old_device_id, doc.attendance_device_id or "-"),
		)

	if not new_doj:
		return

	if old_doj and new_doj > old_doj:
		_warn_attendance_before_doj(doc, new_doj)

	if not doc.attendance_device_id or not _is_onboarded(doc.name):
		return

	if not old_device_id:
		# First Device ID: pull everything from DOJ (e.g. joined the 7th, onboarded the 10th).
		if new_doj <= yesterday:
			_queue_sync(doc.name, new_doj, today(), _("Device ID set"))
	elif old_doj and new_doj < old_doj and new_doj <= yesterday:
		# DOJ moved earlier: only the newly covered days, which HRMS would otherwise mark Absent.
		_queue_sync(doc.name, new_doj, min(add_days(old_doj, -1), getdate(today())), _("Date of Joining moved earlier"))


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
	return sync_attendance(employee, from_date, to_date)
