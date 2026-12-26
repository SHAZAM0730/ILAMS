"""
ILAMS — Intelligent Library Access & Attendance Management System
PythonAnywhere Flask Backend API
File path on PythonAnywhere: /home/YOUR_USERNAME/mysite/flask_app.py
"""

from flask import Flask, request, jsonify
from html import escape
import os
import requests
import smtplib
from email.mime.text import MIMEText
from datetime import datetime, timedelta

app = Flask(__name__)

# ---------- CONFIGURATION ----------
# Set these as environment variables in PythonAnywhere (or replace locally — never commit real secrets!)
FIREBASE_URL = os.environ.get("FIREBASE_URL", "https://YOUR_PROJECT-default-rtdb.asia-southeast1.firebasedatabase.app")
GMAIL_ADDRESS = os.environ.get("GMAIL_ADDRESS", "YOUR_GMAIL_ADDRESS")
GMAIL_APP_PASSWORD = os.environ.get("GMAIL_APP_PASSWORD", "YOUR_GMAIL_APP_PASSWORD")

COLLEGE_START = "08:45"
COLLEGE_END = "16:15"
TIMEOUT = 6   # seconds for Firebase requests

IST_OFFSET = timedelta(hours=5, minutes=30)
MIN_PRESENT_MINUTES = 50.0  # Student must be inside for >= 50 minutes in 1-hour library period


def get_ist_now():
    return datetime.utcnow() + IST_OFFSET


def fb_get(path):
    try:
        r = requests.get(f"{FIREBASE_URL}/{path}.json", timeout=TIMEOUT)
        return r.json()
    except Exception as e:
        print(f"fb_get error for {path}:", e)
        return None


def fb_add_log(record):
    try:
        r = requests.post(f"{FIREBASE_URL}/attendance_logs.json", json=record, timeout=TIMEOUT)
        data = r.json()
        return data.get("name") if data else None
    except Exception as e:
        print("fb_add_log error:", e)
        return None


def fb_patch(path, data):
    try:
        requests.patch(f"{FIREBASE_URL}/{path}.json", json=data, timeout=TIMEOUT)
    except Exception as e:
        print(f"fb_patch error for {path}:", e)


def fb_set(path, data):
    try:
        requests.put(f"{FIREBASE_URL}/{path}.json", json=data, timeout=TIMEOUT)
    except Exception as e:
        print(f"fb_set error for {path}:", e)


def fb_set_attendance(key, value):
    fb_patch(f"attendance_logs/{key}", {"attendance": value, "status": value})


def send_email(to_email, student, when):
    try:
        msg = MIMEText(
            f"Student Name: {student['name']}\n"
            f"Roll Number: {student['roll_number']}\n"
            f"Phone Number: {student.get('phone_number', '')}\n"
            f"Entered the library during class time at {when.strftime('%I:%M %p')}."
        )
        msg['Subject'] = f"ILAMS Library Entry Alert - {student['name']}"
        msg['From'] = GMAIL_ADDRESS
        msg['To'] = to_email
        with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=10) as server:
            server.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
            server.send_message(msg)
    except Exception as e:
        print("send_email error:", e)


def get_period(student, now):
    """Returns (period_type, slot). period_type is 'outside', 'library' or 'class'."""
    current_time = now.strftime("%H:%M")
    if current_time < COLLEGE_START or current_time > COLLEGE_END:
        return "library", "Night Library Access"

    # --- TEACHER PERMISSION PASS CHECK ---
    today_date = now.strftime("%Y-%m-%d")
    passes = fb_get("permission_passes") or {}
    for p in passes.values():
        if (p.get("roll_number", "").upper() == student.get("roll_number", "").upper()
            and p.get("valid_date") == today_date
            and p.get("status") == "Approved"):
            return "library", p.get("slot", "Teacher Permission Pass")

    schedule = fb_get(f"timetable/{student['class_name']}/{now.strftime('%A')}") or {}
    # Check if the day is declared as a holiday by staff
    if any(str(ptype).lower() == "holiday" for ptype in schedule.values()):
        return "outside", "Holiday"

    for slot, ptype in schedule.items():
        if "-" in slot:
            start, end = slot.split("-")
            if start <= current_time <= end:
                return ptype, slot
    return "class", None


