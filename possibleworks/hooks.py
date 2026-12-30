app_name = "possibleworks"
app_title = "Possibleworks"
app_publisher = "Possibleworks"
app_description = "White-label branding app for Frappe/ERPNext"
app_email = "contact@possibleworks.com"
app_license = "MIT"
app_logo_url = "/assets/possibleworks/images/possibleworks-logo.svg"


import possibleworks.finance.erpnext_bug_fixes


# Template resolution: our app first so overrides apply
template_apps = ["possibleworks", "erpnext", "hrms", "frappe"]

# Desk assets: CSS (cacheable) + JS patches
app_include_css = [
    "/assets/possibleworks/css/whitelabel.css",
    "/assets/possibleworks/css/ap_invoice.css"
]
app_include_js = [
    "/assets/possibleworks/js/whitelabel.js",
    # Shared by the three buying form scripts below; see the file header for why it is
    # here rather than copied into each one.
    "/assets/possibleworks/js/purchase_indent/buying_picker.js",
]

doctype_js = {
	"Purchase Invoice": "public/js/ap_invoice/purchase_invoice_ai_form.js",
	"Purchase Receipt": "public/js/ap_invoice/ai_document_form.js",
	# Two scripts: the AP-invoice AI form, plus the Purchase Indent picker swap. A second
	# "Supplier Quotation" key would silently replace this one (duplicate dict key), so
	# they share it as a list.
	"Supplier Quotation": [
		"public/js/ap_invoice/ai_document_form.js",
		"public/js/purchase_indent/supplier_quotation_form.js",
	],
	"Payment Entry": "public/js/ap_invoice/ai_document_form.js",
	"Sales Order": "public/js/ap_invoice/ai_document_form.js",
	"Quotation": "public/js/ap_invoice/ai_document_form.js",
	"Delivery Note": "public/js/ap_invoice/ai_document_form.js",
	"AI Document Queue": "ap_invoice_processing/doctype/ai_document_queue/ai_document_queue.js",
	"AI Document Processor Settings": "ap_invoice_processing/doctype/ai_document_processor_settings/ai_document_processor_settings.js",
	"Employee": [
		"public/js/employee/employee_letters.js",
		"public/js/employee/employee_status_reassignment.js",
		"public/js/employee/employee_attendance_sync.js",
	],
	# Route the buying flow through Purchase Indent: MR -> PI -> PO / RFQ / SQ. Each of
	# these swaps erpnext's direct "Material Request" picker for a Purchase Indent one.
	# Stock Entry keeps its Material Request picker on purpose -- transfer and issue
	# requests are not buying documents and never pass through an indent.
	"Material Request": "public/js/purchase_indent/material_request_form.js",
	"Purchase Order": "public/js/purchase_indent/purchase_order_form.js",
	"Request for Quotation": "public/js/purchase_indent/request_for_quotation_form.js",
	"Payroll Period": "public/js/payroll/payroll_period_attendance_report.js",
	"Shift Type": "public/js/shift_type/mark_absent_for_date.js",
}

# Jinja methods exposed to print formats / templates (Employee letters, Notification
# emails)
jinja = {
	"methods": [
		"possibleworks.hr_documents.letters.utils.get_letter_context",
		"possibleworks.hr_documents.letters.utils.get_employee_tenure_text",
		"possibleworks.utils.print_assets.get_file_as_data_uri",
		"possibleworks.finance.email_helpers.get_app_deep_link",
	],
}

# Wraps Frappe's renderer so every print (print view, PDF, email attachment, the React
# client's get_html_and_style) can end with the "computer generated" line chosen in
# Print Settings. Frappe calls only the LAST app's entry, so keep this the only override.
pdf_body_html = "possibleworks.utils.computer_generated_line.pdf_body_html"
# NOTE: do NOT list a doctype here when the .js already lives in that doctype's own
# folder in this app -- Frappe loads it automatically, and a second entry injects the
# file twice into the same `new Function` body (ScriptManager.setup). Any top-level
# `const` then raises "Identifier has already been declared" and the form renders blank.
# `doctype_js` is for attaching scripts to OTHER apps' doctypes.

