// Copyright (c) 2026, Possibleworks and contributors
// For license information, please see license.txt

// "Sync Attendance" button on Employee: re-pulls this employee's biometric punches from
// Date of Joining to today via the reprocess server (possibleworks.employee_attendance_sync).
// For when the automatic onboarding sync failed, or the employee was not onboarded.
frappe.ui.form.on("Employee", {
	refresh(frm) {
		if (frm.is_new() || !frm.doc.attendance_device_id || !frm.doc.date_of_joining) return;

		frm.add_custom_button(__("Sync Attendance"), () => {
			frappe.confirm(
				__("Sync biometric attendance for {0} from {1} to today?", [
					frm.doc.employee_name || frm.doc.name,
					frappe.datetime.str_to_user(frm.doc.date_of_joining),
				]),
				() =>
					frappe.call({
						method: "possibleworks.employee_attendance_sync.sync_employee_attendance",
						args: { employee: frm.doc.name },
						freeze: true,
						freeze_message: __("Starting attendance sync..."),
						callback(r) {
							frappe.msgprint((r.message && r.message.message) || __("Attendance sync started."));
						},
					})
			);
		});
	},
});
