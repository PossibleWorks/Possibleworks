# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Token and one-time-code helpers. Only the SHA-256 hex is ever stored."""

import hashlib
import hmac
import secrets

import frappe


def hash_token(raw: str) -> str:
	return hashlib.sha256(raw.encode()).hexdigest()


def new_token() -> tuple[str, str]:
	"""Returns (raw, hash). Raw is 48 hex chars; give it to the signer, store only the hash."""
	raw = frappe.generate_hash(length=48)
	return raw, hash_token(raw)


def new_code() -> tuple[str, str]:
	"""Returns (6-digit zero-padded code, hash)."""
	code = f"{secrets.randbelow(10**6):06d}"
	return code, hash_token(code)


def matches(raw: str, hashed: str | None) -> bool:
	return bool(hashed) and hmac.compare_digest(hash_token(raw), hashed)
