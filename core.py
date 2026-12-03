import datetime as dt
import os
import secrets
from functools import wraps
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
import mysql.connector
from flask import abort, redirect, request, session, url_for

load_dotenv()


def school_now():
    return dt.datetime.now(ZoneInfo('Asia/Kolkata')).replace(tzinfo=None)


def db():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", 3306)),
        user=os.getenv("DB_USER", "root"), password=os.getenv("DB_PASS", ""),
        database=os.getenv("DB_NAME", "smart_attendance"))


def query(sql, args=(), one=False, commit=False):
    with db() as con, con.cursor(dictionary=True) as cursor:
        cursor.execute(sql, args)
        if commit:
            con.commit()
            return cursor.lastrowid
        return cursor.fetchone() if one else cursor.fetchall()


def login_required(view):
    @wraps(view)
    def authenticated(*args, **kwargs):
        if session.get('role') not in ('admin', 'teacher') or not session.get('uid'):
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return authenticated


def token():
    if 'form_token' not in session:
        session['form_token'] = secrets.token_urlsafe(32)
    return session['form_token']


def check_token():
    value = request.form.get('token') or request.headers.get('X-Form-Token', '')
    if not session.get('form_token') or not secrets.compare_digest(value.encode(), session['form_token'].encode()):
        abort(403)


def can_manage(owner):
    # Admins and teachers update the timetable and attendance registers.
    # Students never hold these roles, so the student portal stays view-only.
    return session.get('role') in ('admin', 'teacher')


def lock_resource(cur, kind, identity):
    # Each write transaction owns a dedicated connection. MySQL releases the
    # advisory lock when that connection closes, after commit or rollback.
    cur.execute("SELECT GET_LOCK(SHA2(CONCAT(DATABASE(), %s),256),5) AS acquired",
                (f"/rollcall/{kind}/{identity}",))
    if cur.fetchone()['acquired'] != 1:
        abort(503, 'Another change is in progress. Please retry.')


def locked_meeting(cur, sid):
    # Serialize check-ins, early closure, cancellations and later reviews.
    lock_resource(cur, "register", sid)
    cur.execute("SELECT session_id FROM meetings WHERE session_id=%s", (sid,))
    if not cur.fetchone():
        abort(409, 'This historical register is read-only.')
    cur.execute("SELECT * FROM session_windows WHERE id=%s", (sid,))
    meeting = cur.fetchone()
    if not can_manage(meeting['created_by']):
        abort(403)
    return meeting


def write_checkin(cur, sid, student_id, status, confidence):
    # Check the database clock and membership in the actual insertion statement.
    cur.execute("""INSERT INTO attendance(student_id,session_id,marked_at,status,confidence)
        SELECT %s,w.id,UTC_TIMESTAMP()+INTERVAL 330 MINUTE,
        COALESCE(%s,IF(UTC_TIMESTAMP(6)+INTERVAL 330 MINUTE>w.start_time+INTERVAL 10 MINUTE,'late','present')),%s
        FROM session_windows w WHERE w.id=%s AND w.phase='open'
        AND EXISTS (SELECT 1 FROM course_roster r WHERE r.course_id=w.course_id AND r.student_id=%s
          AND r.joined_at<=w.start_time AND (r.left_at IS NULL OR r.left_at>w.start_time))""",
        (student_id, status, confidence, sid, student_id))
    if cur.rowcount != 1:
        abort(409, 'Check-in is closed or the student was not on this course roster at class start.')
