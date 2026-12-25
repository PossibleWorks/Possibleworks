# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Shared names for the Contracts module."""

from dataclasses import dataclass
from typing import Literal

import frappe

Access = Literal["View", "Fill", "Edit", "Full"]  # contract-level
FieldAcc = Literal["hidden", "read", "write"]  # per field, lower case in API replies


@dataclass(frozen=True)
class Actor:
	user: str | None = None  # staff Frappe user
	participant: str | None = None  # Possibleworks Contract Participant row name (outsiders)
	ip: str | None = None
	user_agent: str | None = None


class ContractFrozenError(frappe.ValidationError):
	"""Values are locked after the first signature."""


class LinkError(frappe.ValidationError):
	reason: Literal["invalid", "expired", "replaced", "withdrawn", "completed", "declined"]

	def __init__(self, reason, *args):
		self.reason = reason
		super().__init__(reason, *args)
