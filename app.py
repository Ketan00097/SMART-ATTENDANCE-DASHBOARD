import os, io, secrets, datetime as dt
from time import monotonic
from werkzeug.exceptions import HTTPException
from quality import quality
from academics import academic
from core import db, query, login_required, can_manage, check_token, token, locked_meeting, write_checkin, school_now
import numpy as np, pandas as pd, mysql.connector, click
from flask import (Flask, render_template, request, redirect, session,
                   jsonify, url_for, flash, Response, abort)
from werkzeug.security import generate_password_hash, check_password_hash
try:
    from dotenv import load_dotenv; load_dotenv()
except ImportError:
    pass
import face_engine as fe


app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.register_blueprint(academic)
app.register_blueprint(quality)
app.jinja_env.globals.update(form_token=token, school_now=school_now)

KNOWN = None                         # in-memory (student IDs, encodings)
BLINK = {}                           # (session_id, student_id) -> liveness state

def load_known():
    global KNOWN
    rows = query("SELECT id, encoding FROM students WHERE consent_given=1 AND LENGTH(encoding)=1024")
    KNOWN = ([r["id"] for r in rows],
             [np.frombuffer(r["encoding"], dtype=np.float64) for r in rows])
    return KNOWN

def known_students():
    return load_known() if KNOWN is None else KNOWN

# ---------------------------------------------------------------- accounts
MIN_PASSWORD = 8
MAX_ATTEMPTS, LOCK_SECONDS = 5, 300
FAILED = {}                          # (ip, username) -> [count, first_failure_monotonic]


def check_new_credentials(username, password):
    username = (username or "").strip()
    if not 1 <= len(username) <= 50:
        raise click.ClickException("Username must be 1-50 characters.")
    if len(password or "") < MIN_PASSWORD:
        raise click.ClickException(f"Password must be at least {MIN_PASSWORD} characters.")
    return username


@app.cli.command("create-admin")
@click.argument("username")
@click.option("--password", default=None, help="Omit this to be prompted securely.")
def create_admin(username, password):
    """Create an admin account. Example: flask --app app create-admin admin"""
    if password is None:
        password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    username = check_new_credentials(username, password)
    try:
        query("INSERT INTO users(username,password_hash,role) VALUES(%s,%s,'admin')",
              (username, generate_password_hash(password)), commit=True)
    except mysql.connector.IntegrityError:
        raise click.ClickException(f"'{username}' already exists. Use reset-password to change it.")
    click.echo(f"Admin '{username}' created. Sign in at /login.")


@app.cli.command("reset-password")
@click.argument("username")
@click.option("--password", default=None, help="Omit this to be prompted securely.")
def reset_password(username, password):
    """Change the password of any admin or teacher account (needs UPDATE privilege)."""
    if password is None:
        password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    username = check_new_credentials(username, password)
    if not query("SELECT id FROM users WHERE username=%s", (username,), one=True):
        raise click.ClickException(f"No user named '{username}'. Run list-users to see accounts.")
    query("UPDATE users SET password_hash=%s WHERE username=%s",
          (generate_password_hash(password), username), commit=True)
    click.echo(f"Password updated for '{username}'.")


@app.cli.command("list-users")
def list_users():
    """Show every staff account (never shows passwords)."""
    rows = query("SELECT username, role FROM users ORDER BY role, username")
    if not rows:
        click.echo("No users yet. Create one: flask --app app create-admin admin")
    for r in rows:
        click.echo(f"{r['role']:<8} {r['username']}")


