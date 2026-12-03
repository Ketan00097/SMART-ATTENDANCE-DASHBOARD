import configparser
import datetime as dt
import os
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

import mysql.connector
import numpy as np
import pytest
from app import app
import app as main
import academics
import quality
from core import school_now
from werkzeug.security import check_password_hash, generate_password_hash
from academics import student_stamp


def test_student_can_change_own_password(monkeypatch):
    original_hash = generate_password_hash('initial-password')
    stored_hash = {'value': original_hash}

    def fake_query(statement, args=(), one=False, commit=False):
        if statement.startswith('SELECT p.password_hash FROM student_access'):
            return {'password_hash': stored_hash['value']} if one else []
        if 'FROM students st' in statement and 'JOIN student_access' in statement:
            return dict(name='Student Test', roll_no='A', password_hash=stored_hash['value'])
        if statement.startswith('SELECT * FROM register_entries'):
            return []
        if statement.startswith('SELECT a.*,s.subject,s.start_time FROM attendance_requests'):
            return []
        if statement.startswith('INSERT INTO student_passwords'):
            stored_hash['value'] = args[1]
            return 1
        raise AssertionError(f'Unexpected query: {statement}')

    monkeypatch.setattr(academics, 'query', fake_query)
    monkeypatch.setitem(app.config, 'TESTING', True)
    client = app.test_client()
    with client.session_transaction() as ses:
        ses.update(student_id=1, stamp=student_stamp(original_hash), form_token='test-token')
    portal = client.get('/student')
    assert portal.status_code == 200
    assert b'Login settings' in portal.data
    assert b'name="new_password"' in portal.data
    assert b'This register is view-only' in portal.data
    assert client.post('/student', data=dict(token='test-token',sid=1,status='present')).status_code == 405

    def update(current, new, confirm):
        return client.post('/student/password', data=dict(
            token='test-token', current_password=current, new_password=new, confirm_password=confirm))

    assert update('incorrect-password', 'new-student-password', 'new-student-password').status_code == 302
    assert update('initial-password', 'short', 'short').status_code == 302
    assert update('initial-password', 'new-student-password', 'different-password').status_code == 302
    assert stored_hash['value'] == original_hash
    assert update('initial-password', 'new-student-password', 'new-student-password').status_code == 302
    assert check_password_hash(stored_hash['value'], 'new-student-password')
    with client.session_transaction() as ses:
        assert ses['stamp'] == student_stamp(stored_hash['value'])

    stale_client = app.test_client()
    with stale_client.session_transaction() as ses:
        ses.update(student_id=1, stamp=student_stamp(original_hash), form_token='test-token')
    assert stale_client.post('/student/password', data=dict(
        token='test-token', current_password='initial-password',
        new_password='another-new-password', confirm_password='another-new-password'
    )).location.endswith('/student/login')


def test_face_enrollment_reports_missing_backend(monkeypatch):
    monkeypatch.setattr(main.fe, 'AVAILABLE', False)
    monkeypatch.setitem(app.config, 'TESTING', True)
    client = app.test_client()
    with client.session_transaction() as ses:
        ses.update(uid=2, role='teacher', user='teacher')
    response = client.post('/enroll', json=dict(mode='face', consent=True))
    assert response.status_code == 503
    assert 'face-recognition and dlib' in response.json['msg']



