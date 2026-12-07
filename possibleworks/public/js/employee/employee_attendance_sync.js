// Copyright (c) 2026, Possibleworks and contributors
// For license information, please see license.txt

// Employee attendance sync (possibleworks.employee_attendance_sync), behind Policy
// Configuration > Enable Employee Attendance Sync:
// - "Sync Attendance" button: re-pull biometric punches for a chosen range (default DOJ -> today).
// - After a save that sets/changes the Attendance Device ID or moves DOJ earlier, ask whether
//   to sync. Only form saves prompt; bulk imports and API writes never do.
frappe.ui.form.on("Employee", {
	async refresh(frm) {
		// Only a saved, clean doc reflects what is in the database.
		if (!frm.is_new() && !frm.is_dirty()) {
			frm._attendance_sync_saved = {
				device_id: frm.doc.attendance_device_id,
				doj: frm.doc.date_of_joining,
			};
		}

		if (frm.is_new() || !frm.doc.attendance_device_id || !frm.doc.date_of_joining) return;
		if (!(await possibleworks.employee_attendance_sync.is_enabled())) return;
		frm.add_custom_button(__("Sync Attendance"), () => possibleworks.employee_attendance_sync.open_dialog(frm));
	},

	before_save(frm) {
		frm._attendance_sync_before = frm.is_new() ? {} : frm._attendance_sync_saved || {};
	},

	async after_save(frm) {
		const before = frm._attendance_sync_before || {};
		const { attendance_device_id: device_id, date_of_joining: doj } = frm.doc;
		const today = frappe.datetime.get_today();
		if (!device_id || !doj || doj > today) return;
		if (!(await possibleworks.employee_attendance_sync.is_enabled())) return;

		const name = frm.doc.employee_name || frm.doc.name;
		if (device_id !== before.device_id) {
			const message = before.device_id
				? __("Attendance Device ID changed from {0} to {1}. Sync attendance for {2} now?", [
						before.device_id,
						device_id,
						name,
				  ])
				: __("Attendance Device ID set to {0}. Sync attendance for {1} now?", [device_id, name]);
			frappe.confirm(message, () => possibleworks.employee_attendance_sync.open_dialog(frm));
		} else if (before.doj && doj < before.doj) {
			// Only the newly covered days need syncing.
			const day_before_old_doj = frappe.datetime.add_days(before.doj, -1);
			frappe.confirm(
				__("Date of Joining moved earlier to {0}. Sync attendance for {1} from {0} to {2}?", [
					frappe.datetime.str_to_user(doj),
					name,
					frappe.datetime.str_to_user(day_before_old_doj < today ? day_before_old_doj : today),
				]),
				() =>
					possibleworks.employee_attendance_sync.open_dialog(frm, {
						from_date: doj,
						to_date: day_before_old_doj < today ? day_before_old_doj : today,
					})
			);
		}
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

possibleworks.employee_attendance_sync.open_dialog = function (frm, defaults = {}) {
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
				default: defaults.from_date || frm.doc.date_of_joining,
				reqd: 1,
				...date_limits,
			},
			{
				fieldname: "to_date",
				fieldtype: "Date",
				label: __("To Date"),
				default: defaults.to_date || today,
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
