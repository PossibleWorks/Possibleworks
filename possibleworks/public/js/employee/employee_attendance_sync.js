// Copyright (c) 2026, Possibleworks and contributors
// For license information, please see license.txt

// Employee attendance sync (possibleworks.employee_attendance_sync), behind Policy
// Configuration > Enable Employee Attendance Sync: the "Sync Attendance" button re-pulls
// biometric punches for a chosen range (default DOJ -> today). The server first checks that
// every date has a shift and a holiday list.
frappe.ui.form.on("Employee", {
	async refresh(frm) {
		if (frm.is_new() || !frm.doc.attendance_device_id || !frm.doc.date_of_joining) return;
		if (!(await possibleworks.employee_attendance_sync.is_enabled())) return;
		frm.add_custom_button(__("Sync Attendance"), () => possibleworks.employee_attendance_sync.open_dialog(frm));
	},
});

frappe.provide("possibleworks.employee_attendance_sync");

possibleworks.employee_attendance_sync.is_enabled = async function () {
	// Cached per page load; toggling the policy takes effect after a reload.
	if (possibleworks.employee_attendance_sync._enabled === undefined) {
		const r = await frappe.call("possibleworks.employee_attendance_sync.get_sync_enabled");
		possibleworks.employee_attendance_sync._enabled = Boolean(r.message);
	}
	return possibleworks.employee_attendance_sync._enabled;
};

possibleworks.employee_attendance_sync.open_dialog = function (frm) {
	const today = frappe.datetime.get_today();
	const date_limits = {
		min_date: frappe.datetime.str_to_obj(frm.doc.date_of_joining),
		max_date: frappe.datetime.str_to_obj(today),
	};

	const dialog = new frappe.ui.Dialog({
		title: __("Sync Attendance: {0}", [frm.doc.employee_name || frm.doc.name]),
		fields: [
			{
				fieldname: "from_date",
				fieldtype: "Date",
				label: __("From Date"),
				default: frm.doc.date_of_joining,
				reqd: 1,
				...date_limits,
			},
			{
				fieldname: "to_date",
				fieldtype: "Date",
				label: __("To Date"),
				default: today,
				reqd: 1,
				...date_limits,
			},
		],
		primary_action_label: __("Sync"),
		primary_action(values) {
			if (values.to_date > today || values.from_date > today) {
				frappe.msgprint(__("Dates cannot be in the future."));
				return;
			}
			if (values.from_date > values.to_date) {
				frappe.msgprint(__("From Date must be on or before To Date."));
				return;
			}
			dialog.hide();
			frappe.call({
				method: "possibleworks.employee_attendance_sync.sync_employee_attendance",
				args: { employee: frm.doc.name, from_date: values.from_date, to_date: values.to_date },
				freeze: true,
				freeze_message: __("Starting attendance sync..."),
				callback(r) {
					frappe.msgprint((r.message && r.message.message) || __("Attendance sync started."));
				},
			});
		},
	});
	dialog.show();
};
