# CSI-RF — Offline Spectrum Threat Dashboard

Antenna → SDR → spectrogram → CNN → **this dashboard** (real time, fully offline).

```
 Antenna ─► SDR (RTL-SDR / HackRF / USRP)
              │  IQ samples
              ▼
       Spectrogram (STFT)  ──►  CNN  (PyTorch / TensorFlow)
                                  │  label, confidence, probs, freq, image
                                  ▼
                    csirf_client.send_result(...)   ── HTTP POST ──►  server.py
                                                                        │ SQLite (data/signals.db)
                                                                        │ PNGs   (data/spectrograms/)
                                                                        ▼  Server-Sent Events
                                                              Browser dashboard (static/index.html)
```

## Quick start (no internet, nothing to install)

```bash
python server.py --model-accuracy 0.962     # your CNN's test accuracy (optional)
# open http://127.0.0.1:8000
python simulate.py                          # optional: fake signals to test without hardware
```

* Needs only Python 3.8+. `simulate.py` / `spectrogram_to_png` also use numpy + matplotlib (already in your CNN env).
* Show it on other PCs on the same LAN (no internet): `python server.py --host 0.0.0.0` then open `http://<this-pc-ip>:8000`.
* Open `static/index.html` directly (double-click) → **demo mode** with simulated signals — handy for presentations.
* `python server.py --reset` wipes the database and images.

## Connect your CNN (3 lines)

```python
from csirf_client import send_result

# inside your SDR -> CNN loop
probs = model_softmax_output            # e.g. {"Drone":0.94,"Mobile":0.01,"WiFi":0.03,"Bluetooth":0.02}
label = max(probs, key=probs.get)
send_result(label, probs[label], center_freq_mhz=sdr_center_mhz, probs=probs,
            bandwidth_mhz=2.4, power_dbm=-52.0, snr_db=18.0,
            spectrogram=spec_db)        # 2-D numpy array, OR image_path="spec.png"
```

`send_result` never crashes your pipeline if the dashboard is closed — it just prints a warning.

Other languages (C++, GNU Radio, MATLAB) can POST JSON to `http://127.0.0.1:8000/api/signals`:

```json
{"label":"Drone","confidence":0.94,"center_freq_mhz":2440,"probs":{"Drone":0.94,"WiFi":0.06},
 "bandwidth_mhz":10,"power_dbm":-50,"snr_db":20,"spectrogram_png_b64":"<base64 PNG>"}
```

## What the dashboard shows

| Feature | Where |
|---|---|
| Live feed, newest first, with spectrogram thumbnail + time | Live detections table |
| Classification confidence per signal + full CNN probability bars | Table + details panel |
| Risk Low / Medium / High with the reasons | Badge + "Why this risk level" |
| Operator instructions per risk level | Details panel |
| Sort: newest / highest risk / highest confidence | Filter bar |
| Filter: risk, signal type, time window, unacknowledged only | Filter bar |
| Spectrum strip 0.4–2.5 GHz (last 10 min, height = power) | Top panel — hover/click a dot |
| Alerts: red toast + optional beep for every HIGH | Bottom right, "Sound" button |
| Acknowledge, mark ✓ correct / ✗ wrong, notes | Details panel (saved in DB) |
| Accuracy: operator-verified live accuracy + model test accuracy | KPI tile |
| Export filtered list to CSV (Excel) | ⬇ CSV |

## Risk rules (edit `risk.py`)

| Class | Base risk | Adjustments |
|---|---|---|
| Drone | **High** | Medium if confidence < 60 % ("possible drone — verify") |
| Mobile | **Medium** | flagged if outside cellular bands |
| WiFi / Bluetooth | **Low** | → Medium if detected outside 2.4 GHz ISM (suspicious) |
| Any | — | → at least Medium if confidence < 50 % |

Operator instructions per level are in `ACTIONS` in the same file.

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/signals` | add one result (or a list) |
| GET | `/api/signals?sort=risk&risk=High&label=Drone&since_min=60&unack=1&limit=500` | query DB |
| GET | `/api/stats` | counts, risk mix, accuracy |
| GET | `/api/stream` | live Server-Sent Events |
| POST | `/api/signals/{id}/ack` · `/verify` · `/notes` | operator actions |
| GET | `/api/export.csv` | CSV export (same filters) |

## Database

SQLite file `data/signals.db`, table `signals`: id, ts, label, confidence, probs (JSON), center_freq_mhz,
bandwidth_mhz, power_dbm, snr_db, risk, band, reasons, image, acknowledged, verified, notes.
Open it with *DB Browser for SQLite* (free, offline) if you want to inspect it.