def parse_ts(t_val, today_str, fallback_dt=None):
    if not t_val or t_val in ("-", "Inside Library", "Still Inside"):
        return fallback_dt
    s = str(t_val).strip()
    s_time = s.split(" ")[1] if " " in s else s
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(f"{today_str} {s_time}", fmt)
        except Exception:
            pass
    return fallback_dt


def compute_session_dwell_time(entries, exits, slot_str, now_dt):
    """
    Computes total minutes spent inside the library from paired entry and exit timestamp lists.
    Clamps duration to period slot boundaries if slot_str has HH:MM-HH:MM.
    """
    today_str = now_dt.strftime("%Y-%m-%d")
    slot_start_dt = None
    slot_end_dt = None
    if slot_str and "-" in str(slot_str):
        try:
            s_hm, e_hm = str(slot_str).split("-")
            sh, sm = map(int, s_hm.strip().split(":"))
            eh, em = map(int, e_hm.strip().split(":"))
            slot_start_dt = datetime(now_dt.year, now_dt.month, now_dt.day, sh, sm, 0)
            slot_end_dt = datetime(now_dt.year, now_dt.month, now_dt.day, eh, em, 0)
        except Exception:
            pass

    total_seconds = 0.0
    num_pairs = max(len(entries) if entries else 0, len(exits) if exits else 0)

    for i in range(num_pairs):
        in_str = entries[i] if (entries and i < len(entries)) else None
        out_str = exits[i] if (exits and i < len(exits)) else None

        if not in_str:
            continue

        in_dt = parse_ts(in_str, today_str, None)
        if not in_dt:
            continue

        out_dt = parse_ts(out_str, today_str, now_dt)

        eff_in = max(in_dt, slot_start_dt) if slot_start_dt else in_dt
        eff_out = min(out_dt, slot_end_dt) if slot_end_dt else out_dt
        diff = (eff_out - eff_in).total_seconds()
        if diff > 0:
            total_seconds += diff

    return total_seconds / 60.0


def get_assigned_visitor(clean_uid, today):
    """
    Checks if a visitor is currently assigned to this RFID card.
    If assigned, returns their actual visitor details.
    If not assigned, returns None so it defaults to General Visitor.
    """
    # 1. Check dedicated visitor_assignments node
    assign = fb_get(f"visitor_assignments/{clean_uid}")
    if assign and isinstance(assign, dict):
        v_name = assign.get("name")
        if v_name and v_name not in ("General Visitor", "Visitor"):
            return {
                "name": v_name,
                "occupation": assign.get("occupation") or "Visitor",
                "phone_number": assign.get("phone_number") or "",
                "address": assign.get("address") or "",
                "purpose": assign.get("purpose") or "LIBRARY VISIT"
            }

    # 2. Check occupancy allocation
    occ = fb_get(f"occupancy/{clean_uid}") or {}
    v_name = occ.get("visitor_name") or occ.get("name")
    if v_name and v_name not in ("General Visitor", "Visitor"):
        return {
            "name": v_name,
            "occupation": occ.get("occupation") or "Visitor",
            "phone_number": occ.get("phone_number") or "",
            "address": occ.get("address") or "",
            "purpose": occ.get("purpose") or "LIBRARY VISIT"
        }

    # 3. Check visitors registry (where visitor registration stores entries)
    visitors = fb_get("visitors")
    if visitors and isinstance(visitors, dict):
        matched = [
            v for v in visitors.values()
            if isinstance(v, dict) and str(v.get("card_uid", "")).replace(" ", "").upper() == clean_uid
        ]
        if matched:
            matched.sort(key=lambda x: str(x.get("time", "")), reverse=True)
            latest_v = matched[0]
            v_name = latest_v.get("name")
            if v_name and v_name not in ("General Visitor", "Visitor"):
                return {
                    "name": v_name,
                    "occupation": latest_v.get("occupation") or "Visitor",
                    "phone_number": latest_v.get("phone_number") or "",
                    "address": latest_v.get("address") or "",
                    "purpose": latest_v.get("purpose") or "LIBRARY VISIT"
                }

    return None


