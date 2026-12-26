#include <SPI.h>
#include <MFRC522.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ESP32Servo.h>

// ---------------- CONFIGURATION & HARDWARE CONSTANTS ----------------
#define GATE_OPEN_MS      6000       // Maximum gate approach timeout (milliseconds)

// WiFi Network Credentials (replace with your own network before flashing)
const char* ssid     = "YOUR_WIFI_SSID";     // WiFi Network SSID
const char* password = "YOUR_WIFI_PASSWORD"; // WiFi Network Password

// Central Cloud Server Endpoints (replace with your PythonAnywhere URL)
const char* scanURL  = "https://YOUR_USERNAME.pythonanywhere.com/scan";
const char* entryURL = "https://YOUR_USERNAME.pythonanywhere.com/entry";

// Hardware Pin Definitions
#define SS_PIN       21              // RC522 SPI SDA/SS
#define RST_PIN      22              // RC522 Reset
#define SERVO_PIN    13              // SG90 Servo Signal
#define IR_PIN       27              // FC-51 IR Sensor Output
#define LED_PIN      2               // Status Indicator LED
#define IR_DETECTED  LOW             // Active-low output when obstacle is detected
// -------------------------------------------------------------------

MFRC522 rfid(SS_PIN, RST_PIN);
Servo doorServo;

// --- WiFi Connection Manager with Auto-Reconnect ---
void connectWiFi() {
  Serial.print("[WIFI] Connecting to network: ");
  Serial.println(ssid);
  
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);

  WiFi.onEvent([](WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
      Serial.print("[WIFI] Disconnected. Reason: ");
      Serial.println(info.wifi_sta_disconnected.reason);
    } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
      Serial.print("[WIFI] Connected. IP Address: ");
      Serial.println(WiFi.localIP());
    }
  });

  WiFi.begin(ssid, password);

  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 25) {
    delay(400);
    Serial.print(".");
    attempts++;
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\n[WIFI] Connection Established.");
  } else {
    Serial.println("\n[WIFI] Connection pending. Reconnecting in background.");
  }
}

// --- Universal HTTP/HTTPS POST Helper with Dual Protocol Support ---
int postJSON(const char* url, const String& body, String& reply) {
  HTTPClient http;
  bool isHttps = (strncmp(url, "https", 5) == 0);
  int code = -1;

  if (isHttps) {
    WiFiClientSecure secureClient;
    secureClient.setInsecure(); // Bypass CA verification for embedded client
    if (!http.begin(secureClient, url)) {
      Serial.print("[HTTP] Secure connection failed for URL: ");
      Serial.println(url);
      return -1;
    }
    http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
    http.setTimeout(7000);
    http.addHeader("Content-Type", "application/json");
    code = http.POST(body);
    reply = (code > 0) ? http.getString() : "";
    http.end();
  } else {
    WiFiClient standardClient;
    if (!http.begin(standardClient, url)) {
      Serial.print("[HTTP] Standard connection failed for URL: ");
      Serial.println(url);
      return -1;
    }
    http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
    http.setTimeout(5000);
    http.addHeader("Content-Type", "application/json");
    code = http.POST(body);
    reply = (code > 0) ? http.getString() : "";
    http.end();
  }
  return code;
}

// --- Servo & Gate Control ---
void gateOpen() {
  digitalWrite(LED_PIN, HIGH);
  doorServo.write(90);  // Open gate to 90 degrees
  Serial.println("[GATE] State: OPEN (Servo 90 deg, LED ON)");
}

void gateClose() {
  doorServo.write(0);   // Close gate to 0 degrees
  digitalWrite(LED_PIN, LOW);
  Serial.println("[GATE] State: CLOSED (Servo 0 deg, LED OFF)");
}

// --- Debounced IR Sensor Detection ---
bool irDetected() {
  if (digitalRead(IR_PIN) != IR_DETECTED) return false;
  delay(25); // 25ms filter to eliminate false electrical spikes
  return (digitalRead(IR_PIN) == IR_DETECTED);
}

// --- Gate Cycle Operation: Close immediately when person is detected ---
bool runGateCycle(const String& action) {
  Serial.print("[CYCLE] Gate opened for direction: ");
  Serial.println(action);
  gateOpen();
  delay(350); // Settle time for servo swing before checking IR sensor

  bool entered = false;
  unsigned long start = millis();
  
  // Wait for person to approach doorway and trigger the bottom IR sensor
  while (millis() - start < GATE_OPEN_MS) {
    if (irDetected()) { 
      Serial.println("[IR] Person physically detected at gate! Closing gate immediately.");
      entered = true; 
      break; 
    }
    delay(15);
  }

  if (!entered) {
    Serial.println("[IR] Approach timeout reached WITHOUT IR detection! Person did not pass through.");
    Serial.print("[GATE] Auto-closing gate. Physical ");
    Serial.print(action);
    Serial.println(" CANCELLED.");
    entered = false;
  }

  delay(200); // Brief 200ms debounce before servo closure
  gateClose();
  return entered;
}

