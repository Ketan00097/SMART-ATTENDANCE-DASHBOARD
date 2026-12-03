import datetime as dt
import hashlib
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, render_template_string, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from mysql.connector import IntegrityError

from core import can_manage, check_token, db, lock_resource, locked_meeting, login_required, query, school_now

academic = Blueprint('academic', __name__)
STATUSES = ('present', 'late', 'absent', 'excused')


TIMETABLE_ROWS = """SELECT w.*, tc.subject_code, tc.room, tc.faculty_initials,
    u.username AS instructor FROM session_windows w
    LEFT JOIN timetable_catalog tc ON tc.course_id=w.course_id
    LEFT JOIN users u ON u.id=w.created_by"""


def message(text, endpoint, **kwargs):
    flash(text)
    return redirect(url_for(endpoint, **kwargs))


def reasons():
    value = request.form.get('reason', '').strip()
    if not 1 <= len(value) <= 240:
        abort(400, 'Enter a reason of 1–240 characters.')
    return value


@academic.route('/timetable', methods=['GET', 'POST'])
@login_required
def timetable():
    if request.method == 'POST':
        check_token()
        title = request.form.get('title', '').strip()
        if not 1 <= len(title) <= 100:
            abort(400, 'Enter a course name of 1–100 characters.')
        owner = session['uid']
        if session['role'] == 'admin' and request.form.get('owner'):
            owner = request.form.get('owner', type=int)
            if not query("SELECT id FROM users WHERE id=%s", (owner,), one=True):
                abort(400)
        try:
            cid = query("INSERT INTO courses(title,owner_id) VALUES(%s,%s)", (title,owner), commit=True)
        except IntegrityError as error:
            if error.errno != 1062:
                raise
            return message('This instructor already has that course.', 'academic.timetable')
        return redirect(url_for('academic.course', cid=cid))
    courses = query("""SELECT c.*,u.username,tc.subject_code,tc.term_id,tc.faculty_initials FROM courses c
        JOIN users u ON u.id=c.owner_id LEFT JOIN timetable_catalog tc ON tc.course_id=c.id ORDER BY c.title""")
    try:
        anchor = dt.date.fromisoformat(request.args['week']) if request.args.get('week') else school_now().date()
        week = anchor - dt.timedelta(days=anchor.weekday())
        following = week + dt.timedelta(days=7)
        previous = week - dt.timedelta(days=7)
    except (ValueError,OverflowError):
        abort(400,'Choose a valid week.')
    meetings = query(TIMETABLE_ROWS + """ WHERE w.course_id IS NOT NULL AND w.session_date>=%s
        AND w.session_date<%s ORDER BY w.start_time,tc.lab_group,w.subject""",(week,following))
    terms = query("""SELECT *, section_name AS section, LEFT(lunch_start,5) AS lunch_from, LEFT(lunch_end,5) AS lunch_to
        FROM teaching_terms WHERE starts_on<%s AND ends_on>=%s ORDER BY section_name""",(following,week))
    staff = query("SELECT id,username FROM users ORDER BY username") if session['role']=='admin' else []
    return render_template('timetable.html', terms=terms, courses=courses, meetings=meetings, staff=staff,week=week,previous=previous,following=following)


