// Copyright (c) 2026, Possibleworks and contributors
// For license information, please see license.txt

// "Mark Absent for Date" button on Shift Type. HRMS only marks a day's absents once the
// next day's shift has ended; this lets HR close one past day straight away.
frappe.ui.form.on("Shift Type", {
	refresh(frm) {
		if (frm.is_new()) return;

		frm.add_custom_button(__("Mark Absent for Date"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Mark Absent for Date"),
				fields: [
					{
						fieldname: "date",
						fieldtype: "Date",
						label: __("Date"),
						default: frappe.datetime.add_days(frappe.datetime.get_today(), -1),
						reqd: 1,
					},
				],
				primary_action_label: __("Mark Absent"),
				primary_action(values) {
					dialog.hide();
					frappe.call({
						method: "possibleworks.shift_type.mark_absent_for_date",
						args: { shift_type: frm.doc.name, date: values.date },
						freeze: true,
						freeze_message: __("Marking absents..."),
						callback(r) {
							frappe.msgprint(
								__("{0} employee(s) marked Absent for {1}.", [
									r.message || 0,
									frappe.datetime.str_to_user(values.date),
								])
							);
						},
					});
				},
			});
			dialog.show();
		});
	},
});