doctype_list_js = {
	"Purchase Invoice": "public/js/ap_invoice/ai_document_list.js",
	"Purchase Receipt": "public/js/ap_invoice/ai_document_list.js",
	"Supplier Quotation": "public/js/ap_invoice/ai_document_list.js",
	"Payment Entry": "public/js/ap_invoice/ai_document_list.js",
	"Sales Order": "public/js/ap_invoice/ai_document_list.js",
	"Quotation": "public/js/ap_invoice/ai_document_list.js",
	"Delivery Note": "public/js/ap_invoice/ai_document_list.js",
	"AI Document Queue": "ap_invoice_processing/doctype/ai_document_queue/ai_document_queue_list.js",
	"Observer Event Log": "observer/doctype/observer_event_log/observer_event_log_list.js",
	# Onboarding Applicant is deliberately absent -- see the note under doctype_js.
	# `onboarding_applicant_list.js` sits in the doctype folder and is auto-loaded.
}

# Row-level scoping for the external onboarding app's service user.
#
# DocPerm `read` is doctype-wide, so without these a leaked integration API key could
# enumerate every applicant's Aadhaar, PAN and bank details. Both are needed: the
# query conditions cover list/report views, has_permission covers single-document
# access (get_doc, read_doc, upload_file). HR roles are unaffected.
permission_query_conditions = {
	"Onboarding Applicant": "possibleworks.onboarding.doctype.onboarding_applicant.onboarding_applicant.get_permission_query_conditions",
}

has_permission = {
	"Onboarding Applicant": "possibleworks.onboarding.doctype.onboarding_applicant.onboarding_applicant.has_permission",
}

after_install = "possibleworks.setup.after_install.set_default_branding"

# Relabel third-party apps in the desk sidebar (see the module for why a hook
# override is not possible).
extend_bootinfo = ["possibleworks.branding.bootinfo.override_app_titles"]
after_migrate = "possibleworks.setup.after_install.seed_ai_settings"

# Extend other apps' Connections tabs. Frappe passes the existing data in and takes the
# result back, so these add to erpnext's dashboards rather than replacing them.
override_doctype_dashboards = {
	"Material Request": "possibleworks.finance.dashboard_overrides.material_request",
}

