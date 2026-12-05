# Copyright (c) 2026, nsdLabs - Nest Software Development and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class LinkedInAccount(Document):
    def validate(self):
        urn = (self.default_organization or "").strip()
        if urn and urn.isdigit():
            urn = f"urn:li:organization:{urn}"
        if urn and not urn.startswith("urn:li:organization:"):
            frappe.throw(_("Default Organization must look like urn:li:organization:12345678."))
        self.default_organization = urn
        self.disconnect_on_app_change()

    def disconnect_on_app_change(self):
        """Tokens belong to the LinkedIn app that issued them: switching the app drops them."""
        before = self.get_doc_before_save()
        if self.is_new() or not before:
            return
        # accounts from before this field existed hold no value, which means the sign-in app
        if (before.oauth_app or "Sign-in App") == (self.oauth_app or "Sign-in App"):
            return
        self.access_token = self.refresh_token = ""
        self.expires_at = self.refresh_expires_at = None
        self.scopes = self.member_name = self.member_email = self.member_urn = self.picture_url = ""
        self.set("organizations", [])
        self.status = "Not Connected"
        frappe.msgprint(_("Connected Through changed, so the old LinkedIn sign-in was removed. Click Connect."),
                        indicator="orange", alert=True)

    def on_trash(self):
        if frappe.db.get_single_value("LinkedIn Settings", "post_account") == self.name:
            frappe.throw(_("This account is used for company posts in LinkedIn Settings. Choose another account there first."))
