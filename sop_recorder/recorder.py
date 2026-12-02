"""Global mouse/keyboard hooks -> screenshots -> SOP steps.

Hook callbacks must return fast (Windows silently drops slow low-level hooks), so
they only filter and queue. Three threads then run in order:
capture (screenshot) -> UIA (name the clicked element) -> encode (PNG + save step).
"""
import logging
import queue
import threading
import time

import mss
import mss.tools
from pynput import keyboard, mouse

from . import describe, winapi

log = logging.getLogger(__name__)

K = keyboard.Key
MOD_KEYS = {K.ctrl, K.ctrl_l, K.ctrl_r, K.alt, K.alt_l, K.alt_r, K.alt_gr,
            K.shift, K.shift_l, K.shift_r}
WIN_KEYS = {K.cmd, K.cmd_l, K.cmd_r}
COMMAND_KEYS = {K.enter, K.esc, K.delete} | {getattr(K, f"f{i}") for i in range(1, 13)}
VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x11, 0x12, 0x5B, 0x5C
SPECIAL_NAMES = {"esc": "Esc", "page_up": "Page Up", "page_down": "Page Down",
                 "print_screen": "Print Screen", "caps_lock": "Caps Lock"}
OEM = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
       0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'"}
HOTKEYS = {"P": "pause", "S": "shot", "F": "finish"}  # Ctrl+Alt+<key>
BUTTON_KIND = {mouse.Button.left: "click", mouse.Button.right: "rightclick",
               mouse.Button.middle: "middleclick"}
DOUBLE_CLICK_S = 0.5


def key_name(key):
    if isinstance(key, K):
        return SPECIAL_NAMES.get(key.name, key.name.replace("_", " ").title())
    vk = getattr(key, "vk", None)
    if vk is not None:
        if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
            return chr(vk)
        if 0x60 <= vk <= 0x69:
            return f"Num {vk - 0x60}"
        if vk in OEM:
            return OEM[vk]
    ch = getattr(key, "char", None)
    return ch.upper() if ch and ch.isprintable() else None


def key_char(key):
    """The printable character a key types, or None."""
    if key == K.space:
        return " "
    if isinstance(key, K):
        return None
    ch = getattr(key, "char", None)
    if ch and ch.isprintable():
        return ch
    vk = getattr(key, "vk", None)
    if vk is not None and 0x60 <= vk <= 0x69:  # numpad digits
        return str(vk - 0x60)
    return None


