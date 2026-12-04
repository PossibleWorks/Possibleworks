from datetime import datetime

import frappe
from frappe import _
from frappe.utils import add_days, get_time, getdate, now_datetime
from hrms.hr.doctype.shift_assignment.shift_assignment import get_shift_details
from hrms.hr.doctype.shift_type.shift_type import ShiftType


def _is_negative_attendance_employee(employee: str) -> bool:
    return bool(frappe.db.get_value("Employee", employee, "custom_negative_attendance"))


class PossibleWorksShiftType(ShiftType):
    def should_mark_attendance(self, employee: str, attendance_date: str) -> bool:
        if _is_negative_attendance_employee(employee):
            frappe.logger().info(
                f"[PossibleWorks] Skipping checkin-based attendance marking for negative attendance employee {employee} on {attendance_date}"
            )
            return False
        return super().should_mark_attendance(employee, attendance_date)

    def mark_absent_for_dates_with_no_attendance(self, employee: str):
        if _is_negative_attendance_employee(employee):
            frappe.logger().info(
                f"[PossibleWorks] Skipping absent marking (no checkins) for negative attendance employee {employee}"
            )
            return
        super().mark_absent_for_dates_with_no_attendance(employee)

    def mark_absent_for_half_day_dates(self, employee: str):
        if _is_negative_attendance_employee(employee):
            frappe.logger().info(
                f"[PossibleWorks] Skipping half-day absent conversion for negative attendance employee {employee}"
            )
            return
        super().mark_absent_for_half_day_dates(employee)

    def get_dates_for_attendance(self, employee: str) -> list:
        dates = super().get_dates_for_attendance(employee)
        target = getattr(self, "_absent_target_date", None)
        return [d for d in dates if getdate(d) == target] if target else dates

    def mark_absent_for_date(self, date) -> int:
        """Marks Absent for one finished day now, instead of waiting for the hourly job to
        reach it. Same rules as the job: skips holidays, dates with attendance or leave,
        employees not on this shift that day, and negative-attendance employees."""
        target = getdate(date)

        if not self.enable_auto_attendance or not self.process_attendance_after:
            frappe.throw(_("Enable Auto Attendance and set Process Attendance After first."))
        if target < getdate(self.process_attendance_after):
            frappe.throw(_("Date is before Process Attendance After."))

        shift = get_shift_details(self.name, datetime.combine(target, get_time(self.start_time)))
        if shift.actual_end >= now_datetime():
            frappe.throw(_("The shift on {0} has not ended yet.").format(frappe.format(target, "Date")))

        # In memory only (never saved): HRMS marks absents up to the shift one day before
        # last_sync_of_checkin, so a sync at the next day's shift start ends the window on `target`.
        self.last_sync_of_checkin = datetime.combine(add_days(target, 1), get_time(self.start_time))
        self._absent_target_date = target

        filters = {"attendance_date": target, "shift": self.name, "status": "Absent", "docstatus": 1}
        before = frappe.db.count("Attendance", filters)
        # shortcut: runs inside the request; move to frappe.enqueue if a shift has thousands of employees.
        for employee in self.get_assigned_employees(target, True):
            self.mark_absent_for_dates_with_no_attendance(employee)
        return frappe.db.count("Attendance", filters) - before


@frappe.whitelist()
def mark_absent_for_date(shift_type: str, date: str) -> int:
    doc = frappe.get_doc("Shift Type", shift_type)
    doc.check_permission("write")
    return doc.mark_absent_for_date(date)
