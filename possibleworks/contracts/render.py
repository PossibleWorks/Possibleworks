# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""Contract body rendering: fills values, conditions, tables, parties and signatures into stored HTML.

Pure apart from the system date and number formats: callers pass all data. Cleaning lives in sanitize.py (re-exported here).
"""

import json
from decimal import Decimal, InvalidOperation
from html import escape
from zoneinfo import ZoneInfo

import frappe
from bs4 import BeautifulSoup
from frappe.utils import get_datetime, get_system_timezone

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


def _boxes_html(kind: str, heading: str, boxes: list[tuple[str, str]]) -> str:
	"""(body, foot) pairs as bordered boxes, two a row, as the editor shows them; foot is the strip under a box ("" for
	none): grey, or green once signed. Tables, one per row of boxes: wkhtmltopdf and Word have no grid or flexbox."""
	def cell(html: str | None) -> str:
		if html is None:
			return '<td class="empty"></td>'
		return f'<td class="signed">{html}</td>' if html.startswith(SIGNED_FOOT) else f"<td>{html}</td>"

	def row(cls: str, left: str, right: str | None) -> str:
		return f'<tr{cls}>{cell(left)}<td class="gap"></td>{cell(right)}</tr>'

	tables = ""
	for i in range(0, len(boxes), 2):
		(left, left_foot), (right, right_foot) = boxes[i], boxes[i + 1] if i + 1 < len(boxes) else (None, None)
		foot = row(' class="foot"', left_foot, right_foot) if left_foot or right_foot else ""
		tables += (f'<table class="contract-boxes {kind}{" with-foot" if foot else ""}"><tbody>'
			f'{row("", left, right)}{foot}</tbody></table>')
	return f'<p class="contract-boxes-title"><strong>{heading}</strong></p>{tables}' if tables else ""


def _detail(label: str, html: str) -> str:
	return f'<p><span class="box-label">{label}</span><br>{html or "-"}</p>'


def _party_box(p: dict) -> str:
	label = p.get("label") or p.get("referred_as") or p.get("party_key") or "Party"
	person = p.get("party_type") == "Person"
	details = (
		("Address" if person else "Company address", p.get("address")),
		("ID no." if person else "Company ID no.", p.get("registration_no")),
		("Hereinafter referred to as", p.get("referred_as") or label),
	)
	name = p.get("legal_name") or f"[{label}]"  # placeholder in template previews
	return f"<p><strong>{_text(name)}</strong></p>" + "".join(_detail(k, _text(v)) for k, v in details)


def _parties_html(parties: list[dict]) -> str:
	return _boxes_html("contract-parties", "Parties", [(_party_box(p), "") for p in parties])


# Method -> (how they will sign, how they signed); the editor's signee cards use the same words.
SIGNATURE_METHODS = {
	"Click": ("Signing with a click", "Signed with a click"),
	"Draw": ("Signing with a drawn signature", "Signed with a drawn signature"),
	"SMS": ("Signing with an SMS code", "Signed with an SMS code"),
}


SIGNED_FOOT = '<strong class="signed-how">'


def _signed_at(value) -> str:
	"""28 December 2026 at 16:07:35 GMT+5:30 (times are stored in the site's time zone)."""
	at = get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone()))
	minutes = int(at.utcoffset().total_seconds() // 60)
	hours, rest = divmod(abs(minutes), 60)
	zone = f"GMT{'-' if minutes < 0 else '+'}{hours}" + (f":{rest:02d}" if rest else "")
	return f"{at.day} {at:%B %Y} at {at:%H:%M:%S} {zone}"


def _signee_box(number: int, s: dict) -> tuple[str, str]:
	name, label = str(s.get("full_name") or ""), str(s.get("label") or "")
	shown = name or label
	# The initials are drawn by CSS from the attribute, so Word (no ::before) doesn't print stray letters.
	initials = escape("".join(w[0] for w in shown.split()[:2]).upper())
	body = f'<p><span class="signee-tag">Signee {number}</span></p>'
	if is_file_url(s.get("signature_url")):
		body += f'<p><img src="{escape(s["signature_url"])}"></p>'
	body += _detail("Full name" if name else "Role",
		f'<span class="signee-initials" data-initials="{initials}"></span>{_text(shown)}')
	body += _detail("On behalf of", _text(s.get("on_behalf_of") or label))
	if s.get("email"):
		body += _detail("Email", _text(s["email"]))
	signing, signed = SIGNATURE_METHODS.get(s.get("method") or "", ("", ""))
	if s.get("signed_on"):
		if s.get("signed_ip"):
			body += _detail("IP address", _text(s["signed_ip"]))
		return body, f"{SIGNED_FOOT}{signed or 'Signed'}</strong><br>{_signed_at(s['signed_on'])}"
	if s.get("status") == "Declined":
		foot = "Declined"
	else:
		foot = signing or "Not signed yet"
	return body, escape(foot)


def _signatures_html(signers: list[dict]) -> str:
	return _boxes_html("contract-signatures", "Signees", [_signee_box(n, s) for n, s in enumerate(signers, 1)])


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
