#!/usr/bin/env python3
"""Clear existing database data and populate the official timetable for
Delhi Technical Campus, CSE Sec CD (B.Tech IIIrd Year) Vth Sem,
w.e.f 2026-09-07 until 2026-12-31.
"""
import configparser
import datetime as dt
import os
import mysql.connector
from werkzeug.security import generate_password_hash

# Read admin DB credentials from .venv/mysql-admin.cnf
cfg = configparser.ConfigParser()
cfg.read('.venv/mysql-admin.cnf')
client = cfg['client']
db_kwargs = dict(
    host=client.get('host', '127.0.0.1'),
    port=client.getint('port', 3306),
    user=client['user'],
    password=client.get('password', ''),
    database=os.getenv('DB_NAME', 'smart_attendance'),
    autocommit=False
)

def run():
    conn = mysql.connector.connect(**db_kwargs)
    cur = conn.cursor(dictionary=True)

    print("Backing up student Taksh profile & biometric encoding...")
    cur.execute("SELECT * FROM students WHERE roll_no='24'")
    taksh_student = cur.fetchone()
    taksh_password = None
    if taksh_student:
        cur.execute("SELECT password_hash FROM student_passwords WHERE student_id=%s ORDER BY id DESC LIMIT 1", (taksh_student['id'],))
        pwd_row = cur.fetchone()
        if pwd_row:
            taksh_password = pwd_row['password_hash']
        print(f"Backed up student: {taksh_student['name']} (roll: {taksh_student['roll_no']}, encoding length: {len(taksh_student['encoding'])})")

    # Save existing admin hash if present
    cur.execute("SELECT password_hash FROM users WHERE username='admin'")
    admin_row = cur.fetchone()
    admin_hash = admin_row['password_hash'] if admin_row else generate_password_hash('admin123')

    print("Clearing all data from tables...")
    cur.execute("SET FOREIGN_KEY_CHECKS = 0;")
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='smart_attendance' AND table_type='BASE TABLE'")
    base_tables = [row.get('TABLE_NAME') or row.get('table_name') for row in cur.fetchall()]
    for tbl in base_tables:
        cur.execute(f"TRUNCATE TABLE `{tbl}`;")
    cur.execute("SET FOREIGN_KEY_CHECKS = 1;")
    conn.commit()
    print(f"Truncated {len(base_tables)} base tables successfully.")

    # 1. Insert Users: Admin and Faculty
    print("Creating users...")
    cur.execute("INSERT IGNORE INTO recognition_calibrations(id, tolerance) VALUES(1, 0.50);")
    cur.execute("INSERT INTO users(username, password_hash, role) VALUES(%s, %s, 'admin')", ('admin', admin_hash))
    admin_id = cur.lastrowid

    default_teacher_hash = generate_password_hash('teacher@123')
    faculty_list = [
        ('Ms. Manisha Grover', 'M.G'),
        ('Mr. Upendra Pandey', 'U.P'),
        ('Dr. Yashu Shanker', 'Y.S'),
        ('Ms. Shilpa Khurana', 'S.K'),
        ('Dr. Eirtty Telang', 'E.T'),
        ('Mr. Akash Bhardwaj', 'A.B'),
        ('Ms. Preeti Pandey', 'P.P'),
        ('Ms. Manisha Verma', 'M.V'),
        ('Ms. Anupam Singh', 'A.S')
    ]
    faculty_users = {}
    for name, initials in faculty_list:
        cur.execute("INSERT INTO users(username, password_hash, role) VALUES(%s, %s, 'teacher')", (name, default_teacher_hash))
        faculty_users[initials] = cur.lastrowid

    # 2. Insert Teaching Term
    print("Creating teaching term...")
    cur.execute("""
        INSERT INTO teaching_terms(
            campus, term_name, section_name, credits, home_room, starts_on, ends_on, lunch_start, lunch_end
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s
        )
    """, (
        'DELHI TECHNICAL CAMPUS, Greater Noida',
        'Odd Session 2026-27',
        'CSE Sec CD (B.TECH-IIIrd YEAR)-Vth SEM',
        26,
        'LT-D41[2A41] IVth Floor (BLOCK-D)',
        dt.date(2026, 9, 7),
        dt.date(2026, 12, 31),
        dt.time(13, 20),
        dt.time(14, 0)
    ))
    term_id = cur.lastrowid

    # 3. Insert Courses & Catalog
    print("Creating courses and catalog...")
    courses_def = [
        # (title, owner_id, subject_code, abbr, lab_group, room, initials)
        # Theory
        ('Economics for Engineers', faculty_users['M.G'], 'HS 301', 'ECO', None, 'LT-D41[2A41]', 'M.G'),
        ('Compiler Design', faculty_users['U.P'], 'CIC 303', 'CD', None, 'LT-D41[2A41]', 'U.P'),
        ('Operating Systems', faculty_users['Y.S'], 'CIC 305', 'OS', None, 'LT-D41[2A41]', 'Y.S'),
        ('Computer Networks', faculty_users['S.K'], 'CIC 307', 'CN', None, 'LT-D41[2A41]', 'S.K'),
        ('Software Engineering', faculty_users['E.T'], 'CIC 309', 'SE', None, 'LT-D41[2A41]', 'E.T'),
        ('Design and Analysis of Algorithm', faculty_users['A.B'], 'CIC 311', 'DAA', None, 'LT-D41[2A41]', 'A.B'),
        ('Library', admin_id, None, 'LIBRARY', None, 'LT-D41[2A41]', None),
        ('Mentorship', admin_id, None, 'MENTORSHIP', None, 'LT-D41[2A41]', None),
        # Labs
        ('Compiler Design Lab (G1)', faculty_users['M.V'], 'CIC 351', 'CD LAB', 'G1', 'Lab B22', 'M.V'),
        ('Compiler Design Lab (G2)', faculty_users['M.V'], 'CIC 351', 'CD LAB', 'G2', 'Lab C11', 'M.V'),
        ('Compiler Design Lab (G3)', faculty_users['U.P'], 'CIC 351', 'CD LAB', 'G3', 'Lab B21', 'U.P'),
        ('Operating Systems Lab (G1)', faculty_users['Y.S'], 'CIC 353', 'OS LAB', 'G1', 'Lab D31', 'Y.S'),
        ('Operating Systems Lab (G2)', faculty_users['Y.S'], 'CIC 353', 'OS LAB', 'G2', 'Lab D31', 'Y.S'),
        ('Operating Systems Lab (G3)', faculty_users['Y.S'], 'CIC 353', 'OS LAB', 'G3', 'Lab D31', 'Y.S'),
        ('Computer Networks Lab (G1)', faculty_users['S.K'], 'CIC 355', 'CN LAB', 'G1', 'Lab B23', 'S.K'),
        ('Computer Networks Lab (G2)', faculty_users['S.K'], 'CIC 355', 'CN LAB', 'G2', 'Lab B24', 'S.K'),
        ('Computer Networks Lab (G3)', faculty_users['S.K'], 'CIC 355', 'CN LAB', 'G3', 'Lab B24', 'S.K'),
        ('Software Engineering Lab (G1)', faculty_users['E.T'], 'CIC 357', 'SE LAB', 'G1', 'Lab B23', 'E.T'),
        ('Software Engineering Lab (G2)', faculty_users['E.T'], 'CIC 357', 'SE LAB', 'G2', 'Lab B23', 'E.T'),
        ('Software Engineering Lab (G3)', faculty_users['E.T'], 'CIC 357', 'SE LAB', 'G3', 'Lab B23', 'E.T'),
        ('Design and Analysis of Algorithm Lab (G1)', faculty_users['P.P'], 'CIC 359', 'DAA LAB', 'G1', 'Lab D31', 'P.P'),
        ('Design and Analysis of Algorithm Lab (G2)', faculty_users['P.P'], 'CIC 359', 'DAA LAB', 'G2', 'Lab D31', 'P.P'),
        ('Design and Analysis of Algorithm Lab (G3)', faculty_users['P.P'], 'CIC 359', 'DAA LAB', 'G3', 'Lab C11', 'P.P'),
    ]

    course_ids = {}
    course_owners = {}
    for title, owner, code, abbr, lgroup, room, initials in courses_def:
        cur.execute("INSERT INTO courses(title, owner_id) VALUES(%s, %s)", (title, owner))
        cid = cur.lastrowid
        course_ids[title] = cid
        course_owners[title] = owner
        cur.execute("""
            INSERT INTO timetable_catalog(course_id, term_id, subject_code, abbreviation, lab_group, room, faculty_initials)
            VALUES(%s, %s, %s, %s, %s, %s, %s)
        """, (cid, term_id, code, abbr, lgroup, room, initials))

    # 4. Weekly schedule template
    # Mapping of day_of_week (0=Mon, 1=Tue, 2=Wed, 3=Thu, 4=Fri) to list of (course_title, start_time_str, end_time_str)
    weekly_schedule = {
        0: [ # Monday
            ('Software Engineering Lab (G2)', '09:30', '11:30'),
            ('Design and Analysis of Algorithm Lab (G1)', '09:30', '11:30'),
            ('Computer Networks Lab (G3)', '09:30', '11:30'),
            ('Compiler Design', '11:30', '12:25'),
            ('Design and Analysis of Algorithm', '12:25', '13:20'),
            ('Operating Systems', '14:00', '14:50'),
            ('Computer Networks', '14:50', '15:40'),
            ('Library', '15:40', '16:30'),
        ],
        1: [ # Tuesday
            ('Compiler Design', '09:30', '10:30'),
            ('Operating Systems', '10:30', '11:30'),
            ('Software Engineering', '11:30', '12:25'),
            ('Computer Networks', '12:25', '13:20'),
            ('Software Engineering Lab (G1)', '14:00', '15:40'),
            ('Operating Systems Lab (G2)', '14:00', '15:40'),
            ('Design and Analysis of Algorithm Lab (G3)', '14:00', '15:40'),
            ('Library', '15:40', '16:30'),
        ],
        2: [ # Wednesday
            ('Design and Analysis of Algorithm', '09:30', '10:30'),
            ('Operating Systems', '10:30', '11:30'),
            ('Computer Networks Lab (G2)', '11:30', '13:20'),
            ('Operating Systems Lab (G1)', '11:30', '13:20'),
            ('Compiler Design Lab (G3)', '11:30', '13:20'),
            ('Software Engineering', '14:00', '14:50'),
            ('Economics for Engineers', '14:50', '15:40'),
            ('Mentorship', '15:40', '16:30'),
        ],
        3: [ # Thursday
            ('Computer Networks', '09:30', '10:30'),
            ('Operating Systems', '10:30', '11:30'),
            ('Compiler Design Lab (G1)', '11:30', '13:20'),
            ('Software Engineering Lab (G3)', '11:30', '13:20'),
            ('Design and Analysis of Algorithm Lab (G2)', '11:30', '13:20'),
            ('Design and Analysis of Algorithm', '14:00', '14:50'),
            ('Compiler Design', '14:50', '15:40'),
            ('Library', '15:40', '16:30'),
        ],
        4: [ # Friday
            ('Software Engineering', '09:30', '10:30'),
            ('Computer Networks', '10:30', '11:30'),
            ('Compiler Design Lab (G2)', '11:30', '13:20'),
            ('Computer Networks Lab (G1)', '11:30', '13:20'),
            ('Operating Systems Lab (G3)', '11:30', '13:20'),
            ('Design and Analysis of Algorithm', '14:00', '14:50'),
            ('Economics for Engineers', '14:50', '15:40'),
            ('Library', '15:40', '16:30'),
        ]
    }

    print("Generating term session occurrences from 2026-09-07 to 2026-12-31...")
    cur_date = dt.date(2026, 9, 7)
    end_date = dt.date(2026, 12, 31)
    session_count = 0

    while cur_date <= end_date:
        weekday = cur_date.weekday()
        if weekday in weekly_schedule:
            for course_title, start_str, end_str in weekly_schedule[weekday]:
                cid = course_ids[course_title]
                owner_id = course_owners[course_title]
                start_t = dt.datetime.strptime(start_str, '%H:%M').time()
                end_t = dt.datetime.strptime(end_str, '%H:%M').time()
                start_dt = dt.datetime.combine(cur_date, start_t)
                end_dt = dt.datetime.combine(cur_date, end_t)

                cur.execute("""
                    INSERT INTO class_sessions(subject, session_date, start_time, created_by)
                    VALUES(%s, %s, %s, %s)
                """, (course_title, cur_date, start_dt, owner_id))
                sid = cur.lastrowid

                cur.execute("""
                    INSERT INTO meetings(session_id, course_id, ends_at)
                    VALUES(%s, %s, %s)
                """, (sid, cid, end_dt))
                session_count += 1
        cur_date += dt.timedelta(days=1)

    print(f"Total meetings scheduled: {session_count}")

    # 5. Restore or insert Student Taksh
    if taksh_student:
        print("Restoring student Taksh...")
        cur.execute("""
            INSERT INTO students(id, roll_no, name, department, email, encoding, consent_given, created_at)
            VALUES(%s, %s, %s, %s, %s, %s, %s, %s)
        """, (
            taksh_student['id'],
            taksh_student['roll_no'],
            taksh_student['name'],
            'CSE Sec CD',
            taksh_student['email'] or '',
            taksh_student['encoding'],
            taksh_student['consent_given'],
            taksh_student['created_at'] or dt.datetime(2026, 9, 7, 9, 0)
        ))
        student_id = taksh_student['id']
        if taksh_password:
            cur.execute("INSERT INTO student_passwords(student_id, password_hash) VALUES(%s, %s)", (student_id, taksh_password))

        # Enroll Taksh in all theory courses, Library, Mentorship, and G1 labs
        enrolled_courses = [
            'Economics for Engineers',
            'Compiler Design',
            'Operating Systems',
            'Computer Networks',
            'Software Engineering',
            'Design and Analysis of Algorithm',
            'Library',
            'Mentorship',
            'Compiler Design Lab (G1)',
            'Operating Systems Lab (G1)',
            'Computer Networks Lab (G1)',
            'Software Engineering Lab (G1)',
            'Design and Analysis of Algorithm Lab (G1)'
        ]
        term_start_dt = dt.datetime(2026, 9, 7, 0, 0, 0)
        for cname in enrolled_courses:
            cur.execute("""
                INSERT INTO course_memberships(course_id, student_id, joined_at)
                VALUES(%s, %s, %s)
            """, (course_ids[cname], student_id, term_start_dt))
        print(f"Enrolled Taksh in {len(enrolled_courses)} courses (Theory + G1 Labs).")

    conn.commit()
    conn.close()
    print("Database population completed successfully!")

if __name__ == '__main__':
    run()
