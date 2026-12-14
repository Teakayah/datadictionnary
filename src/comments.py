"""Comments and discussions functionality."""
from __future__ import annotations
import logging
import os
import re
import uuid
import streamlit as st

from src.auth import is_admin
from src.config import CATALOG_CACHE, SCHEMA_CACHE, is_demo_mode
from src.db.duckdb_adapter import _duckdb_available
from src.db.queries import _get_write_connection, get_authorized_table_names, get_db_connection
from src.sync.push import enqueue_sync

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\Z")

def get_table_comments(object_name: str) -> list:
    """Fetch all comments for an object, returned as a tree (parent comments
    with a ``replies`` list each).

    In demo mode reads from st.session_state["demo_comments"].
    Not cached — always fresh so new comments appear immediately.

    Args:
        object_name (str): The Unity Catalog full name of the table or object.

    Returns:
        list: A list of root comment dictionaries, each containing a nested 'replies' list.
    """
    if is_demo_mode():
        flat = st.session_state.get("demo_comments", {}).get(object_name, [])
        return _build_comment_tree(flat)
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        try:
            rt = get_write_behind_runtime()
            if rt is not None:
                rows = [
                    r for r in rt.read_merged("comments")
                    if r.get("object_name") == object_name
                ]
                rows.sort(key=lambda r: str(r.get("created_at") or ""))
                return _build_comment_tree(rows)
        except Exception as e:
            logging.warning("Could not fetch write-behind comments for %s: %s", object_name, e)
        return []
    try:
        conn = get_db_connection()
        tbl = "user_data.comments" if _duckdb_available() else f"{CATALOG_CACHE}.{SCHEMA_CACHE}.comments"
        with conn.cursor() as cursor:
            cursor.execute(
                # The table is selected from internal names; the object name is bound.
                f"SELECT comment_id, author_name, author_email, comment_text, created_at, parent_comment_id "  # nosec B608
                f"FROM {tbl} "
                f"WHERE object_name = %(object_name)s ORDER BY created_at ASC",
                {"object_name": object_name},
            )
            rows = cursor.fetchall_as_pandas()
            if rows is not None and not rows.empty:
                return _build_comment_tree(rows.to_dict(orient="records"))
    except Exception as e:
        logging.warning("Could not fetch comments for %s: %s", object_name, e)
    return []


def _build_comment_tree(flat: list) -> list:
    """Group a flat list of comment dicts into a parent/replies tree.

    Args:
        flat (list): A flat list of comment dictionaries.

    Returns:
        list: A list of root comment dictionaries, each with a nested 'replies' list.
    """
    by_id = {c["comment_id"]: {**c, "replies": []} for c in flat}
    roots = []
    for c in by_id.values():
        pid = c.get("parent_comment_id")
        if pid and pid in by_id:
            by_id[pid]["replies"].append(c)
        else:
            roots.append(c)
    return roots



