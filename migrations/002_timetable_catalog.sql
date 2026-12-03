CREATE TABLE IF NOT EXISTS teaching_terms (
  id INT PRIMARY KEY AUTO_INCREMENT,
  campus VARCHAR(120) NOT NULL, term_name VARCHAR(80) NOT NULL,
  section_name VARCHAR(100) NOT NULL, credits SMALLINT UNSIGNED NOT NULL,
  home_room VARCHAR(120) NOT NULL, starts_on DATE NOT NULL, ends_on DATE NOT NULL,
  lunch_start TIME NOT NULL, lunch_end TIME NOT NULL
);
CREATE TABLE IF NOT EXISTS timetable_catalog (
  course_id INT PRIMARY KEY, term_id INT NOT NULL,
  subject_code VARCHAR(24), abbreviation VARCHAR(24) NOT NULL, lab_group VARCHAR(8),
  room VARCHAR(120), faculty_initials VARCHAR(20),
  FOREIGN KEY(course_id) REFERENCES courses(id), FOREIGN KEY(term_id) REFERENCES teaching_terms(id)
);