website_context = {
	"favicon": "/assets/possibleworks/images/possibleworks-logo.svg",
	"splash_image": "/assets/possibleworks/images/possibleworks-logo.svg"
}

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Leave Application": {
		"before_validate": "possibleworks.request_overlap.validate_no_attendance_request_overlap",
		"validate": "possibleworks.leave_application.validate_custom_attachments_required",
		"on_cancel": "possibleworks.leave_application.reconstruct_attendance_on_leave_cancel",
	},
	"Attendance Request": {
		"before_validate": "possibleworks.request_overlap.validate_no_leave_overlap",
	},
	"Employee": {
		"validate": "possibleworks.employee.block_status_change_with_active_reports",
		"before_save": "possibleworks.employee.sync_leave_approver_and_reports_to",
		# Runs after erpnext's own Employee.update_user_permissions (which fires first in
		# the same on_update chain) -- see sync_company_user_permission for why that core
		# method misses company transfers.
		"on_update": [
			"possibleworks.employee.sync_company_user_permission",
			"possibleworks.employee_attendance_sync.handle_employee_update",
		],
	},
	# Keeps a Purchase Indent's ordered_qty / % Ordered / status current. erpnext drives
	# Material Request the same way, but through Purchase Order's own `status_updater`
	# list, which cannot be extended from another app without overriding the class.
	# `on_update_after_submit` is needed too: PO's "Update Items" edits qty in place.
	# after_insert / on_submit also attach the RFQ's stored AI quotation comparison
	# (finance/quotation_comparison_file.py); on_submit only fills a gap after_insert left.
	"Purchase Order": {
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
		"after_insert": "possibleworks.finance.quotation_comparison_file.attach_to_purchase_order",
		"on_submit": [
			"possibleworks.finance.purchase_indent_status.update_from_purchase_order",
			"possibleworks.finance.budget.enforce_cumulative_budget_on_submit",
			"possibleworks.finance.quotation_comparison_file.attach_to_purchase_order",
		],
		"on_cancel": "possibleworks.finance.purchase_indent_status.update_from_purchase_order",
		"on_update_after_submit": "possibleworks.finance.purchase_indent_status.update_from_purchase_order",
		"before_insert": [
			"possibleworks.finance.service_naming.set_service_naming_series",
			"possibleworks.finance.service_naming.add_company_abbreviation",
		],
	},

	"Material Request": {
		"before_insert": [
			"possibleworks.finance.service_naming.set_service_naming_series",
			"possibleworks.finance.service_naming.add_company_abbreviation",
		],
	},
	"Purchase Indent": {
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
		"before_insert": [
			"possibleworks.finance.service_naming.set_service_naming_series",
			"possibleworks.finance.service_naming.add_company_abbreviation",
		],
		"on_submit": "possibleworks.finance.budget.enforce_cumulative_budget_on_submit",
	},
	# Local purchases (LPV) are Material Receipts: Purchase Receipt's fields, rejected
	# stock, discount and totals, and the indent/request they were fetched from.
	"Stock Entry": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
		"before_validate": "possibleworks.finance.local_purchase.before_validate",
		"validate": "possibleworks.finance.local_purchase.validate",
		"before_submit": "possibleworks.finance.local_purchase.before_submit",
		"on_submit": "possibleworks.finance.local_purchase.on_submit_or_cancel",
		"on_cancel": "possibleworks.finance.local_purchase.on_submit_or_cancel",
	},
	"Purchase Receipt": {
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
		"before_insert": [
			"possibleworks.finance.service_naming.set_service_naming_series",
			"possibleworks.finance.service_naming.add_company_abbreviation",
		],
		"validate": "possibleworks.finance.receipt_approval.guard_receipt_approval",
	},
	# Reduces payment_days for the Sandwich Leave Policy's holiday-only gap days (the
	# bridging leave dates already reduce payment_days natively once marked Absent, so
	# this only needs to account for the holiday dates native payroll can never see).
	# No-op on every site until Policy Configuration.enable_sandwich_leave_policy is on
	# and Sandwich Leave Log actually has rows for the employee/period -- see
	# hr_documents/sandwich_leave_policy/payroll.py for the guard.
	"Salary Slip": {
		"validate": "possibleworks.hr_documents.sandwich_leave_policy.payroll.apply_sandwich_payment_days_adjustment",
	},
	"Purchase Invoice": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
		"before_validate": [
			"possibleworks.finance.invoice_taxes.apply_tds_from_supplier",
			"possibleworks.finance.invoice_taxes.validate_tds_rates",
			"possibleworks.finance.invoice_taxes.validate_item_tax_templates",
		],
		"on_submit": "possibleworks.finance.purchase_indent_budget_status.update_from_purchase_invoice",
	},
	"Sales Invoice": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"before_validate": "possibleworks.finance.invoice_taxes.validate_item_tax_templates",
	},
	# Carries attachments from the earlier purchase documents; the doctypes above that are
	# part of that flow have the same hook.
	"Request for Quotation": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
	},
	"Supplier Quotation": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
	},
	"Landed Cost Voucher": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
	},
	"Payment Request": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
	},
	"Payment Entry": {
		"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation",
		"on_update": "possibleworks.finance.attachment_carry_forward.carry_forward",
	},
	# Company abbreviation at the start of the ID, as on the finance doctypes above.
	"Payment Order": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Journal Entry": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Expense Claim": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Bank Transaction": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Quotation": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Sales Order": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
	"Delivery Note": {"before_insert": "possibleworks.finance.service_naming.add_company_abbreviation"},
    "*": {
        "after_insert": "possibleworks.observer.observer.handle_workflow_event",
        "on_update": "possibleworks.observer.observer.handle_workflow_event",
        "on_submit": "possibleworks.observer.observer.handle_workflow_event",
        "on_cancel": "possibleworks.observer.observer.handle_workflow_event",
        "on_trash": "possibleworks.observer.observer.handle_workflow_event",
        "on_discard": "possibleworks.observer.observer.handle_workflow_event",
        # "after_delete": "possibleworks.observer.observer.handle_workflow_event",
        "validate": "possibleworks.finance.workflow_validations.validate_workflow_transition_early",
    },
}

