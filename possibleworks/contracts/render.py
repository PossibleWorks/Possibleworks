# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract body rendering: fills values, conditions, tables, parties and signatures into stored HTML.

Pure apart from the system date and number formats: callers pass all data. Cleaning lives in sanitize.py (re-exported here).
"""

import json
from decimal import Decimal, InvalidOperation
from html import escape

import frappe
from bs4 import BeautifulSoup

from possibleworks.contracts.sanitize import is_file_url, sanitize  # noqa: F401
from possibleworks.contracts.types import FieldAcc


def _soup(html: str | None) -> BeautifulSoup:
	return BeautifulSoup(html or "", "html.parser")


def extract_field_keys(html: str | None) -> set[str]:
	"""Keys of every field placed in the body: chips (data-field) and table blocks (data-table-field)."""
	soup = _soup(html)
	return {
		t[attr] for attr in ("data-field", "data-table-field") for t in soup.find_all(attrs={attr: True}) if t[attr]
	}


def extract_condition_keys(html: str | None) -> set[str]:
	"""Keys that conditional blocks (data-if="key") depend on."""
	return {t["data-if"] for t in _soup(html).find_all(attrs={"data-if": True}) if t["data-if"]}


def _number_format() -> str:
	# The system's format, not the viewer's language: everyone sees the same letter.
	return frappe.get_system_settings("number_format") or "#,###.##"


def _fmt_number(value: str) -> str:
	"""Grouped per the system number format; decimals only as many as the value has, no currency symbol."""
	try:
		number = Decimal(value)
	except InvalidOperation:
		return value
	if not number.is_finite():
		return value
	places = max(0, -number.normalize().as_tuple().exponent)
	return frappe.utils.fmt_money(number, precision=places, format=_number_format())


def fmt_value(value, fieldtype: str | None) -> str:
	"""A value as the letter shows it (empty -> "")."""
	if value in (None, ""):
		return ""
	value = str(value)
	if fieldtype == "Date":
		try:
			return frappe.utils.formatdate(value)
		except Exception:
			return value
	if fieldtype == "Number":
		return _fmt_number(value)
	return value


def _test(op: str | None, actual: str | None, expected: str | None) -> bool:
	actual, expected = actual or "", expected or ""
	return {
		"equals": actual == expected,
		"not_equals": actual != expected,
		"contains": expected in actual,
		"is_empty": actual.strip() == "",
		"is_not_empty": actual.strip() != "",
	}.get(op or "", False)  # unknown op hides the block


def _table_html(rows_json: str | None, options: str | None) -> str:
	try:
		cols = json.loads(options or "[]")
		rows = json.loads(rows_json or "[]")
	except (TypeError, ValueError):
		cols, rows = [], []
	if not isinstance(cols, list) or not isinstance(rows, list):
		cols, rows = [], []
	cols = [c for c in cols if isinstance(c, dict) and c.get("key")]
	head = "".join(f"<th>{escape(str(c.get('label') or c['key']))}</th>" for c in cols)
	body = "".join(
		"<tr>" + "".join(f"<td>{escape(fmt_value(row.get(c['key']), c.get('type')))}</td>" for c in cols) + "</tr>"
		for row in rows
		if isinstance(row, dict)
	)
	return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _text(value) -> str:
	return escape(str(value or "")).replace("\n", "<br>")


def _boxes_html(kind: str, heading: str, boxes: list[str]) -> str:
	"""Bordered boxes, two a row, as the editor shows them. A table: wkhtmltopdf and Word have no grid or flexbox."""
	if not boxes:
		return ""
	cells = [f"<td>{b}</td>" for b in boxes] + ['<td class="empty"></td>'] * (len(boxes) % 2)
	rows = "".join(f"<tr>{cells[i]}{cells[i + 1]}</tr>" for i in range(0, len(cells), 2))
	return (f'<p class="contract-boxes-title"><strong>{heading}</strong></p>'
		f'<table class="contract-boxes {kind}"><tbody>{rows}</tbody></table>')


def _party_box(p: dict) -> str:
	label = p.get("label") or p.get("referred_as") or p.get("party_key") or "Party"
	person = p.get("party_type") == "Person"
	details = (
		("Address" if person else "Company address", p.get("address")),
		("ID no." if person else "Company ID no.", p.get("registration_no")),
		("Hereinafter referred to as", p.get("referred_as") or label),
	)
	name = p.get("legal_name") or f"[{label}]"  # placeholder in template previews
	return f"<p><strong>{_text(name)}</strong></p>" + "".join(
		f'<p><span class="box-label">{k}</span><br>{_text(v) or "-"}</p>' for k, v in details)


def _parties_html(parties: list[dict]) -> str:
	return _boxes_html("contract-parties", "Parties", [_party_box(p) for p in parties])


SIGNATURE_METHODS = {"Click": "Signed by click", "Draw": "Drawn signature", "SMS": "Signed with an SMS code"}


def _signatures_html(signers: list[dict]) -> str:
	boxes = []
	for n, s in enumerate(signers, 1):
		sig = f'<p><img src="{escape(s["signature_url"])}"></p>' if is_file_url(s.get("signature_url")) else ""
		if s.get("signed_on"):
			state = escape(f"Signed on {fmt_value(s['signed_on'], 'Date')}")
			if method := SIGNATURE_METHODS.get(s.get("method") or ""):
				state += f"<br>{escape(method)}"
		else:
			state = "Not signed yet" if s.get("status") in ("Pending", "Viewed") else _text(s.get("status"))
		lines = [f"<strong>{_text(s.get('full_name') or s.get('label'))}</strong>"]
		if s.get("full_name"):
			lines += [_text(s.get("label")), _text(s.get("title"))]
		boxes.append(f'<p><span class="box-label">Signee {n}</span></p>{sig}'
			+ "".join(f"<p>{line}</p>" for line in [*lines, state] if line))
	return _boxes_html("contract-signatures", "Signees", boxes)


def _toc_html(soup: BeautifulSoup) -> str:
	"""The headings, in order, as a list (no page numbers: wkhtmltopdf can't print them inline)."""
	items = "".join(
		f'<li class="toc-{h.name}">{escape(text)}</li>'
		for h in soup.find_all(["h1", "h2", "h3"]) if (text := h.get_text(" ", strip=True))
	)
	return f'<ul class="contract-toc">{items}</ul>' if items else ""


def with_agreement_blocks(html: str | None) -> str:
	"""The body with the blocks every agreement prints: parties at the top (under a logo that opens the text) and
	signatures at the end, each added only when the text doesn't place it itself."""
	soup = _soup(html)
	new = lambda block: soup.new_tag("div", attrs={"data-block": block})
	if not soup.find(attrs={"data-block": "parties"}):
		first = soup.find(True, recursive=False)
		if first is not None and first.get("data-block") == "logo":
			first.insert_after(new("parties"))
		else:
			soup.insert(0, new("parties"))
	if not soup.find(attrs={"data-block": "signatures"}):
		soup.append(new("signatures"))
	return str(soup)


def _fill(tag, fragment: str) -> None:
	tag.clear()
	if fragment:
		tag.append(BeautifulSoup(fragment, "html.parser"))


def render(
	html: str | None,
	*,
	fields: dict[str, dict],
	values: dict[str, str | None],
	parties: list[dict],
	signers: list[dict],
	access: dict[str, FieldAcc] | None = None,
	logo_url: str | None = None,
) -> str:
	"""Fill a stored contract body. All interpolated data is escaped; never trusts values."""
	access = access or {}
	soup = _soup(html)
	hidden = {k for k, v in access.items() if v == "hidden"}
	vals = {k: (None if k in hidden else v) for k, v in values.items()}  # hidden keys never feed conditions

	for tag in soup.find_all(attrs={"data-if": True}):  # document order: parents before children
		if tag.decomposed:
			continue
		if _test(tag.get("data-op"), vals.get(tag["data-if"]), tag.get("data-value")):
			tag.unwrap()
		else:
			tag.decompose()

	for tag in soup.find_all(attrs={"data-field": True}):
		key = tag["data-field"]
		if key in hidden:
			tag.decompose()
			continue
		fdef = fields.get(key) or {}
		tag.string = fmt_value(vals.get(key), fdef.get("fieldtype")) or f"[{fdef.get('label') or key}]"

	for tag in soup.find_all(attrs={"data-table-field": True}):
		key = tag["data-table-field"]
		if key in hidden:
			tag.decompose()
		else:
			_fill(tag, _table_html(vals.get(key), (fields.get(key) or {}).get("options")))

	for tag in soup.find_all(attrs={"data-block": True}):
		block = tag["data-block"]
		if block == "parties":
			_fill(tag, _parties_html(parties))
		elif block == "signatures":
			_fill(tag, _signatures_html(signers))
		elif block == "logo" and is_file_url(logo_url):
			size = tag.get("data-size") or ""
			# Overrides the max-height the layout CSS gives the named sizes.
			width = f' style="width: {size}px; max-height: none"' if size.isdecimal() else ""
			_fill(tag, f'<img src="{escape(logo_url)}"{width}>')
		elif block == "toc":
			_fill(tag, _toc_html(soup))
		elif block == "page-break":
			tag.clear()  # kept empty: the PDF stylesheet breaks the page there
		else:
			tag.decompose()

	return str(soup)
