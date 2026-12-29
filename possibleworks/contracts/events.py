# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract doc events (hooks.py): history entries and autosave versions on every save."""

import frappe

from possibleworks.contracts import activity, versions
from possibleworks.contracts.types import Actor


def on_contract_update(doc, method=None) -> None:
	if frappe.flags.contract_restoring or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	actor = doc.flags.contract_actor or Actor(user=frappe.session.user)
	if doc.flags.in_insert:
		activity.log(doc.name, "Created", actor)
	# Sending fills in the parties and signatures blocks: not somebody's edit (a sent text can't be edited).
	elif (doc.status != "Sent" and (before := doc.get_doc_before_save()) and (before.body_html or "") != (doc.body_html or "")
			and not activity.edited_recently(doc.name, actor, versions.AUTOSAVE_GAP)):  # autosaves: one entry per stretch
		activity.log(doc.name, "Edited", actor)
	versions.maybe_snapshot(doc, actor.user or actor.participant)
