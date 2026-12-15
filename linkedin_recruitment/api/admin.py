# Copyright (c) 2026, nsdLabs - Nest Software Development and contributors
# For license information, please see license.txt

"""Settings, accounts, applicants and imports: actions for LinkedIn Managers and HR."""

import frappe
from frappe import _
from frappe.utils import cint

from linkedin_recruitment.linkedin.client import LinkedInAPIError
from linkedin_recruitment.services import applicants, importer, oauth
from linkedin_recruitment.services.settings import (
    MANAGER_ROLES,
    api_error_text,
    app_token,
    get_settings,
    has_role,
    member_token,
    redirect_uri,
    webhook_url,
)


def _manager():
    if not has_role(MANAGER_ROLES):
        frappe.throw(_("Only a LinkedIn Manager or System Manager can do this."), frappe.PermissionError)


@frappe.whitelist()
def setup_info():
    """URLs to register in the LinkedIn developer app."""
    _manager()
    return {"redirect_uri": redirect_uri(), "webhook_url": webhook_url(),
            "https": webhook_url().startswith("https://")}


@frappe.whitelist(methods=["POST"])
def test_connection():
    """Check each enabled feature against LinkedIn and report in plain words."""
    _manager()
    settings = get_settings()
    checks = []
    if not settings.client_id or not settings.get_password("client_secret", raise_exception=False):
        return [{"ok": False, "check": _("Credentials"), "detail": _("Client ID and Client Secret are required.")}]

    if cint(settings.enable_job_posting_api) or cint(settings.enable_apply_connect):
        try:
            app_token(force=True)
            checks.append({"ok": True, "check": _("Application token"),
                           "detail": _("LinkedIn issued a client-credentials token.")})
        except LinkedInAPIError as e:
            checks.append({"ok": False, "check": _("Application token"), "detail": api_error_text(e)})

    if cint(settings.enable_company_posts):
        if not settings.post_account:
            checks.append({"ok": False, "check": _("Company posts"), "detail": _("Choose the LinkedIn Account to post with.")})
        else:
            try:
                token, account = member_token(settings.post_account)
                checks.append({"ok": True, "check": _("Company posts"),
                               "detail": _("{0} is connected.").format(settings.post_account)})
                checks.append(image_upload_check(settings, account, token))
            except frappe.ValidationError as e:
                frappe.clear_messages()
                checks.append({"ok": False, "check": _("Company posts"), "detail": str(e)})

    if cint(settings.enable_apply_connect) or cint(settings.enable_webhook):
        https = webhook_url().startswith("https://")
        checks.append({"ok": https, "check": _("Webhook URL"),
                       "detail": webhook_url() if https else _("LinkedIn only calls HTTPS webhooks; this site is served over HTTP.")})
    if not checks:
        checks.append({"ok": True, "check": _("Settings"), "detail": _("Saved. Turn on a feature to test it against LinkedIn.")})
    return checks


IMAGE_ROLES = {"ADMINISTRATOR", "CONTENT_ADMIN", "DIRECT_SPONSORED_CONTENT_POSTER"}


