# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Backfills biometric attendance from Date of Joining for employees whose Employee record
was created after they started work (e.g. onboarding finished on the 10th, DOJ the 7th).

Calls the same reprocess server as the Attendance Reprocess page. That server posts the
day's punches and rebuilds each day's Attendance, replacing any Absent HRMS marked meanwhile.
"""

import frappe
from frappe import _
from frappe.utils import getdate, today

from possibleworks.branding.page.attendance_reprocess.attendance_reprocess import (
	trigger_attendance_reprocess,
)


def _is_onboarded(employee: str) -> bool:
	return bool(frappe.db.exists("Onboarding Applicant", {"employee": employee}))


def sync_attendance_from_doj(employee: str) -> dict:
	"""Triggers a reprocess for `employee` from Date of Joining to today."""
	doj, company = frappe.db.get_value("Employee", employee, ["date_of_joining", "company"])
	if not doj:
		frappe.throw(_("Set Date of Joining on {0} first.").format(employee))
	if getdate(doj) > getdate(today()):
		frappe.throw(_("Date of Joining is in the future, so there is nothing to sync yet."))
	return trigger_attendance_reprocess([company], [employee], str(getdate(doj)), today())


def queue_onboarding_attendance_sync(doc, method=None):
	"""Employee on_update: the first time an onboarded employee with a past Date of Joining
	gets an Attendance Device ID, pull their punches from DOJ to today in the background."""
	if not doc.attendance_device_id or not doc.date_of_joining:
		return
	before = doc.get_doc_before_save()
	if before and before.attendance_device_id:
		return
	if getdate(doc.date_of_joining) >= getdate(today()) or not _is_onboarded(doc.name):
		return

	frappe.enqueue(
		"possibleworks.employee_attendance_sync.run_onboarding_attendance_sync",
		employee=doc.name,
		job_id=f"onboarding_attendance_sync::{doc.name}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def run_onboarding_attendance_sync(employee: str):
	employee_doc = frappe.get_doc("Employee", employee)
	try:
		result = sync_attendance_from_doj(employee)
	except Exception:
		frappe.log_error(title=f"Onboarding attendance sync failed for {employee}")
		employee_doc.add_comment(
			"Comment",
			_("Automatic attendance sync from Date of Joining failed. Use Sync Attendance to retry."),
		)
		return
	employee_doc.add_comment(
		"Comment",
		_("Attendance sync from Date of Joining started: {0}").format((result or {}).get("message", "")),
	)


@frappe.whitelist()
def sync_employee_attendance(employee: str) -> dict:
	frappe.has_permission("Employee", "write", doc=employee, throw=True)
	return sync_attendance_from_doj(employee)
