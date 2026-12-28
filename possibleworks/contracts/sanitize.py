# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""HTML cleaner for contract bodies, run on every save."""

import re

import bleach
from bleach.css_sanitizer import CSSSanitizer
from bs4 import BeautifulSoup
from bs4.formatter import Formatter
from bs4.dammit import EntitySubstitution

TAGS = [
	"p", "h1", "h2", "h3", "h4", "strong", "em", "u", "s", "ul", "ol", "li", "blockquote", "a", "img",
	"table", "thead", "tbody", "tr", "th", "td", "br", "hr", "span", "div",
]  # fmt: skip
PLAIN_ATTRS = {"data-field", "data-if", "data-op", "data-value", "data-block", "data-table-field", "style", "colspan", "rowspan"}
# Layout choices, each kept only on its own element and only with these values (the shared CSS reads them).
LAYOUT_VALUES = {
	"data-size": {"small", "medium", "large", *map(str, range(40, 401))},  # a number: the logo's width in px
	"data-width": {"25", "50", "75", "100"},
	"data-align": {"left", "center", "right"},
}
# Tags whose text content must vanish too (bleach strip=True would keep it as text)
DROP_WITH_CONTENT = ["script", "style", "xml", "head", "iframe", "object", "template"]

# Same rule pw-server uses for attachments: no dot-segments, %-escapes, backslashes, ?, # or control chars.
_FILE_URL = re.compile(r"/(private/)?files/(?!\.)[^/\\%?#\x00-\x1f]+(/(?!\.)[^/\\%?#\x00-\x1f]+)*")
_HREF = re.compile(r"(https?:|mailto:)", re.I)
_TEXT_ALIGN = re.compile(r"(?:^|;)\s*text-align\s*:\s*(left|right|center|justify)\s*(?=;|$)", re.I)

# bs4 would single-quote attrs containing ", and bleach double-escapes & in those; force &quot; instead.
_FORMATTER = Formatter(entity_substitution=lambda s: EntitySubstitution.substitute_xml(s).replace('"', "&quot;"))
_css = CSSSanitizer(allowed_css_properties=["text-align"])


def is_file_url(url: str | None) -> bool:
	return bool(url) and _FILE_URL.fullmatch(url) is not None


def _layout_attrs(tag) -> set[str]:
	if tag.name == "img":
		return {"data-width", "data-align"}
	return {"data-size", "data-align"} if tag.name == "div" and tag.get("data-block") == "logo" else set()


def _allow_attr(tag: str, name: str, value: str) -> bool:
	if name in PLAIN_ATTRS:
		return True
	if name in LAYOUT_VALUES:  # _prune also drops them from the wrong element
		return value in LAYOUT_VALUES[name]
	if name == "href":
		return tag == "a" and _HREF.match(value.strip()) is not None
	return name == "src" and tag == "img" and is_file_url(value)


def _prune(soup: BeautifulSoup) -> None:
	"""Removal and rewriting done before bleach, so bleach's output is returned as is (idempotent)."""
	for t in soup.find_all(DROP_WITH_CONTENT):
		t.decompose()
	for t in soup.find_all("img"):
		if not is_file_url(t.get("src")):
			t.decompose()
	for name, allowed in LAYOUT_VALUES.items():
		for t in soup.find_all(attrs={name: True}):
			if name not in _layout_attrs(t) or t[name] not in allowed:
				del t[name]
	for t in soup.find_all(style=True):
		m = _TEXT_ALIGN.search(t["style"])
		if m:
			t["style"] = f"text-align: {m.group(1).lower()};"
		else:
			del t["style"]


def sanitize(html: str | None) -> str:
	soup = BeautifulSoup(html or "", "html.parser")
	_prune(soup)
	return bleach.clean(
		soup.decode(formatter=_FORMATTER),
		tags=TAGS,
		attributes=_allow_attr,
		protocols=["http", "https", "mailto"],
		css_sanitizer=_css,
		strip=True,
		strip_comments=True,
	).strip()


def sanitize_changed_body(doc) -> None:
	"""From the contract's and template's validate, so every save path (API, REST, desk) stores a cleaned body. Frappe's
	own XSS filter skips a body that parses as JSON. An unchanged body is already clean (cleaning is idempotent)."""
	if doc.body_html and (doc.is_new() or doc.has_value_changed("body_html")):
		doc.body_html = sanitize(doc.body_html)
