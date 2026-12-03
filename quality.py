import datetime as dt
from collections import defaultdict
from statistics import median

import numpy as np

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

import face_engine as fe
from core import check_token, db, lock_resource, login_required, query, school_now

quality = Blueprint('quality', __name__)


def admin():
    if session.get('role') != 'admin':
        abort(403)


def threshold(value):
    try:
        result = float(value)
    except (TypeError,ValueError):
        abort(400, 'Invalid match threshold.')
    if not 0.30 <= result <= 0.60:
        abort(400, 'Use a threshold between 0.30 and 0.60.')
    return round(result,2)


def measured(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[(row['camera'],row['lighting'],row['tolerance'])].append(row)
    results = []
    for (camera,light,tol),trials in groups.items():
        counts = {k:sum(t['outcome']==k for t in trials) for k in ('correct','wrong_identity','missed','false_accept','correct_reject')}
        known = counts['correct']+counts['missed']+counts['wrong_identity']
        unknown = counts['false_accept']+counts['correct_reject']
        times = [t['elapsed_ms']/1000 for t in trials if t['outcome']=='correct']
        results.append(dict(camera=camera,light=light,tol=tol,known=known,unknown=unknown,
                            counts=counts,seconds=round(median(times),2) if times else None))
    return results


@quality.route('/admin/recognition',methods=['GET','POST'])
@login_required
def station():
    admin()
    if request.method == 'POST' and not fe.AVAILABLE:
        abort(503,fe.UNAVAILABLE_MESSAGE)
    setting = query("SELECT tolerance FROM recognition_settings WHERE id=1",one=True)
    current = setting['tolerance'] if setting else 0.50
    rows = query("SELECT camera,lighting,tolerance,outcome,elapsed_ms FROM recognition_trials t JOIN recognition_results r ON r.trial_id=t.id WHERE outcome IS NOT NULL AND outcome<>'incomplete'")
    if request.method=='POST':
        check_token()
        chosen = threshold(request.form.get('tolerance'))
        known = any(r['tolerance']==chosen and r['outcome'] in ('correct','missed','wrong_identity') for r in rows)
        unknown = any(r['tolerance']==chosen and r['outcome'] in ('correct_reject','false_accept') for r in rows)
        if not known or not unknown:
            abort(400,'Run both enrolled and unknown-person trials at this threshold first.')
        query("INSERT INTO recognition_calibrations(tolerance,changed_by,changed_at) VALUES(%s,%s,%s)",
              (chosen,session['uid'],school_now()),commit=True)
        flash('Live match threshold updated.')
        return redirect(url_for('quality.station'))
    students = query("SELECT id,name,roll_no FROM students WHERE consent_given=1 AND LENGTH(encoding)=1024 ORDER BY name")
    return render_template('quality.html',groups=measured(rows),current=current,students=students,
                           face_available=fe.AVAILABLE)


@quality.post('/admin/recognition/trials')
@login_required
def begin():
    admin()
    check_token()
    if not fe.AVAILABLE:
        abort(503,fe.UNAVAILABLE_MESSAGE)
    expected = request.form.get('expected','')
    camera, light = (request.form.get(k,'').strip() for k in ('camera','lighting'))
    if not 1 <= len(camera) <= 80 or not 1 <= len(light) <= 40 or not request.form.get('consent'):
        abort(400,'Enter the camera and lighting and confirm volunteer consent.')
    expected_id = None
    if expected:
        student = query("SELECT id FROM students WHERE id=%s AND consent_given=1 AND LENGTH(encoding)=1024",(expected,),one=True)
        if not student:
            abort(400)
        expected_id=student['id']
    if not query("SELECT id FROM students WHERE consent_given=1 AND LENGTH(encoding)=1024 LIMIT 1",one=True):
        abort(409,'Enroll a consenting reference student first.')
    trial = query("""INSERT INTO recognition_trials(actor_id,expected_id,camera,lighting,tolerance,started_at)
        VALUES(%s,%s,%s,%s,%s,%s)""",(session['uid'],expected_id,camera,light,threshold(request.form.get('tolerance')),school_now()),commit=True)
    session['trial_state']=dict(id=trial,frames=0,faces=0,candidate=None,opened=None)
    return jsonify(id=trial)


@quality.post('/admin/recognition/trials/<int:trial_id>/frame')
@login_required
def frame(trial_id):
    admin()
    check_token()
    if not fe.AVAILABLE:
        abort(503,fe.UNAVAILABLE_MESSAGE)
    with db() as con, con.cursor(dictionary=True) as cur:
        lock_resource(cur, 'trial', trial_id)
        cur.execute('SELECT * FROM recognition_trials WHERE id=%s AND actor_id=%s',(trial_id,session['uid']))
        trial = cur.fetchone()
        if not trial:
            abort(404)
        cur.execute('SELECT outcome FROM recognition_results WHERE trial_id=%s',(trial_id,))
        completed=cur.fetchone()
        if completed:
            return jsonify(outcome=completed['outcome'])
        state = session.get('trial_state',{})
        if state.get('id')!=trial_id:
            abort(409,'Start a new trial in this browser.')
        cur.execute('SELECT id,encoding FROM students WHERE consent_given=1 AND LENGTH(encoding)=1024')
        gallery = cur.fetchall()
        faces = fe.analyse(request.get_json()['frame'],[r['id'] for r in gallery],
                           [np.frombuffer(r['encoding'],dtype=np.float64) for r in gallery],trial['tolerance'])
        now = school_now()
        ms = int((now-trial['started_at']).total_seconds()*1000)
        identity = state['candidate']
        opened = dt.datetime.fromisoformat(state['opened']) if state['opened'] else None
        observed = outcome = None
        if ms>16000 or len(faces)>1:
            outcome='incomplete'
        elif len(faces)==1 and faces[0]['student_id'] is not None:
            f = faces[0]
            if f['ear']>fe.EAR_OPEN:
                identity,opened=f['student_id'],now
            elif f['ear']<fe.EAR_CLOSED and identity==f['student_id'] and opened and (now-opened).total_seconds()<=3:
                observed=identity
                outcome='false_accept' if trial['expected_id'] is None else ('correct' if observed==trial['expected_id'] else 'wrong_identity')
        if not outcome and ms>=10000:
            if state['frames']<2 or (not trial['expected_id'] and not (state['faces'] or faces)):
                outcome='incomplete'
            else:
                outcome='missed' if trial['expected_id'] else 'correct_reject'
        if outcome:
            cur.execute("""INSERT INTO recognition_results(trial_id,observed_id,finished_at,elapsed_ms,outcome)
                VALUES(%s,%s,%s,%s,%s)""",(trial_id,observed,now,ms,outcome))
            con.commit()
            session.pop('trial_state',None)
        else:
            session['trial_state']=dict(id=trial_id,frames=state['frames']+1,faces=state['faces']+int(bool(faces)),
                                        candidate=identity,opened=opened.isoformat() if opened else None)
    return jsonify(outcome=outcome,elapsed_ms=ms)