class Recorder:
    def __init__(self, session, source, record_text, notify):
        """source: {"mode": "cursor" | "all" | "window", "hwnd": int (window mode)}.
        notify(event, data) is called from background threads."""
        self.session = session
        self.source = source
        self.record_text = record_text
        self.notify = notify
        self.paused = False
        self.target_pid = winapi.window_pid(source["hwnd"]) if source["mode"] == "window" else None
        self.cap_q = queue.Queue()
        self.q = queue.Queue()
        self.enc_q = queue.Queue()
        self._sct_inst = None
        self._lock = threading.RLock()
        self._typed = None  # list of chars while the user is typing
        self._typing_hwnd = None
        self._last_press = None
        self._last_point = None
        self._down = set()
        self._win_alone = False
        self._threads = [threading.Thread(target=fn, name=f"sop-{fn.__name__}", daemon=True)
                         for fn in (self._capture_loop, self._uia_loop, self._encode_loop)]
        self._ml = mouse.Listener(on_click=self._on_click)
        self._kl = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)

    # ---- control (called from the UI thread) -------------------------------
    def start(self):
        for t in self._threads:
            t.start()
        self._ml.start()
        self._kl.start()
        self._ml.wait()
        self._kl.wait()

    def stop(self):
        self._ml.stop()
        self._kl.stop()
        with self._lock:
            self._flush_typing()
        self.cap_q.put(None)  # each thread passes the None on when it's drained
        for t in self._threads:
            t.join(timeout=120)

    def set_paused(self, paused):
        with self._lock:
            if paused:
                self._flush_typing()
            self.paused = paused
        return paused

    def manual_shot(self):
        x, y = self._last_point or winapi.cursor_pos()
        with self._lock:
            self._flush_typing()
        self.cap_q.put(("shot", x, y, winapi.window_from_point(x, y)))

    # ---- capture helpers (capture thread only) -----------------------------
    def _sct(self):
        if self._sct_inst is None:
            self._sct_inst = (getattr(mss, "MSS", None) or mss.mss)()
        return self._sct_inst

    def _region(self, x, y, hwnd=None):
        mons = [{k: m[k] for k in ("left", "top", "width", "height")} for m in self._sct().monitors]
        virt = mons[0]
        mode = self.source["mode"]
        if mode == "all":
            return virt
        if mode == "window":
            l, t, r, b = winapi.window_rect(self.source["hwnd"])
            # Include popups/dialogs of the same app that spill outside the main window.
            if hwnd and hwnd != self.source["hwnd"] and winapi.window_pid(hwnd) == self.target_pid:
                l2, t2, r2, b2 = winapi.window_rect(hwnd)
                l, t, r, b = min(l, l2), min(t, t2), max(r, r2), max(b, b2)
            l, t = max(l, virt["left"]), max(t, virt["top"])
            r = min(r, virt["left"] + virt["width"])
            b = min(b, virt["top"] + virt["height"])
            if r > l and b > t:
                return {"left": l, "top": t, "width": r - l, "height": b - t}
            return virt
        for m in mons[1:]:
            if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
                return m
        return mons[1] if len(mons) > 1 else virt

    def _grab(self, x, y, hwnd=None):
        region = self._region(x, y, hwnd)
        shot = self._sct().grab(region)
        # Scale travels with the image so the editor can size markers to match the UI.
        return shot, dict(region, scale=winapi.dpi_scale(x, y))

    def _accept(self, hwnd):
        pid = winapi.window_pid(hwnd)
        if not pid or pid == winapi.OWN_PID:
            return False
        if self.target_pid is not None:
            return pid == self.target_pid and winapi.is_window(self.source["hwnd"])
        return True

    @staticmethod
    def _center(hwnd):
        if hwnd:
            l, t, r, b = winapi.window_rect(hwnd)
            if r > l and b > t:
                return (l + r) // 2, (t + b) // 2
        return winapi.cursor_pos()

    # ---- mouse -------------------------------------------------------------
    def _on_click(self, x, y, button, pressed, *_):
        if not pressed or self.paused:
            return
        try:
            hwnd = winapi.window_from_point(x, y)
            if not self._accept(hwnd):
                return
            now = time.monotonic()
            lp = self._last_press
            if (lp and button == mouse.Button.left and lp[3] == button
                    and now - lp[0] < DOUBLE_CLICK_S and abs(x - lp[1]) <= 6 and abs(y - lp[2]) <= 6):
                self._last_press = None
                self.cap_q.put(("double",))
                return
            self._last_press = (now, x, y, button)
            self._last_point = (x, y)
            with self._lock:
                self._flush_typing()
            self.cap_q.put(("click", BUTTON_KIND.get(button, "click"), x, y, hwnd))
        except Exception:
            log.exception("click handler failed")

    # ---- keyboard ----------------------------------------------------------
    @staticmethod
    def _mods():
        mods = []
        if winapi.key_down(VK_CONTROL):
            mods.append("Ctrl")
        if winapi.key_down(VK_MENU):
            mods.append("Alt")
        if winapi.key_down(VK_SHIFT):
            mods.append("Shift")
        if winapi.key_down(VK_LWIN) or winapi.key_down(VK_RWIN):
            mods.append("Win")
        return mods

    def _on_press(self, key, *_):
        try:
            self._press(key)
        except Exception:
            log.exception("key press handler failed")

    def _press(self, key):
        if key in WIN_KEYS:
            if key not in self._down:
                self._win_alone = True
            self._down.add(key)
            return
        self._win_alone = False
        if key in MOD_KEYS:
            return
        if key in self._down:  # auto-repeat
            return
        self._down.add(key)
        name = key_name(key)
        if name is None:
            return
        mods = self._mods()
        if set(mods) == {"Ctrl", "Alt"} and name in HOTKEYS:
            self.notify("hotkey", HOTKEYS[name])
            return
        if self.paused:
            return
        hwnd = winapi.foreground_window()
        if not self._accept(hwnd):
            return
        if {"Ctrl", "Alt", "Win"} & set(mods):
            self._key_step(" + ".join(mods + [name]), hwnd)
            return
        with self._lock:
            if key == K.backspace:
                if self._typed:
                    self._typed.pop()
                return
            ch = key_char(key)
            if ch is not None:
                if self._typed is None:
                    self._typed, self._typing_hwnd = [], hwnd
                    self.cap_q.put(("type_start",))
                self._typed.append(ch)
                return
            if key in (K.enter, K.tab) and self._typed is not None:
                self._flush_typing(then_key=("Shift + " if "Shift" in mods else "") + name)
                return
        if key in COMMAND_KEYS:
            self._key_step(name, hwnd)

    def _on_release(self, key, *_):
        try:
            self._down.discard(key)
            if key in WIN_KEYS:
                alone, self._win_alone = self._win_alone, False
                if alone and not self.paused:
                    hwnd = winapi.foreground_window()
                    if self._accept(hwnd):
                        self._key_step("Win", hwnd)
        except Exception:
            log.exception("key release handler failed")

    def _key_step(self, label, hwnd):
        with self._lock:
            self._flush_typing()
        x, y = self._center(hwnd)
        self._last_point = (x, y)
        self.cap_q.put(("key", label, x, y, hwnd))

    def _flush_typing(self, then_key=None):
        """Close the current typing run as one step. Caller holds self._lock."""
        if self._typed is None:
            return
        text, self._typed = "".join(self._typed), None
        hwnd = self._typing_hwnd
        x, y = self._center(hwnd)
        self.cap_q.put(("type_end", text, then_key, x, y, hwnd))

    # ---- background threads ------------------------------------------------
    @staticmethod
    def _title(hwnd):
        if not hwnd or winapi.window_pid(hwnd) == winapi.OWN_PID:
            return ""
        return winapi.window_title(hwnd)

    def _capture_loop(self):
        """Screenshot each event as soon as it's queued; pass everything on in order."""
        while True:
            item = self.cap_q.get()
            if item is None:
                break
            try:
                kind = item[0]
                if kind == "click":
                    _, k, x, y, hwnd = item
                    self.q.put(("click", k, x, y, hwnd, *self._grab(x, y, hwnd)))
                elif kind == "key":
                    _, label, x, y, hwnd = item
                    self.q.put(("key", label, hwnd, *self._grab(x, y, hwnd)))
                elif kind == "type_end":
                    _, text, then_key, x, y, hwnd = item
                    self.q.put(("type_end", text, then_key, hwnd, *self._grab(x, y, hwnd)))
                elif kind == "shot":
                    _, x, y, hwnd = item
                    self.q.put(("shot", hwnd, *self._grab(x, y, hwnd)))
                else:
                    self.q.put(item)
            except Exception:
                log.exception("screenshot failed")
        self.q.put(None)

    def _uia_loop(self):
        """Describe each event while the UI still looks like it did at click time."""
        last_click = None
        typing_info = {}
        with describe.uia_thread():
            while True:
                item = self.q.get()
                if item is None:
                    break
                try:
                    kind = item[0]
                    if kind == "click":
                        _, k, x, y, hwnd, shot, region = item
                        info, window = describe.element_at(x, y), self._title(hwnd)
                        self.enc_q.put(("step", shot, region, k, describe.click_text(k, info, window),
                                        (x, y), window))
                        last_click = (info, window) if k == "click" else None
                    elif kind == "double":
                        if last_click:
                            self.enc_q.put(("double", describe.click_text("doubleclick", *last_click)))
                        last_click = None
                    elif kind == "key":
                        _, label, hwnd, shot, region = item
                        self.enc_q.put(("step", shot, region, "key", describe.key_text(label), None,
                                        self._title(hwnd)))
                        last_click = None
                    elif kind == "type_start":
                        typing_info = describe.focused_element()
                    elif kind == "type_end":
                        _, text, then_key, hwnd, shot, region = item
                        if text.strip():
                            desc = describe.type_text(text if self.record_text else None, typing_info, then_key)
                        elif then_key:
                            desc = describe.key_text(then_key)
                        else:
                            desc = None
                        if desc:
                            r = typing_info.get("rect")
                            point = ((r[0] + r[2]) // 2, (r[1] + r[3]) // 2) if r and r[2] > r[0] else None
                            self.enc_q.put(("step", shot, region, "type", desc, point, self._title(hwnd)))
                        typing_info, last_click = {}, None
                    elif kind == "shot":
                        _, hwnd, shot, region = item
                        window = self._title(hwnd)
                        self.enc_q.put(("step", shot, region, "shot", describe.shot_text(window), None, window))
                        last_click = None
                except Exception:
                    log.exception("describing step failed")
        self.enc_q.put(None)

    def _encode_loop(self):
        last = None
        while True:
            item = self.enc_q.get()
            if item is None:
                break
            try:
                if item[0] == "double":
                    if last and last["kind"] == "click":
                        last["kind"], last["description"] = "doubleclick", item[1]
                        self.session.save()
                    continue
                _, shot, region, kind, desc, point, window = item
                png = mss.tools.to_png(shot.rgb, shot.size)
                hotspot = None
                if point:
                    hx, hy = point[0] - region["left"], point[1] - region["top"]
                    if 0 <= hx < region["width"] and 0 <= hy < region["height"]:
                        hotspot = {"x": hx, "y": hy}
                last = self.session.add_step(png, kind, desc, hotspot, window, region.get("scale", 1.0))
                self.notify("steps", len(self.session.steps))
            except Exception:
                log.exception("saving step failed")
