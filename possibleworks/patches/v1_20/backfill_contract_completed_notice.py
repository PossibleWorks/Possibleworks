# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contracts completed before completed_notice_sent_on existed already had their signed copy emailed; mark them so the
daily job (contracts/jobs.py) doesn't send it again."""

import frappe


def execute():
	frappe.db.sql("""update `tabPossibleworks Contract` set completed_notice_sent_on = coalesce(completed_on, modified)
		where status = 'Completed' and ifnull(signed_pdf, '') != '' and completed_notice_sent_on is null""")