@academic.route('/courses/<int:cid>', methods=['GET','POST'])
@login_required
def course(cid):
    course_info = query("""SELECT c.*,tc.subject_code,tc.room,tc.faculty_initials,u.username
        FROM courses c JOIN users u ON u.id=c.owner_id
        LEFT JOIN timetable_catalog tc ON tc.course_id=c.id WHERE c.id=%s""",(cid,),one=True)
    if not course_info:
        abort(404)
    manage = can_manage(course_info['owner_id'])
    if request.method == 'GET':
        roster = query("""SELECT st.roll_no,st.name,r.joined_at FROM course_roster r JOIN students st
            ON st.id=r.student_id WHERE r.course_id=%s AND r.left_at IS NULL ORDER BY st.name""",(cid,))
        page=max(1,request.args.get('page',1,type=int))
        meetings=query(TIMETABLE_ROWS + " WHERE w.course_id=%s ORDER BY w.start_time DESC,w.id DESC LIMIT 31 OFFSET %s",
                       (cid,(page-1)*30))
        return render_template('course.html', course=course_info, roster=roster, meetings=meetings[:30], page=page, more=len(meetings)>30, manage=manage, today=school_now().date())
    check_token()
    if not manage:
        abort(403)
    action = request.form.get('action')
    with db() as con, con.cursor(dictionary=True) as cur:
        # One instructor cannot be allocated to overlapping classes in different courses.
        lock_resource(cur, "instructor", course_info['owner_id'])
        if action in ('add','remove'):
            rolls = list(dict.fromkeys(value.strip() for value in request.form.get('roll','').replace(',', '\n').splitlines() if value.strip()))
            if not rolls:
                abort(400,'Enter at least one roll number.')
            for roll in rolls:
                cur.execute("SELECT id FROM students WHERE roll_no=%s",(roll,))
                student = cur.fetchone()
                if not student:
                    return message(f'Unknown roll number {roll}. No roster changes were made.', 'academic.course', cid=cid)
                cur.execute("""SELECT id FROM course_roster WHERE course_id=%s AND student_id=%s
                    AND left_at IS NULL""",(cid,student['id']))
                existing = cur.fetchone()
                if action == 'add' and not existing:
                    cur.execute("INSERT INTO course_memberships(course_id,student_id,joined_at) VALUES(%s,%s,%s)",
                                (cid,student['id'],school_now()))
                elif action == 'remove' and existing:
                    cur.execute("INSERT INTO roster_departures(membership_id,left_at) VALUES(%s,%s)",(existing['id'],school_now()))
        elif action == 'schedule':
            try:
                first = dt.date.fromisoformat(request.form['first'])
                until = dt.date.fromisoformat(request.form.get('until') or request.form['first'])
                start = dt.datetime.strptime(request.form['start'], '%H:%M').time()
                end = dt.datetime.strptime(request.form['end'], '%H:%M').time()
            except (ValueError, KeyError):
                abort(400, 'Enter valid dates and class times.')
            if until < first or (until-first).days > 366 or start >= end:
                return message('Choose a future start, a later same-day end, and a term of up to one year.', 'academic.course', cid=cid)
            days = request.form.getlist('weekday')
            if any(day not in list('0123456') for day in days):
                abort(400)
            weekdays = {int(day) for day in days} or {first.weekday()}
            dates = [first + dt.timedelta(days=i) for i in range((until-first).days+1)]
            dates = [day for day in dates if day.weekday() in weekdays and dt.datetime.combine(day,start)>school_now()]
            if not dates:
                return message('No future class matches those dates and weekdays.', 'academic.course', cid=cid)
            for day in dates:
                begins, ends = dt.datetime.combine(day,start), dt.datetime.combine(day,end)
                cur.execute("""SELECT w.id FROM session_windows w WHERE w.created_by=%s AND w.course_id IS NOT NULL
                    AND w.phase<>'cancelled' AND w.start_time<%s AND w.ends_at>%s LIMIT 1""",
                    (course_info['owner_id'],ends,begins))
                if cur.fetchone():
                    return message(f'Instructor already has a class on {day} at that time. No dates were added.', 'academic.course', cid=cid)
                cur.execute("INSERT INTO class_sessions(subject,session_date,start_time,created_by) VALUES(%s,%s,%s,%s)",
                            (course_info['title'],day,begins,course_info['owner_id']))
                cur.execute("INSERT INTO meetings(session_id,course_id,ends_at) VALUES(%s,%s,%s)",(cur.lastrowid,cid,ends))
        else:
            abort(400)
        con.commit()
    return message('Timetable saved.' if action=='schedule' else 'Roster saved.', 'academic.course', cid=cid)


@academic.post('/sessions/<int:sid>/state')
@login_required
def change_state(sid):
    check_token()
    action = request.form.get('action')
    reason = reasons()
    with db() as con, con.cursor(dictionary=True) as cur:
        w = locked_meeting(cur,sid)
        if not ((action=='close' and w['phase']=='open') or (action=='cancel' and w['phase']!='cancelled')):
            abort(409, 'This action is unavailable for the current register state.')
        cur.execute("INSERT INTO meeting_actions(session_id,action,actor_id,reason,recorded_at) VALUES(%s,%s,%s,%s,%s)",
                    (sid,action,session['uid'],reason,school_now()))
        if action=='cancel':
            cur.execute("""SELECT id FROM attendance_requests WHERE session_id=%s AND decision='pending'""",(sid,))
            for appeal in cur.fetchall():
                cur.execute("""INSERT INTO request_decisions(request_id,decision,reply,reviewed_by,reviewed_at)
                    VALUES(%s,'declined','Class cancelled',%s,%s)""",(appeal['id'],session['uid'],school_now()))
        cur.execute("INSERT INTO audit_log(user_id,action,detail) VALUES(%s,%s,%s)",
                    (session['uid'],action,(f'Session {sid} | '+reason)[:255]))
        con.commit()
    return redirect(url_for('take',sid=sid))


