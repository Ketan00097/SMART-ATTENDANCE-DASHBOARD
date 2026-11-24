CREATE DATABASE IF NOT EXISTS smart_attendance;
USE smart_attendance;
CREATE TABLE users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(50) UNIQUE NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role ENUM('admin','teacher') DEFAULT 'teacher'
);
CREATE TABLE students (
  id INT AUTO_INCREMENT PRIMARY KEY,
  roll_no VARCHAR(30) UNIQUE NOT NULL,
  name VARCHAR(100) NOT NULL,
  department VARCHAR(50),
  email VARCHAR(120),
  encoding BLOB NOT NULL,
  consent_given TINYINT(1) DEFAULT 1,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE class_sessions (
  id INT AUTO_INCREMENT PRIMARY KEY,
  subject VARCHAR(100) NOT NULL,
  session_date DATE NOT NULL,
  start_time DATETIME NOT NULL,
  created_by INT,
  FOREIGN KEY (created_by) REFERENCES users(id)
);
CREATE TABLE attendance (
  id INT AUTO_INCREMENT PRIMARY KEY,
  student_id INT NOT NULL,
  session_id INT NOT NULL,
  marked_at DATETIME NOT NULL,
  status ENUM('present','late') NOT NULL,
  confidence FLOAT,
  UNIQUE KEY one_per_session (student_id, session_id),
  INDEX (session_id),
  FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
  FOREIGN KEY (session_id) REFERENCES class_sessions(id) ON DELETE CASCADE
);
CREATE TABLE audit_log (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT, action VARCHAR(50), detail VARCHAR(255),
  at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);