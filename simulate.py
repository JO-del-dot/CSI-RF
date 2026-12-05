#!/usr/bin/env python3
"""
Fake SDR + CNN feed so you can test the dashboard without hardware.
Needs numpy + matplotlib (already in any CNN environment).

    python simulate.py              # one signal every ~1.5 s
    python simulate.py --rate 0.5 --count 50
"""
import argparse, random, time
import numpy as np
from csirf_client import send_result, spectrogram_to_png

H, W = 192, 256          # time rows x frequency bins
CLASSES = ["Drone", "Mobile", "WiFi", "Bluetooth"]
FREQS = {"Drone": [433.9, 915.0, 1280.0, 2440.0], "Mobile": [935.0, 1842.0, 2140.0],
         "WiFi": [2412.0, 2437.0, 2462.0], "Bluetooth": [2402.0, 2426.0, 2441.0, 2480.0]}
BW = {"Drone": 10.0, "Mobile": 5.0, "WiFi": 20.0, "Bluetooth": 1.0}


def make_spec(label, rng):
    s = rng.normal(-95, 3, (H, W))                      # noise floor (dB)
    if label == "WiFi":                                   # wide OFDM bursts
        c = W // 2
        for t in range(0, H, rng.integers(14, 26)):
            d = rng.integers(4, 10)
            s[t:t + d, c - 60:c + 60] += rng.uniform(30, 40)
    elif label == "Bluetooth":                            # narrow fast hops
        for t in range(0, H, 3):
            f = rng.integers(10, W - 10)
            s[t:t + 2, f - 2:f + 2] += rng.uniform(25, 35)
    elif label == "Drone":                                # FHSS control bursts + video carrier
        for t in range(0, H, 6):
            f = rng.integers(20, W - 20)
            s[t:t + 3, f - 5:f + 5] += rng.uniform(28, 38)
        if rng.random() < 0.6:
            s[:, W // 2 - 30:W // 2 + 30] += rng.uniform(12, 18)
    else:                                                 # Mobile: continuous carriers w/ TDMA slots
        for c in rng.choice(np.arange(30, W - 30, 18), 4, replace=False):
            on = (np.arange(H) // 4) % 8 < 5
            s[on, c - 6:c + 6] += rng.uniform(20, 32)
    return s


def fake_probs(true_label, rng):
    conf = rng.choice([rng.uniform(0.85, 0.99), rng.uniform(0.45, 0.8)], p=[0.8, 0.2])
    rest = rng.dirichlet(np.ones(3)) * (1 - conf)
    others = [c for c in CLASSES if c != true_label]
    p = {true_label: float(conf)}
    p.update({c: float(v) for c, v in zip(others, rest)})
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=1.5, help="seconds between signals")
    ap.add_argument("--count", type=int, default=0, help="0 = run forever")
    ap.add_argument("--server", default="http://127.0.0.1:8000")
    a = ap.parse_args()
    rng = np.random.default_rng()
    n = 0
    while a.count == 0 or n < a.count:
        label = random.choices(CLASSES, weights=[2, 3, 4, 3])[0]
        probs = fake_probs(label, rng)
        top = max(probs, key=probs.get)
        if label == "Drone":   # ~70 % of drones on 2.4 GHz (main band), rest on RC / FPV bands
            freq = random.uniform(2405, 2475) if random.random() < 0.7 else random.choice([433.9, 868.0, 915.0, 1258.0])
        else:
            freq = random.choice(FREQS[label]) + random.uniform(-0.5, 0.5)
        r = send_result(top, probs[top], freq, probs=probs, bandwidth_mhz=BW[label],
                        power_dbm=round(random.uniform(-85, -35), 1), snr_db=round(random.uniform(6, 30), 1),
                        image_png=spectrogram_to_png(make_spec(label, rng)), source="simulator", server=a.server)
        if r:
            print(f"#{r['id']:<5} {r['label']:<9} {r['confidence']:.0%}  {r['center_freq_mhz']:.1f} MHz  -> {r['risk']}")
        n += 1
        time.sleep(a.rate)


if __name__ == "__main__":
    main()