# ---------- Step 1: Card tapped (/scan) ----------
@app.route('/scan', methods=['POST'])
def scan():
    data = request.get_json(silent=True) or {}
    uid = str(data.get('card_uid', '')).strip().upper()
    if not uid:
        return jsonify({"status": "denied", "reason": "no uid"}), 400

    now = get_ist_now()
    today = now.strftime("%Y-%m-%d")

    clean_uid = uid.replace(" ", "").upper()
    occ = fb_get(f"occupancy/{clean_uid}") or fb_get(f"occupancy/{uid}") or {}
    is_inside = (occ.get("status") == "INSIDE" and occ.get("current_date") == today)
    next_action = "EXIT" if is_inside else "ENTRY"

    # --- A. General Visitor Pass (162D9A69, CEBD7406, or general_pass node) ---
    is_gen_pass = (
        clean_uid in ("CEBD7406", "162D9A69")
        or fb_get(f"general_pass/{clean_uid}") == True
        or fb_get(f"general_pass/{uid}") == True
        or occ.get("user_type") == "Visitor"
        or occ.get("status") == "ALLOCATED"
    )
    if is_gen_pass:
        vis_info = get_assigned_visitor(clean_uid, today)
        v_name = vis_info["name"] if vis_info else "General Visitor"

        return jsonify({
            "status": "open",
            "type": "visitor",
            "name": v_name,
            "action": next_action
        })

    # --- B. Staff RFID Card Check (3 Staff cards: ECE-A, ECE-B, ECE-C) ---
    staff = fb_get(f"staff/{uid}")
    if staff:
        return jsonify({
            "status": "open",
            "type": "staff",
            "name": staff.get("name", "Staff"),
            "action": next_action
        })

    # --- C. Student Card Check ---
    student = fb_get(f"students/{uid}")
    if not student:
        return jsonify({"status": "denied", "reason": "unknown card"})

    # If student is EXITING, always unlock gate so student can leave safely
    if next_action == "EXIT":
        return jsonify({
            "status": "open",
            "type": "student",
            "name": student['name'],
            "action": "EXIT"
        })

    # If student is ENTERING, check schedule
    period, slot = get_period(student, now)
    result = "Present" if period in ("library", "night_access", "outside") else "Flagged"
    return jsonify({
        "status": "open",
        "type": "student",
        "result": result,
        "name": student['name'],
        "action": "ENTRY"
    })


