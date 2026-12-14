# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Backfills biometric attendance for an employee whose Employee record was created after
they started work (e.g. Employee created on the 10th, DOJ the 7th).

HR runs it from the Employee form's "Sync Attendance" button (employee_attendance_sync.js).
It calls the same reprocess server as the Attendance Reprocess page. That server posts the
day's punches and rebuilds each day's Attendance, replacing any Absent HRMS marked meanwhile.

Every date in the range must have a shift and a valid holiday list first. Without a shift HRMS
never marks the day Absent and the rebuild ignores the shift's thresholds. Without a holiday list
HRMS marks holidays Absent.
"""

import frappe
from frappe import _
from frappe.utils import add_days, format_date, getdate, today
from hrms.utils.holiday_list import get_holiday_list_ranges_for_employee

from possibleworks.branding.page.attendance_reprocess.attendance_reprocess import trigger_attendance_reprocess

# Dates listed in the "attendance before new DOJ" warning; the rest are counted.
MAX_LISTED_DATES = 10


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

	validate_shift_and_holiday_list(employee, from_date, to_date)
	return trigger_attendance_reprocess([company], [employee], str(from_date), str(to_date))


def validate_shift_and_holiday_list(employee: str, from_date, to_date) -> None:
	"""Throws, listing the uncovered dates, unless every date has a shift and a holiday list."""
	problems = []
	if missing := _dates_without_shift(employee, from_date, to_date):
		problems.append(
			_("No shift for {0}. Set a Default Shift on the Employee or add a Shift Assignment.").format(
				_format_date_ranges(missing)
			)
		)
	if missing := _dates_without_holiday_list(employee, from_date, to_date):
		problems.append(
			_(
				"No valid Holiday List for {0}. Add a Holiday List Assignment, or extend the assigned Holiday List's dates."
			).format(_format_date_ranges(missing))
		)
	if problems:
		frappe.throw(
			"<br>".join(f"• {p}" for p in problems),
			title=_("Cannot Sync Attendance"),
		)


def _dates_between(from_date, to_date):
	day = getdate(from_date)
	while day <= getdate(to_date):
		yield day
		day = add_days(day, 1)


def _dates_without_shift(employee: str, from_date, to_date) -> list:
	# Same sources HRMS uses to find who to mark Absent: Default Shift, then active Shift Assignments.
	if frappe.db.get_value("Employee", employee, "default_shift"):
		return []
	assignments = frappe.get_all(
		"Shift Assignment",
		filters={"employee": employee, "docstatus": 1, "status": "Active", "start_date": ("<=", to_date)},
		fields=["start_date", "end_date"],
	)
	return [
		day
		for day in _dates_between(from_date, to_date)
		if not any(a.start_date <= day and (not a.end_date or day <= a.end_date) for a in assignments)
	]


def _dates_without_holiday_list(employee: str, from_date, to_date) -> list:
	# HRMS's own resolver (Holiday List Assignments, employee then company), plus the list's own
	# From/To: HRMS uses an expired list anyway and then finds no holidays in it.
	ranges = get_holiday_list_ranges_for_employee(employee, from_date, to_date, raise_exception=False)
	validity = {
		hl.name: hl
		for hl in frappe.get_all(
			"Holiday List",
			filters={"name": ("in", list({r.holiday_list for r in ranges}) or [""])},
			fields=["name", "from_date", "to_date"],
		)
	}

	def covered(day):
		for r in ranges:
			if getdate(r.from_date) <= day <= getdate(r.to_date):
				hl = validity.get(r.holiday_list)
				return bool(hl) and getdate(hl.from_date) <= day <= getdate(hl.to_date)
		return False

	return [day for day in _dates_between(from_date, to_date) if not covered(day)]


def _format_date_ranges(dates: list) -> str:
	"""[1, 2, 3, 7 Dec] -> "01-12-2026 to 03-12-2026, 07-12-2026"."""
	spans = []
	for day in dates:
		if spans and add_days(spans[-1][1], 1) == day:
			spans[-1][1] = day
		else:
			spans.append([day, day])
	return ", ".join(
		format_date(start) if start == end else _("{0} to {1}").format(format_date(start), format_date(end))
		for start, end in spans
	)


def handle_employee_update(doc, method=None):
	"""Employee on_update: records Device ID changes and flags attendance left before a later DOJ.
	Syncing is manual, from the Sync Attendance button (employee_attendance_sync.js)."""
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
