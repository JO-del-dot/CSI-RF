"""
Risk rules for CSI-RF  (edit this file to match your own threat policy).

The CNN gives:  label + confidence (+ optional per-class probabilities)
The SDR gives:  centre frequency (MHz), bandwidth, power
This module turns that into:  Low / Medium / High  + reasons + operator instructions.
"""

RANGE_MHZ = (400.0, 2500.0)          # monitored range 0.4 - 2.5 GHz

CLASSES = ["Drone", "Mobile", "WiFi", "Bluetooth"]

# Base risk of each class (before confidence / band checks)
CLASS_BASE_RISK = {
    "Drone": "High",
    "Mobile": "Medium",
    "WiFi": "Low",
    "Bluetooth": "Low",
}

RISK_RANK = {"Low": 1, "Medium": 2, "High": 3}

# Confidence thresholds
DRONE_CONFIRM_CONF = 0.60   # drone below this -> Medium ("possible drone, verify")
UNCERTAIN_CONF = 0.50       # anything below this is at least Medium ("uncertain")

# Bands drawn on the spectrum strip and used for "does the class match the band?" checks
BANDS = [
    # Drones: 2.4 GHz is the MAIN band (control + digital video, e.g. DJI). 5.8 GHz is outside our range.
    # 433 / 868 / 915 MHz = long-range RC control links; 1.2-1.3 GHz = analog FPV video on some long-range drones.
    {"name": "433 RC",         "lo": 433.05, "hi": 434.79, "classes": ["Drone"]},
    {"name": "868 / 915 RC",   "lo": 863.0,  "hi": 928.0,  "classes": ["Drone"]},
    {"name": "GSM 900",        "lo": 880.0,  "hi": 960.0,  "classes": ["Mobile"]},
    {"name": "1.2 GHz FPV",    "lo": 1200.0, "hi": 1300.0, "classes": ["Drone"]},
    {"name": "GSM 1800 / LTE", "lo": 1710.0, "hi": 1880.0, "classes": ["Mobile"]},
    {"name": "UMTS / LTE 2100","lo": 1920.0, "hi": 2170.0, "classes": ["Mobile"]},
    {"name": "2.4 GHz ISM (drone main)", "lo": 2400.0, "hi": 2483.5, "classes": ["Drone", "WiFi", "Bluetooth"]},
]

# What the operator should do (shown in the dashboard next to each signal)
ACTIONS = {
    "High": [
        "Raise an alert to the security / duty officer immediately.",
        "Confirm with a second sweep on the same frequency (rule out a false positive).",
        "Record time, frequency, power and direction of arrival (if available).",
        "Follow the site SOP for unauthorized drones; do NOT jam or transmit unless legally authorized.",
        "Acknowledge the alert in the dashboard once handled and add notes.",
    ],
    "Medium": [
        "Keep monitoring this frequency for repeated or growing activity.",
        "Check whether the emitter is a known / authorized device.",
        "Escalate to High if it repeats, gets stronger, or a drone is confirmed.",
    ],
    "Low": [
        "No action needed - logged for situational awareness.",
        "Review only if this frequency becomes unusually busy.",
    ],
}


def band_of(freq_mhz):
    for b in BANDS:
        if b["lo"] <= freq_mhz <= b["hi"]:
            return b
    return None


def _raise(current, new):
    return new if RISK_RANK[new] > RISK_RANK[current] else current


def assess(label, confidence, freq_mhz):
    """Return dict(risk, band, reasons) for one classified signal."""
    reasons = []
    risk = CLASS_BASE_RISK.get(label)
    if risk is None:
        risk = "Medium"
        reasons.append(f"Unknown class '{label}' - needs manual review.")
    else:
        reasons.append(f"{label} signals are rated {risk} by policy.")

    if label == "Drone" and confidence < DRONE_CONFIRM_CONF:
        risk = "Medium"
        reasons.append(f"Possible drone, but confidence {confidence:.0%} < {DRONE_CONFIRM_CONF:.0%} - verify.")

    if confidence < UNCERTAIN_CONF:
        risk = _raise(risk, "Medium")
        reasons.append(f"Low classifier confidence ({confidence:.0%}).")

    band = band_of(freq_mhz)
    if not (RANGE_MHZ[0] <= freq_mhz <= RANGE_MHZ[1]):
        reasons.append("Frequency is outside the monitored 0.4-2.5 GHz range.")
    if label in ("WiFi", "Bluetooth") and not (2400.0 <= freq_mhz <= 2483.5):
        risk = _raise(risk, "Medium")
        reasons.append(f"{label} detected outside the 2.4 GHz ISM band - suspicious.")
    if label == "Mobile" and (band is None or "Mobile" not in band["classes"]):
        reasons.append("Mobile-like signal outside the usual cellular bands.")

    return {"risk": risk, "band": band["name"] if band else "Other", "reasons": reasons}
