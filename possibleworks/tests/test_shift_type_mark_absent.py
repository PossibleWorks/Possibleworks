# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Tests for PossibleWorksShiftType.mark_absent_for_date: marking one past day's absents
on demand instead of waiting for the hourly job (which lags a day behind, see
hrms ShiftType.get_start_and_end_dates).

Fixtures follow test_attendance_payroll_report.py: the Employee is built from the live
meta and the Observer is patched out, since creating an Employee commits otherwise.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today

from hrms.payroll.doctype.salary_slip.test_salary_slip import make_holiday_list

from possibleworks.observer.observer import WorkflowEventObserver
from possibleworks.shift_type import mark_absent_for_date
from possibleworks.tests.test_attendance_payroll_report import COMPANY, _make_report_employee

SHIFT_TYPE = "_Test Mark Absent Shift"
HOLIDAY_LIST = "_Test Mark Absent Holidays"


class TestMarkAbsentForDate(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()

		cls._observer_patch = patch.object(WorkflowEventObserver, "should_process", return_value=False)
		cls._observer_patch.start()
		cls.addClassCleanup(cls._observer_patch.stop)

		frappe.set_user("Administrator")

		cls.target = getdate(add_days(today(), -3))
		cls.day_before = add_days(cls.target, -1)
		cls.process_after = add_days(cls.target, -5)

		holiday_list = make_holiday_list(
			list_name=HOLIDAY_LIST,
			from_date=add_days(cls.target, -30),
			to_date=add_days(cls.target, 30),
			add_weekly_offs=False,
		)

		frappe.delete_doc_if_exists("Shift Type", SHIFT_TYPE, force=True)
		frappe.get_doc(
			{
				"doctype": "Shift Type",
				"__newname": SHIFT_TYPE,
				"start_time": "01:00:00",
				"end_time": "02:00:00",
				"enable_auto_attendance": 1,
				"begin_check_in_before_shift_start_time": 0,
				"allow_check_out_after_shift_end_time": 0,
				"process_attendance_after": cls.process_after,
				# Hourly job would only reach the day before process_after: nothing to mark.
				"last_sync_of_checkin": f"{cls.process_after} 00:00:00",
				"holiday_list": holiday_list,
			}
		).insert()

		cls.employee = _make_report_employee("mark.absent.date@example.com", company=COMPANY)
		assignment = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"shift_type": SHIFT_TYPE,
				"company": COMPANY,
				"employee": cls.employee,
				"start_date": cls.day_before,
				"end_date": cls.target,
			}
		)
		assignment.insert()
		assignment.submit()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Attendance", {"employee": self.employee})

	def _status(self, date):
		return frappe.db.get_value(
			"Attendance", {"employee": self.employee, "attendance_date": date, "docstatus": 1}, "status"
		)

	def test_marks_only_the_chosen_date(self):
		self.assertEqual(mark_absent_for_date(SHIFT_TYPE, str(self.target)), 1)
		self.assertEqual(self._status(self.target), "Absent")
		# The day before is also unmarked and on this shift, but was not asked for.
		self.assertIsNone(self._status(self.day_before))

	def test_running_twice_does_not_duplicate(self):
		mark_absent_for_date(SHIFT_TYPE, str(self.target))
		self.assertEqual(mark_absent_for_date(SHIFT_TYPE, str(self.target)), 0)

	def test_does_not_save_last_sync(self):
		before = frappe.db.get_value("Shift Type", SHIFT_TYPE, "last_sync_of_checkin")
		mark_absent_for_date(SHIFT_TYPE, str(self.target))
		self.assertEqual(frappe.db.get_value("Shift Type", SHIFT_TYPE, "last_sync_of_checkin"), before)

	def test_skips_date_with_existing_attendance(self):
		doc = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": self.target,
				"status": "Present",
				"company": COMPANY,
			}
		)
		doc.insert()
		doc.submit()
		self.assertEqual(mark_absent_for_date(SHIFT_TYPE, str(self.target)), 0)
		self.assertEqual(self._status(self.target), "Present")

	def test_skips_negative_attendance_employee(self):
		if not frappe.get_meta("Employee").has_field("custom_negative_attendance"):
			self.skipTest("custom_negative_attendance not on this site")
		frappe.db.set_value("Employee", self.employee, "custom_negative_attendance", 1)
		try:
			self.assertEqual(mark_absent_for_date(SHIFT_TYPE, str(self.target)), 0)
		finally:
			frappe.db.set_value("Employee", self.employee, "custom_negative_attendance", 0)

	def test_rejects_shift_that_has_not_ended(self):
		with self.assertRaises(frappe.ValidationError):
			mark_absent_for_date(SHIFT_TYPE, add_days(today(), 1))

	def test_rejects_date_before_process_attendance_after(self):
		with self.assertRaises(frappe.ValidationError):
			mark_absent_for_date(SHIFT_TYPE, str(add_days(self.process_after, -1)))