// --- Initialization ---
void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("\n==============================================");
  Serial.println("  ILAMS Bidirectional Library Gate Access Controller");
  Serial.println("  Dual RFID Entry/Exit & Safe IR Gate Cycle");
  Serial.println("==============================================");

  pinMode(LED_PIN, OUTPUT);
  pinMode(IR_PIN, INPUT_PULLUP);
  digitalWrite(LED_PIN, LOW);

  // Initialize SPI bus and RFID reader
  SPI.begin();
  rfid.PCD_Init();

  // Initialize Servo PWM driver
  doorServo.setPeriodHertz(50);
  doorServo.attach(SERVO_PIN, 500, 2400);
  doorServo.write(0);

  // Connect to Network
  connectWiFi();
  Serial.println("[SYSTEM] Ready. Present RFID card at reader for Entry or Exit.\n");
}

// --- Main Operational Loop ---
void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("[WIFI] Connection lost. Reconnecting...");
    WiFi.disconnect();
    WiFi.reconnect();
    int retry = 0;
    while (WiFi.status() != WL_CONNECTED && retry < 12) {
      delay(400);
      Serial.print(".");
      retry++;
    }
    if (WiFi.status() != WL_CONNECTED) {
      delay(1000);
      return;
    }
    Serial.println("\n[WIFI] Connected.");
  }

  // Periodic health check on RC522 SPI connection (every 60 seconds)
  static unsigned long lastSpiCheck = 0;
  if (millis() - lastSpiCheck > 60000) {
    lastSpiCheck = millis();
    byte v = rfid.PCD_ReadRegister(rfid.VersionReg);
    if (v == 0xFF) {
      Serial.println("[RFID] SPI bus offline, re-initializing RC522...");
      rfid.PCD_Init();
    }
  }

  delay(30);

  // Poll for RFID Card
  if (!rfid.PICC_IsNewCardPresent() || !rfid.PICC_ReadCardSerial()) {
    return;
  }

  // Convert Card UID to Hex String
  String uid = "";
  for (byte i = 0; i < rfid.uid.size; i++) {
    if (rfid.uid.uidByte[i] < 0x10) uid += "0";
    uid += String(rfid.uid.uidByte[i], HEX);
  }
  uid.toUpperCase();

  Serial.println("\n----------------------------------------------");
  Serial.print("[RFID] Card UID Read: ");
  Serial.println(uid);

  // Step 1: Query backend server to verify credentials, schedule, and Entry/Exit mode
  String reply;
  String scanPayload = "{\"card_uid\":\"" + uid + "\"}";
  Serial.println("[SERVER] Sending verification query to /scan...");
  int code = postJSON(scanURL, scanPayload, reply);

  if (code == 200) {
    Serial.print("[SERVER] Response: ");
    Serial.println(reply);

    // If server responds with "open", unlock gate
    if (reply.indexOf("open") >= 0) {
      // Determine if this tap is an ENTRY or EXIT from server payload
      String action = "ENTRY";
      if (reply.indexOf("\"action\":\"EXIT\"") >= 0 || reply.indexOf("\"action\": \"EXIT\"") >= 0) {
        action = "EXIT";
      }

      Serial.print("[ACCESS] Access Granted. Direction: ");
      Serial.println(action);

      // Step 2: Open gate and monitor physical transit via bottom IR sensor
      bool entered = runGateCycle(action);

      if (!entered) {
        Serial.println("\n-------------------------------------------------------------");
        Serial.println("[GATE SECURITY] NO IR TRANSIT DETECTED BEFORE TIMEOUT!");
        Serial.print("[GATE SECURITY] Card tap for ");
        Serial.print(action);
        Serial.println(" is CANCELLED. Nothing will be saved to server.");
        Serial.println("-------------------------------------------------------------\n");

        // Double blink status LED to signal cancelled attempt
        digitalWrite(LED_PIN, HIGH); delay(150); digitalWrite(LED_PIN, LOW); delay(150);
        digitalWrite(LED_PIN, HIGH); delay(150); digitalWrite(LED_PIN, LOW);
      } else {
        // Step 3: ONLY if IR sensor physically detected the person crossing:
        String entryPayload = "{\"card_uid\":\"" + uid + "\",\"entered\":true,\"action\":\"" + action + "\"}";
        String reply2;
        Serial.print("\n[SERVER] Physical IR crossing verified! Transmitting verified ");
        Serial.print(action);
        Serial.println(" to /entry...");
        
        int code2 = postJSON(entryURL, entryPayload, reply2);
        Serial.print("[SERVER] Transit report status: HTTP ");
        Serial.println(code2);
        if (code2 > 0) {
          Serial.print("[SERVER] Attendance Update: ");
          Serial.println(reply2);
        }
      }
    } else {
      Serial.println("[ACCESS] Access Denied: Card not authorized.");
      digitalWrite(LED_PIN, HIGH);
      delay(300);
      digitalWrite(LED_PIN, LOW);
    }
  } else {
    Serial.print("[HTTP] Server request failed with code: ");
    Serial.println(code);
  }

  rfid.PICC_HaltA();
  rfid.PCD_StopCrypto1();
  delay(1000); // Debounce delay before next card read
}
