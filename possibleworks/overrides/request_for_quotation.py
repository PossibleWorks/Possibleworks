from email.utils import formataddr, parseaddr

import frappe
from erpnext.buying.doctype.request_for_quotation.request_for_quotation import RequestforQuotation
from frappe.desk.form.load import get_attachments
from frappe.email.doctype.email_account.email_account import EmailAccount
from frappe.utils import format_date

from possibleworks.finance.attachment_carry_forward import FOLDER as CARRIED_FORWARD_FOLDER
from possibleworks.finance.queries import supplier_contact_number
from possibleworks.finance.rfq_portal import build_guest_quotation_url, generate_and_store_token

# Same PossibleWorks email-card styling used by pw-server-v3's own
# notification emails (src/helpers/email/emailSender.ts's
# generateEmailTemplate()) - kept visually consistent across both systems.
PW_LOGO_URL = "https://migrated-pw-images-dev.s3.ap-south-1.amazonaws.com/PWLogoForEmailV3.png"
PW_BLUE = "#3d7bf5"
PW_CARD_BG = "#eaf1fe"
PW_TEXT_DARK = "#0f1e3d"
PW_TEXT_BODY = "#3d475c"


def _build_supplier_email_html(supplier_name, rfq_name, schedule_date, buyer_message, guest_link):
	due_date_text = format_date(schedule_date) if schedule_date else "-"
	body_text = buyer_message or "Please supply the specified items at the best possible rates."

	return f"""
<div style="max-width:600px; margin:0 auto;">
	<div style="padding:32px 24px; background-color:{PW_CARD_BG}; border-radius:12px; box-sizing:border-box;">
		<img src="{PW_LOGO_URL}" alt="PossibleWorks" style="height:40px; margin-bottom:24px; display:block;" />
		<h2 style="font-size:20px; font-weight:500; color:{PW_TEXT_DARK}; margin:0 0 12px 0;">Hey {supplier_name},</h2>
		<p style="color:{PW_TEXT_BODY}; font-size:14px; font-weight:400; margin:0 0 20px 0; line-height:1.5;">{body_text}</p>
		<div style="background-color:#ffffff; border-radius:12px; padding:16px 20px; margin-bottom:24px;">
			<div style="font-weight:600; color:{PW_TEXT_DARK}; font-size:14px;">{rfq_name}</div>
			<div style="color:{PW_TEXT_BODY}; font-size:13px; margin-top:4px;">Required by {due_date_text}</div>
		</div>
		<a href="{guest_link}" target="_blank" rel="noopener noreferrer" style="background-color:{PW_BLUE}; color:#ffffff !important; text-decoration:none; padding:12px 20px; border-radius:25px; font-weight:bold; font-size:14px; display:inline-block;">Submit your Quotation</a>
	</div>
</div>
"""


class CustomRequestForQuotation(RequestforQuotation):
	def validate(self):
		super().validate()
		self.set_contact_numbers()

	def set_contact_numbers(self):
		"""Keep each supplier row's pw_contact_number in step with its contacts.

		Filled here rather than with fetch_from: fetch_from can only copy one contact's
		mobile_no, which is empty unless a number is ticked "Is Primary Mobile", and the
		number may be on another of the supplier's contacts.
		"""
		for row in self.suppliers:
			row.pw_contact_number = supplier_contact_number(row.supplier, row.contact)

	def send_to_supplier(self):
		"""
		Overrides ERPNext's native send_to_supplier(): replaces the login-gated
		supplier portal link with a tokenized, expiring "magic link" so the
		supplier can submit a quotation with no account/login at all, and
		replaces the plain-text email body with a PossibleWorks-styled card
		(same visual language as pw-server-v3's own notification emails).
		Mail sending/attachments are untouched - only the message content and
		the link itself change. Also skips update_supplier_contact (no
		Website User is provisioned - there's nothing for it to log into).

		Link validity is set per supplier row (pw_quotation_link_validity_days),
		7 days when a row has none.
		"""
		original_message = self.message_for_supplier

		try:
			for rfq_supplier in self.suppliers:
				if rfq_supplier.email_id is not None and rfq_supplier.send_email:
					self.validate_email_id(rfq_supplier)
					self.update_supplier_part_no(rfq_supplier.supplier)

					validity_days = rfq_supplier.get("pw_quotation_link_validity_days") or 7
					token = generate_and_store_token(rfq_supplier, validity_days)
					guest_link = build_guest_quotation_url(token, self.company)
					if not guest_link:
						frappe.msgprint(
							f"Skipped emailing {rfq_supplier.supplier}: this Company isn't"
							" connected to a PossibleWorks tenant yet (custom_tenant_id is"
							" not set), so no working link could be built.",
							title="Quotation link not sent",
							indicator="orange",
						)
						continue

					self.message_for_supplier = _build_supplier_email_html(
						rfq_supplier.supplier_name or rfq_supplier.supplier,
						self.name,
						self.schedule_date,
						original_message,
						guest_link,
					)
					self.supplier_rfq_mail(rfq_supplier, "", guest_link)
					rfq_supplier.email_sent = 1
					rfq_supplier.save()
		finally:
			self.message_for_supplier = original_message

	def get_attachments(self):
		"""Files mailed to suppliers: only those attached to the RFQ itself. Files carried
		forward from the request or indent are internal until a buyer attaches them here."""
		return [
			file.name
			for file in get_attachments(self.doctype, self.name)
			if file.folder != CARRIED_FORWARD_FOLDER
		]

	def send_email(self, data, sender, subject, message, attachments):
		"""Send the supplier RFQ from the site's outgoing address, not the buyer's.

		erpnext resolves the sender as `frappe.session.user` unless Buying Settings ->
		fixed_email names an Email Account, so an RFQ reached the supplier from whoever
		happened to submit it (toshiro@finance.com). That address is an internal identity,
		is usually not a monitored mailbox, and does not belong to the sending domain, so
		it also weakens SPF/DKIM alignment on the message.

		fixed_email is still honoured first -- it is erpnext's own way to nominate a
		procurement address, and overriding it here would make that field silently do
		nothing. Otherwise the site's DEFAULT OUTGOING account is resolved at send time,
		so this tracks that setting instead of duplicating it in a second place.

		The display name follows the same rule Frappe applies in
		email_body.replace_sender: keep one if the sender carried it, otherwise fall back
		to the Email Account's name. erpnext passes a bare `frappe.session.user`, so in
		practice the supplier sees the account name -- without this the address ends up
		repeated as its own display name.
		"""
		super().send_email(data, self._outgoing_sender(sender), subject, message, attachments)

	def _outgoing_sender(self, sender):
		if frappe.db.get_single_value("Buying Settings", "fixed_email"):
			# erpnext already resolved `sender` from the nominated Email Account.
			return sender

		# find_default_outgoing, not a query on Email Account: it also covers an SMTP
		# account configured in site_config rather than as a doctype row, and the muted
		# -email case used by tests.
		account = EmailAccount.find_default_outgoing()
		outgoing_email = account and account.get("email_id")
		if not outgoing_email:
			return sender

		display_name = parseaddr(sender or "")[0] or account.name
		return formataddr((display_name, outgoing_email))
