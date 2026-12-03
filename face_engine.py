"""Face detection, matching and blink-based liveness."""
import base64
import cv2
import numpy as np

try:
    import face_recognition
except ImportError:
    face_recognition = None

from logic import eye_aspect_ratio

TOLERANCE = 0.5          # lower = stricter matching
EAR_CLOSED, EAR_OPEN = 0.21, 0.26
AVAILABLE = face_recognition is not None
UNAVAILABLE_MESSAGE = "Face recognition requires the face-recognition and dlib packages."

def decode(b64):
    data = base64.b64decode(b64.split(",")[-1])
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)

def encode_student(frames):
    """Average the embeddings from several enrollment frames."""
    if not AVAILABLE:
        raise RuntimeError(UNAVAILABLE_MESSAGE)
    encs = []
    for f in frames:
        e = face_recognition.face_encodings(decode(f))
        if len(e) == 1:
            encs.append(e[0])
    return np.mean(encs, axis=0) if encs else None

def analyse(frame_b64, known_ids, known_encs, tolerance=TOLERANCE):
    """Return a list of {student_id, confidence, ear} for each face in the frame."""
    if not AVAILABLE:
        raise RuntimeError(UNAVAILABLE_MESSAGE)
    rgb = decode(frame_b64)
    small = cv2.resize(rgb, (0, 0), fx=0.5, fy=0.5)
    locs = face_recognition.face_locations(small)
    encs = face_recognition.face_encodings(small, locs)
    marks = face_recognition.face_landmarks(small, locs)
    out = []
    for enc, lm in zip(encs, marks):
        ear = (eye_aspect_ratio(lm["left_eye"]) + eye_aspect_ratio(lm["right_eye"])) / 2
        sid, conf = None, 0.0
        if known_encs:
            d = face_recognition.face_distance(known_encs, enc)
            i = int(np.argmin(d))
            distinct = len(d) == 1 or np.partition(d, 1)[1] - d[i] >= 0.04
            if d[i] <= tolerance and distinct:
                sid, conf = known_ids[i], round(1 - float(d[i]), 2)
        out.append({"student_id": sid, "confidence": conf, "ear": ear})
    return out