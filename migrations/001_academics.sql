CREATE TABLE IF NOT EXISTS courses (
  id INT PRIMARY KEY AUTO_INCREMENT,
  title VARCHAR(100) NOT NULL,
  owner_id INT NOT NULL,
  UNIQUE(owner_id,title),
  FOREIGN KEY(owner_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS course_memberships (
  id INT PRIMARY KEY AUTO_INCREMENT,
  course_id INT NOT NULL, student_id INT NOT NULL,
  joined_at DATETIME(6) NOT NULL,
  INDEX(course_id,student_id,joined_at),
  FOREIGN KEY(course_id) REFERENCES courses(id),
  FOREIGN KEY(student_id) REFERENCES students(id)
);
CREATE TABLE IF NOT EXISTS roster_departures (
  membership_id INT PRIMARY KEY, left_at DATETIME(6) NOT NULL,
  FOREIGN KEY(membership_id) REFERENCES course_memberships(id)
);
CREATE OR REPLACE SQL SECURITY INVOKER VIEW course_roster AS
SELECT m.*,d.left_at FROM course_memberships m LEFT JOIN roster_departures d ON d.membership_id=m.id;
CREATE TABLE IF NOT EXISTS meetings (
  session_id INT PRIMARY KEY, course_id INT NOT NULL,
  ends_at DATETIME NOT NULL,
  FOREIGN KEY(session_id) REFERENCES class_sessions(id),
  FOREIGN KEY(course_id) REFERENCES courses(id)
);
CREATE TABLE IF NOT EXISTS meeting_actions (
  session_id INT NOT NULL, action ENUM('close','cancel') NOT NULL,
  actor_id INT NOT NULL, reason VARCHAR(240) NOT NULL, recorded_at DATETIME(6) NOT NULL,
  PRIMARY KEY(session_id,action), FOREIGN KEY(session_id) REFERENCES meetings(session_id),
  FOREIGN KEY(actor_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS student_passwords (
  id INT PRIMARY KEY AUTO_INCREMENT, student_id INT NOT NULL, password_hash VARCHAR(255) NOT NULL,
  INDEX(student_id,id), FOREIGN KEY(student_id) REFERENCES students(id)
);
CREATE OR REPLACE SQL SECURITY INVOKER VIEW student_access AS
SELECT p.student_id,p.password_hash FROM student_passwords p WHERE p.id=(
 SELECT MAX(p2.id) FROM student_passwords p2 WHERE p2.student_id=p.student_id);
CREATE TABLE IF NOT EXISTS attendance_submissions (
  id INT PRIMARY KEY AUTO_INCREMENT, student_id INT NOT NULL, session_id INT NOT NULL,
  requested ENUM('present','late','absent','excused') NOT NULL, message VARCHAR(240) NOT NULL,
  submitted_at DATETIME(6) NOT NULL, INDEX(session_id,student_id),
  FOREIGN KEY(student_id) REFERENCES students(id), FOREIGN KEY(session_id) REFERENCES class_sessions(id)
);
CREATE TABLE IF NOT EXISTS request_decisions (
  request_id INT PRIMARY KEY, decision ENUM('approved','declined') NOT NULL,
  reply VARCHAR(240) NOT NULL, reviewed_by INT NOT NULL, reviewed_at DATETIME(6) NOT NULL,
  FOREIGN KEY(request_id) REFERENCES attendance_submissions(id), FOREIGN KEY(reviewed_by) REFERENCES users(id)
);
CREATE OR REPLACE SQL SECURITY INVOKER VIEW attendance_requests AS
SELECT a.*,COALESCE(d.decision,'pending') decision,d.reply,d.reviewed_by,d.reviewed_at
FROM attendance_submissions a LEFT JOIN request_decisions d ON d.request_id=a.id;
CREATE TABLE IF NOT EXISTS attendance_revisions (
  id INT PRIMARY KEY AUTO_INCREMENT, session_id INT NOT NULL, student_id INT NOT NULL,
  previous_status VARCHAR(12) NOT NULL, new_status ENUM('present','late','absent','excused') NOT NULL,
  reason VARCHAR(240) NOT NULL, actor_id INT NOT NULL, revised_at DATETIME(6) NOT NULL,
  request_id INT UNIQUE, INDEX(session_id,student_id,id),
  FOREIGN KEY(session_id) REFERENCES class_sessions(id), FOREIGN KEY(student_id) REFERENCES students(id),
  FOREIGN KEY(actor_id) REFERENCES users(id), FOREIGN KEY(request_id) REFERENCES attendance_submissions(id)
);
CREATE OR REPLACE SQL SECURITY INVOKER VIEW session_windows AS
SELECT s.*, m.course_id, m.ends_at, cancelled.recorded_at AS cancelled_at, closed.recorded_at AS closed_at,
 LEAST(m.ends_at, s.start_time + INTERVAL 20 MINUTE) AS cutoff,
 CASE WHEN m.session_id IS NULL THEN 'archived'
      WHEN cancelled.recorded_at IS NOT NULL THEN 'cancelled'
      WHEN closed.recorded_at IS NOT NULL THEN 'closed'
      WHEN UTC_TIMESTAMP(6) + INTERVAL 330 MINUTE < s.start_time THEN 'upcoming'
      WHEN UTC_TIMESTAMP(6) + INTERVAL 330 MINUTE < LEAST(m.ends_at,s.start_time + INTERVAL 20 MINUTE) THEN 'open'
      ELSE 'closed' END AS phase
FROM class_sessions s LEFT JOIN meetings m ON m.session_id=s.id
LEFT JOIN meeting_actions closed ON closed.session_id=s.id AND closed.action='close'
LEFT JOIN meeting_actions cancelled ON cancelled.session_id=s.id AND cancelled.action='cancel';
CREATE OR REPLACE SQL SECURITY INVOKER VIEW register_entries AS
SELECT w.id AS session_id,w.course_id,w.subject,w.start_time,w.phase,st.id AS student_id,
 st.roll_no,st.name, a.marked_at,a.status AS original_status,
 COALESCE(v.new_status,a.status,IF(w.phase='closed','absent','pending')) AS status,
 CASE WHEN v.id IS NOT NULL THEN 'Review' WHEN a.id IS NULL THEN NULL
      WHEN a.confidence IS NULL THEN 'Staff' ELSE 'Camera' END AS source
FROM session_windows w
JOIN course_roster r ON r.course_id=w.course_id AND r.joined_at<=w.start_time
 AND (r.left_at IS NULL OR r.left_at>w.start_time)
JOIN students st ON st.id=r.student_id
LEFT JOIN attendance a ON a.session_id=w.id AND a.student_id=st.id
LEFT JOIN attendance_revisions v ON v.id=(SELECT MAX(v2.id) FROM attendance_revisions v2
 WHERE v2.session_id=w.id AND v2.student_id=st.id)
UNION ALL
SELECT w.id,NULL,w.subject,w.start_time,w.phase,st.id,st.roll_no,st.name,
 a.marked_at,a.status,COALESCE(v.new_status,a.status),
 CASE WHEN v.id IS NOT NULL THEN 'Review' WHEN a.confidence IS NULL THEN 'Staff' ELSE 'Camera' END
FROM session_windows w JOIN attendance a ON a.session_id=w.id JOIN students st ON st.id=a.student_id
LEFT JOIN attendance_revisions v ON v.id=(SELECT MAX(v2.id) FROM attendance_revisions v2
 WHERE v2.session_id=w.id AND v2.student_id=st.id)
WHERE w.phase='archived';
CREATE TABLE IF NOT EXISTS recognition_trials (
  id INT PRIMARY KEY AUTO_INCREMENT, actor_id INT NOT NULL, expected_id INT,
  camera VARCHAR(80) NOT NULL, lighting VARCHAR(40) NOT NULL, tolerance DOUBLE NOT NULL,
  started_at DATETIME(6) NOT NULL,
  FOREIGN KEY(actor_id) REFERENCES users(id), FOREIGN KEY(expected_id) REFERENCES students(id)
);
CREATE TABLE IF NOT EXISTS recognition_results (
  trial_id INT PRIMARY KEY, observed_id INT, finished_at DATETIME(6) NOT NULL, elapsed_ms INT NOT NULL,
  outcome ENUM('correct','wrong_identity','missed','false_accept','correct_reject','incomplete') NOT NULL,
  FOREIGN KEY(trial_id) REFERENCES recognition_trials(id), FOREIGN KEY(observed_id) REFERENCES students(id)
);
CREATE TABLE IF NOT EXISTS recognition_calibrations (
  id INT PRIMARY KEY AUTO_INCREMENT, tolerance DOUBLE NOT NULL, changed_by INT, changed_at DATETIME(6),
  FOREIGN KEY(changed_by) REFERENCES users(id)
);
INSERT IGNORE INTO recognition_calibrations(id,tolerance) VALUES(1,0.50);
CREATE OR REPLACE SQL SECURITY INVOKER VIEW recognition_settings AS
SELECT 1 AS id,tolerance FROM recognition_calibrations ORDER BY recognition_calibrations.id DESC LIMIT 1;