def image_upload_check(settings, account, token):
    """Whether this account may upload post images, checked without writing to LinkedIn.

    LinkedIn accepts rest/images uploads with w_organization_social (organization owner: the member
    must be a page admin, content admin or DSC poster) or w_member_social (member owner)."""
    from linkedin_recruitment.linkedin import payloads as P
    from linkedin_recruitment.services.settings import get_client

    label = _("Image upload")
    scopes = set((account.scopes or "").split())
    note = _("Checked from permissions only; nothing was uploaded.")
    if (settings.post_as or "Organization") == "Member":
        ok = "w_member_social" in scopes
        detail = _("Member posts: w_member_social is granted.") if ok else _("w_member_social is not granted to {0}.").format(account.name)
        return {"ok": ok, "check": label, "detail": f"{detail} {note}"}
    if "w_organization_social" not in scopes:
        return {"ok": False, "check": label,
                "detail": _("{0} lacks w_organization_social: connect it through the Page Posting App.").format(account.name)}
    try:
        org = P.choose_author("Organization", None, account.default_organization, settings.organization_id)
    except P.PayloadError:
        return {"ok": False, "check": label, "detail": _("No organization to post as: set Default Organization URN.")}
    try:
        acls = get_client(settings, app=account.oauth_app).organization_acls(token)
    except LinkedInAPIError as e:
        return {"ok": False, "check": label, "detail": api_error_text(e)}
    roles = {a["role"] for a in acls if a["organization"] == org and a["state"] == "APPROVED"}
    if roles & IMAGE_ROLES:
        return {"ok": True, "check": label,
                "detail": _("{0} may upload images for {1} (role {2}). {3}").format(
                    account.name, org, ", ".join(sorted(roles & IMAGE_ROLES)), note)}
    return {"ok": False, "check": label,
            "detail": _("The member is not an administrator, content admin or sponsored-content poster of {0}.").format(org)}


@frappe.whitelist(methods=["POST"])
def connect_account(account=None):
    """Start OAuth for a LinkedIn Account; returns the LinkedIn sign-in URL."""
    _manager()
    app = None
    if account:
        if not frappe.db.exists("LinkedIn Account", account):
            frappe.throw(_("LinkedIn Account {0} does not exist.").format(account))
        app = frappe.db.get_value("LinkedIn Account", account, "oauth_app")
    return oauth.start("account", account=account, app=app)


@frappe.whitelist(methods=["POST"])
def disconnect_account(account):
    _manager()
    doc = frappe.get_doc("LinkedIn Account", account)
    doc.access_token = ""
    doc.refresh_token = ""
    doc.status = "Not Connected"
    doc.expires_at = doc.refresh_expires_at = None
    doc.save()
    return doc.status


@frappe.whitelist(methods=["POST"])
def reload_organizations(account):
    _manager()
    token, doc = member_token(account)
    if not oauth.load_organizations(doc, token):
        frappe.throw(_("LinkedIn did not allow reading this member's company pages. This needs an account connected "
                       "through the Page Posting App after LinkedIn approved the Community Management API on it "
                       "(Granted Scopes then include rw_organization_admin). Granted now: {0}").format(doc.scopes or "-"))
    doc.save()
    return [o.as_dict() for o in doc.organizations]


@frappe.whitelist(methods=["POST"])
def make_job_applicant(applicant):
    if not frappe.has_permission("LinkedIn Applicant", "write", doc=applicant) or not frappe.has_permission("Job Applicant", "create"):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("LinkedIn Applicant", applicant)
    if not doc.job_opening:
        frappe.throw(_("Set the Job Opening first."))
    return applicants.make_job_applicant(doc)


@frappe.whitelist(methods=["POST"])
def download_resume(applicant):
    if not frappe.has_permission("LinkedIn Applicant", "write", doc=applicant):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("LinkedIn Applicant", applicant)
    if not doc.resume_url:
        frappe.throw(_("LinkedIn sent no resume for this application."))
    return applicants.download_resume(doc)


@frappe.whitelist(methods=["POST"])
def reprocess_event(event):
    _manager()
    doc = applicants.process_event(event)
    return {"status": doc.status, "error": doc.error_message}


@frappe.whitelist(methods=["POST"])
def start_import(import_name):
    if not frappe.has_permission("LinkedIn Applicant Import", "write", doc=import_name):
        frappe.throw(_("Not permitted"), frappe.PermissionError)
    doc = frappe.get_doc("LinkedIn Applicant Import", import_name)
    if doc.status in ("Queued", "In Progress"):
        frappe.throw(_("This import is already running."))
    doc.db_set("status", "Queued")
    frappe.enqueue(importer.run, queue="long", import_name=import_name, enqueue_after_commit=True,
                   job_id=f"linkedin-import-{import_name}", deduplicate=True)
    return "Queued"