# ---------- Step 2: IR sensor transit result (/entry) ----------
@app.route('/entry', methods=['POST'])
def entry():
    data = request.get_json(silent=True) or {}
    uid = str(data.get('card_uid', '')).strip().upper()
    entered = bool(data.get('entered', False))
    action_req = str(data.get('action', '')).strip().upper()

    now = get_ist_now()
    today = now.strftime("%Y-%m-%d")
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    time_only = now.strftime("%H:%M:%S")

    clean_uid = uid.replace(" ", "").upper()
    if not entered:
        print(f"[SECURITY] Card {clean_uid} tapped, but IR beam was not crossed. Gate auto-closed. Entry cancelled.")
        return jsonify({
            "saved": False,
            "status": "cancelled",
            "reason": "Transit not completed: IR beam was not crossed before gate auto-close timeout.",
            "card_uid": clean_uid,
            "action": action_req or "ENTRY"
        }), 200
    occ = fb_get(f"occupancy/{clean_uid}") or fb_get(f"occupancy/{uid}") or {}
    is_inside = (occ.get("status") == "INSIDE" and occ.get("current_date") == today)
    action = action_req if action_req in ("ENTRY", "EXIT") else ("EXIT" if is_inside else "ENTRY")

    # Record transit status: True if IR sensor confirmed, also records verified card tap
    transit_ok = bool(entered)

    # 1. Visitor Pass
    is_gen_pass = (
        clean_uid in ("CEBD7406", "162D9A69")
        or fb_get(f"general_pass/{clean_uid}") == True
        or fb_get(f"general_pass/{uid}") == True
        or occ.get("user_type") == "Visitor"
        or occ.get("status") == "ALLOCATED"
    )
    if is_gen_pass:
        vis_info = get_assigned_visitor(clean_uid, today)
        if vis_info:
            v_name = vis_info["name"]
            v_occ = vis_info["occupation"]
            v_phone = vis_info["phone_number"]
            v_addr = vis_info["address"]
            v_purp = vis_info["purpose"]
        else:
            v_name = "General Visitor"
            v_occ = "Visitor"
            v_phone = ""
            v_addr = ""
            v_purp = "LIBRARY VISIT"

        active_key = occ.get("active_log_key")

        # Find existing log today if active_key not in occ
        logs_data = fb_get("attendance_logs") or {}
        existing_key = None
        existing_log = None

        if active_key and active_key in logs_data:
            existing_key = active_key
            existing_log = logs_data[active_key]
        else:
            for k, l in logs_data.items():
                if isinstance(l, dict) and l.get("date") == today and l.get("card_uid") in (clean_uid, uid) and occ.get("status") != "ALLOCATED":
                    existing_key = k
                    existing_log = l
                    break

        is_allocated = (occ.get("status") == "ALLOCATED")

        if action == "ENTRY":
            if existing_key and existing_log and not is_allocated:
                # Update existing record: append new entry
                entries = existing_log.get("entries") or [existing_log.get("entry_time")]
                if time_only not in entries:
                    entries.append(time_only)

                patch_data = {
                    "entry_time": ", ".join(entries),
                    "entries": entries,
                    "status": "Inside Library",
                    "time": now_str
                }
                # Upgrade visitor name & occupation if existing record had generic label
                if v_name != "General Visitor":
                    patch_data["name"] = v_name
                    patch_data["class_name"] = v_occ
                    patch_data["occupation"] = v_occ

                fb_patch(f"attendance_logs/{existing_key}", patch_data)
                fb_patch(f"occupancy/{clean_uid}", {
                    "status": "INSIDE",
                    "last_action": "ENTRY",
                    "active_log_key": existing_key,
                    "entry_time": time_only,
                    "name": v_name,
                    "visitor_name": v_name,
                    "occupation": v_occ,
                    "current_date": today
                })
                if clean_uid != uid:
                    fb_patch(f"occupancy/{uid}", {"status": "INSIDE", "active_log_key": existing_key})
                return jsonify({"saved": True, "action": "ENTRY", "type": "visitor", "name": v_name})
            else:
                # Create initial single visitor record with actual visitor details
                rec = {
                    "name": v_name,
                    "roll_number": "VISITOR",
                    "class_name": v_occ,
                    "user_type": "Visitor",
                    "occupation": v_occ,
                    "phone_number": v_phone,
                    "address": v_addr,
                    "purpose": v_purp,
                    "date": today,
                    "time": now_str,
                    "slot": "General Visitor Pass",
                    "entry_time": time_only,
                    "exit_time": "-",
                    "entries": [time_only],
                    "exits": [],
                    "tapped": True,
                    "entry": True,
                    "card_uid": clean_uid,
                    "attendance": "Present",
                    "status": "Inside Library"
                }
                new_key = fb_add_log(rec)
                fb_patch(f"occupancy/{clean_uid}", {
                    "status": "INSIDE",
                    "card_uid": clean_uid,
                    "name": v_name,
                    "visitor_name": v_name,
                    "roll_number": "VISITOR",
                    "class_name": v_occ,
                    "user_type": "Visitor",
                    "occupation": v_occ,
                    "phone_number": v_phone,
                    "address": v_addr,
                    "purpose": v_purp,
                    "current_date": today,
                    "current_slot": "General Visitor Pass",
                    "entry_time": time_only,
                    "active_log_key": new_key
                })
                if clean_uid != uid:
                    fb_patch(f"occupancy/{uid}", {"status": "INSIDE", "active_log_key": new_key})
                return jsonify({"saved": True, "action": "ENTRY", "type": "visitor", "name": v_name})

        else:
            # action == "EXIT"
            # Update the SAME existing record with exit time!
            if existing_key and existing_log:
                entries = existing_log.get("entries") or [existing_log.get("entry_time") or time_only]
                exits = existing_log.get("exits") or []
                if time_only not in exits:
                    exits.append(time_only)
                time_spent = compute_session_dwell_time(entries, exits, "General Visitor Pass", now)
                exit_patch = {
                    "exit_time": ", ".join(exits),
                    "exits": exits,
                    "status": "Completed",
                    "attendance": "Present",
                    "time_spent_min": round(time_spent, 1),
                    "time": now_str
                }
                if v_name != "General Visitor":
                    exit_patch["name"] = v_name
                    exit_patch["class_name"] = v_occ
                    exit_patch["occupation"] = v_occ
                fb_patch(f"attendance_logs/{existing_key}", exit_patch)

            fb_patch(f"occupancy/{clean_uid}", {
                "status": "OUTSIDE",
                "last_action": "EXIT",
                "exit_time": time_only
            })
            if clean_uid != uid:
                fb_patch(f"occupancy/{uid}", {"status": "OUTSIDE", "last_action": "EXIT"})
            return jsonify({"saved": True, "action": "EXIT", "type": "visitor", "name": v_name})

    # 2. Staff
    staff = fb_get(f"staff/{uid}")
    if staff:
        s_id = staff.get("staff_id", "STAFF")
        logs_data = fb_get("attendance_logs") or {}
        existing_key = None
        existing_log = None
        for k, l in logs_data.items():
            if isinstance(l, dict) and l.get("date") == today and l.get("roll_number") == s_id:
                existing_key = k
                existing_log = l
                break

        if action == "ENTRY":
            if existing_key and existing_log:
                entries = existing_log.get("entries") or [existing_log.get("entry_time")]
                if time_only not in entries:
                    entries.append(time_only)
                fb_patch(f"attendance_logs/{existing_key}", {
                    "entry_time": ", ".join(entries),
                    "entries": entries,
                    "time": now_str
                })
                fb_patch(f"occupancy/{uid}", {"status": "INSIDE", "active_log_key": existing_key})
            else:
                rec = {
                    "name": staff.get("name", "Staff Member"),
                    "roll_number": s_id,
                    "class_name": staff.get("class_name", "Staff"),
                    "user_type": "Staff",
                    "date": today,
                    "time": now_str,
                    "slot": "Staff Access",
                    "entry_time": time_only,
                    "exit_time": "-",
                    "entries": [time_only],
                    "exits": [],
                    "tapped": True,
                    "entry": True,
                    "card_uid": uid,
                    "attendance": "Present",
                    "status": "Present",
                    "time_spent_min": 0
                }
                new_key = fb_add_log(rec)
                fb_set(f"occupancy/{uid}", {
                    "status": "INSIDE",
                    "card_uid": uid,
                    "name": staff.get("name"),
                    "roll_number": s_id,
                    "current_date": today,
                    "active_log_key": new_key
                })
            return jsonify({"saved": True, "action": "ENTRY", "type": "staff"})
        else:
            # EXIT
            if existing_key and existing_log:
                entries = existing_log.get("entries") or [existing_log.get("entry_time") or time_only]
                exits = existing_log.get("exits") or []
                if time_only not in exits:
                    exits.append(time_only)
                time_spent = compute_session_dwell_time(entries, exits, "Staff Access", now)
                fb_patch(f"attendance_logs/{existing_key}", {
                    "exit_time": ", ".join(exits),
                    "exits": exits,
                    "time_spent_min": round(time_spent, 1),
                    "time": now_str
                })
            fb_patch(f"occupancy/{uid}", {"status": "OUTSIDE", "last_action": "EXIT"})
            return jsonify({"saved": True, "action": "EXIT", "type": "staff"})

    # 3. Student
    student = fb_get(f"students/{uid}")
    if not student:
        return jsonify({"saved": False, "reason": "unknown card"}), 404

    period, slot = get_period(student, now)
    effective_slot = slot or "Outside College Hours"

    logs_data = fb_get("attendance_logs") or {}
    existing_key = None
    existing_log = None
    active_key = occ.get("active_log_key")
    if active_key and active_key in logs_data:
        existing_key = active_key
        existing_log = logs_data[active_key]
        if existing_log.get("slot"):
            effective_slot = existing_log.get("slot")
    else:
        for k, l in logs_data.items():
            if isinstance(l, dict) and l.get("date") == today and l.get("roll_number") == student['roll_number'] and (l.get("slot") == effective_slot or l.get("slot") == slot):
                existing_key = k
                existing_log = l
                break

    if action == "ENTRY":
        if period == "class":
            att = "Flagged"
            advisor = fb_get(f"advisors/{student['class_name']}")
            if advisor and advisor.get('email'):
                try:
                    send_email(advisor['email'], student, now)
                except Exception as e:
                    print("Email failed:", e)
        else:
            att = "Inside Library"

        if existing_key and existing_log:
            # Update EXISTING single row (re-entry)
            entries = existing_log.get("entries") or [existing_log.get("entry_time")]
            if time_only not in entries:
                entries.append(time_only)

            current_att = "Flagged" if (existing_log.get("status") == "Flagged" or existing_log.get("attendance") == "Flagged" or period == "class") else "Inside Library"
            fb_patch(f"attendance_logs/{existing_key}", {
                "entry_time": ", ".join(entries),
                "entries": entries,
                "attendance": current_att,
                "status": current_att,
                "time": now_str
            })
            fb_patch(f"occupancy/{uid}", {
                "status": "INSIDE",
                "last_action": "ENTRY",
                "active_log_key": existing_key,
                "entry_time": time_only,
                "current_date": today
            })
            return jsonify({"saved": True, "action": "ENTRY", "attendance": current_att})
        else:
            # Create the SINGLE record for this student for this slot today
            rec = {
                "name": student['name'],
                "roll_number": student['roll_number'],
                "class_name": student['class_name'],
                "user_type": "Student",
                "date": today,
                "time": now_str,
                "slot": effective_slot,
                "entry_time": time_only,
                "exit_time": "-",
                "entries": [time_only],
                "exits": [],
                "tapped": True,
                "entry": True,
                "card_uid": uid,
                "attendance": att,
                "status": att,
                "time_spent_min": 0
            }
            new_key = fb_add_log(rec)
            fb_set(f"occupancy/{uid}", {
                "status": "INSIDE",
                "card_uid": uid,
                "name": student['name'],
                "roll_number": student['roll_number'],
                "class_name": student['class_name'],
                "current_date": today,
                "current_slot": effective_slot,
                "entry_time": time_only,
                "active_log_key": new_key
            })
            return jsonify({"saved": True, "action": "ENTRY", "attendance": att})

    else:
        # action == "EXIT"
        # Update the SAME existing record with exit time!
        if existing_key and existing_log:
            entries = existing_log.get("entries") or [existing_log.get("entry_time") or time_only]
            exits = existing_log.get("exits") or []
            if time_only not in exits:
                exits.append(time_only)

            time_spent = compute_session_dwell_time(entries, exits, effective_slot, now)
            if period == "class" or existing_log.get("status") == "Flagged" or existing_log.get("attendance") == "Flagged":
                att = "Flagged"
            else:
                # Strict 50-minute rule: must have >= 50.0 cumulative minutes inside during the period!
                att = "Present" if time_spent >= MIN_PRESENT_MINUTES else "Absent"

            fb_patch(f"attendance_logs/{existing_key}", {
                "exit_time": ", ".join(exits),
                "exits": exits,
                "attendance": att,
                "status": att,
                "time_spent_min": round(time_spent, 1),
                "time": now_str
            })
        else:
            att = "Absent"
            time_spent = 0

        fb_patch(f"occupancy/{uid}", {
            "status": "OUTSIDE",
            "last_action": "EXIT",
            "exit_time": time_only
        })
        return jsonify({
            "saved": True,
            "action": "EXIT",
            "attendance": att,
            "time_spent_min": round(time_spent, 1)
        })


