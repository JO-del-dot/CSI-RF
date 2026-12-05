"""
Tiny client your CNN script imports to push each classification to the dashboard.
Standard library only (numpy / matplotlib are used only if you pass a numpy spectrogram).

    from csirf_client import send_result
    send_result(label="Drone", confidence=0.94, center_freq_mhz=2440,
                probs={"Drone": .94, "WiFi": .03, "Bluetooth": .02, "Mobile": .01},
                spectrogram=spec_db_array)          # or image_path="spec_0001.png"
"""
import base64, io, json, time, urllib.request

SERVER = "http://127.0.0.1:8000"


def spectrogram_to_png(arr, cmap="viridis"):
    """2-D numpy array (time x freq, dB) -> PNG bytes."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    buf = io.BytesIO()
    plt.imsave(buf, arr, cmap=cmap, format="png", origin="upper")
    return buf.getvalue()


def send_result(label, confidence, center_freq_mhz, probs=None, bandwidth_mhz=None, power_dbm=None,
                snr_db=None, image_path=None, image_png=None, spectrogram=None, timestamp=None,
                source="sdr", server=SERVER, timeout=3):
    """Send one CNN result. Returns the stored record (dict) or None if the dashboard is down."""
    if spectrogram is not None and image_png is None:
        image_png = spectrogram_to_png(spectrogram)
    if image_path and image_png is None:
        with open(image_path, "rb") as f:
            image_png = f.read()
    payload = {
        "label": label, "confidence": float(confidence), "center_freq_mhz": float(center_freq_mhz),
        "probs": {k: float(v) for k, v in probs.items()} if probs else None,
        "bandwidth_mhz": bandwidth_mhz, "power_dbm": power_dbm, "snr_db": snr_db,
        "timestamp": timestamp or time.time(), "source": source,
    }
    if image_png:
        payload["spectrogram_png_b64"] = base64.b64encode(image_png).decode()
    req = urllib.request.Request(server + "/api/signals", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception as e:                      # never crash the SDR/CNN loop because of the UI
        print(f"[csirf] dashboard not reachable: {e}")
        return None