def test_academic_workflows(monkeypatch):
    cfg=configparser.ConfigParser()
    config_path = os.getenv('ROLLCALL_TEST_MYSQL_CONFIG')
    if not config_path:
        pytest.skip('Set ROLLCALL_TEST_MYSQL_CONFIG for the isolated MySQL integration check.')
    assert cfg.read(config_path), 'Could not read the MySQL test option file'
    client_config=cfg['client']
    credentials=dict(user=client_config['user'],password=client_config.get('password',''))
    if client_config.get('socket'):
        credentials['unix_socket']=client_config['socket']
    else:
        credentials.update(host=client_config.get('host','127.0.0.1'),port=client_config.getint('port',3306))
    database='rollcall_verify_'+uuid4().hex
    root=mysql.connector.connect(**credentials,autocommit=True)
    root_cursor=root.cursor()
    root_cursor.execute('CREATE DATABASE '+database)
    def sql(statement,args=(),one=False):
        with mysql.connector.connect(**credentials,database=database) as con,con.cursor(dictionary=True) as cur:
            cur.execute(statement,args)
            if cur.with_rows:
                return cur.fetchone() if one else cur.fetchall()
            con.commit()
            return cur.lastrowid
    try:
        for path in ['schema.sql', *sorted(Path('migrations').glob('*.sql'))]:
            for statement in Path(path).read_text().split(';'):
                statement=statement.strip()
                if statement and not statement.startswith(('USE ','CREATE DATABASE')):
                    sql(statement)
        print('Fresh install and migration passed.')
        import core
        connect=lambda:mysql.connector.connect(**credentials,database=database)
        for module in (core,main,academics,quality):
            monkeypatch.setattr(module,"db",connect)
        monkeypatch.setattr(main,"KNOWN",None)
        monkeypatch.setattr(main,"BLINK",{})
        monkeypatch.setattr(main.fe,"AVAILABLE",True)
        monkeypatch.setitem(app.config,"TESTING",True)
        sql("INSERT INTO users(username,password_hash,role) VALUES('owner','x','admin'),('other','x','teacher')")
        staff,other,student=[app.test_client() for _ in range(3)]
        for client,uid,role in [(staff,1,'admin'),(other,2,'teacher')]:
            with client.session_transaction() as ses:
                ses.update(uid=uid,role=role,user='owner',form_token='test-token')
        def post(client,path,**values):
            return client.post(path,data=dict(token='test-token',**values))
        def enroll(roll):
            assert staff.post('/enroll',json=dict(mode='staff',name='Student '+roll,roll_no=roll)).json['ok']
        enroll('A');enroll('B')
        assert sql("SELECT SUM(LENGTH(encoding)) n FROM students",one=True)['n']==0
        assert post(staff,'/timetable',title='Robotics').status_code==302
        course='/courses/1'
        assert post(staff,course,action='add',roll='A, B').status_code==302
        assert post(staff,course,action='remove',roll='B').status_code==302
        assert post(other,course,action='add',roll='B').status_code==302
        assert post(other,course,action='remove',roll='B').status_code==302
        first=school_now().date()+dt.timedelta(days=1)
        schedule=dict(action='schedule',first=str(first),until=str(first+dt.timedelta(days=7)),start='09:00',end='10:00',weekday=[str(first.weekday())])
        assert post(staff,course,**schedule).status_code==302
        assert post(staff,course,**schedule).status_code==302
        assert sql("SELECT COUNT(*) n FROM meetings",one=True)['n']==2
        assert b'Scheduled for' in staff.get('/take/1').data
        mark=dict(roll_no='A',reason='Roster check',status='present')
        assert post(staff,'/session/1/manual',**mark).status_code==409
        assert staff.post('/api/recognize/1',json={'frame':'test'}).status_code==409
        assert staff.post('/session/start',data={'subject':'shortcut'}).status_code==302
        assert sql("SELECT COUNT(*) n FROM class_sessions",one=True)['n']==2
        # Freeze the database clock to prove both exclusive edges without waiting in real time.
        from zoneinfo import ZoneInfo
        epoch=int(dt.datetime.combine(first,dt.time(9),ZoneInfo('Asia/Kolkata')).timestamp())
        with connect() as timed,timed.cursor() as cursor:
            for offset,expected in [(-1,'upcoming'),(0,'open'),(1199,'open'),(1200,'closed'),(3600,'closed')]:
                cursor.execute('SET timestamp=%s',(epoch+offset,))
                cursor.execute('SELECT phase FROM session_windows WHERE id=1')
                assert cursor.fetchone()[0]==expected
        # Move only the isolated fixtures through the clock boundaries.
        now=school_now().replace(microsecond=0)
        def place(start,end):
            sql("UPDATE class_sessions SET start_time=%s,session_date=DATE(%s) WHERE id=1",(start,start))
            sql("UPDATE meetings SET ends_at=%s WHERE session_id=1",(end,))
        sql("UPDATE course_memberships SET joined_at=%s",(now-dt.timedelta(days=2),))
        sql("UPDATE roster_departures SET left_at=%s",(now-dt.timedelta(days=1),))
        place(now-dt.timedelta(minutes=12),now+dt.timedelta(minutes=48))
        assert b'Check-in open' in staff.get('/take/1').data
        assert post(other,'/session/1/manual',**mark).status_code==302
        assert post(staff,'/session/1/manual',**{**mark,'roll_no':'B'}).status_code==409
        assert post(staff,'/session/1/manual',**mark).status_code==302
        assert post(staff,'/session/1/manual',**mark).status_code==302
        assert sql("SELECT COUNT(*) n FROM attendance",one=True)['n']==1
        place(now-dt.timedelta(minutes=20),now+dt.timedelta(minutes=40))
        assert post(staff,'/session/1/manual',**mark).status_code==409
        assert staff.post('/api/recognize/1',json={'frame':'test'}).status_code==409
        place(now-dt.timedelta(minutes=5),now)
        assert post(staff,'/session/1/manual',**mark).status_code==409
        place(now-dt.timedelta(minutes=12),now+dt.timedelta(minutes=18))
        sql("DELETE FROM attendance WHERE session_id=1")
        def recognize():
            return staff.post('/api/recognize/1',json={'frame':'fixture'})
        known=([1],[np.zeros(128)])
        with patch.object(main,'known_students',return_value=known):
            with patch.object(main.fe,'analyse',return_value=[dict(student_id=1,ear=.32,confidence=.9)]):
                assert recognize().json[0]['state']=='blink'
            def close_during_analysis(*args):
                place(now-dt.timedelta(minutes=21),now+dt.timedelta(minutes=18))
                return [dict(student_id=1,ear=.12,confidence=.9)]
            with patch.object(main.fe,'analyse',side_effect=close_during_analysis):
                assert recognize().status_code==409
            assert sql('SELECT COUNT(*) n FROM attendance',one=True)['n']==0
            place(now-dt.timedelta(minutes=12),now+dt.timedelta(minutes=18))
            with patch.object(main.fe,'analyse',return_value=[dict(student_id=1,ear=.32,confidence=.9)]):
                assert recognize().json[0]['state']=='blink'
            with patch.object(main.fe,'analyse',return_value=[dict(student_id=1,ear=.12,confidence=.9)]):
                assert recognize().json[0]['state']=='late'
        assert post(staff,'/sessions/1/state',action='close',reason='Roll checked').status_code==302
        assert recognize().status_code==409
        # Issue a private student account and log in via the normal entry point.
        import re
        pwd=re.search(rb'<code>([^<]+)</code>',post(staff,'/students/1/access').data)[1].decode()
        assert post(other,'/students/1/access').status_code==403
        student.get('/student/login')
        with student.session_transaction() as ses:
            student_token=ses['form_token']
        assert student.post('/student/login',data=dict(token=student_token,roll='A',password=pwd)).location.endswith('/student')
        previous_session=app.test_client()
        previous_session.get('/student/login')
        with previous_session.session_transaction() as ses:
            previous_token=ses['form_token']
        assert previous_session.post('/student/login',data=dict(token=previous_token,roll='A',password=pwd)).location.endswith('/student')
        student.get('/student')
        with student.session_transaction() as ses:
            student_token=ses['form_token']
        change_password=lambda current,new,confirm: student.post('/student/password',data=dict(
            token=student_token,current_password=current,new_password=new,confirm_password=confirm))
        assert change_password('wrong-password','student-new-password','student-new-password').status_code==302
        assert change_password(pwd,'short','short').status_code==302
        assert change_password(pwd,'student-new-password','different-password').status_code==302
        assert change_password(pwd,'student-new-password','student-new-password').status_code==302
        assert b'Your password has been updated.' in student.get('/student').data
        assert previous_session.get('/student').location.endswith('/student/login')
        student.get('/logout')
        student.get('/student/login')
        with student.session_transaction() as ses:
            student_token=ses['form_token']
        assert student.post('/student/login',data=dict(token=student_token,roll='A',password=pwd)).status_code==200
        assert student.post('/student/login',data=dict(token=student_token,roll='A',password='student-new-password')).location.endswith('/student')
        assert student.get('/admin').status_code==302
        assert student.get('/api/stats').status_code==302
        assert b'Student B' not in student.get('/student?student_id=2').data
        with student.session_transaction() as ses:
            student_token=ses['form_token']
        assert b'Request a correction' not in student.get('/student').data
        assert b'Current attendance' in student.get('/student').data
        assert student.post('/student',data=dict(token=student_token,sid=1,status='excused',reason='Documented leave')).status_code==405
        assert sql('SELECT COUNT(*) n FROM attendance_submissions',one=True)['n']==0
        assert b'view-only' in student.get('/student').data
        assert post(staff,'/sessions/1/review',student_id=1,status='excused',reason='Leave approved').status_code==302
        assert sql('SELECT status FROM attendance',one=True)['status']=='late'
        assert sql('SELECT previous_status,new_status FROM attendance_revisions',one=True)==dict(previous_status='late',new_status='excused')
        assert sql("SELECT status FROM register_entries WHERE session_id=1",one=True)['status']=='excused'
        stats=staff.get('/api/stats').json['students']
        assert all(r['total']==0 for r in stats)
        assert post(staff,'/sessions/1/review',student_id=1,status='late',reason='Updated documentation').status_code==302
        assert next(r for r in staff.get('/api/stats').json['students'] if r['roll_no']=='A')['percentage']==100
        assert post(staff,'/sessions/1/state',action='cancel',reason='Holiday').status_code==302
        assert all(r['total']==0 for r in staff.get('/api/stats').json['students'])
        for path in ['/','/students','/students/profile?roll=A','/sessions','/enroll','/timetable','/courses/1','/take/1','/admin','/admin/recognition','/export/report.csv']:
            assert staff.get(path).status_code==200,path
        assert staff.get('/student-logins').status_code==200
        assert other.get('/student-logins').status_code==403
        # Simulate model outputs to exercise supervised scoring without real volunteers.
        sql("UPDATE students SET encoding=%s,consent_given=1 WHERE id=1",(np.zeros(128).tobytes(),))
        with patch.object(quality.fe,'analyse',return_value=[dict(student_id=1,ear=.3)]):
            for expected,outcome in [('1','correct'),('','false_accept')]:
                trial=post(staff,'/admin/recognition/trials',expected=expected,lighting='Daylight',camera='Test',tolerance='.48',consent='yes').json['id']
                url=f'/admin/recognition/trials/{trial}/frame'
                frame=lambda:staff.post(url,json={'frame':'fixture'},headers={'X-Form-Token':'test-token'})
                assert not frame().json['outcome']
                with patch.object(quality.fe,'analyse',return_value=[dict(student_id=1,ear=.14)]):
                    assert frame().json['outcome']==outcome
        assert post(staff,'/admin/recognition',tolerance='.48').status_code==302
        assert sql('SELECT tolerance FROM recognition_settings',one=True)['tolerance']==.48
        assert other.get('/admin/recognition').status_code==403
        teacher_course = post(other,'/timetable',title='Teacher course')
        assert teacher_course.status_code==302
        teacher_course_id=sql("SELECT id FROM courses WHERE title='Teacher course'",one=True)['id']
        teacher_first=school_now().date()+dt.timedelta(days=2)
        teacher_schedule=dict(action='schedule',first=str(teacher_first),until=str(teacher_first),
                              start='11:00',end='12:00',weekday=[str(teacher_first.weekday())])
        assert post(other,f'/courses/{teacher_course_id}',**teacher_schedule).status_code==302
        assert sql("SELECT COUNT(*) n FROM meetings WHERE course_id=%s",(teacher_course_id,),one=True)['n']==1
        print('Teacher timetable and attendance editing, student read-only portal, isolated schema workflows and calibration passed.')
    finally:
        root_cursor.execute('DROP DATABASE '+database)
        root_cursor.close()
        root.close()
