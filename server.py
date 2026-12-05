#!/usr/bin/env python3
"""
CSI-RF dashboard server.

* Python standard library only -> runs 100 % offline, nothing to pip install.
* SQLite mini-database  (data/signals.db)  + spectrogram images (data/spectrograms/)
* Real-time push to the browser with Server-Sent Events (/api/stream)

Run:   python server.py            then open  http://127.0.0.1:8000
       python server.py --model-accuracy 0.962 --port 8000 --host 0.0.0.0
"""
import argparse, base64, csv, io, json, os, queue, re, shutil, sqlite3, threading, time, uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import risk as R

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
IMG_DIR = os.path.join(DATA, "spectrograms")
STATIC = os.path.join(ROOT, "static")
ARGS = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  label TEXT NOT NULL,
  confidence REAL NOT NULL,
  probs TEXT,
  center_freq_mhz REAL NOT NULL,
  bandwidth_mhz REAL,
  power_dbm REAL,
  snr_db REAL,
  risk TEXT NOT NULL,
  risk_rank INTEGER NOT NULL,
  band TEXT,
  reasons TEXT,
  image TEXT,
  source TEXT,
  acknowledged INTEGER NOT NULL DEFAULT 0,
  verified INTEGER,            -- NULL = not reviewed, 1 = operator says correct, 0 = wrong
  notes TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ts   ON signals(ts DESC);
