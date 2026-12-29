# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Fresh reads for contract writes.

InnoDB REPEATABLE READ fixes a transaction's read view at its first plain read, and Frappe reads (session, user)
before a whitelisted method runs. A contract write that then locks the contract row still loads its child rows, and
Frappe's before-save copy, from that older view, and saving writes the stale rows back over a concurrent signature,
fill or code count. Running the write in a READ COMMITTED transaction makes every read after the row lock see what is
committed, which fixes all those readers at once."""

import functools

import frappe


def fresh_read_committed() -> None:
	"""End the request's transaction and start a READ COMMITTED one. Call before the method reads any contract.
	Verified on MariaDB: Frappe's commit() begins the next transaction at once, and SET TRANSACTION (no SESSION, so it
	covers only the next transaction) is refused inside one (error 1568). So: commit, close that empty transaction,
	SET, begin. The request's later commit starts a REPEATABLE READ transaction again."""
	if frappe.flags.in_test:
		return  # IntegrationTestCase rolls each test back; a commit here would keep the test's data
	if frappe.db.transaction_writes:  # the commit below would end the request's atomicity
		frappe.throw(frappe._("A fresh read must come before any write in the request."))
	frappe.db.commit()  # nothing written yet (checked above): this only ends the old read view
	frappe.db.sql("rollback")  # the empty transaction commit() began
	frappe.db.sql("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
	frappe.db.begin()


def fresh_reads(fn):
	"""Decorator for contract write endpoints (put it under @frappe.whitelist)."""

	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		fresh_read_committed()
		return fn(*args, **kwargs)

	return wrapper
