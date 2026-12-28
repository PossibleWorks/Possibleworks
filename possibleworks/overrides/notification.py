import frappe
from frappe.email.doctype.notification.notification import Notification
from jinja2 import TemplateSyntaxError
from jinja2.meta import find_undeclared_variables


class PossibleWorksNotification(Notification):
	"""Sends one email per recipient when the message greets `recipient`.

	Stock Notification renders the message once and mails every recipient the same
	copy, so a rule addressed to a role cannot say who it is talking to: the approval
	mails used to open "Dear <every holder of the role>". A message that uses the
	`recipient` variable is now rendered and sent once per address, with
	`recipient` = {email, user, full_name, first_name} for that address. Messages
	that do not use it, and Email Template based rules, are sent as before.

	CC and BCC addresses are copied on every individual email, which is how Frappe's
	own `queue_separately` sending treats them.
	"""

	def send_an_email(self, doc, context, template_content=None):
		if template_content is None:
			template_content = self.get_email_template_content(doc)
		if template_content or not self._greets_recipient():
			return super().send_an_email(doc, context, template_content)

		recipients, cc, bcc = self.get_list_of_recipients(doc, context)
		if not recipients:
			if cc or bcc:
				self._send_to(doc, {**context, "recipient": None}, ([], cc, bcc))
			return

		for email in sorted(recipients):
			self._send_to(doc, {**context, "recipient": recipient_info(email)}, ([email], cc, bcc))

	def get_list_of_recipients(self, doc, context):
		fixed = getattr(self, "_pw_fixed_recipients", None)
		if fixed is not None:
			return fixed
		return super().get_list_of_recipients(doc, context)

	def _send_to(self, doc, context, recipients):
		self._pw_fixed_recipients = recipients
		try:
			super().send_an_email(doc, context, None)
		finally:
			self._pw_fixed_recipients = None

	def _greets_recipient(self):
		variables = set()
		jenv = frappe.get_jenv()
		for template in (self.subject, self.message):
			if not template:
				continue
			try:
				variables |= find_undeclared_variables(jenv.parse(template))
			except TemplateSyntaxError:
				return False
		return "recipient" in variables


def recipient_info(email):
	user = frappe.db.get_value(
		"User", {"email": email}, ["name", "full_name", "first_name"], as_dict=True
	)
	return frappe._dict(
		email=email,
		user=user.name if user else None,
		full_name=(user.full_name or user.first_name or None) if user else None,
		first_name=user.first_name if user else None,
	)