def locked_out(key):
    entry = FAILED.get(key)
    if not entry:
        return False
    if monotonic() - entry[1] > LOCK_SECONDS:
        FAILED.pop(key, None)
        return False
    return entry[0] >= MAX_ATTEMPTS


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        key = (request.remote_addr, username.lower())
        if locked_out(key):
            flash("Too many failed attempts. Try again in a few minutes.")
            return render_template("login.html"), 429
        u = query("SELECT * FROM users WHERE username=%s", (username,), one=True) if username else None
        if u and check_password_hash(u["password_hash"], password):
            FAILED.pop(key, None)
            session.clear()
            session.update(uid=u["id"], role=u["role"], user=u["username"])
            return redirect(url_for("dashboard"))
        entry = FAILED.setdefault(key, [0, monotonic()])
        entry[0] += 1
        flash("Wrong username or password.")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear(); return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    today = school_now().date()
    first = today - dt.timedelta(days=6)
    activity = query("""
        SELECT s.session_date, COUNT(DISTINCT s.id) sessions, COUNT(a.student_id) checkins
        FROM session_windows s LEFT JOIN register_entries a ON a.session_id=s.id AND a.status IN ('present','late')
        WHERE s.phase IN ('open','closed','archived') AND s.session_date BETWEEN %s AND %s GROUP BY s.session_date
    """, (first, today))
    metric = 'checkins' if request.args.get('metric') == 'checkins' else 'sessions'
    by_date = {r['session_date']: r[metric] for r in activity}
    days = [(day, by_date.get(day, 0)) for day in (first + dt.timedelta(days=i) for i in range(7))]
    total = query("SELECT COUNT(*) n FROM session_windows WHERE phase IN ('open','closed','archived')", one=True)['n']
    roster = student_summary()
    risk = roster.loc[roster['at_risk']].sort_values(['percentage', 'name']) if not roster.empty else roster
    return render_template('dashboard.html', sessions=session_rows(limit=4), days=days,
        metric=metric, peak=max(1, max(v for _, v in days)), week_total=sum(v for _, v in days),
        total=total, students=len(roster), at_risk=len(risk), risk=risk.head(4).to_dict('records'),
        average=roster.loc[roster.total>0,'percentage'].mean() if not roster.empty and (roster.total>0).any() else None)

def session_rows(term='', day='', limit=21, offset=0):
    conditions, args = ["s.phase <> 'upcoming'"], []
    if term:
        conditions.append("LOCATE(%s, s.subject) > 0")
        args.append(term)
    if day:
        conditions.append("s.session_date=%s")
        args.append(day)
    where = 'WHERE ' + ' AND '.join(conditions) if conditions else ''
    return query(f"""SELECT s.id, s.subject, s.start_time, s.phase, COUNT(a.student_id) checkins
        FROM session_windows s LEFT JOIN register_entries a ON a.session_id=s.id AND a.status IN ('present','late')
        {where} GROUP BY s.id,s.subject,s.start_time,s.phase ORDER BY s.start_time DESC, s.id DESC LIMIT %s OFFSET %s""",
        (*args, limit, offset))

@app.route('/sessions')
@login_required
def sessions():
    term = request.args.get('q', '').strip()
    day = request.args.get('day', '')
    if day:
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            abort(400)
    page = max(1, request.args.get('page', 1, type=int))
    rows = session_rows(term, day, offset=(page - 1) * 20)
    return render_template('sessions.html', rows=rows[:20], more=len(rows)>20,
                           term=term, day=day, page=page)

@app.route('/students')
@login_required
def students():
    total = query("SELECT COUNT(*) n FROM session_windows WHERE phase IN ('open','closed','archived')", one=True)['n']
    roster = student_summary()
    term = request.args.get('q', '').strip()
    risk_only = request.args.get('view') == 'risk'
    if not roster.empty:
        if risk_only:
            roster = roster.loc[roster['at_risk']]
        if term:
            fields = roster[['name', 'roll_no', 'department']].fillna('')
            roster = roster[fields.apply(lambda col: col.str.contains(term, case=False, regex=False)).any(axis=1)]
        roster = roster.sort_values(['name', 'roll_no'])
    page = max(1, request.args.get('page', 1, type=int))
    start = (page - 1) * 20
    return render_template('students.html', rows=roster.iloc[start:start+20].to_dict('records'),
        term=term, risk_only=risk_only, count=len(roster), total=total, page=page, more=start+20<len(roster))

@app.get('/students/profile')
@login_required
def student_profile():
    student = query("SELECT id, roll_no, name, department FROM students WHERE roll_no=%s",
                    (request.args.get('roll', ''),), one=True)
    if not student:
        abort(404)
    totals = query("""SELECT COUNT(*) n, COUNT(CASE WHEN status IN ('present','late') THEN 1 END) attended
        FROM register_entries WHERE student_id=%s AND phase='closed' AND status<>'excused'""",
        (student['id'],),one=True)
    total, attended = totals['n'], totals['attended']
    page = max(1, request.args.get('page', 1, type=int))
    history = query("""SELECT subject,session_id id,start_time,status,marked_at FROM register_entries
        WHERE student_id=%s AND phase IN ('archived','closed','open') ORDER BY start_time DESC,session_id DESC
        LIMIT 21 OFFSET %s""",(student['id'],(page-1)*20))
    # (attended + k) / (total + k) >= 3/4 first holds at k = 3*total - 4*attended.
    return render_template('profile.html', student=student, total=total, attended=attended,
                           needed=max(0, 3*total-4*attended), history=history[:20], page=page, more=len(history)>20)