CREATE INDEX IF NOT EXISTS idx_risk ON signals(risk_rank DESC, ts DESC);
"""

SORTS = {
    "newest": "ts DESC",
    "risk": "risk_rank DESC, ts DESC",
    "confidence": "confidence DESC, ts DESC",
}


# ----------------------------------------------------------------------------- database
class Store:
    def __init__(self, path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.executescript(SCHEMA)

    def insert(self, rec):
        cols = list(rec.keys())
        with self.lock:
            cur = self.conn.execute(
                f"INSERT INTO signals({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                [rec[c] for c in cols])
            self.conn.commit()
            return cur.lastrowid

    def update(self, sid, **fields):
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.conn.execute(f"UPDATE signals SET {sets} WHERE id=?", [*fields.values(), sid])
            self.conn.commit()

    def get(self, sid):
        with self.lock:
            row = self.conn.execute("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
        return to_dict(row) if row else None

    def query(self, q):
        where, args = [], []
        if q.get("risk") and q["risk"] != "All":
            where.append("risk=?"); args.append(q["risk"])
        if q.get("label") and q["label"] != "All":
            where.append("label=?"); args.append(q["label"])
        if q.get("since_min"):
            where.append("ts>=?"); args.append(time.time() - float(q["since_min"]) * 60)
        if q.get("fmin"):
            where.append("center_freq_mhz>=?"); args.append(float(q["fmin"]))
        if q.get("fmax"):
            where.append("center_freq_mhz<=?"); args.append(float(q["fmax"]))
        if q.get("unack") in ("1", "true"):
            where.append("acknowledged=0")
        sql = "SELECT * FROM signals"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY " + SORTS.get(q.get("sort", "newest"), SORTS["newest"])
        sql += " LIMIT ?"; args.append(min(int(q.get("limit", 500)), 10000))
        with self.lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [to_dict(r) for r in rows]

    def stats(self):
        with self.lock:
            c = self.conn
            total = c.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
            hour = c.execute("SELECT COUNT(*) FROM signals WHERE ts>=?", (time.time() - 3600,)).fetchone()[0]
            by_risk = dict(c.execute("SELECT risk, COUNT(*) FROM signals GROUP BY risk").fetchall())
            by_label = dict(c.execute("SELECT label, COUNT(*) FROM signals GROUP BY label").fetchall())
            avg = c.execute("SELECT AVG(confidence) FROM signals").fetchone()[0]
            v = c.execute("SELECT COUNT(*), SUM(verified) FROM signals WHERE verified IS NOT NULL").fetchone()
            open_high = c.execute("SELECT COUNT(*) FROM signals WHERE risk='High' AND acknowledged=0").fetchone()[0]
        return {"total": total, "last_hour": hour, "by_risk": by_risk, "by_label": by_label,
                "avg_confidence": avg, "verified_n": v[0], "verified_correct": v[1] or 0,
                "open_high": open_high, "model_accuracy": ARGS.model_accuracy}


def to_dict(row):
    d = dict(row)
    d["probs"] = json.loads(d["probs"]) if d["probs"] else None
    d["reasons"] = json.loads(d["reasons"]) if d["reasons"] else []
    d["actions"] = R.ACTIONS.get(d["risk"], [])
    d["image_url"] = f"/spectrograms/{d['image']}" if d["image"] else None
    return d


# ----------------------------------------------------------------------------- live push (SSE)
class Hub:
    def __init__(self):
        self.subs, self.lock = [], threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=500)
        with self.lock:
            self.subs.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subs:
                self.subs.remove(q)

    def publish(self, event, data):
        msg = f"event: {event}\ndata: {json.dumps(data)}\n\n"
        with self.lock:
            for q in self.subs:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass


STORE = HUB = None


# ----------------------------------------------------------------------------- ingest
def save_image(payload, ts):
    raw, ext = None, ".png"
    b64 = payload.get("spectrogram_png_b64") or payload.get("spectrogram_b64")
    if b64:
        b64 = re.sub(r"^data:image/\w+;base64,", "", b64)
        raw = base64.b64decode(b64)
    elif payload.get("spectrogram_path"):
        p = payload["spectrogram_path"]
        if not os.path.isfile(p):
            raise ValueError(f"spectrogram_path not found: {p}")
        with open(p, "rb") as f:
            raw = f.read()
    if raw is None:
        return None
    if raw[:3] == b"\xff\xd8\xff":
        ext = ".jpg"
    elif raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("spectrogram must be PNG or JPEG")
    name = f"{int(ts * 1000)}_{uuid.uuid4().hex[:6]}{ext}"
    with open(os.path.join(IMG_DIR, name), "wb") as f:
        f.write(raw)
    return name


def ingest(p):
    label = str(p["label"]).strip()
    conf = float(p["confidence"])
    if conf > 1.0:                    # accept 0-100 %
        conf /= 100.0
    if "center_freq_mhz" in p:
        freq = float(p["center_freq_mhz"])
    elif "center_freq_hz" in p:
        freq = float(p["center_freq_hz"]) / 1e6
    else:
        raise ValueError("center_freq_mhz (or center_freq_hz) is required")
    ts = float(p.get("timestamp") or time.time())
    a = R.assess(label, conf, freq)
    rec = {
        "ts": ts, "label": label, "confidence": conf,
        "probs": json.dumps(p.get("probs")) if p.get("probs") else None,
        "center_freq_mhz": freq,
        "bandwidth_mhz": p.get("bandwidth_mhz"), "power_dbm": p.get("power_dbm"), "snr_db": p.get("snr_db"),
        "risk": a["risk"], "risk_rank": R.RISK_RANK[a["risk"]], "band": a["band"],
        "reasons": json.dumps(a["reasons"]), "image": save_image(p, ts),
        "source": p.get("source", "sdr"),
    }
    sid = STORE.insert(rec)
    sig = STORE.get(sid)
    HUB.publish("signal", sig)
    return sig


# ----------------------------------------------------------------------------- HTTP
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
        ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    server_version = "CSI-RF/1.0"

    def log_message(self, fmt, *a):
        if ARGS.verbose:
            super().log_message(fmt, *a)

    # helpers
    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        if not os.path.isfile(path):
            return self.send_json({"error": "not found"}, 404)
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(os.path.splitext(path)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # GET
    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
        if path in ("/", "/index.html"):
            return self.send_file(os.path.join(STATIC, "index.html"))
        if path.startswith("/logos/"):
            return self.send_file(os.path.join(STATIC, "logos", os.path.basename(path)))
        if path.startswith("/static/"):
            return self.send_file(os.path.join(STATIC, os.path.basename(path)))
        if path.startswith("/spectrograms/"):
            return self.send_file(os.path.join(IMG_DIR, os.path.basename(path)))
        if path == "/api/config":
            return self.send_json({"classes": R.CLASSES, "bands": R.BANDS, "range_mhz": R.RANGE_MHZ,
                                   "actions": R.ACTIONS, "model_accuracy": ARGS.model_accuracy})
        if path == "/api/signals":
            return self.send_json(STORE.query(q))
        m = re.fullmatch(r"/api/signals/(\d+)", path)
        if m:
            s = STORE.get(int(m.group(1)))
            return self.send_json(s) if s else self.send_json({"error": "not found"}, 404)
        if path == "/api/stats":
            return self.send_json(STORE.stats())
        if path == "/api/export.csv":
            return self.export_csv(q)
        if path == "/api/stream":
            return self.stream()
        self.send_json({"error": "not found"}, 404)

    def export_csv(self, q):
        q.setdefault("limit", "10000")
        rows = STORE.query(q)
        cols = ["id", "ts", "time", "label", "confidence", "risk", "band", "center_freq_mhz", "bandwidth_mhz",
                "power_dbm", "snr_db", "acknowledged", "verified", "notes", "image"]
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(cols)
        for r in rows:
            r["time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
            w.writerow([r.get(c) for c in cols])
        body = buf.getvalue().encode("utf-8-sig")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Disposition", 'attachment; filename="csi-rf-signals.csv"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = HUB.subscribe()
        try:
            self.wfile.write(b"event: hello\ndata: {}\n\n"); self.wfile.flush()
            while True:
                try:
                    msg = q.get(timeout=15).encode()
                except queue.Empty:
                    msg = b": ping\n\n"
                self.wfile.write(msg); self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            HUB.unsubscribe(q)

    # POST
    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.read_json()
            if path == "/api/signals":
                items = body if isinstance(body, list) else [body]
                out = [ingest(p) for p in items]
                return self.send_json(out if isinstance(body, list) else out[0], 201)
            m = re.fullmatch(r"/api/signals/(\d+)/(ack|verify|notes)", path)
            if m:
                sid, what = int(m.group(1)), m.group(2)
                if not STORE.get(sid):
                    return self.send_json({"error": "not found"}, 404)
                if what == "ack":
                    STORE.update(sid, acknowledged=1 if body.get("ack", True) else 0)
                elif what == "verify":
                    c = body.get("correct")
                    STORE.update(sid, verified=None if c is None else (1 if c else 0))
                else:
                    STORE.update(sid, notes=str(body.get("notes", ""))[:2000])
                s = STORE.get(sid)
                HUB.publish("update", s)
                return self.send_json(s)
            self.send_json({"error": "not found"}, 404)
        except (KeyError, ValueError, TypeError) as e:
            self.send_json({"error": f"bad request: {e}"}, 400)


def main():
    global ARGS, STORE, HUB
    ap = argparse.ArgumentParser(description="CSI-RF offline dashboard server")
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 to view from other PCs on the LAN")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--model-accuracy", type=float, default=None,
                    help="test-set accuracy of your CNN (e.g. 0.962) - shown on the dashboard")
    ap.add_argument("--reset", action="store_true", help="delete the database and images first")
    ap.add_argument("--verbose", action="store_true")
    ARGS = ap.parse_args()
    if ARGS.reset and os.path.isdir(DATA):
        shutil.rmtree(DATA)
    os.makedirs(IMG_DIR, exist_ok=True)
    STORE, HUB = Store(os.path.join(DATA, "signals.db")), Hub()
    srv = ThreadingHTTPServer((ARGS.host, ARGS.port), Handler)
    srv.daemon_threads = True
    print(f"CSI-RF dashboard  ->  http://{'127.0.0.1' if ARGS.host == '0.0.0.0' else ARGS.host}:{ARGS.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


if __name__ == "__main__":
    main()
