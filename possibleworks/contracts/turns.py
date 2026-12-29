# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Whose turn it is to sign. The single home for signing-order rules."""


def current_turn(doc) -> list:
	"""Unsigned signer rows with the lowest sign_order; with no orders set (all 0) that is every unsigned signer."""
	waiting = [p for p in doc.participants if p.is_signer and p.status != "Signed"]
	low = min((p.sign_order or 0 for p in waiting), default=0)
	return [p for p in waiting if (p.sign_order or 0) == low]
