"""On-disk storage for recordings: one folder per SOP with session.json + step PNGs."""
import json
import math
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SOPRecorder"
SESSIONS = BASE / "sessions"
CONFIG = BASE / "config.json"

SID_RE = re.compile(r"\d{8}-\d{6}(?:-\d{1,3})?")
IMG_RE = re.compile(r"step-[0-9a-f]{8}\.png")
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
ANN_TYPES = {"rect", "arrow", "text", "blur"}
ANN_NUMS = {"x", "y", "w", "h", "x1", "y1", "x2", "y2", "size"}
MARKER_SHAPES = {"circle", "ring", "dot", "box", "cursor"}
PNG_SIG = b"\x89PNG\r\n\x1a\n"

_lock = threading.RLock()


def _atomic_write(path, text):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    with _lock:
        BASE.mkdir(parents=True, exist_ok=True)
        _atomic_write(CONFIG, json.dumps(cfg, indent=2))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _clean_ann(a):
    if not isinstance(a, dict) or a.get("type") not in ANN_TYPES:
        return None
    out = {"type": a["type"]}
    for k, v in a.items():
        if k in ANN_NUMS and _num(v):
            out[k] = round(v, 1)
        elif k == "text":
            out[k] = str(v)[:500]
        elif k == "color" and isinstance(v, str) and COLOR_RE.fullmatch(v):
            out[k] = v
    return out


def _marker(m):
    """Click-marker style: shape, colour, size multiplier. Missing keys use editor defaults."""
    if not isinstance(m, dict):
        return None
    out = {}
    if m.get("shape") in MARKER_SHAPES:
        out["shape"] = m["shape"]
    if isinstance(m.get("color"), str) and COLOR_RE.fullmatch(m["color"]):
        out["color"] = m["color"]
    if _num(m.get("size")):
        out["size"] = round(min(max(m["size"], 0.25), 5), 2)
    return out or None


def _point(p):
    if isinstance(p, dict) and _num(p.get("x")) and _num(p.get("y")):
        return {"x": round(p["x"], 1), "y": round(p["y"], 1)}
    return None


def _rect(r):
    if isinstance(r, dict) and all(_num(r.get(k)) for k in "xywh") and r["w"] > 0 and r["h"] > 0:
        return {k: round(r[k], 1) for k in "xywh"}
    return None


class Session:
    def __init__(self, path, data):
        self.dir = Path(path)
        self.data = data

    @property
    def id(self):
        return self.data["id"]

    @property
    def steps(self):
        return self.data["steps"]

    @classmethod
    def create(cls, title):
        with _lock:
            SESSIONS.mkdir(parents=True, exist_ok=True)
            sid = time.strftime("%Y%m%d-%H%M%S")
            n = 1
            while (SESSIONS / sid).exists():
                n += 1
                sid = f"{time.strftime('%Y%m%d-%H%M%S')}-{n}"
            path = SESSIONS / sid
            path.mkdir()
            sess = cls(path, {"id": sid, "title": title,
                              "created": datetime.now().isoformat(timespec="seconds"), "steps": []})
            sess.save()
            return sess

    @classmethod
    def load(cls, sid):
        if not isinstance(sid, str) or not SID_RE.fullmatch(sid):
            raise ValueError("Bad session id")
        path = SESSIONS / sid
        with _lock:
            data = json.loads((path / "session.json").read_text(encoding="utf-8"))
        return cls(path, data)

    def save(self):
        with _lock:
            _atomic_write(self.dir / "session.json", json.dumps(self.data, indent=1))

    def delete(self):
        with _lock:
            shutil.rmtree(self.dir, ignore_errors=True)

    def image_path(self, name):
        if not isinstance(name, str) or not IMG_RE.fullmatch(name):
            raise ValueError("Bad image name")
        return self.dir / name

    def add_step(self, png, kind, description, hotspot=None, window="", scale=1.0):
        step_id = uuid.uuid4().hex[:8]
        image = f"step-{step_id}.png"
        (self.dir / image).write_bytes(png)
        step = {"id": step_id, "image": image, "kind": kind, "description": description,
                "window": window, "hotspot": hotspot, "showHotspot": hotspot is not None,
                "marker": None, "scale": round(scale, 3), "annotations": [], "crop": None}
        with _lock:
            self.steps.append(step)
            self.save()
        return step

    def replace_image(self, name, png):
        """Overwrite a screenshot (used to burn in blur so the original is gone)."""
        path = self.image_path(name)
        if not png.startswith(PNG_SIG):
            raise ValueError("Not a PNG")
        if not any(s["image"] == name for s in self.steps):
            raise ValueError("Unknown image")
        with _lock:
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(png)
            os.replace(tmp, path)

    def update_from_editor(self, payload):
        """Apply the editor's title/order/edits. Unknown fields and step ids are dropped."""
        if not isinstance(payload, dict) or not isinstance(payload.get("steps"), list):
            raise ValueError("Bad payload")
        with _lock:
            by_id = {s["id"]: s for s in self.steps}
            kept, seen = [], set()
            for s in payload["steps"]:
                sid = s.get("id") if isinstance(s, dict) else None
                if sid not in by_id or sid in seen:
                    continue
                seen.add(sid)
                step = dict(by_id[sid])
                step["description"] = str(s.get("description") or "")[:5000]
                anns = s.get("annotations") if isinstance(s.get("annotations"), list) else []
                step["annotations"] = [a for a in map(_clean_ann, anns[:500]) if a]
                step["hotspot"] = _point(s.get("hotspot"))
                step["showHotspot"] = bool(s.get("showHotspot")) and step["hotspot"] is not None
                step["marker"] = _marker(s.get("marker"))
                step["crop"] = _rect(s.get("crop"))
                kept.append(step)
            removed = [s["image"] for i, s in by_id.items() if i not in seen]
            self.data["title"] = str(payload.get("title") or "Untitled SOP").strip()[:200]
            self.data["steps"] = kept
            self.save()
            for name in removed:  # deleted steps take their screenshots with them
                (self.dir / name).unlink(missing_ok=True)


def list_sessions():
    out = []
    if not SESSIONS.is_dir():
        return out
    for d in sorted(SESSIONS.iterdir(), reverse=True):
        if not SID_RE.fullmatch(d.name):
            continue
        try:
            data = json.loads((d / "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"id": d.name, "title": data.get("title", ""), "created": data.get("created", ""),
                    "steps": len(data.get("steps", []))})
    return out
