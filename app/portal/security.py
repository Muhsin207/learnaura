"""Authentication helpers for accounts linked to one student."""
import functools

from flask import abort, g, redirect, session, url_for

from ..db import get_db


def load_portal_account():
    account_id = session.get("portal_account_id")
    if account_id is None:
        return None
    return get_db().execute(
        """SELECT a.*, s.name AS student_name, s.roll_no, s.class_id, c.name AS class_name,
                  s.phone AS student_phone, s.email AS student_email, s.photo_key AS student_photo_key,
                  s.guardian_name, s.guardian_phone
           FROM portal_accounts a
           JOIN students s ON s.id = a.student_id
           JOIN classes c ON c.id = s.class_id
           WHERE a.id = ? AND a.is_active = 1 AND s.is_active = 1""",
        (account_id,),
    ).fetchone()


def portal_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        account = load_portal_account()
        if account is None:
            session.pop("portal_account_id", None)
            return redirect(url_for("portal.student_login"))
        g.portal_account = account
        return view(*args, **kwargs)
    return wrapped


def require_linked_class(class_id):
    account = load_portal_account()
    if account is None:
        session.pop("portal_account_id", None)
        abort(403)
    if account["class_id"] != class_id:
        abort(403)
    return account
