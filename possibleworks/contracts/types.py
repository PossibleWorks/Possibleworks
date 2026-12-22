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


# Party columns that make up a contract's parties (what a signer agrees to, and what an amendment copies).
PARTY_KEYS = ("party_key", "label", "party_type", "legal_name", "address", "registration_no", "referred_as")


class ContractFrozenError(frappe.ValidationError):
	"""Values are locked after the first signature."""


class StaleDraftError(frappe.TimestampMismatchError):
	"""Someone saved the contract after the caller loaded it."""

	http_status_code = 409


# What a signer (outside or staff) is told for each LinkError reason. The one place these sentences live.
LINK_REASON_TEXT = {
	"invalid": "This signing link isn't valid.",
	"replaced": "This link was replaced. Check your latest email.",
	"withdrawn": "This contract was withdrawn for changes.",
	"expired": "This signing link has expired.",
	"completed": "This contract has been signed by everyone.",
	"declined": "This contract was declined.",
}


class LinkError(frappe.ValidationError):
	"""`reason` is the machine key (replies carry it); the message is its sentence from LINK_REASON_TEXT."""

	reason: Literal["invalid", "expired", "replaced", "withdrawn", "completed", "declined"]

	def __init__(self, reason, *args):
		self.reason = reason
		super().__init__(frappe._(LINK_REASON_TEXT[reason]), *args)
