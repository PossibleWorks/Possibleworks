# Copyright (c) 2026, Possibleworks and contributors
# For license information, please see license.txt

"""HTML cleaner for contract bodies, run on every save."""

import bleach
from bleach.css_sanitizer import CSSSanitizer
from bs4 import BeautifulSoup

TAGS = [
	"p", "h1", "h2", "h3", "h4", "strong", "em", "u", "s", "ul", "ol", "li", "blockquote", "a", "img",
	"table", "thead", "tbody", "tr", "th", "td", "br", "hr", "span", "div",
]  # fmt: skip
PLAIN_ATTRS = {"data-field", "data-if", "data-op", "data-value", "data-block", "data-table-field", "style", "colspan", "rowspan"}
FILE_PREFIXES = ("/files/", "/private/files/")
# Tags whose text content must vanish too (bleach strip=True would keep it as text)
DROP_WITH_CONTENT = ["script", "style", "xml", "head", "iframe", "object", "template"]

_css = CSSSanitizer(allowed_css_properties=["text-align"])


def is_file_url(url: str | None) -> bool:
	return bool(url) and url.startswith(FILE_PREFIXES) and ".." not in url


def _allow_attr(tag: str, name: str, value: str) -> bool:
	if name in PLAIN_ATTRS:
		return True
	if name == "href":
		return tag == "a"  # scheme limited by `protocols`
	return name == "src" and tag == "img" and is_file_url(value)


def sanitize(html: str | None) -> str:
	soup = BeautifulSoup(html or "", "html.parser")
	for t in soup.find_all(DROP_WITH_CONTENT):
		t.decompose()
	cleaned = bleach.clean(
		str(soup),
		tags=TAGS,
		attributes=_allow_attr,
		protocols=["http", "https", "mailto"],
		css_sanitizer=_css,
		strip=True,
		strip_comments=True,
	)
	out = BeautifulSoup(cleaned, "html.parser")
	for t in out.find_all(style=""):  # bleach leaves style="" when every property was dropped
		del t["style"]
	for t in out.find_all("img", src=False):  # src was stripped (data: or external)
		t.decompose()
	return out.decode(formatter="html5").strip()
