# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract body rendering. Task 8 extends this file; for now only key extraction."""

from bs4 import BeautifulSoup


def _soup(html: str | None) -> BeautifulSoup:
	return BeautifulSoup(html or "", "html.parser")


def extract_field_keys(html: str | None) -> set[str]:
	"""Keys of every field chip (<span data-field="key">) in the body."""
	return {t["data-field"] for t in _soup(html).find_all(attrs={"data-field": True}) if t["data-field"]}


def extract_condition_keys(html: str | None) -> set[str]:
	"""Keys that conditional blocks (data-if="key") depend on."""
	return {t["data-if"] for t in _soup(html).find_all(attrs={"data-if": True}) if t["data-if"]}
