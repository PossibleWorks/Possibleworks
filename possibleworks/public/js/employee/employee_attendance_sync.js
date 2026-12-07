// Copyright (c) 2026, Possibleworks and contributors
// For license information, please see license.txt

// "Sync Attendance" on Employee: re-pulls this employee's biometric punches for a chosen
// range (default Date of Joining -> today) via the reprocess server
// (possibleworks.employee_attendance_sync). Also offers the sync right after HR changes the
// Attendance Device ID, since the old ID may have been wrong.
frappe.ui.form.on("Employee", {
	refresh(frm) {
		// Only a saved, clean doc reflects what is in the database.
		if (!frm.is_dirty()) frm._saved_device_id = frm.doc.attendance_device_id;

		if (frm.is_new() || !frm.doc.attendance_device_id || !frm.doc.date_of_joining) return;
		frm.add_custom_button(__("Sync Attendance"), () => possibleworks.employee_attendance_sync.open_dialog(frm));
	},

	before_save(frm) {
		frm._device_id_before_save = frm._saved_device_id;
	},

	after_save(frm) {
		const old_id = frm._device_id_before_save;
		const new_id = frm.doc.attendance_device_id;
		if (!old_id || !new_id || old_id === new_id || !frm.doc.date_of_joining) return;

		frappe.confirm(
			__("Attendance Device ID changed from {0} to {1}. If {0} was wrong, sync attendance now?", [old_id, new_id]),
			() => possibleworks.employee_attendance_sync.open_dialog(frm)
		);
	},
});

frappe.provide("possibleworks.employee_attendance_sync");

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
