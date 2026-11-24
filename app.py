import os, io, datetime as dt
from functools import wraps
import numpy as np, pandas as pd, mysql.connector, click
from flask import (Flask, render_template, request, redirect, session,
                   jsonify, url_for, flash, Response)
from werkzeug.security import generate_password_hash, check_password_hash
try:
    from dotenv import load_dotenv; load_dotenv()
except ImportError:
    pass
import face_engine as fe
from logic import attendance_status

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-me-in-production")
LATE_AFTER_MIN = 10
KNOWN = {"ids": [], "encs": []}      # in-memory embedding cache
BLINK = {}                           # (session_id, student_id) -> liveness state

def db():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"), user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASS", ""), database="smart_attendance")

def query(sql, args=(), one=False, commit=False):
    con = db(); cur = con.cursor(dictionary=True)
    cur.execute(sql, args)
    res = None if commit else (cur.fetchone() if one else cur.fetchall())
    if commit: con.commit()
    last = cur.lastrowid; cur.close(); con.close()
    return last if commit else res

def load_known():
    rows = query("SELECT id, encoding FROM students")
    KNOWN["ids"] = [r["id"] for r in rows]
    KNOWN["encs"] = [np.frombuffer(r["encoding"], dtype=np.float64) for r in rows]

def login_required(f):
    @wraps(f)
    def w(*a, **k):
        if "uid" not in session: return redirect(url_for("login"))
        return f(*a, **k)
    return w

@app.cli.command("create-admin")
@click.argument("username")
@click.argument("password")
def create_admin(username, password):
    query("INSERT INTO users(username,password_hash,role) VALUES(%s,%s,'admin')",
          (username, generate_password_hash(password)), commit=True)
    print("Admin created")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = query("SELECT * FROM users WHERE username=%s", (request.form["username"],), one=True)
        if u and check_password_hash(u["password_hash"], request.form["password"]):
            session.update(uid=u["id"], role=u["role"], user=u["username"])
            return redirect(url_for("dashboard"))
        flash("Wrong username or password.")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear(); return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    sessions = query("SELECT * FROM class_sessions ORDER BY start_time DESC LIMIT 8")
    return render_template("dashboard.html", sessions=sessions)

@app.route("/enroll", methods=["GET", "POST"])
@login_required
def enroll():
    if request.method == "GET": return render_template("enroll.html")
    d = request.get_json()
    if not d.get("consent"):
        return jsonify(ok=False, msg="Student consent is required."), 400
    enc = fe.encode_student(d["frames"])
    if enc is None:
        return jsonify(ok=False, msg="No single clear face found. Retake in good light."), 400
    try:
        query("INSERT INTO students(roll_no,name,department,email,encoding) VALUES(%s,%s,%s,%s,%s)",
              (d["roll_no"], d["name"], d["department"], d.get("email"), enc.tobytes()), commit=True)
    except mysql.connector.IntegrityError:
        return jsonify(ok=False, msg="Roll number already enrolled."), 400
    load_known()
    audit("enroll", d["roll_no"])
    return jsonify(ok=True, msg=f"{d['name']} enrolled.")

@app.route("/session/start", methods=["POST"])
@login_required
def start_session():
    now = dt.datetime.now()
    sid = query("INSERT INTO class_sessions(subject,session_date,start_time,created_by) "
                "VALUES(%s,%s,%s,%s)", (request.form["subject"], now.date(), now, session["uid"]), commit=True)
    return redirect(url_for("take", sid=sid))

@app.route("/take/<int:sid>")
@login_required
def take(sid):
    s = query("SELECT * FROM class_sessions WHERE id=%s", (sid,), one=True)
    return render_template("take.html", s=s)

@app.route("/api/recognize/<int:sid>", methods=["POST"])
@login_required
def recognize(sid):
    s = query("SELECT start_time FROM class_sessions WHERE id=%s", (sid,), one=True)
    results = []
    for f in fe.analyse(request.get_json()["frame"], KNOWN["ids"], KNOWN["encs"]):
        if f["student_id"] is None:
            results.append({"name": "Unknown", "state": "unknown"}); continue
        st = BLINK.setdefault((sid, f["student_id"]), {"open": False, "live": False})
        if f["ear"] > fe.EAR_OPEN: st["open"] = True
        elif f["ear"] < fe.EAR_CLOSED and st["open"]: st["live"] = True   # blink seen
        stu = query("SELECT name, roll_no FROM students WHERE id=%s", (f["student_id"],), one=True)
        if not st["live"]:
            results.append({"name": stu["name"], "state": "blink"}); continue
        now = dt.datetime.now()
        status = attendance_status(s["start_time"], now, LATE_AFTER_MIN)
        query("INSERT IGNORE INTO attendance(student_id,session_id,marked_at,status,confidence) "
              "VALUES(%s,%s,%s,%s,%s)", (f["student_id"], sid, now, status, f["confidence"]), commit=True)
        results.append({"name": stu["name"], "state": status})
    return jsonify(results)

@app.route("/api/session/<int:sid>/list")
@login_required
def session_list(sid):
    rows = query("SELECT st.roll_no, st.name, a.status, a.marked_at FROM attendance a "
                 "JOIN students st ON st.id=a.student_id WHERE a.session_id=%s ORDER BY a.marked_at", (sid,))
    for r in rows: r["marked_at"] = r["marked_at"].strftime("%H:%M:%S")
    return jsonify(rows)

def student_summary():
    total = query("SELECT COUNT(*) c FROM class_sessions", one=True)["c"] or 1
    df = pd.DataFrame(query(
        "SELECT st.roll_no, st.name, st.department, COUNT(a.id) attended FROM students st "
        "LEFT JOIN attendance a ON a.student_id=st.id GROUP BY st.id"))
    if df.empty: return df
    df["percentage"] = (df["attended"] / total * 100).round(1)
    df["at_risk"] = df["percentage"] < 75
    return df

@app.route("/api/stats")
@login_required
def stats():
    df = student_summary()
    daily = pd.DataFrame(query("SELECT s.session_date d, COUNT(a.id) n FROM class_sessions s "
                               "LEFT JOIN attendance a ON a.session_id=s.id GROUP BY s.session_date ORDER BY d"))
    return jsonify(
        students=df.to_dict("records") if not df.empty else [],
        daily=[{"d": str(r.d), "n": int(r.n)} for r in daily.itertuples()] if not daily.empty else [],
        avg=float(df["percentage"].mean()) if not df.empty else 0,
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
        query("SELECT 1", one=True); return jsonify(status="ok", students=len(KNOWN["ids"]))
    except Exception as e:
        return jsonify(status="db_error", error=str(e)), 503

if __name__ == "__main__":
    load_known()
    app.run(debug=True)