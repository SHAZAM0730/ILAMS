# ILAMS — Intelligent Library Access & Attendance Management System

An IoT-based, timetable-aware smart library gate control and automated attendance system built with **ESP32**, **MFRC522 RFID**, **SG90 servo single swing gate**, **FC-51 IR sensor**, **Python (Flask)** on PythonAnywhere, and **Firebase Realtime Database**, paired with role-based web portals for **Students**, **Staff**, and **Librarians**.

---

## Live Portal (GitHub Pages)

Once GitHub Pages is enabled for this repository (`Settings → Pages → Deploy from branch → main / root`), opening the repository URL in Chrome automatically redirects from `index.html` to `ILAMS_Portal/login.html`.

---

## Working Principle

Every entry **and** exit requires a strict three-step physical verification:

```text
RFID Card Tap → Gate Opens (Servo 90°) → Physical IR Beam Crossing → Logged in Firebase
```

1. **Card Scan (`POST /scan`)**: The MFRC522 reader sends the card UID to the Flask backend on PythonAnywhere. The backend checks isolated records for **Students**, **Staff**, and **Temporary Visitors**, determines direction (`ENTRY` or `EXIT`), and checks the college timetable (8:45 AM – 4:15 PM).
2. **Gate Actuation**: For authorized cards, the ESP32 swings the single gate open to `90°` and lights the onboard LED.
3. **Strict IR Transit Verification**:
   - **IR Beam Crossed (`LOW`)**: Gate closes immediately (`0°`), and ESP32 sends `POST /entry` with `{"entered": true, "action": "ENTRY" | "EXIT"}`.
   - **No IR Crossing Within 6 Seconds (Timeout)**: Gate auto-closes (`0°`), the LED double-blinks, and the ESP32 **aborts without sending `/entry`**. The backend also rejects any request where `entered` is `false`. No ghost entry or exit is recorded.
4. **Automated Attendance Logic**:
   - **Present**: Student entered during a scheduled library period (or with an approved teacher permission pass) and stayed for the required **50-minute** dwell threshold.
   - **Flagged**: Entered during regular class hours without a permission pass (triggers an SMTP email alert to the class mentor).
   - **Absent**: Period-end evaluation marks unscanned students Absent automatically.
   - **Staff & Visitors**: Logged separately under Staff Access and General Visitor Pass records.

---

## Repository Structure

```text
├── index.html                  # Redirects GitHub Pages root to ILAMS_Portal/login.html
├── .nojekyll                   # Serves static files directly on GitHub Pages
├── flask_app.py                # Flask REST backend API (PythonAnywhere)
├── requirements.txt            # Python dependencies (flask, requests)
├── ILAMS_ESP32/
│   └── ILAMS_ESP32.ino         # ESP32 firmware (RC522 + Servo + FC-51 IR)
└── ILAMS_Portal/
    ├── login.html              # Unified login portal (Student / Staff / Librarian)
    ├── librarian.html          # Live logs, visitor passes, card registry, CSV export
    ├── staff.html              # Class attendance, permission passes, timetable editor
    └── student.html            # Personal visit history, dwell time & CSV export
```

---

## Hardware Wiring (ESP32)

| Module / Pin | ESP32 GPIO | Function |
| :--- | :--- | :--- |
| **RC522 SDA (SS)** | `GPIO 21` | SPI Chip Select |
| **RC522 SCK** | `GPIO 18` | SPI Clock |
| **RC522 MOSI** | `GPIO 23` | SPI MOSI |
| **RC522 MISO** | `GPIO 19` | SPI MISO |
| **RC522 RST** | `GPIO 22` | Module Reset |
| **RC522 VCC / GND** | `3.3V` / `GND` | Power *(do not connect to 5V)* |
| **SG90 Servo Signal** | `GPIO 13` | Single swing gate PWM (`0°` – `90°`) |
| **SG90 VCC / GND** | `5V (VIN)` / `GND` | Servo power |
| **FC-51 IR OUT** | `GPIO 27` | Active-LOW obstacle detection |
| **FC-51 VCC / GND** | `3.3V` or `5V` / `GND` | IR sensor power |
| **Status LED** | `GPIO 2` | Onboard status / cancel indicator |

---

## Setup & Configuration

### 1. Backend (`flask_app.py` on PythonAnywhere)
Install dependencies:
```bash
pip install -r requirements.txt
```
Set these environment variables (or configure them in your PythonAnywhere WSGI file):
- `FIREBASE_URL` — Your Firebase Realtime Database URL
- `GMAIL_ADDRESS` — Sender Gmail address for bunking alerts
- `GMAIL_APP_PASSWORD` — Gmail App Password (16-character)

### 2. ESP32 Firmware (`ILAMS_ESP32/ILAMS_ESP32.ino`)
Update the placeholders before uploading via Arduino IDE:
- `ssid` / `password` — Your WiFi credentials
- `scanURL` / `entryURL` — Your deployed PythonAnywhere `/scan` and `/entry` URLs

### 3. Web Portal (`ILAMS_Portal/`)
- All tables display **newest records first** at the top (Row 1).
- Supports date filtering, class/roll-number search, real-time Firebase sync, and CSV export.

---

## Test Cases

| Case | Action | Expected Result |
| :--- | :--- | :--- |
| **Authorized Entry + IR** | Tap valid card during library hour, cross IR within 6s | Gate opens, closes on IR, entry logged |
| **Authorized Entry, No IR** | Tap valid card, do **not** cross IR for 6s | Gate auto-closes, LED double-blinks, **nothing saved** |
| **Authorized Exit + IR** | Tap card again to exit, cross IR within 6s | Gate opens, closes on IR, exit & dwell time logged |
| **Authorized Exit, No IR** | Tap card again to exit, do **not** cross IR for 6s | Gate auto-closes, **exit cancelled, still marked Inside** |
| **Class-Hour Entry** | Tap student card during lecture hour without pass | Logged as `Flagged` + SMTP email alert sent |
| **Unknown Card** | Tap unregistered RFID card | Gate stays closed, no record created |

---

## Security Note

Never commit real WiFi passwords, Gmail app passwords, or private API keys to a public repository. For production deployments, lock down Firebase Realtime Database rules using Firebase Authentication.
