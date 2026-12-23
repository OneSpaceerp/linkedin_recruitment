# Copyright (c) 2026, nsdLabs - Nest Software Development and contributors
# For license information, please see license.txt

"""The apply page's application questions, checked without Frappe so the same rules can be unit
tested and enforced on the server whatever the browser sent.

Every question is required. Work experience takes one to three companies, each with a start date
and either an end date or "present".
"""

import re
from datetime import date

MIN_COMPANIES = 1
MAX_COMPANIES = 3
MAX_SALARY = 1_000_000_000
MAX_YEARS = 60
MAX_NOTICE_DAYS = 365
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE = re.compile(r"^\+?[\d\s\-()./]{6,40}$")


class AnswerError(ValueError):
    """Every problem found, as (English template, format args) pairs so callers can translate
    the template before formatting it."""

    def __init__(self, problems):
        self.problems = problems
        super().__init__("; ".join(t.format(*a) for t, a in problems))


def _text(value, limit):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _number(value):
    if value in (None, ""):
        return None
    try:
        number = float(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return number if number == number else None  # NaN


def _date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _truthy(value):
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def clean(data, today=None):
    """Normalised answers from the apply form, or AnswerError listing every problem.

    data keys: applicant_name, email, phone, residence, expected_salary, years_experience and
    notice_period_days and
    experience (a list of {company, from_date, to_date, is_current}).
    """
    today = today or date.today()
    errors = []
    out = {
        "applicant_name": _text(data.get("applicant_name"), 140),
        "email": _text(data.get("email"), 140).lower(),
        "phone": _text(data.get("phone"), 40),
        "residence": _text(data.get("residence"), 140),
    }
    if not out["applicant_name"]:
        errors.append(("Enter your full name.", ()))
    if not EMAIL.match(out["email"]):
        errors.append(("Enter a valid email address.", ()))
    if not PHONE.match(out["phone"]) or len(re.sub(r"\D", "", out["phone"])) < 6:
        errors.append(("Enter a valid mobile number.", ()))
    if not out["residence"]:
        errors.append(("Enter where you live.", ()))

    salary = _number(data.get("expected_salary"))
    if salary is None or salary <= 0 or salary > MAX_SALARY:
        errors.append(("Enter your expected salary as a number.", ()))
    out["expected_salary"] = salary

    years = _number(data.get("years_experience"))
    if years is None or years < 0 or years > MAX_YEARS:
        errors.append(("Enter your total years of experience as a number.", ()))
    out["years_experience"] = round(years, 1) if years is not None else None

    notice = _number(data.get("notice_period_days"))
    if notice is None or notice < 0 or notice > MAX_NOTICE_DAYS or notice != int(notice):
        errors.append(("Enter your notice period in days (0 if you can start now).", ()))
    out["notice_period_days"] = int(notice) if notice is not None and notice == int(notice) else None

    rows = data.get("experience") or []
    if not isinstance(rows, list):
        rows = []
    # rows the candidate left completely empty do not count
    rows = [r for r in rows if isinstance(r, dict) and any(r.get(k) for k in ("company", "from_date", "to_date"))]
    if len(rows) < MIN_COMPANIES:
        errors.append(("Add at least one company you have worked at.", ()))
    if len(rows) > MAX_COMPANIES:
        errors.append(("Add at most {0} companies.", (MAX_COMPANIES,)))
    experience = []
    for i, row in enumerate(rows[:MAX_COMPANIES], start=1):
        company = _text(row.get("company"), 140)
        start = _date(row.get("from_date"))
        current = _truthy(row.get("is_current"))
        end = None if current else _date(row.get("to_date"))
        if not company:
            errors.append(("Company {0}: enter the company name.", (i,)))
        if not start:
            errors.append(("Company {0}: enter the start date.", (i,)))
        elif start > today:
            errors.append(("Company {0}: the start date cannot be in the future.", (i,)))
        if not current:
            if not end:
                errors.append(("Company {0}: enter the end date, or tick Present.", (i,)))
            elif end > today:
                errors.append(("Company {0}: the end date cannot be in the future.", (i,)))
            elif start and end < start:
                errors.append(("Company {0}: the end date is before the start date.", (i,)))
        experience.append({"company": company, "from_date": start, "to_date": end, "is_current": 1 if current else 0})
    out["experience"] = experience

    if errors:
        raise AnswerError(errors)
    return out


def _recency(row):
    """Sort key: current jobs first, then by end date, then by start date."""
    start = _date(row.get("from_date")) or date.min
    if row.get("is_current"):
        return (1, date.max, start)
    return (0, _date(row.get("to_date")) or date.min, start)


def latest_company(experience):
    """The current company, else the one with the latest end date."""
    if not experience:
        return ""
    return max(experience, key=_recency).get("company") or ""


def company_list(experience):
    """All company names, most recent first, for one filterable text field."""
    seen, names = set(), []
    for row in sorted(experience or [], key=_recency, reverse=True):
        name = row.get("company") or ""
        if name and name.lower() not in seen:
            seen.add(name.lower())
            names.append(name)
    return ", ".join(names)[:500]