@academic.post('/sessions/<int:sid>/review')
@login_required
def review(sid):
    check_token()
    reason = reasons()
    student_id = request.form.get('student_id',type=int)
    request_id = request.form.get('request_id',type=int)
    window = query("SELECT * FROM session_windows WHERE id=%s",(sid,),one=True)
    if not window:
        abort(404)
    if window['phase']=='archived':
        if not can_manage(window['created_by']):
            abort(403)
        status = request.form.get('status')
        if request_id or status not in STATUSES:
            abort(400,'Select an eligible student and a valid status.')
        with db() as con, con.cursor(dictionary=True) as cur:
            lock_resource(cur, "register", sid)
            cur.execute("SELECT status FROM register_entries WHERE session_id=%s AND student_id=%s",(sid,student_id))
            entry = cur.fetchone()
            if not entry:
                abort(400,'Select an eligible student and a valid status.')
            if entry['status']!=status:
                cur.execute("""INSERT INTO attendance_revisions(session_id,student_id,previous_status,new_status,reason,
                    actor_id,revised_at,request_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (sid,student_id,entry['status'],status,reason,session['uid'],school_now(),None))
            con.commit()
        return message('Attendance updated.', 'take', sid=sid)
    with db() as con, con.cursor(dictionary=True) as cur:
        w = locked_meeting(cur,sid)
        if w['phase']!='closed':
            abort(409,'Reviews open after the attendance window closes.')
        status = request.form.get('status')
        decision = request.form.get('decision','approved')
        if decision not in ('approved','declined') or (not request_id and decision!='approved'):
            abort(400)
        if request_id:
            cur.execute("SELECT * FROM attendance_requests WHERE id=%s AND session_id=%s",(request_id,sid))
            appeal = cur.fetchone()
            if not appeal or appeal['decision']!='pending':
                abort(409,'Request already resolved or unavailable.')
            student_id, status = appeal['student_id'], appeal['requested']
            cur.execute("INSERT INTO request_decisions(decision,reply,reviewed_by,reviewed_at,request_id) VALUES(%s,%s,%s,%s,%s)",
                        (decision,reason,session['uid'],school_now(),request_id))
        cur.execute("SELECT status FROM register_entries WHERE session_id=%s AND student_id=%s",(sid,student_id))
        entry = cur.fetchone()
        if not entry or status not in STATUSES:
            abort(400,'Select an eligible student and a valid status.')
        if decision=='approved' and entry['status']!=status:
            cur.execute("""INSERT INTO attendance_revisions(session_id,student_id,previous_status,new_status,reason,
                actor_id,revised_at,request_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (sid,student_id,entry['status'],status,reason,session['uid'],school_now(),request_id))
        con.commit()
    return message('Review saved.', 'take',sid=sid)


@academic.post('/students/<int:student_id>/access')
@login_required
def issue_access(student_id):
    """Admin sets a student's portal password. Login ID = the student's roll number.
    Leave the password blank to generate a random one."""
    if session.get('role') != 'admin':
        abort(403)
    check_token()
    student = query('SELECT roll_no,name FROM students WHERE id=%s',(student_id,),one=True)
    if not student:
        abort(404)
    password = request.form.get('password','').strip()
    if password and len(password) < 8:
        return message('Password must be at least 8 characters.', 'academic.student_logins')
    password = password or secrets.token_urlsafe(16)
    query("INSERT INTO student_passwords(student_id,password_hash) VALUES(%s,%s)",
          (student_id,generate_password_hash(password)),commit=True)
    return render_template('credentials.html',student=student,password=password),200,{'Cache-Control':'no-store'}


LOGINS_PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Student logins</title>
<style>body{font:15px system-ui;max-width:860px;margin:2rem auto;padding:0 1rem}
table{width:100%;border-collapse:collapse}td,th{padding:.5rem;border-bottom:1px solid #8884;text-align:left}
input{padding:.4rem}.ok{color:#0a7a3d}.no{color:#b45309}.msg{padding:.6rem;background:#8882;margin:.5rem 0}</style>
<p><a href="{{ url_for('dashboard') }}">&larr; Dashboard</a></p>
<h1>Student logins</h1>
<p>The student's <b>login ID is their roll number</b>. Set a password for each student here
(minimum 8 characters), or leave it blank to generate a random one. Setting it again replaces the old password.</p>
{% for m in get_flashed_messages() %}<div class=msg>{{ m }}</div>{% endfor %}
<form method=get><input name=q value="{{ q }}" placeholder="Search name or roll no"> <button>Search</button></form>
<table><tr><th>Roll no (login ID)</th><th>Name</th><th>Login</th><th>Set password</th></tr>
{% for s in students %}<tr><td>{{ s.roll_no }}</td><td>{{ s.name }}</td>
<td class="{{ 'ok' if s.has_login else 'no' }}">{{ 'Active' if s.has_login else 'Not set' }}</td>
<td><form method=post action="{{ url_for('academic.issue_access', student_id=s.id) }}">
<input type=hidden name=token value="{{ form_token() }}">
<input name=password type=password minlength=8 placeholder="new password" autocomplete=new-password>
<button>Set</button></form></td></tr>{% endfor %}</table>
{% if not students %}<p>No students found.</p>{% endif %}"""


@academic.get('/student-logins')
@login_required
def student_logins():
    if session.get('role') != 'admin':
        abort(403)
    q = request.args.get('q','').strip()
    like = f"%{q}%"
    students = query("""SELECT st.id,st.roll_no,st.name,(a.student_id IS NOT NULL) AS has_login FROM students st
        LEFT JOIN student_access a ON a.student_id=st.id WHERE %s='' OR st.name LIKE %s OR st.roll_no LIKE %s
        ORDER BY st.name LIMIT 200""",(q,like,like))
    return render_template_string(LOGINS_PAGE,students=students,q=q),200,{'Cache-Control':'no-store'}


def student_stamp(hashed):
    return hashlib.sha256(hashed.encode()).hexdigest()


@academic.route('/student/login', methods=['GET','POST'])
def student_login():
    if request.method=='POST':
        check_token()
        student = query("""SELECT st.id,p.password_hash FROM students st JOIN student_access p ON p.student_id=st.id
            WHERE st.roll_no=%s""",(request.form.get('roll','').strip(),),one=True)
        if student and check_password_hash(student['password_hash'],request.form.get('password','')):
            session.clear()
            session.update(student_id=student['id'],stamp=student_stamp(student['password_hash']))
            return redirect(url_for('academic.portal'))
        flash('Incorrect roll number or password.')
    return render_template('student_login.html')


@academic.get('/student')
def portal():
    identity = session.get('student_id')
    student = query("""SELECT st.name,st.roll_no,p.password_hash FROM students st
        JOIN student_access p ON p.student_id=st.id WHERE st.id=%s""",(identity,),one=True) if identity else None
    if not student or session.get('stamp')!=student_stamp(student['password_hash']):
        return redirect(url_for('academic.student_login'))
    rows = query("""SELECT * FROM register_entries WHERE student_id=%s ORDER BY start_time DESC""",(identity,))
    courses = {}
    for row in rows:
        if row['phase'] not in ('closed','open','upcoming'):
            continue
        item = courses.setdefault((row['course_id'],row['subject']),dict(title=row['subject'],total=0,attended=0))
        if row['phase']=='closed' and row['status']!='excused':
            item['total']+=1
            item['attended']+=int(row['status'] in ('present','late'))
    return render_template('portal.html',student=student,rows=rows,courses=courses.values()),200,{'Cache-Control':'no-store'}


@academic.post('/student/password')
def change_student_password():
    identity = session.get('student_id')
    student = query("""SELECT st.name,st.roll_no,p.password_hash FROM students st
        JOIN student_access p ON p.student_id=st.id WHERE st.id=%s""",(identity,),one=True) if identity else None
    if not student or session.get('stamp') != student_stamp(student['password_hash']):
        return redirect(url_for('academic.student_login'))
    check_token()
    current = request.form.get('current_password', '')
    new = request.form.get('new_password', '')
    confirm = request.form.get('confirm_password', '')
    if not check_password_hash(student['password_hash'], current):
        return message('Current password is incorrect.', 'academic.portal')
    if len(new) < 8 or new != confirm:
        return message('Enter a new password of at least 8 characters and confirm it.', 'academic.portal')
    hashed = generate_password_hash(new)
    query("INSERT INTO student_passwords(student_id,password_hash) VALUES(%s,%s)",
          (identity, hashed), commit=True)
    session['stamp'] = student_stamp(hashed)
    return message('Your password has been updated.', 'academic.portal')


@academic.route('/admin', methods=['GET','POST'])
@login_required
def admin_portal():
    if session['role']!='admin':
        abort(403)
    credential = None
    if request.method=='POST':
        check_token()
        username = request.form.get('username','').strip()
        if not 1<=len(username)<=50:
            abort(400,'Enter an instructor username of 1–50 characters.')
        credential=secrets.token_urlsafe(16)
        try:
            query("INSERT INTO users(username,password_hash,role) VALUES(%s,%s,'teacher')",
                  (username,generate_password_hash(credential)),commit=True)
        except IntegrityError as error:
            if error.errno!=1062:
                raise
            return message('That username is already in use.', 'academic.admin_portal')
    pending = query("""SELECT a.id,a.session_id,st.name,s.subject,s.start_time FROM attendance_requests a
        JOIN students st ON st.id=a.student_id JOIN class_sessions s ON s.id=a.session_id
        WHERE a.decision='pending' ORDER BY a.id""")
    return render_template('admin.html',credential=credential,pending=pending),200,{'Cache-Control':'no-store'}