# ---------- Step 3: Close ended library periods (Evaluate 50-minute rule / Mark Absent) ----------
def close_ended_library_periods():
    now = get_ist_now()
    today = now.strftime("%Y-%m-%d")
    day_name = now.strftime("%A")
    current_time = now.strftime("%H:%M")

    timetable = fb_get("timetable") or {}
    students = fb_get("students") or {}
    logs_dict = fb_get("attendance_logs") or {}
    today_logs = [(k, l) for k, l in logs_dict.items() if isinstance(l, dict) and l.get("date") == today]
    passes = list((fb_get("permission_passes") or {}).values())
    today_passes = [p for p in passes if p.get("valid_date") == today and p.get("status") == "Approved"]

    added = 0
    for class_name, days in timetable.items():
        slots = (days or {}).get(day_name) or {}
        if any(str(ptype).lower() == "holiday" for ptype in slots.values()):
            continue
        for slot, ptype in slots.items():
            if ptype != "library":
                continue
            start, end = slot.split("-")
            if end >= current_time:
                continue

            for s in students.values():
                if s.get("class_name") != class_name:
                    continue
                s_roll = s["roll_number"].upper()
                mine = [(k, l) for k, l in today_logs
                        if str(l.get("roll_number", "")).upper() == s_roll
                        and (l.get("slot") == slot or start <= str(l.get("time", ""))[11:16] <= end)]

                flagged_today = any(l.get("attendance") == "Flagged" for _, l in mine)
                has_pass = any(p.get("roll_number", "").upper() == s_roll and (p.get("slot") == slot or p.get("slot") == "Full Day Pass") for p in today_passes)
                
                if flagged_today:
                    continue

                if len(mine) == 0:
                    if has_pass:
                        continue
                    # Student never showed up at all -> Mark Absent
                    fb_add_log({
                        "name": s["name"],
                        "roll_number": s["roll_number"],
                        "class_name": class_name,
                        "date": today,
                        "time": f"{today} {end}:00",
                        "slot": slot,
                        "entry_time": "-",
                        "exit_time": "-",
                        "entries": [],
                        "exits": [],
                        "tapped": False,
                        "entry": False,
                        "attendance": "Absent",
                        "status": "Absent",
                        "time_spent_min": 0
                    })
                    added += 1
                else:
                    # Student visited during this period -> Check 50-minute rule!
                    k, l = mine[0]
                    entries = l.get("entries") or [l.get("entry_time")]
                    exits = l.get("exits") or []
                    # If still open, clamp exit to slot end
                    if len(entries) > len(exits):
                        exits.append(f"{end}:00")

                    time_spent = compute_session_dwell_time(entries, exits, slot, now)
                    att = "Present" if time_spent >= MIN_PRESENT_MINUTES else "Absent"
                    fb_patch(f"attendance_logs/{k}", {
                        "exit_time": ", ".join(exits),
                        "exits": exits,
                        "attendance": att,
                        "status": att,
                        "time_spent_min": round(time_spent, 1)
                    })

    return added