@app.route("/enroll", methods=["GET", "POST"])
@login_required
def enroll():
    if request.method == "GET":
        return render_template("enroll.html", face_available=fe.AVAILABLE)
    d = request.get_json()
    biometric = d.get('mode','face') == 'face'
    if biometric and not fe.AVAILABLE:
        return jsonify(ok=False, msg=fe.UNAVAILABLE_MESSAGE + " Select staff check-in instead."), 503
    if biometric and not d.get('consent'):
        return jsonify(ok=False, msg="Student consent is required for face enrollment."), 400
    fields = [str(d.get(key) or '').strip() for key in ('roll_no','name','department','email')]
    if not all(fields[:2]) or any(len(v)>limit for v,limit in zip(fields,(30,100,50,120))):
        return jsonify(ok=False,msg="Check the student details."),400
    encoding = b''
    if biometric:
        frames = d.get('frames')
        if not isinstance(frames,list) or not 1 <= len(frames) <= 5:
            return jsonify(ok=False,msg="Capture up to five enrollment frames."),400
        enc = fe.encode_student(frames)
        if enc is None:
            return jsonify(ok=False, msg="No single clear face found. Retake in good light."), 400
        encoding = enc.tobytes()
    try:
        query("INSERT INTO students(roll_no,name,department,email,encoding,consent_given) VALUES(%s,%s,%s,%s,%s,%s)",
              (*fields,encoding,int(biometric)),commit=True)
    except mysql.connector.IntegrityError:
        return jsonify(ok=False, msg="Roll number already enrolled."), 400
    load_known()
    audit("enroll", d["roll_no"])
    return jsonify(ok=True, msg=f"{d['name']} enrolled.")

@app.route("/session/start", methods=["POST"])
@login_required
def start_session():
    flash('Classes start automatically at their timetabled time.')
    return redirect(url_for('academic.timetable'))


@app.get('/take/<int:sid>')
@login_required
def take(sid):
    w = query("SELECT * FROM session_windows WHERE id=%s",(sid,),one=True)
    if not w:
        abort(404)
    entries = query("SELECT * FROM register_entries WHERE session_id=%s ORDER BY name,roll_no",(sid,))
    manage = can_manage(w['created_by'])
    revisions = query("""SELECT v.*,st.name,u.username FROM attendance_revisions v JOIN students st ON st.id=v.student_id
        JOIN users u ON u.id=v.actor_id WHERE v.session_id=%s ORDER BY v.id DESC""",(sid,)) if manage else []
    appeals = query("""SELECT a.*,st.name FROM attendance_requests a JOIN students st ON st.id=a.student_id
        WHERE a.session_id=%s ORDER BY a.id DESC""",(sid,)) if manage else []
    notes = query("""SELECT u.username,l.detail,l.at FROM audit_log l JOIN users u ON u.id=l.user_id
        WHERE l.detail LIKE %s AND l.action IN ('manual_checkin','close','cancel') ORDER BY l.id DESC""",(f'Session {sid} | %',)) if manage else []
    return render_template('take.html',s=w,entries=entries,manage=manage,revisions=revisions,appeals=appeals,
                           notes=notes,now=school_now(),face_available=fe.AVAILABLE,
                           has_faces=fe.AVAILABLE and bool(known_students()[0]))


@app.post('/session/<int:sid>/manual')
@login_required
def manual_checkin(sid):
    check_token()
    reason = request.form.get('reason','').strip()
    roll = request.form.get('roll_no','').strip()
    status = request.form.get('status')
    if not 1<=len(reason)<=140 or status not in ('present','late'):
        abort(400,'Enter a reason and attendance status.')
    try:
        with db() as con, con.cursor(dictionary=True) as cur:
            w = locked_meeting(cur,sid)
            if w['phase']!='open':
                abort(409,'The check-in window is closed.')
            cur.execute("SELECT id FROM students WHERE roll_no=%s",(roll,))
            student = cur.fetchone()
            if not student:
                abort(400,'Unknown roll number.')
            write_checkin(cur,sid,student['id'],status,None)
            cur.execute("INSERT INTO audit_log(user_id,action,detail) VALUES(%s,'manual_checkin',%s)",
                        (session['uid'],f'Session {sid} | {roll} · {status} · {reason}'))
            con.commit()
        flash('Check-in recorded.')
    except mysql.connector.IntegrityError as error:
        if error.errno != 1062:
            raise
        flash('A check-in already exists for that student.')
    return redirect(url_for('take',sid=sid))