def _send_email_notification(
    recipients: list[str],
    subject: str,
    body: str,
    demo_log_msg: str,
) -> None:
    """Internal helper to send an email or log it in demo mode."""
    import smtplib
    from email.mime.text import MIMEText

    valid_recipients = [
        r.strip()
        for r in recipients
        if isinstance(r, str) and _EMAIL_RE.match(r.strip())
    ]
    if not valid_recipients:
        return

    if is_demo_mode():
        print(demo_log_msg)
        return

    smtp_host = os.getenv("SMTP_HOST", "")
    if not smtp_host:
        logging.warning("Comment saved but email not sent: SMTP_HOST not configured.")
        return

    safe_recipients = valid_recipients
    msg = MIMEText(body, "plain")
    msg["Subject"] = subject
    msg["From"] = os.getenv("SMTP_FROM", os.getenv("SMTP_USER", ""))
    msg["To"] = ", ".join(safe_recipients)

    try:
        with smtplib.SMTP(smtp_host, int(os.getenv("SMTP_PORT", "587")), timeout=15) as s:
            s.starttls()
            s.login(os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASSWORD", ""))
            s.sendmail(msg["From"], safe_recipients, msg.as_string())
        logging.info("Email sent to %s", safe_recipients)
    except Exception as e:
        logging.error("Failed to send email to %s: %s", safe_recipients, e)


def send_comment_email(to_email: str, author_name: str, object_name: str, comment_text: str) -> None:
    """Notify the steward of a new root-level comment.

    In demo mode logs to console instead of sending. Silently skips if
    SMTP_HOST or to_email is not configured rather than raising.

    Args:
        to_email (str): The email address of the steward.
        author_name (str): The name of the comment author.
        object_name (str): The full name of the object being commented on.
        comment_text (str): The text of the comment.

    Returns:
        None
    """
    safe_object_name = object_name.replace("\r", "").replace("\n", "")
    safe_author_name = author_name.replace("\r", "").replace("\n", "")
    _send_email_notification(
        recipients=[to_email],
        subject=f"[Data Dictionary] Comment on {safe_object_name}",
        body=f"{safe_author_name} left a comment on {safe_object_name}:\n\n{comment_text}",
        demo_log_msg=f"[DEMO EMAIL] To: {to_email} | Object: {object_name} | From: {author_name}\n{comment_text}"
    )


def send_reply_email(
    parent_author_email: str,
    reply_author_name: str,
    object_name: str,
    reply_text: str,
    steward_email: str,
) -> None:
    """Notify the original commenter (and the steward if different) of a reply.

    In demo mode logs to console. Silently skips if SMTP_HOST is not configured.

    Args:
        parent_author_email (str): The email address of the original commenter.
        reply_author_name (str): The name of the person replying.
        object_name (str): The full name of the object being commented on.
        reply_text (str): The text of the reply.
        steward_email (str): The email address of the steward.

    Returns:
        None
    """
    recipients = list({e for e in [parent_author_email, steward_email] if e})
    safe_object_name = object_name.replace("\r", "").replace("\n", "")
    safe_reply_author = reply_author_name.replace("\r", "").replace("\n", "")

    _send_email_notification(
        recipients=recipients,
        subject=f"[Data Dictionary] Reply on {safe_object_name}",
        body=f"{safe_reply_author} replied to a comment on {safe_object_name}:\n\n{reply_text}",
        demo_log_msg=f"[DEMO REPLY] To: {recipients} | Object: {object_name} | From: {reply_author_name}\n{reply_text}"
    )


def _fetch_comment_author_email(comment_id: str) -> str:
    """Look up the author_email of a comment from the DB.
    
    Args:
        comment_id (str): The unique identifier of the comment.
    
    Returns:
        str: The email address of the comment author.
    """
    if is_demo_mode():
        for comments in st.session_state.get("demo_comments", {}).values():
            for c in comments:
                if c["comment_id"] == comment_id:
                    return str(c.get("author_email", ""))
        return ""
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        try:
            rt = get_write_behind_runtime()
            if rt is not None:
                rows = rt.read_merged("comments", pk_value=comment_id)
                if rows:
                    return str(rows[0].get("author_email") or "")
        except Exception as e:
            logging.warning("Could not fetch write-behind author_email for %s: %s", comment_id, e)
        return ""
    try:
        conn = get_db_connection()
        tbl = "user_data.comments" if _duckdb_available() else f"{CATALOG_CACHE}.{SCHEMA_CACHE}.comments"
        with conn.cursor() as cursor:
            cursor.execute(
                # The table is selected from internal names; the comment ID is bound.
                f"SELECT author_email FROM {tbl} "  # nosec B608
                f"WHERE comment_id = %(comment_id)s LIMIT 1",
                {"comment_id": comment_id},
            )
            row = cursor.fetchall_as_pandas()
            if row is not None and not row.empty:
                return str(row.iloc[0]["author_email"] or "")
    except Exception as e:
        logging.warning("Could not fetch author_email for comment %s: %s", comment_id, e)
    return ""


def save_comment(
    object_type: str,
    object_name: str,
    comment_text: str,
    steward_email: str,
    parent_comment_id: str = None,
) -> None:
    """Persist a comment (or reply) and trigger notification emails.

    Args:
        object_type (str): The type of the object (e.g., 'table', 'column').
        object_name (str): The full name of the object being commented on.
        comment_text (str): The text of the comment.
        steward_email (str): Fallback steward email in demo mode.
        parent_comment_id (str, optional): The ID of the parent comment, if this is a reply. Defaults to None.

    Raises:
        PermissionError: If the non-admin caller is not authorized to access ``object_name``.
    """
    if not is_admin():
        raw_groups = st.session_state.get("user_groups", ())
        if isinstance(raw_groups, (list, tuple, set, frozenset)):
            groups = tuple(raw_groups)
        elif isinstance(raw_groups, str) and raw_groups:
            groups = (raw_groups,)
        else:
            groups = ()
        if object_name not in get_authorized_table_names(groups):
            raise PermissionError(f"Not authorized to comment on '{object_name}'.")

    comment_id   = str(uuid.uuid4())
    author_name  = st.session_state.get("user_name", "unknown")
    author_email = (st.session_state.get("user_email", "") or "").lower().strip()

    _event_type = "comment_reply" if parent_comment_id else "comment_added"

    from src.audit import get_table_steward, log_audit_event

    raw_fallback = (steward_email or "").strip() if isinstance(steward_email, str) else ""
    fallback_steward = raw_fallback if _EMAIL_RE.match(raw_fallback) else ""
    if is_demo_mode():
        resolved_steward = fallback_steward
    else:
        server_steward = (get_table_steward(object_name) or "").strip()
        resolved_steward = server_steward if _EMAIL_RE.match(server_steward) else fallback_steward

    if is_demo_mode():
        demo = st.session_state.setdefault("demo_comments", {})
        demo.setdefault(object_name, []).append({
            "comment_id":        comment_id,
            "author_name":       author_name,
            "author_email":      author_email,
            "comment_text":      comment_text,
            "created_at":        "just now",
            "parent_comment_id": parent_comment_id,
        })
        if parent_comment_id:
            verified_parent_email = _fetch_comment_author_email(parent_comment_id)
            send_reply_email(verified_parent_email, author_name, object_name, comment_text, resolved_steward)
        else:
            send_comment_email(resolved_steward, author_name, object_name, comment_text)
        log_audit_event(_event_type, object_type, object_name, "", comment_text)
        return

    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        try:
            rt = get_write_behind_runtime()
            if rt is not None:
                from platform_core.outbox import utc_now_iso

                rt.upsert(
                    "comments",
                    {
                        "comment_id": comment_id,
                        "object_type": object_type,
                        "object_name": object_name,
                        "comment_text": comment_text,
                        "author_name": author_name,
                        "author_email": author_email,
                        "created_at": utc_now_iso(),
                        "steward_email": resolved_steward,
                        "parent_comment_id": parent_comment_id,
                    },
                    actor=author_email,
                )
        except Exception as e:
            logging.error("Could not save write-behind comment for %s: %s", object_name, e)
            return

        if parent_comment_id:
            verified_parent_email = _fetch_comment_author_email(parent_comment_id)
            send_reply_email(verified_parent_email, author_name, object_name, comment_text, resolved_steward)
        else:
            send_comment_email(resolved_steward, author_name, object_name, comment_text)
        log_audit_event(_event_type, object_type, object_name, "", comment_text)
        return

    try:
        conn = _get_write_connection()
        with conn.cursor() as cursor:
            if _duckdb_available():
                cursor.execute_write(
                    "INSERT INTO user_data.comments "
                    "(comment_id, object_type, object_name, comment_text, author_name, author_email, "
                    "created_at, steward_email, parent_comment_id) "
                    "VALUES (%(comment_id)s, %(object_type)s, %(object_name)s, %(comment_text)s, "
                    "%(author_name)s, %(author_email)s, current_localtimestamp(), %(steward_email)s, %(parent_comment_id)s)",
                    {
                        "comment_id":        comment_id,
                        "object_type":       object_type,
                        "object_name":       object_name,
                        "comment_text":      comment_text,
                        "author_name":       author_name,
                        "author_email":      author_email,
                        "steward_email":     resolved_steward,
                        "parent_comment_id": parent_comment_id,
                    },
                )
            else:
                cursor.execute(
                    # Catalog and schema are fixed constants; inserted values are bound.
                    f"INSERT INTO {CATALOG_CACHE}.{SCHEMA_CACHE}.comments "  # nosec B608
                    f"(comment_id, object_type, object_name, comment_text, author_name, author_email, "
                    f"created_at, steward_email, parent_comment_id) "
                    f"VALUES (%(comment_id)s, %(object_type)s, %(object_name)s, %(comment_text)s, "
                    f"%(author_name)s, %(author_email)s, current_timestamp(), %(steward_email)s, %(parent_comment_id)s)",
                    {
                        "comment_id":        comment_id,
                        "object_type":       object_type,
                        "object_name":       object_name,
                        "comment_text":      comment_text,
                        "author_name":       author_name,
                        "author_email":      author_email,
                        "steward_email":     resolved_steward,
                        "parent_comment_id": parent_comment_id,
                    },
                )
    except Exception as e:
        logging.error("Could not save comment for %s: %s", object_name, e)
        return

    enqueue_sync("COMMENT", object_name, {
        "comment_id":        comment_id,
        "object_type":       object_type,
        "object_name":       object_name,
        "comment_text":      comment_text,
        "author_name":       author_name,
        "author_email":      author_email,
        "steward_email":     resolved_steward,
        "parent_comment_id": parent_comment_id,
    }, author_email)

    if parent_comment_id:
        verified_parent_email = _fetch_comment_author_email(parent_comment_id)
        send_reply_email(verified_parent_email, author_name, object_name, comment_text, resolved_steward)
    else:
        send_comment_email(resolved_steward, author_name, object_name, comment_text)
    log_audit_event(_event_type, object_type, object_name, "", comment_text)