@app.route('/close_periods')
def close_periods():
    n = close_ended_library_periods()
    return f"Done. {n} Absent record(s) evaluated."


@app.route('/attendance')
def attendance_page():
    date = request.args.get("date", "").strip()
    roll = request.args.get("roll", "").strip().upper()
    cls = request.args.get("class", "").strip().upper()

    logs = list((fb_get("attendance_logs") or {}).values())
    if date:
        logs = [l for l in logs if l.get("date") == date]
    if roll:
        logs = [l for l in logs if roll in str(l.get("roll_number", "")).upper()]
    if cls:
        logs = [l for l in logs if str(l.get("class_name", "")).upper() == cls]
    logs.sort(key=lambda l: str(l.get("time", "")), reverse=True)

    rows = ""
    for l in logs:
        att = str(l.get("attendance") or l.get("status") or "")
        rows += (
            f"<tr><td>{escape(str(l.get('name', '')))}</td>"
            f"<td>{escape(str(l.get('roll_number', '')))}</td>"
            f"<td>{escape(str(l.get('class_name', '')))}</td>"
            f"<td>{escape(str(l.get('date', '')))}</td>"
            f"<td>{escape(str(l.get('slot', '')))}</td>"
            f"<td>{escape(str(l.get('entry_time', '-')))}</td>"
            f"<td>{escape(str(l.get('exit_time', '-')))}</td>"
            f"<td class=\"{escape(att.replace(' ', ''))}\"><b>{escape(att)}</b></td></tr>"
        )

    return f"<h2>ILAMS - Attendance</h2><table><tr><th>Name</th><th>Roll No</th><th>Class</th><th>Date</th><th>Period</th><th>Entry Time</th><th>Exit Time</th><th>Attendance</th></tr>{rows}</table>"


@app.route('/')
def home():
    return "ILAMS backend is running."
