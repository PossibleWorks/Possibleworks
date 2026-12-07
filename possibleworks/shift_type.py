import time
from contextlib import contextmanager
from datetime import datetime

import frappe
from frappe import _
from frappe.utils import add_days, get_time, getdate, now_datetime
from hrms.hr.doctype.shift_assignment.shift_assignment import get_shift_details
from hrms.hr.doctype.shift_type.shift_type import ShiftType

# Expiry only matters if a worker dies holding the lock; it is released as soon as the run ends.
LOCK_TTL_SECONDS = 3600
# The 1 AM job runs on the default queue (300s timeout), so it cannot wait long per shift.
DAILY_JOB_LOCK_WAIT_SECONDS = 60


def _is_negative_attendance_employee(employee: str) -> bool:
    return bool(frappe.db.get_value("Employee", employee, "custom_negative_attendance"))


@contextmanager
def attendance_lock(shift_type: str, wait_seconds: int = 0):
    """Per-shift Redis lock so HRMS's hourly attendance job and our absent marking never
    process the same shift at once. Yields False if it could not be taken in time."""
    key = frappe.cache.make_key(f"possibleworks:attendance_lock:{shift_type}")
    token = frappe.generate_hash(length=12)
    deadline = time.monotonic() + wait_seconds
    while not frappe.cache.set(key, token, nx=True, ex=LOCK_TTL_SECONDS):
        if time.monotonic() >= deadline:
            yield False
            return
        time.sleep(5)
    try:
        yield True
    finally:
        if (frappe.cache.get(key) or b"").decode() == token:
            frappe.cache.delete(key)


class PossibleWorksShiftType(ShiftType):
    def process_auto_attendance(self, is_manually_triggered=False):
        # shortcut: the >1000-log manual path enqueues _process, which then runs outside this lock.
        with attendance_lock(self.name) as acquired:
            if not acquired:
                msg = _("Attendance for shift {0} is already being processed. Try again in a few minutes.").format(
                    self.name
                )
                frappe.logger().info(f"[PossibleWorks] Skipping auto attendance for {self.name}: lock held")
                return msg if is_manually_triggered else None
            return super().process_auto_attendance(is_manually_triggered)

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

    def get_absent_marking_block_reason(self, target) -> str | None:
        """Why absents cannot be marked for `target` yet, or None if they can."""
        if not self.enable_auto_attendance or not self.process_attendance_after:
            return _("Enable Auto Attendance and set Process Attendance After first.")
        if target < getdate(self.process_attendance_after):
            return _("Date is before Process Attendance After.")
        shift = get_shift_details(self.name, datetime.combine(target, get_time(self.start_time)))
        if shift.actual_end >= now_datetime():
            return _("The shift on {0} has not ended yet.").format(frappe.format(target, "Date"))
        return None

    def mark_absent_for_date(self, date, lock_wait_seconds: int = 0) -> int:
        """Marks Absent for one finished day now, instead of waiting for the hourly job to
        reach it. Same rules as the job: skips holidays, dates with attendance or leave,
        employees not on this shift that day, and negative-attendance employees."""
        target = getdate(date)
        if reason := self.get_absent_marking_block_reason(target):
            frappe.throw(reason)

        with attendance_lock(self.name, lock_wait_seconds) as acquired:
            if not acquired:
                frappe.throw(
                    _("Attendance for shift {0} is already being processed. Try again in a few minutes.").format(
                        self.name
                    )
                )

            # In memory only (never saved): HRMS marks absents up to the shift one day before
            # last_sync_of_checkin, so a sync at the next day's shift start ends the window on `target`.
            self.last_sync_of_checkin = datetime.combine(add_days(target, 1), get_time(self.start_time))
            self._absent_target_date = target

            filters = {"attendance_date": target, "shift": self.name, "status": "Absent", "docstatus": 1}
            before = frappe.db.count("Attendance", filters)
            # shortcut: runs inside the request; move to frappe.enqueue if a shift has thousands of employees.
            for employee in self.get_assigned_employees(target, True):
                self.mark_absent_for_dates_with_no_attendance(employee)
            marked = frappe.db.count("Attendance", filters) - before
            # Commit before the lock is released, so HRMS's job never sees half-written absents.
            frappe.db.commit()  # nosemgrep
            return marked


@frappe.whitelist()
def mark_absent_for_date(shift_type: str, date: str) -> int:
    doc = frappe.get_doc("Shift Type", shift_type)
    doc.check_permission("write")
    return doc.mark_absent_for_date(date)


def mark_yesterday_absents():
    """Daily 1 AM job: marks yesterday's absents for every auto-attendance shift, a day
    earlier than HRMS's hourly job would. Shifts that have not ended yet (night shifts)
    are skipped and left to the hourly job."""
    yesterday = add_days(getdate(), -1)
    for name in frappe.get_all("Shift Type", filters={"enable_auto_attendance": 1}, pluck="name"):
        # get_doc, not get_cached_doc: mark_absent_for_date changes last_sync_of_checkin in memory.
        doc = frappe.get_doc("Shift Type", name)
        if reason := doc.get_absent_marking_block_reason(yesterday):
            frappe.logger().info(f"[PossibleWorks] Daily absent marking skipped {name}: {reason}")
            continue
        try:
            marked = doc.mark_absent_for_date(yesterday, lock_wait_seconds=DAILY_JOB_LOCK_WAIT_SECONDS)
            frappe.logger().info(f"[PossibleWorks] Daily absent marking: {marked} for {name} on {yesterday}")
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title=f"Daily absent marking failed for {name}")