override_doctype_class = {
	"Shift Type": "possibleworks.shift_type.PossibleWorksShiftType",
	"Request for Quotation": "possibleworks.overrides.request_for_quotation.CustomRequestForQuotation",
	"Compensatory Leave Request": "possibleworks.compensatory_leave_request.PossibleWorksCompensatoryLeaveRequest",
	"AI Document Processor Settings": "possibleworks.ap_invoice_processing.doctype.ai_document_processor_settings.ai_document_processor_settings.AIDocumentProcessorSettings",
	"AI Document Processor Supported DocType": "possibleworks.ap_invoice_processing.doctype.ai_document_processor_supported_doctype.ai_document_processor_supported_doctype.AIDocumentProcessorSupportedDocType",
	"AI Document Extraction Log": "possibleworks.ap_invoice_processing.doctype.ai_document_extraction_log.ai_document_extraction_log.AIDocumentExtractionLog",
	"AI Document Queue": "possibleworks.ap_invoice_processing.doctype.ai_document_queue.ai_document_queue.AIDocumentQueue",
	"Notification": "possibleworks.overrides.notification.PossibleWorksNotification",
}


# ============================================================================
# Scheduler Events - Batch Processing
# ============================================================================

scheduler_events = {
    "cron": {
        "*/1 * * * *": [
            "possibleworks.observer.batch_processor.process_event_batch"
        ],
        "30 23 * * *": [
            "possibleworks.attendance_scheduler.mark_negative_attendance"
        ],
        "0 1 * * *": [
            "possibleworks.shift_type.mark_yesterday_absents"
        ],
    },
    "daily": [
        "possibleworks.observer.doctype.observer_event_log.observer_event_log.run_log_cleanup",
        "possibleworks.hr_documents.attendance_payroll_report.attendance_payroll_report.daily_attendance_report_dispatch",
    ],
}

# Fixtures: Custom Fields for these doctypes are synced via standard bench.
# From a site that has the custom fields:
#   bench --site <site> export-fixtures --app frappe_customizations
# Then commit fixtures/custom_field.json. Other sites get them via bench migrate.
# hooks.py

fixture_doctypes_with_custom_fields = [
	"Leave Type", "Leave Application", "Payroll Period","Employee","Shift Location",
	"Material Request", "Material Request Item", "Company", "Request for Quotation",
	"Request for Quotation Supplier", "Purchase Order", "Purchase Receipt",
	"Item", "Stock Entry", "Print Settings",
]

fixtures = [
    # Your existing custom fields
    {
        "doctype": "Custom Field",
        "filters": [["dt", "in", fixture_doctypes_with_custom_fields]],
    },
    # Add this — export the child DocType definition itself
    {
        "doctype": "DocType",
        "filters": [["name", "in", [
            "Leave Supporting Documents",
            "AI Document Processor Settings",
            "AI Document Processor Supported DocType",
            "AI Document Extraction Log",
            "AI Document Queue",
			"Policy Configuration",
            "Possibleworks Settings",
            "Shift Location Zone",
            "Sandwich Eligible Leave Type",
        ]]],
    },
    # Extends naming_series / material_request_type options on erpnext core doctypes
    # for the Service procurement flow -- see possibleworks/finance/service_naming.py.
    {
        "doctype": "Property Setter",
        "filters": [["doc_type", "in", [
            "Material Request", "Purchase Order", "Purchase Receipt", "Budget",
            "Request for Quotation Supplier",
        ]]],
    },
    # Role *definitions* only -- never export "Has Role" assignments here, those are
    # per-user/per-site data and must be granted manually via the User form on each site.
    {
        "doctype": "Role",
        "filters": [["name", "in", ["Attendance Sync Admin"]]],
    },
]
