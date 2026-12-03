# Rollcall · Smart Attendance Dashboard

Rollcall is an enterprise-grade academic attendance management system built with **Flask**, **MySQL 8**, **OpenCV**, and **face-recognition** (dlib). It integrates live facial recognition with blink-based anti-spoofing liveness detection, automatic timetable scheduling with instructor conflict prevention, time-bound attendance registers evaluated in India Standard Time (IST), and a private self-service student portal.

---

## Table of Contents

- [Key Features](#key-features)
- [System Architecture](#system-architecture)
- [Prerequisites](#prerequisites)
  - [macOS](#macos)
  - [Ubuntu / Debian](#ubuntu--debian)
  - [Windows (WSL2)](#windows-wsl2)
- [Step-by-Step Installation](#step-by-step-installation)
  - [1. Clone Repository & Set Up Virtual Environment](#1-clone-repository--set-up-virtual-environment)
  - [2. Install Dependencies](#2-install-dependencies)
  - [3. Configure MySQL Database](#3-configure-mysql-database)
  - [4. Apply Database Migrations](#4-apply-database-migrations)
  - [5. Environment Variables Configuration](#5-environment-variables-configuration)
  - [6. Seed Data & Create Administrator](#6-seed-data--create-administrator)
- [Running the Application](#running-the-application)
- [User Roles & Workflows](#user-roles--workflows)
  - [Administrator Portal](#administrator-portal)
  - [Teacher / Instructor Portal](#teacher--instructor-portal)
  - [Student Self-Service Portal](#student-self-service-portal)
  - [Face Recognition Benchmark Station](#face-recognition-benchmark-station)
- [Academic Rules & Business Logic](#academic-rules--business-logic)
- [Testing & Quality Assurance](#testing--quality-assurance)
- [Troubleshooting & FAQs](#troubleshooting--faqs)

---

## Key Features

- **Biometric Face Recognition**: Real-time 128-dimensional facial embedding extraction and Euclidean distance matching with distinctiveness margin checks.
- **Anti-Spoofing Liveness Detection**: Computes Eye Aspect Ratio (EAR) across facial landmarks in real time, requiring students to blink naturally before attendance is recorded.
- **Academic Timetable & Conflict Engine**: Manages teaching terms, rooms, parallel lab batches (G1, G2, G3), and automatically prevents double-booking instructors across overlapping classes.
- **Strict Time-Bound Registers**: Sessions open and close automatically based on IST (`Asia/Kolkata`):
  - Normal check-ins: First 20 minutes of class or until scheduled end (whichever is earlier).
  - Late check-ins: Check-ins between minute 10 and minute 20 are automatically marked `late`.
- **Database-Level Advisory Locking**: Uses MySQL `GET_LOCK` to serialize concurrent check-ins, early register closures, and review decisions without race conditions.
- **Non-Destructive Audit Trail**: Original camera scans are preserved permanently; corrections and excused absences are recorded as revisions with logged justifications.
- **Private Student Portal**: Students sign in with their roll number to track attendance percentages against the 75% threshold and submit formal dispute appeals.

---

## System Architecture

```
├── app.py                     # Application entry point, core routes, authentication, sessions
├── academics.py               # Blueprint: timetables, courses, rosters, admin & student portals
├── quality.py                 # Blueprint: facial recognition benchmark & calibration station
├── core.py                    # Database connection, MySQL advisory locking, IST time helpers
├── face_engine.py             # OpenCV/dlib frame decoding, embedding averaging, multi-face analysis
├── logic.py                   # Pure mathematical functions (EAR calculation, status rules, risk flag)
├── schema.sql                 # Base MySQL database schema
├── migrations/
│   ├── 001_academics.sql      # Courses, meetings, revisions, recognition trials, and SQL views
│   └── 002_timetable_catalog.sql # Teaching terms and timetable catalog
├── data/
│   └── dtc_cse_cd_odd_2026.json # Official timetable structure & metadata
├── scripts/
│   └── populate_timetable.py  # Database initialization & timetable generator script
├── templates/                 # Jinja2 HTML templates
├── static/                    # CSS stylesheets and UI assets
└── tests/
    └── test_academic_workflows.py # Integration test suite using isolated MySQL schemas
```

---

## Prerequisites

Before starting, ensure you have:
- **Python 3.10+** (tested up to Python 3.12)
- **MySQL Server 8.0+**
- **C++ Compiler & CMake** (required to compile `dlib` if a pre-built wheel is unavailable)
- **A working webcam** (for live facial recognition and face enrollment)

### macOS
Install dependencies via Homebrew:
```bash
brew install cmake pkg-config
brew install mysql
brew services start mysql
```

### Ubuntu / Debian
Install native build tools and development libraries:
```bash
sudo apt update
sudo apt install -y python3-dev python3-venv build-essential cmake pkg-config \
                    libopenblas-dev liblapack-dev libx11-dev libgtk-3-dev \
                    mysql-server libmysqlclient-dev
sudo systemctl start mysql
```

### Windows (WSL2)
Because `dlib` and native compilers can be challenging to configure natively on Windows, running under **WSL2 (Ubuntu 22.04 or 24.04)** is strongly recommended. Follow the Ubuntu/Debian instructions inside your WSL terminal.

---

## Step-by-Step Installation

### 1. Clone Repository & Set Up Virtual Environment

```bash
git clone https://github.com/your-username/smart-attendance-dashboard.git
cd smart-attendance-dashboard

# Create Python virtual environment
python3 -m venv .venv

# Activate virtual environment
# On macOS / Linux:
source .venv/bin/activate
# On Windows (cmd):
# .venv\Scripts\activate.bat
```

### 2. Install Dependencies

```bash
pip install --upgrade pip setuptools wheel
pip install -r requirements.txt
```

> **Note on `face-recognition`:** If `pip` takes several minutes on `dlib`, it is compiling from source. Ensure CMake is installed and accessible in your system `PATH`.

---

### 3. Configure MySQL Database

Log into MySQL as root (or an administrative user):

```bash
mysql -u root -p
```

Execute the following commands to create the database and dedicated application user:

```sql
CREATE DATABASE IF NOT EXISTS smart_attendance;

-- Create an application user
CREATE USER IF NOT EXISTS 'attendance_local'@'127.0.0.1' IDENTIFIED BY 'YourSecurePasswordHere';

-- Grant permissions (SELECT and INSERT are used by the app at runtime)
GRANT SELECT, INSERT ON smart_attendance.* TO 'attendance_local'@'127.0.0.1';
FLUSH PRIVILEGES;

EXIT;
```

---

### 4. Apply Database Migrations

Apply the base schema and all migrations in order using your MySQL administrator account:

```bash
# 1. Base tables
mysql -u root -p smart_attendance < schema.sql

# 2. Academic structures and views
mysql -u root -p smart_attendance < migrations/001_academics.sql

# 3. Timetable catalog and term structures
mysql -u root -p smart_attendance < migrations/002_timetable_catalog.sql
```

For a fresh, empty database, the data-free combined schema is also available as
[`smart_attendance_dump.schema.sql`](./smart_attendance_dump.schema.sql). It contains no student records, password hashes, or biometric values. Create/select the database first, then apply it with:

```bash
mysql -u root -p smart_attendance < smart_attendance_dump.schema.sql
```

---

### 5. Environment Variables Configuration

Copy the example environment configuration file:

```bash
cp .env.example .env
```

Open `.env` in a text editor and fill in your database credentials:

```dotenv
DB_HOST=127.0.0.1
DB_PORT=3306
DB_USER=attendance_local
DB_PASS=YourSecurePasswordHere
DB_NAME=smart_attendance
SECRET_KEY=generate_a_random_secure_secret_key_here
```

To generate a secure `SECRET_KEY`, you can run:
```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

---

### 6. Seed Data & Create Administrator

You have two options to initialize the data:

#### Option A: Seed the Complete Timetable (Recommended)
To automatically load the Delhi Technical Campus (CSE Sec CD) timetable, course catalog, teacher accounts, and meetings for the term:

1. Create a MySQL admin client config file (e.g. `.venv/mysql-admin.cnf`):
   ```ini
   [client]
   host=127.0.0.1
   port=3306
   user=root
   password=YourRootPassword
   ```
2. Run the seeding script:
   ```bash
   python scripts/populate_timetable.py
   ```
   *This seeds the term, creates all 23 course/lab records, schedules 670+ class meetings up to 31 December 2026, initializes calibration thresholds, and creates teacher accounts (`teacher@123`).*

#### Option B: Manual Administrator Setup
If starting completely blank without sample data:

```bash
flask --app app create-admin admin YourAdminPassword
```

---

## Running the Application

Ensure your virtual environment is active, then launch the Flask server:

```bash
flask --app app run --port 5001
```

Or run directly with Python:
```bash
python -m flask --app app run --port 5001
```

Open your browser and navigate to:
```
http://127.0.0.1:5001
```

Sign in with your administrator or teacher credentials.

---

## User Roles & Workflows

### Administrator Portal
- **Dashboard (`/`)**: View weekly attendance activity trends, check-ins vs sessions, and attendance metrics.
- **Admin Portal (`/admin`)**: Create teacher accounts and view pending student attendance appeals across all classes.
- **Student Enrollment (`/enroll`)**: Enroll students via camera frames (averages 128-d embeddings for accuracy) or through staff mode without a webcam.
- **Student Logins (`/student-logins`)**: Set or reset initial student portal passwords; students sign in with their roll number and can change their password in the portal.
- **Student Profile (`/students`)**: View attendance and download biometric backups.
- **CSV Export (`/export/report.csv`)**: Export department-wide attendance records.

### Teacher / Instructor Portal
- **Timetable (`/timetable`)**: Visual weekly timetable view showing active, upcoming, and closed registers.
- **Course Rosters (`/courses/<cid>`)**: Add or remove students from course rosters individually or in bulk.
- **Live Class Register (`/take/<sid>`)**:
  - **Camera Recognition**: Starts webcam scanner. Detects face, validates blink liveness, and logs attendance.
  - **Staff Check-In**: Manually mark students `present` or `late` with a mandatory reason.
  - **Class Controls**: Close the register early or cancel a class session.
  - **Review Register**: For closed sessions, review absent students and record reasoned revisions.

### Student Self-Service Portal
- **Login (`/student/login`)**: Sign in using Roll Number and the administrator-issued temporary password.
- **Student Portal (`/student`)**:
  - Live calculation of attendance percentage across all enrolled courses against the 75% threshold.
  - View current and past attendance statuses (`Present`, `Late`, `Absent`, `Excused`); students cannot edit attendance.
  - **Change Password**: Students can update their own portal password from Login settings; their roll number remains their login ID.

### Face Recognition Benchmark Station
Accessible to administrators at `/admin/recognition`:
- Supervised test-bench to evaluate match precision without affecting student attendance records.
- Run trials with enrolled identities or unknown volunteers under varying cameras and lighting conditions.
- Compare missed matches, wrong identities, false accepts, and median latency to calibrate optimal distance thresholds.

---

## Academic Rules & Business Logic

1. **Roster Eligibility**: A student must have joined the course roster *before or at* the scheduled class start time (`joined_at <= start_time` and `left_at IS NULL`).
2. **Attendance Cutoff**: The attendance window is open for the first **20 minutes** of class or until scheduled end (whichever is earlier).
3. **Late Check-in**:
   - $\le 10$ minutes from class start: **Present**
   - $> 10$ minutes and $< 20$ minutes: **Late**
   - $\ge 20$ minutes: Register locks automatically; unmarked students are categorized as **Absent**.
4. **Calculations**: Cancelled classes and excused revisions are excluded from denominator totals, keeping attendance percentages fair and accurate.

---

## Testing & Quality Assurance

The integration test suite runs against an isolated, dynamically generated MySQL database and tears it down upon completion.

1. Create a MySQL client option file (e.g. `test-mysql.cnf`):
   ```ini
   [client]
   host=127.0.0.1
   port=3306
   user=root
   password=YourRootPassword
   ```
2. Run pytest pointing to the configuration file:
   ```bash
   ROLLCALL_TEST_MYSQL_CONFIG=test-mysql.cnf python -m pytest tests
   ```

---

## Troubleshooting & FAQs

#### 1. "Camera unavailable. Allow camera access, then retry."
- Modern browsers require **HTTPS** or **`localhost` / `127.0.0.1`** to access `navigator.mediaDevices.getUserMedia()`. If testing from another device on your local network, set up an SSL certificate or port-forwarding.
- Ensure your browser has OS permissions to access your camera (e.g. System Settings > Privacy & Security > Camera on macOS).

#### 2. "Recognition is unavailable. Check your connection or reload..."
- This occurs if `/api/recognize/<sid>` encounters an error. Verify that `recognition_calibrations` is populated with a baseline row:
  ```sql
  INSERT IGNORE INTO recognition_calibrations(id, tolerance) VALUES(1, 0.50);
  ```
- Check server logs (`.venv/attendance.log` or console output) for any specific stack traces.

#### 3. `dlib` installation fails during `pip install`
- Ensure `cmake` and a C++ compiler (`gcc`/`clang`) are installed.
- On macOS, run `xcode-select --install` and `brew install cmake`.
- On Ubuntu, run `sudo apt install build-essential cmake`.
- Without `face-recognition`/`dlib`, the dashboard still runs with staff check-in; camera enrollment, scanning, and recognition trials are unavailable.

#### 4. Timezone Mismatches
- All session windows and check-in cutoffs are evaluated in **India Standard Time (IST, UTC+5:30)**.
- If your system clock is off, MySQL's UTC clock or session calculations may miscalculate the active window. Ensure your system time is synchronized with network time (NTP).

---

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