@app.route("/api/recognize/<int:sid>", methods=["POST"])
@login_required
def recognize(sid):
    w = query("SELECT * FROM session_windows WHERE id=%s",(sid,),one=True)
    if not w:
        abort(404)
    if not can_manage(w['created_by']):
        abort(403)
    if w['phase']!='open':
        abort(409,'The check-in window is closed.')
    if not fe.AVAILABLE:
        abort(503,fe.UNAVAILABLE_MESSAGE)
    student_ids, encodings = known_students()
    eligible = {r['student_id']:r for r in query("SELECT student_id,name,status FROM register_entries WHERE session_id=%s",(sid,))}
    results = []
    setting = query('SELECT tolerance FROM recognition_settings WHERE id=1',one=True)
    threshold = setting['tolerance'] if setting else fe.TOLERANCE
    for face in fe.analyse(request.get_json()['frame'],student_ids,encodings,threshold):
        identity = face['student_id']
        if identity not in eligible:
            results.append({'name':'Unknown','state':'review'})
            continue
        entry = eligible[identity]
        status = entry['status']
        if status=='pending':
            key = (sid,identity,session['uid'],token())
            now = monotonic()
            if face['ear']>fe.EAR_OPEN:
                BLINK[key]=now
            if face['ear']>=fe.EAR_CLOSED or now-BLINK.get(key,float('-inf'))>3:
                results.append({'name':entry['name'],'state':'blink'})
                continue
            with db() as con, con.cursor(dictionary=True) as cur:
                locked_meeting(cur,sid)
                try:
                    write_checkin(cur,sid,identity,None,face['confidence'])
                except mysql.connector.IntegrityError as error:
                    if error.errno!=1062:
                        raise
                cur.execute("SELECT status FROM attendance WHERE session_id=%s AND student_id=%s",(sid,identity))
                status=cur.fetchone()['status']
                con.commit()
            BLINK.pop(key,None)
        results.append({'name':entry['name'],'state':status})
    return jsonify(results)


@app.get('/api/session/<int:sid>/list')
@login_required
def session_list(sid):
    rows = query("SELECT roll_no,name,status,marked_at,source FROM register_entries WHERE session_id=%s ORDER BY name",(sid,))
    for row in rows:
        row['marked_at']=row['marked_at'].strftime('%H:%M:%S') if row['marked_at'] else None
    phase = query("SELECT phase FROM session_windows WHERE id=%s",(sid,),one=True)
    if not phase:
        abort(404)
    return jsonify(rows),200,{'X-Register-Phase':phase['phase']}


def student_summary():
    df = pd.DataFrame(query("""SELECT st.roll_no,st.name,st.department,COUNT(e.session_id) total,
        COUNT(CASE WHEN e.status IN ('present','late') THEN 1 END) attended FROM students st
        LEFT JOIN register_entries e ON e.student_id=st.id AND e.phase='closed'
        AND e.status<>'excused' GROUP BY st.id"""))
    if df.empty:
        return df
    df['percentage']=(df.attended / df.total.clip(lower=1) * 100).round(1)
    df['percentage'] = df['percentage'].astype(object).where(df.total>0, None)
    df['at_risk']=(df.total>0) & (df.attended*4<df.total*3)
    return df


@app.errorhandler(HTTPException)
def request_error(error):
    if request.path.startswith('/api/'):
        return jsonify(msg=error.description),error.code
    return render_template('error.html',error=error),error.code


@app.route("/api/stats")
@login_required
def stats():
    df = student_summary()
    daily = pd.DataFrame(query("""SELECT w.session_date d,COUNT(e.student_id) n FROM session_windows w
        LEFT JOIN register_entries e ON e.session_id=w.id AND e.status IN ('present','late')
        WHERE w.phase IN ('open','closed','archived') GROUP BY w.session_date ORDER BY d"""))
    return jsonify(
        students=df.to_dict("records") if not df.empty else [],
        daily=[{"d": str(r.d), "n": int(r.n)} for r in daily.itertuples()] if not daily.empty else [],
        avg=float(df.loc[df.total>0,"percentage"].mean()) if not df.empty and (df.total>0).any() else 0,
        at_risk=int(df["at_risk"].sum()) if not df.empty else 0)

@app.route("/export/report.csv")
@login_required
def export():
    buf = io.StringIO(); student_summary().to_csv(buf, index=False)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=attendance_report.csv"})

def audit(action, detail=""):
    query("INSERT INTO audit_log(user_id,action,detail) VALUES(%s,%s,%s)",
          (session.get("uid"), action, detail), commit=True)

@app.route("/health")
def health():
    try:
        query("SELECT 1", one=True)
        student_ids, _ = known_students()
        return jsonify(status="ok", students=len(student_ids), face_recognition=fe.AVAILABLE)
    except Exception as e:
        return jsonify(status="db_error", error=str(e)), 503

if __name__ == "__main__":
    load_known()
    app.run(debug=True)