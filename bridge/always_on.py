r"""
Always-On OCR (Sekunder) untuk 426800 Bridge.

Berjalan sebagai modul sekunder opsional di dalam proses bridge.py yang sama,
berbagi 1 instance EasyOCR agar tidak memakan RAM dobel dan tidak mengganggu
scan manual (\).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
import base64
import ctypes
from ctypes import wintypes
import datetime
from pathlib import Path
import queue
import re
import threading
import time
import warnings

import cv2
import keyboard
import mss
import numpy as np

from postprocess import StepRead, TurnResult, WordDictionary, _levenshtein, _looks_like_freestyle_gibberish, resolve_turns_detailed
from turn_tracking import TurnTracker
from vision import StrikeCounter, extract_starts_with_box, find_window_bubble, grab_match_clock, grab_starts_with_box, ink_signature, signatures_differ

warnings.filterwarnings("ignore")

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
ALLOWLIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_CLEAN_RE = re.compile(r"[^a-zA-Z]+")
_USER32 = ctypes.windll.user32 if hasattr(ctypes, "windll") else None


def _valid_prompt(text: str, confidence: float) -> bool:
    return confidence >= 0.80 and 1 <= len(text) <= 7 and text.isascii() and text.isalpha()


def _correct_tile_i(gray: np.ndarray, reading: tuple[str, float, float]) -> tuple[str, float, float]:
    text, confidence, weakest = reading
    count, remainder = divmod(gray.shape[1] - 10, 32)
    if gray.shape[0] != 46 or remainder or len(text) != count or "t" not in text:
        return reading
    letters = list(text)
    for idx, ch in enumerate(letters):
        if ch != "t":
            continue
        tile = gray[:, 5 + 32 * idx : 5 + 32 * (idx + 1)]
        ys, xs = np.where(tile < 130)
        if xs.size and np.ptp(ys) >= 15 and np.ptp(xs) <= max(3, np.ptp(ys) * 0.26):
            ink = tile[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
            if (ink < 130).mean() >= 0.80:
                letters[idx] = "i"
    return "".join(letters), confidence, weakest


@dataclass
class Snapshot:
    norm_gray: np.ndarray
    raw_bgr: np.ndarray | None
    ts: float
    duration_ms: float = 0.0
    source: str = ""
    reading: tuple[str, float, float] | None = None
    box: tuple[int, int, int, int] | None = None


def _best_thumb_snap(pkt: TurnPacket, raw_steps=None) -> Snapshot | None:
    if not pkt.snapshots:
        return None
    tail_start = max(0, pkt.last_strike_snap_idx + 1)
    cands = pkt.snapshots[tail_start:] or pkt.snapshots
    best = None
    best_score = (-1, -1)
    if raw_steps and len(raw_steps) == len(pkt.snapshots):
        for idx in range(tail_start, len(pkt.snapshots)):
            sn = pkt.snapshots[idx]
            has_bgr = 1 if (sn.raw_bgr is not None and sn.raw_bgr.size > 0) else 0
            tlen = len(raw_steps[idx].text or "")
            sc = (has_bgr, tlen)
            if sc >= best_score:
                best_score = sc
                best = sn
    if best is not None:
        return best
    for sn in reversed(cands):
        if sn.raw_bgr is not None and sn.raw_bgr.size > 0:
            return sn
    return cands[-1]


def _encode_unchecked_thumb(snap: Snapshot | None, max_w: int = 380, quality: int = 74) -> str:
    if snap is None:
        return "" 
    """Ambil 1 foto bubble terakhir (khusus kata yang perlu dicek) sebagai data URI JPEG ringkas."""
    img = snap.raw_bgr if (snap.raw_bgr is not None and snap.raw_bgr.size > 0) else snap.norm_gray
    if img is None or img.size == 0:
        return ""
    try:
        h, w = img.shape[:2]
        if h < 2 or w < 2:
            return ""
        if w > max_w:
            nh = max(2, int(round(h * (max_w / float(w)))))
            img = cv2.resize(img, (max_w, nh), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
        if not ok:
            return ""
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")
    except Exception:
        return ""


@dataclass
class TurnPacket:
    packet_id: int
    snapshots: list[Snapshot]
    start_prefix_hint: str = ""
    next_prefix_hint: str = ""
    reason: str = ""
    last_strike_snap_idx: int = -1
    strike_count: int = 0
    opening: list[Snapshot] = field(default_factory=list)
    next_opening: list[Snapshot] = field(default_factory=list)
    handoff_at: float | None = None
    local_typed: list[str] = field(default_factory=list)


class SharedOCRAdapter:
    """Berbagi model EasyOCR milik bridge.py dengan jalur cepat PyTorch."""

    def __init__(self, reader, ocr_lock: threading.Lock):
        self._reader = reader
        self._lock = ocr_lock
        self._urgent_ev = threading.Event()
        self._torch = None
        self._f = None
        self._inv_mask = None
        self._inv_mask_upper = None
        self._img_h = 64
        try:
            import torch
            import torch.nn.functional as F

            if hasattr(reader, "recognizer") and hasattr(reader, "converter"):
                self._torch = torch
                self._f = F
                self._img_h = getattr(reader, "imgH", 64) or 64
                charset = getattr(reader.converter, "character", None)
                if charset is not None:
                    inv = torch.ones(len(charset), dtype=torch.bool)
                    inv_up = torch.ones(len(charset), dtype=torch.bool)
                    inv[0] = False
                    inv_up[0] = False
                    for idx, ch in enumerate(charset):
                        if ch in ALLOWLIST:
                            inv[idx] = False
                        if "A" <= ch <= "Z":
                            inv_up[idx] = False
                    self._inv_mask = inv
                    self._inv_mask_upper = inv_up
        except Exception:
            pass

    def read_one(self, gray: np.ndarray, allow_single: bool = True, upper_only: bool = False, urgent: bool = False) -> tuple[str, float, float]:
        if gray is None or gray.size == 0:
            return "", 0.0, 0.0
        if urgent:
            self._urgent_ev.set()
            try:
                return self._read_one_locked(gray, allow_single, upper_only)
            finally:
                self._urgent_ev.clear()
        if self._urgent_ev.is_set():
            deadline = time.perf_counter() + 0.12
            while self._urgent_ev.is_set() and time.perf_counter() < deadline:
                time.sleep(0.004)
        return self._read_one_locked(gray, allow_single, upper_only)

    def _read_one_locked(self, gray: np.ndarray, allow_single: bool = True, upper_only: bool = False) -> tuple[str, float, float]:
        with self._lock:
            if self._torch is not None and self._reader is not None:
                res = self._read_fast(gray, upper_only=upper_only)
                if res is not None:
                    txt, conf, weak = res
                    if txt and (allow_single or len(txt) >= 2):
                        return txt, conf, weak
            if self._reader is None:
                return "", 0.0, 0.0
            try:
                al = "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if upper_only else ALLOWLIST
                out = self._reader.readtext(gray, detail=1, allowlist=al, paragraph=False)
            except Exception:
                return "", 0.0, 0.0
            if not out:
                return "", 0.0, 0.0
            parts = []
            confs = []
            for item in out:
                w = _CLEAN_RE.sub("", str(item[1])).lower()
                if w:
                    parts.append(w)
                    confs.append(float(item[2]))
            txt = "".join(parts)
            if not txt or (not allow_single and len(txt) < 2):
                return "", 0.0, 0.0
            return txt, (sum(confs) / len(confs)), min(confs)

    def _decode_preds(self, preds_tensor) -> list[tuple[str, float, float]]:
        vals, idxs = preds_tensor.max(dim=2)
        charset = self._reader.converter.character
        results = []
        for bi in range(preds_tensor.shape[0]):
            chars = []
            confs = []
            prev = 0
            for idx, val in zip(idxs[bi].tolist(), vals[bi].tolist()):
                if idx != 0 and idx != prev and idx < len(charset):
                    ch = charset[idx]
                    if ch.isascii() and ch.isalpha():
                        chars.append(ch.lower())
                        confs.append(float(val))
                prev = idx
            if not chars:
                results.append(("", 0.0, 0.0))
            else:
                results.append(("".join(chars), float(np.mean(confs)), float(np.min(confs))))
        return results

    @staticmethod
    def _detect_pure_i(gray: np.ndarray) -> str:
        """Deteksi geometris murni untuk awalan yang seluruh hurufnya 'I' (I, II, III, ...).
        Tahan lintas resolusi, scaling DPI (125%/150%), anti-aliasing, dan artefak sudut kotak putih."""
        if gray is None or gray.size == 0 or float(gray.mean()) < 140.0:
            return ""
        h, w = gray.shape[:2]
        if h < 12 or w < 10:
            return ""
        p05 = float(np.percentile(gray, 5))
        p90 = float(np.percentile(gray, 90))
        if p90 - p05 < 55.0:
            return ""
        base_thr = int(np.clip((p05 + p90) * 0.50, 105.0, 180.0))
        for thr in (base_thr, max(80, base_thr - 30)):
            ink = (gray <= thr).astype(np.uint8)
            n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
            comps = []
            aborted = False
            min_area = max(8, int(h * 0.25))
            for i in range(1, n):
                x, y, cw, ch, area = (int(v) for v in st[i])
                if area < min_area:
                    continue
                if ch < 0.22 * h and (x <= 2 or y <= 2 or x + cw >= w - 2 or y + ch >= h - 2):
                    continue
                if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
                    aborted = True
                    break
                comps.append((x, y, cw, ch, area))
            if aborted or not (1 <= len(comps) <= 7):
                continue
            comps.sort(key=lambda c: c[0])
            ws, hs, ys = [c[2] for c in comps], [c[3] for c in comps], [c[1] for c in comps]
            if (max(hs) - min(hs) > max(4, int(0.16 * h))
                    or max(ys) - min(ys) > max(4, int(0.16 * h))
                    or max(ws) - min(ws) > max(3, int(0.14 * h))):
                continue
            ok = True
            for x, y, cw, ch, area in comps:
                if ch < 0.32 * h or ch / max(cw, 1) < 2.0 or area / max(cw * ch, 1) < 0.72:
                    ok = False
                    break
            if ok:
                return "i" * len(comps)
        return ""

    @staticmethod
    def _fix_double_i(gray: np.ndarray, text: str) -> str:
        """Pulihkan huruf 'i' yang hilang (mis. SIK -> sk, SII -> si, IIA -> ia) bila CTC menjatuhkan/menggabungkan batang 'I'."""
        if not text or len(text) >= 7 or float(gray.mean()) < 140.0:
            return text
        h, w = gray.shape[:2]
        ink = (gray <= 130).astype(np.uint8)
        n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        comps = []
        for i in range(1, n):
            x, y, cw, ch, area = (int(v) for v in st[i])
            if ch >= max(8, int(h * 0.34)) and area >= 15 and x > 1 and x + cw < w - 1:
                comps.append((x, y, cw, ch, area))
        if len(comps) != len(text) + 1:
            return text
        comps.sort(key=lambda c: c[0])
        hs = sorted(c[3] for c in comps)
        ys = sorted(c[1] for c in comps)
        med_h = hs[len(hs) // 2]
        med_y = ys[len(ys) // 2]
        is_bar = [
            c[3] / max(c[2], 1) >= 2.2
            and c[4] / max(c[2] * c[3], 1) >= 0.78
            and abs(c[3] - med_h) <= max(3, int(0.16 * h))
            and abs(c[1] - med_y) <= max(3, int(0.16 * h))
            for c in comps
        ]
        if sum(is_bar) != text.count("i") + 1:
            return text
        # Selaraskan text dengan komponen: sisipkan tepat satu 'i' pada batang 'I' ekstra
        out = []
        ci = 0
        inserted = False
        for ch_pred in text:
            if ci >= len(comps):
                return text
            if ch_pred == "i":
                if not inserted and ci + 1 < len(comps) and is_bar[ci] and is_bar[ci + 1]:
                    out.append("ii")
                    ci += 2
                    inserted = True
                elif is_bar[ci]:
                    out.append("i")
                    ci += 1
                else:
                    return text
            else:
                if not inserted and is_bar[ci]:
                    out.append("i")
                    ci += 1
                    inserted = True
                    if ci >= len(comps):
                        return text
                if is_bar[ci]:
                    return text
                out.append(ch_pred)
                ci += 1
        if not inserted and ci == len(comps) - 1 and is_bar[ci]:
            out.append("i")
            ci += 1
            inserted = True
        return "".join(out) if (inserted and ci == len(comps)) else text

    @staticmethod
    def _disambiguate_cg(gray: np.ndarray, text: str) -> str:
        """Bedakan huruf kapital G vs C secara geometris pada kotak awalan putih (G punya palang kanan-tengah, C terbuka)."""
        if not text or ("c" not in text and "g" not in text):
            return text
        if float(gray.mean()) < 140.0:
            return text
        ink_sep = (gray < 115).astype(np.uint8)
        ink_val = (gray < 145).astype(np.uint8)
        n, _, stats, _ = cv2.connectedComponentsWithStats(ink_sep, connectivity=8)
        h_img = gray.shape[0]
        comps = []
        for i in range(1, n):
            x, y, cw, ch, area = (int(v) for v in stats[i])
            if ch >= max(8, int(h_img * 0.35)) and area >= 15:
                comps.append((x, y, cw, ch))
        if len(comps) == len(text):
            comps.sort(key=lambda c: c[0])
        else:
            ys, xs = np.where(ink_val > 0)
            if xs.size == 0:
                return text
            x0, x1 = int(xs.min()), int(xs.max()) + 1
            y0, y1 = int(ys.min()), int(ys.max()) + 1
            tot_w = x1 - x0
            ch = y1 - y0
            if tot_w < len(text) * 6 or ch < 10:
                return text
            step = tot_w / len(text)
            comps = [(int(round(x0 + i * step)), y0, max(6, int(round(step))), ch) for i in range(len(text))]
        out = list(text)
        for idx, (ch_pred, (x, y, cw, ch)) in enumerate(zip(out, comps)):
            if ch_pred not in ("c", "g") or cw < 6 or ch < 10:
                continue
            sub = ink_val[y:y + ch, x:x + cw]
            # Pita kanan-tengah: C terbuka (< 0.08), G punya palang horizontal + kaki kanan (>= 0.20)
            mid_r = sub[int(ch * 0.44):int(ch * 0.68), int(cw * 0.56):int(cw * 0.96)]
            if mid_r.size == 0:
                continue
            density = float(mid_r.mean())
            if ch_pred == "c" and density >= 0.20:
                out[idx] = "g"
            elif ch_pred == "g" and density <= 0.08:
                out[idx] = "c"
        return "".join(out)

    def _read_fast(self, gray: np.ndarray, upper_only: bool = False) -> tuple[str, float, float] | None:
        try:
            torch = self._torch
            h, w = gray.shape[:2]
            if h < 4 or w < 4:
                return "", 0.0, 0.0
            if upper_only:
                pure_i = self._detect_pure_i(gray)
                if pure_i:
                    return pure_i, 1.0, 1.0
            nh = self._img_h
            nw = max(8, int(round(w * (nh / h))))
            resized = cv2.resize(gray, (nw, nh), interpolation=cv2.INTER_LINEAR)
            bright = float(gray.mean()) >= 128.0
            primary = (255 - resized) if (upper_only and bright) else resized
            arr = (primary.astype(np.float32) * (1.0 / 127.5)) - 1.0
            t = torch.from_numpy(arr).unsqueeze(0).unsqueeze(0)
            mask = self._inv_mask_upper if upper_only else self._inv_mask
            with torch.inference_mode():
                preds = self._reader.recognizer(t, torch.zeros((1, 26), dtype=torch.long)).softmax(dim=2)
                if mask is not None:
                    preds[:, :, mask] = 0.0
                    preds = preds / preds.sum(dim=2, keepdim=True).clamp_min(1e-9)
            txt, conf, weak = self._decode_preds(preds)[0]
            if upper_only and txt:
                if weak < 0.85 or (conf < 0.90 and ("c" in txt or "g" in txt)):
                    alt_img = resized if bright else (255 - resized)
                    arr2 = (alt_img.astype(np.float32) * (1.0 / 127.5)) - 1.0
                    t2 = torch.from_numpy(arr2).unsqueeze(0).unsqueeze(0)
                    with torch.inference_mode():
                        preds2 = self._reader.recognizer(t2, torch.zeros((1, 26), dtype=torch.long)).softmax(dim=2)
                        if mask is not None:
                            preds2[:, :, mask] = 0.0
                            preds2 = preds2 / preds2.sum(dim=2, keepdim=True).clamp_min(1e-9)
                    txt2, conf2, weak2 = self._decode_preds(preds2)[0]
                    if txt2 and (conf2 > conf + 0.04 or (len(txt2) == len(txt) and txt2.replace("g", "c") == txt.replace("g", "c") and "g" in txt2 and conf2 >= 0.72)):
                        txt, conf, weak = txt2, conf2, weak2
                txt = self._fix_double_i(gray, self._disambiguate_cg(gray, txt))
            return txt, conf, weak
        except Exception:
            return None

    def read_clock(self, gray: np.ndarray) -> float | None:
        if gray is None or gray.size == 0 or self._reader is None:
            return None
        with self._lock:
            try:
                out = self._reader.readtext(gray, detail=0, allowlist="0123456789.:", paragraph=False)
            except Exception:
                return None
        raw = "".join(out).replace(":", ".")
        m = re.search(r"\d+(?:\.\d+)?", raw)
        if not m:
            return None
        try:
            return float(m.group(0))
        except ValueError:
            return None


class AlwaysOnEngine:
    """Mesin Always-On OCR sekunder yang terintegrasi ke bridge.py."""

    def __init__(
        self,
        get_reader,
        ocr_lock: threading.Lock,
        get_starts_with_region,
        get_strikes_region,
        is_roblox_foreground,
        get_roblox_rect,
        data_dir: Path,
        on_word=None,
        on_prefix=None,
        on_state=None,
        on_unconfirmed=None,
        on_scanning=None,
        log_fn=None,
    ):
        self._get_reader = get_reader
        self._ocr_lock = ocr_lock
        self._get_sw_region = get_starts_with_region
        self._get_strikes_region = get_strikes_region
        self._is_roblox_fg = is_roblox_foreground
        self._get_roblox_rect = get_roblox_rect
        self._data_dir = Path(data_dir)
        self._on_word = on_word
        self._on_prefix = on_prefix
        self._on_state = on_state
        self._on_unconfirmed = on_unconfirmed
        self._on_scanning = on_scanning
        self._log = log_fn or (lambda *_a: None)

        self.enabled = False
        self.auto_prefix = False
        self._stop = threading.Event()
        self._reset_ev = threading.Event()
        self._manual_lock = threading.Lock()
        self._manual_prompt: tuple[str, float, bool] | None = None
        self._last_manual_override: str = ""
        self._emitted_prefix_lock = threading.Lock()
        self._last_emitted_prefix: str = ""
        self._last_emitted_prefix_ts: float = 0.0
        self._prefix_hist: list[tuple[str, float]] = []

        self._ocr: SharedOCRAdapter | None = None
        self.dictionary = WordDictionary()
        self.extra_dictionary = WordDictionary()
        self._dicts_loaded = False

        self._turn_queue: queue.Queue[TurnPacket] = queue.Queue()
        self._pkt_seq = 0
        self._confirmed_packets: set[int] = set()
        self._unconfirmed_packets: set[int] = set()
        self._used_lock = threading.Lock()
        self._used_words: set[str] = set()
        self._last_accepted_word = ""
        self._last_accepted_ts = 0.0
        self._last_chain_prompt: tuple[str, str | None, float] = ("", None, 0.0)
        self._oov_seen: set[str] = set()
        self._oov_lock = threading.Lock()
        self._false_boxes_lock = threading.Lock()
        self._false_boxes: list[tuple[tuple[int, int, int, int], float]] = []

        # Keystroke lokal (0 ms, anti-chat, anti-WASD)
        self._ks_lock = threading.Lock()
        self._local_turn_active = False
        self._ks_chat_open = False
        self._ks_polluted = False
        self._ks_buf: list[str] = []
        self._ks_submitted: list[str] = []
        self._ks_hook = None

        # State ringkas untuk header UI ([ikon bridge | Aku/Lawan | kata terakhir])
        self._cur_owner = ""
        self._cur_last_word = ""
        self._threads_started = False

    def _ensure_ready(self):
        if self._ocr is None:
            reader = self._get_reader()
            if reader is not None:
                self._ocr = SharedOCRAdapter(reader, self._ocr_lock)
        if not self._dicts_loaded:
            self._dicts_loaded = True
            self.dictionary.load_default(REPO_ROOT, self._data_dir)
            if not self.dictionary.words:
                cache = self._data_dir / "ao_words_cache.txt"
                if cache.is_file() and cache.stat().st_size > 0:
                    self.dictionary._load_files([cache])
            if not self.dictionary.words:
                self._emit_state()
            extra_files: list[Path] = []
            sumber_dir = REPO_ROOT / "sumber-kata"
            if sumber_dir.is_dir():
                extra_files.extend(p for p in sorted(sumber_dir.glob("*.txt")) if p.stat().st_size > 0)
            extra_files.extend(p for p in sorted(self._data_dir.glob("luar_kamus_*.txt")) if p.stat().st_size > 0)
            if extra_files:
                self.extra_dictionary._load_files(extra_files)
            today = datetime.date.today().strftime("%Y-%m-%d")
            oov_path = self._data_dir / f"luar_kamus_{today}.txt"
            if oov_path.is_file():
                try:
                    for line in oov_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                        w = line.strip().lower()
                        if w:
                            self._oov_seen.add(w)
                except Exception:
                    pass

    def _append_oov(self, word: str) -> bool:
        w = word.strip().lower()
        if not w:
            return False
        with self._oov_lock:
            if w in self._oov_seen:
                return False
            self._oov_seen.add(w)
            today = datetime.date.today().strftime("%Y-%m-%d")
            oov_path = self._data_dir / f"luar_kamus_{today}.txt"
            try:
                oov_path.parent.mkdir(parents=True, exist_ok=True)
                with oov_path.open("a", encoding="utf-8") as f:
                    f.write(w + "\n")
                return True
            except Exception:
                return False

    def set_options(self, enabled: bool | None = None, auto_prefix: bool | None = None):
        if enabled is not None:
            self.enabled = bool(enabled)
        if auto_prefix is not None:
            self.auto_prefix = bool(auto_prefix)
        if self.enabled:
            self._start_threads()
        else:
            self._set_local_turn_active(False)
            self._cur_owner = ""
            self._emit_state()

    def _start_threads(self):
        if self._threads_started:
            self._emit_state()
            return
        self._threads_started = True
        self._stop.clear()
        try:
            self._ks_hook = keyboard.on_press(self._on_key_press, suppress=False)
        except Exception:
            self._ks_hook = None
        threading.Thread(target=self._worker_loop, daemon=True, name="ao-worker").start()
        threading.Thread(target=self._capture_loop, daemon=True, name="ao-capture").start()
        threading.Thread(target=self._prefix_watch_loop, daemon=True, name="ao-prefix").start()
        self._emit_state()

    def stop(self):
        self.enabled = False
        self._stop.set()
        self._set_local_turn_active(False)
        if self._ks_hook is not None:
            try:
                keyboard.unhook(self._ks_hook)
            except Exception:
                pass
            self._ks_hook = None

    def reset_match(self):
        self._reset_ev.set()
        with self._used_lock:
            self._used_words.clear()
        self._confirmed_packets.clear()
        self._unconfirmed_packets.clear()
        self._last_accepted_word = ""
        self._last_accepted_ts = 0.0
        self._last_chain_prompt = ("", None, 0.0)
        self._cur_last_word = ""
        self._prefix_hist = []
        with self._emitted_prefix_lock:
            self._last_emitted_prefix = ""
            self._last_emitted_prefix_ts = 0.0
        self._consume_local_keystrokes()
        with self._false_boxes_lock:
            self._false_boxes.clear()
        self._emit_state()

    def _add_false_box(self, box: tuple[int, int, int, int] | None, ttl: float = 15.0):
        if not box:
            return
        now = time.perf_counter()
        exp = now + max(1.0, float(ttl))
        with self._false_boxes_lock:
            self._false_boxes = [(b, t) for b, t in self._false_boxes if t > now and b != box][-7:]
            self._false_boxes.append((box, exp))

    def _active_false_boxes(self, now: float) -> list[tuple[int, int, int, int]]:
        with self._false_boxes_lock:
            if not self._false_boxes:
                return []
            alive = [(b, t) for b, t in self._false_boxes if t > now]
            self._false_boxes = alive
            return [b for b, _ in alive]

    def notify_manual_scan(self, prefix: str):
        p = (prefix or "").strip().lower()
        if not p or not self.enabled:
            return
        now = time.perf_counter()
        with self._manual_lock:
            self._manual_prompt = (p, now, True)
            self._last_manual_override = p
        with self._emitted_prefix_lock:
            self._last_emitted_prefix = p
            self._last_emitted_prefix_ts = now

    def _notify_auto_prefix(self, prefix: str):
        p = (prefix or "").strip().lower()
        if not p or not self.enabled:
            return
        self._remember_prefix(p)
        with self._manual_lock:
            self._manual_prompt = (p, time.perf_counter(), False)

    def _remember_prefix(self, p: str):
        now = time.perf_counter()
        hist = [(q, t) for q, t in self._prefix_hist if now - t <= 30.0]
        if not hist or hist[-1][0] != p:
            hist.append((p, now))
        self._prefix_hist = hist[-8:]

    def _reconcile_start_hint(self, pkt, raw_steps) -> None:
        """Awalan giliran bisa basi (giliran cepat terlewat). Bila bacaan OCR yakin konsisten diawali awalan
        lain yang baru saja terlihat, pakai awalan itu (mis. 'aid' basi padahal giliran sebenarnya 'ii')."""
        start = pkt.start_prefix_hint
        if not start or not self._prefix_hist:
            return
        tail = [s for s in raw_steps[max(0, pkt.last_strike_snap_idx + 1):] if s.text and s.conf >= 0.70]
        if len(tail) < 2:
            return
        if any(s.text.startswith(start) and len(s.text) > len(start) for s in tail):
            return
        longest = max(tail, key=lambda s: len(s.text)).text
        end = pkt.next_prefix_hint
        if end and not longest.endswith(end):
            return
        now = time.perf_counter()
        for q, t in reversed(self._prefix_hist):
            if q == start or len(q) < 2 or now - t > 30.0:
                continue
            supporters = sum(1 for s in tail if s.text.startswith(q) and len(s.text) > len(q))
            if supporters >= max(2, len(tail) // 2) and longest.startswith(q):
                pkt.start_prefix_hint = q
                return

    def _emit_prefix(self, prefix: str) -> bool:
        p = (prefix or "").strip().lower()
        if not p:
            return False
        self._remember_prefix(p)
        now = time.perf_counter()
        with self._emitted_prefix_lock:
            if p == self._last_emitted_prefix and now - self._last_emitted_prefix_ts < 4.0:
                return False
            self._last_emitted_prefix = p
            self._last_emitted_prefix_ts = now
        if callable(self._on_prefix):
            try:
                self._on_prefix(p)
            except Exception:
                pass
        return True

    def load_words_text(self, text: str) -> int:
        if not text:
            return 0
        cache = self._data_dir / "ao_words_cache.txt"
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(text, encoding="utf-8")
            n = self.dictionary._load_files([cache])
            self._dicts_loaded = True
            self._log("ok", f"[Always-On] Kamus disinkronkan ({n:,} kata)")
            self._emit_state()
            return n
        except Exception:
            return 0

    def _emit_state(self):
        if callable(self._on_state):
            try:
                self._on_state({
                    "enabled": self.enabled,
                    "auto_prefix": self.auto_prefix,
                    "owner": self._cur_owner,
                    "last_word": self._cur_last_word,
                    "need_dict": len(self.dictionary.words) == 0,
                })
            except Exception:
                pass

    # ---- Keystroke lokal ----
    def _set_local_turn_active(self, active: bool):
        with self._ks_lock:
            if active and not self._local_turn_active:
                self._ks_buf.clear()
                self._ks_submitted.clear()
                self._ks_chat_open = False
                self._ks_polluted = False
            self._local_turn_active = active

    def _on_local_strike(self):
        with self._ks_lock:
            self._ks_buf.clear()
            self._ks_polluted = False

    def _consume_local_keystrokes(self) -> list[str]:
        with self._ks_lock:
            out = list(self._ks_submitted)
            if self._ks_buf and not self._ks_chat_open and not self._ks_polluted:
                out.append("".join(self._ks_buf))
            self._ks_buf.clear()
            self._ks_submitted.clear()
            self._ks_chat_open = False
            self._ks_polluted = False
            return out

    def _on_key_press(self, event):
        if not self.enabled:
            return
        with self._ks_lock:
            if not self._local_turn_active:
                return
        if not self._is_roblox_fg():
            return
        try:
            if keyboard.is_pressed("ctrl") or keyboard.is_pressed("alt"):
                return
        except Exception:
            pass
        name = (getattr(event, "name", None) or "").lower()
        if not name:
            return
        with self._ks_lock:
            if not self._local_turn_active:
                return
            if name == "/":
                self._ks_chat_open = True
                self._ks_buf.clear()
                self._ks_polluted = False
                return
            if name == "esc":
                self._ks_chat_open = False
                self._ks_buf.clear()
                self._ks_polluted = False
                return
            if name == "enter":
                if self._ks_chat_open:
                    self._ks_chat_open = False
                    self._ks_buf.clear()
                    self._ks_polluted = False
                    return
                if self._ks_buf and not self._ks_polluted:
                    self._ks_submitted.append("".join(self._ks_buf))
                self._ks_buf.clear()
                self._ks_polluted = False
                return
            if self._ks_chat_open:
                return
            if name == "backspace":
                if self._ks_buf:
                    self._ks_buf.pop()
                if not self._ks_buf:
                    self._ks_polluted = False
                return
            if name == "space":
                self._ks_polluted = True
                return
            if len(name) == 1 and name.isascii() and name.isalpha():
                if not self._ks_polluted and len(self._ks_buf) < 120:
                    self._ks_buf.append(name)

    def _resolve_local_keystrokes(self, pkt: TurnPacket, used_words: set[str]) -> TurnResult | None:
        if (pkt.reason != "visual_handoff" or not pkt.local_typed
                or not pkt.start_prefix_hint or not pkt.next_prefix_hint
                or pkt.snapshots[-1].source != "local"):
            return None
        start, end = pkt.start_prefix_hint, pkt.next_prefix_hint
        last_snap = pkt.snapshots[-1]
        tile_n = 0
        if last_snap.norm_gray is not None and last_snap.norm_gray.shape[0] == 46:
            tn, rem = divmod(last_snap.norm_gray.shape[1] - 10, 32)
            if rem == 0 and 3 <= tn <= 12:
                tile_n = tn
        # Pass 1: cocok langsung dengan next_prefix_hint (normal handoff)
        for raw in reversed(pkt.local_typed[-3:]):
            if not raw or not raw.isascii() or not raw.isalpha():
                continue
            word = raw if (raw.startswith(start) and len(raw) > len(start)) else (start + raw)
            if len(word) < 3 or len(word) <= len(start) or not word.endswith(end) or word in used_words:
                continue
            if tile_n and len(word) < tile_n:
                continue
            in_dict = word in self.dictionary
            in_extra = bool(self.extra_dictionary and word in self.extra_dictionary)
            if set(raw) <= set("wasd") and not in_dict and not in_extra:
                continue
            if pkt.strike_count >= 4 and not in_dict and not in_extra and len(raw) < 3:
                continue
            return TurnResult(word, [start, word], start, end, in_dict, True, False, "keystroke lokal")
        # Pass 2: bila giliran lawan di tengah sempat terlewat (next_prefix_hint milik 2 giliran kemudian),
        # konfirmasi HANYA jika ketikan Enter terakhir persis sama dengan bacaan OCR ubin putih & ada di kamus/dataset.
        if pkt.strike_count < 4 and self._ocr is not None and last_snap.norm_gray is not None:
            ocr_txt, ocr_conf, _ = self._read_snapshots([last_snap])[0]
            if ocr_txt and ocr_conf >= 0.80:
                for raw in reversed(pkt.local_typed[-2:]):
                    if not raw or not raw.isascii() or not raw.isalpha():
                        continue
                    word = raw if (raw.startswith(start) and len(raw) > len(start)) else (start + raw)
                    if len(word) < 3 or len(word) <= len(start) or word in used_words:
                        continue
                    if word != ocr_txt:
                        continue
                    in_dict = word in self.dictionary
                    in_extra = bool(self.extra_dictionary and word in self.extra_dictionary)
                    if in_dict or in_extra:
                        return TurnResult(word, [start, word], start, "", in_dict, True, False, "keystroke + OCR lokal")
        return None

    # ---- OCR & Pemrosesan Giliran ----
    def _read_snapshots(self, samples: list[Snapshot]) -> list[tuple[str, float, float]]:
        out = []
        for snap in samples:
            if snap.reading is None:
                if self._ocr is None:
                    snap.reading = ("", 0.0, 0.0)
                else:
                    r = self._ocr.read_one(snap.norm_gray, allow_single=True)
                    if snap.source == "local":
                        r = _correct_tile_i(snap.norm_gray, r)
                    snap.reading = r
            out.append(snap.reading)
        return out

    def _quick_visual_samples(self, pkt: TurnPacket):
        if pkt.reason != "visual_handoff" or not pkt.next_prefix_hint:
            return None
        if pkt.start_prefix_hint and len(pkt.snapshots) > 14:
            start_idx = max(pkt.last_strike_snap_idx + 1, len(pkt.snapshots) - 12)
            tail_samples = pkt.snapshots[start_idx:]
            if len(tail_samples) >= 3:
                tail_reads = self._read_snapshots(tail_samples)
                start, end = pkt.start_prefix_hint, pkt.next_prefix_hint
                for snap, (word, conf, weakest) in reversed(list(zip(tail_samples, tail_reads))[-4:]):
                    if conf < 0.82 or len(word) <= len(start) or not word.startswith(start) or not word.endswith(end):
                        continue
                    in_dict = word in self.dictionary
                    has_growth = any(r and r != word and word.startswith(r) and len(r) >= len(start)
                                     for r, c, _ in tail_reads if c >= 0.65)
                    if in_dict or (weakest >= 0.65 and has_growth):
                        pkt.last_strike_snap_idx = -1
                        return tail_samples
        return None

    @staticmethod
    def _has_exact_oov_evidence(word, samples, reads, last_strike) -> bool:
        matches = 0
        for snap, (text, confidence, weakest) in zip(samples[last_strike + 1 :], reads[last_strike + 1 :]):
            if text != word or confidence < 0.84 or weakest < 0.65:
                continue
            matches += 1
            if matches >= 2 or (weakest >= 0.82 and snap.duration_ms >= 120):
                return True
        return False

    def _recover_visual_answer(self, pkt: TurnPacket, samples, reads, used_words: set[str]):
        start, end = pkt.start_prefix_hint, pkt.next_prefix_hint
        tail = list(zip(samples, reads))[pkt.last_strike_snap_idx + 1 :]
        trajectory = [text for _, (text, _, _) in tail if text]
        candidates = {}
        for snap, (raw, confidence, weakest) in tail[-6:]:
            if confidence < 0.72 or len(raw) <= len(start) or not raw.endswith(end):
                continue
            word = raw
            if not raw.startswith(start):
                observed = raw[: len(start)]
                mismatches = [(a, b) for a, b in zip(start, observed) if a != b]
                only_ijl = all({a, b} <= set("ijl") for a, b in mismatches)
                repaired = start + raw[len(start) :]
                in_any_dict = repaired in self.dictionary or bool(self.extra_dictionary and repaired in self.extra_dictionary)
                sticker_first = (
                    len(mismatches) == 1
                    and raw[1 : len(start)] == start[1:]
                    and (
                        (in_any_dict and len(raw) >= len(start) + 1)
                        or (
                            len(raw) >= len(start) + 4
                            and (
                                any(r.startswith(start) and len(r) >= len(start) + 2 for r in trajectory)
                                or (confidence >= 0.84 and len(raw) >= 6 and any(
                                    r != raw and len(r) >= 3 and (raw.startswith(r) or repaired.startswith(r)) for r in trajectory
                                ))
                            )
                        )
                    )
                )
                sticker_extra = (
                    len(raw) >= len(start) + 5
                    and raw[1:].startswith(start)
                    and (raw[1:] in self.dictionary or bool(self.extra_dictionary and raw[1:] in self.extra_dictionary))
                )
                clipped_word = start[0] + raw
                sticker_clipped = (
                    len(start) >= 2
                    and raw.startswith(start[1:])
                    and len(raw) >= len(start) + 3
                    and (
                        clipped_word in self.dictionary
                        or bool(self.extra_dictionary and clipped_word in self.extra_dictionary)
                        or (confidence >= 0.82 and len(start) >= 3)
                        or (confidence >= 0.84 and len(raw) >= 6 and any(
                            r != raw and len(r) >= 3 and (raw.startswith(r) or clipped_word.startswith(r)) for r in trajectory
                        ))
                    )
                )
                if len(start) < 2:
                    continue
                if sticker_extra:
                    word = raw[1:]
                elif sticker_clipped:
                    word = clipped_word
                elif only_ijl or sticker_first:
                    word = repaired
                else:
                    continue
            if word in used_words or len(word) < 3:
                continue
            in_dict = word in self.dictionary
            prior_reads = {r for r in trajectory if r != raw and len(start) <= len(r) < len(raw) and (raw.startswith(r) or word.startswith(r))}
            typing_growth = bool(prior_reads)
            exact = self._has_exact_oov_evidence(word, samples, reads, pkt.last_strike_snap_idx)
            strong_growth = len(raw) >= 8 and len({r for r in prior_reads if len(r) >= len(raw) - 3}) >= 2
            terminal_read = raw == trajectory[-1] and confidence >= 0.88 and (weakest >= 0.65 or (strong_growth and weakest >= 0.50))
            fast_oov_boundary = (
                start != end
                and len(start) >= 2
                and len(end) >= 2
                and raw == trajectory[-1]
                and confidence >= 0.88
                and weakest >= 0.62
                and not _looks_like_freestyle_gibberish(word)
            )
            clean_boundary = (start != end and terminal_read and typing_growth) or fast_oov_boundary
            if in_dict or exact or clean_boundary:
                note = "Awalan dikoreksi" if word != raw else "Terkonfirmasi"
                candidates[word] = TurnResult(word, trajectory, start, end, in_dict, True, word != raw, note)

        # Autocomplete 3 lapis (HANYA untuk lawan dan strike < 4!)
        if not candidates and start != end and pkt.strike_count < 4 and pkt.snapshots[-1].source == "opponent":
            unique_frags = list(dict.fromkeys(raw for _, (raw, conf, _) in tail[-4:] if len(raw) >= 3 and conf >= 0.68))
            dict_comps: set[str] = set()
            for part in unique_frags:
                if part.startswith(start) and len(part) > len(start):
                    lim = 8 if len(part) >= max(4, len(start) + 2) else 4
                    for w in self.dictionary.find_completions(part, end, max_extra=lim):
                        if w not in used_words:
                            dict_comps.add(w)
            if len(dict_comps) == 1:
                w = dict_comps.pop()
                candidates[w] = TurnResult(w, trajectory, start, end, True, True, True, "Dilengkapi unik dari kamus")
            elif len(dict_comps) > 1:
                return None

            if not candidates and self.extra_dictionary and len(self.extra_dictionary.words) > 0:
                extra_comps: set[str] = set()
                for part in unique_frags:
                    if part.startswith(start) and len(part) > len(start):
                        lim = 8 if len(part) >= max(4, len(start) + 2) else 4
                        for w in self.extra_dictionary.find_completions(part, end, max_extra=lim):
                            if w not in used_words and w not in self.dictionary:
                                extra_comps.add(w)
                if len(extra_comps) == 1:
                    w = extra_comps.pop()
                    candidates[w] = TurnResult(w, trajectory, start, end, False, True, True, "Dilengkapi unik dari dataset")
                elif len(extra_comps) > 1:
                    return None

            if not candidates and len(end) >= 2:
                oov_matches: set[str] = set()
                for _, (part, conf, _) in tail[-3:]:
                    if conf < 0.78 or not part.startswith(start) or len(part) < max(len(start) + 2, 5):
                        continue
                    for k in range(min(len(part), len(end)) - 1, 0, -1):
                        if part.endswith(end[:k]) and 1 <= len(end) - k <= 2:
                            joined = part + end[k:]
                            if joined not in used_words and joined not in self.dictionary and not _looks_like_freestyle_gibberish(joined):
                                oov_matches.add(joined)
                            break
                if len(oov_matches) == 1:
                    w = oov_matches.pop()
                    candidates[w] = TurnResult(w, trajectory, start, end, False, True, True, f"Overlap '{end}'")

            # Lapis 4: kata unik kamus dari pasangan (start -> end) saat lawan mengetik sangat cepat (< 80 ms)
            if not candidates and len(start) >= 2 and len(end) >= 2 and self.dictionary.words:
                pair_hits = [
                    w for w in self.dictionary.words
                    if len(w) >= 3 and len(w) > max(len(start), len(end))
                    and w.startswith(start) and w.endswith(end) and w not in used_words
                ]
                if len(pair_hits) == 1:
                    w = pair_hits[0]
                    candidates[w] = TurnResult(w, trajectory, start, end, True, True, True, "Unik dari awalan+akhiran kamus")

        if len(candidates) == 1:
            return next(iter(candidates.values()))
        return None

    def _emit_confirmed(self, res: TurnResult, speaker: str, pkt_id: int, img_uri: str = ''):
        self._confirmed_packets.add(pkt_id)
        self._last_accepted_word = res.word
        self._last_accepted_ts = time.perf_counter()
        self._cur_last_word = res.word
        with self._used_lock:
            self._used_words.add(res.word)
        oov_added = False if res.in_dictionary else self._append_oov(res.word)
        self._emit_state()
        if callable(self._on_word):
            try:
                self._on_word({
                    "word": res.word,
                    "speaker": speaker,
                    "in_dict": res.in_dictionary,
                    "oov_added": oov_added,
                    "start": res.start_prefix,
                    "next": res.next_prefix,
                    "note": res.note,
                    "img": img_uri,
                })
            except Exception:
                pass
        self._log("ok", f"[Always-On] {speaker}: *{res.word}* ({'kamus' if res.in_dictionary else 'LUAR KAMUS'})")

    def _process_packet(self, pkt: TurnPacket):
        if not pkt.snapshots or pkt.packet_id in self._confirmed_packets:
            return
        if not pkt.start_prefix_hint or not pkt.next_prefix_hint:
            return
        with self._used_lock:
            used_snap = set(self._used_words)

        if pkt.local_typed and pkt.snapshots[-1].source == "local":
            ks_res = self._resolve_local_keystrokes(pkt, used_snap)
            if ks_res is not None:
                img_uri = _encode_unchecked_thumb(_best_thumb_snap(pkt), max_w=320, quality=68)
                self._emit_confirmed(ks_res, "kamu", pkt.packet_id, img_uri)
                return

        fast_samples = self._quick_visual_samples(pkt)
        samples = fast_samples or pkt.snapshots
        reads = self._read_snapshots(samples)
        raw_steps = [StepRead(txt, conf, min_c, snap.duration_ms) for (txt, conf, min_c), snap in zip(reads, samples)]

        self._reconcile_start_hint(pkt, raw_steps)
        results, _ = resolve_turns_detailed(
            raw_steps,
            pkt.start_prefix_hint,
            pkt.next_prefix_hint,
            self.dictionary,
            prev_word=self._last_accepted_word,
            used_words=used_snap,
            last_strike_snap_idx=pkt.last_strike_snap_idx,
        )
        late = [s.text for s in raw_steps[pkt.last_strike_snap_idx + 1 :]
                if s.text and s.conf >= 0.65 and len(s.text) > len(pkt.start_prefix_hint)][-8:]
        results = [
            r for r in results
            if r.end_matched and r.word.startswith(pkt.start_prefix_hint) and len(r.word) >= 3
            and not (pkt.strike_count >= 4 and r.reconstructed)
            and (r.in_dictionary or self._has_exact_oov_evidence(r.word, samples, reads, pkt.last_strike_snap_idx))
            and any(t == r.word or (r.in_dictionary and len(t) >= 4 and (r.word.startswith(t) or _levenshtein(t, r.word) <= 1)) for t in late)
        ]
        if not results:
            rec = self._recover_visual_answer(pkt, samples, reads, used_snap)
            if rec is not None:
                results = [rec]
        if len(results) != 1:
            if pkt.strike_count < 4 and pkt.packet_id not in self._unconfirmed_packets:
                self._unconfirmed_packets.add(pkt.packet_id)
                speaker = "kamu" if pkt.snapshots[-1].source == "local" else "lawan"
                tail_texts = [s.text for s in raw_steps[pkt.last_strike_snap_idx + 1 :] if s.text]
                all_texts = [s.text for s in raw_steps if s.text]
                preview = tail_texts[-1] if tail_texts else (all_texts[-1] if all_texts else pkt.start_prefix_hint)
                # Jika kotak lawan sama sekali tidak pernah terbaca mulai dengan huruf awalan giliran
                # (mis. latar cokelat + mahkota / nametag), tandai koordinatnya agar giliran berikutnya dilewati.
                if speaker == "lawan" and pkt.start_prefix_hint and all_texts:
                    p0 = pkt.start_prefix_hint[0]
                    matched_prefix = any(t.startswith(pkt.start_prefix_hint) or (len(pkt.start_prefix_hint) >= 2 and t.startswith(p0)) for t in all_texts)
                    if not matched_prefix:
                        bad_box = next((s.box for s in reversed(pkt.snapshots) if s.box is not None), None)
                        if bad_box is not None:
                            self._add_false_box(bad_box, ttl=20.0)
                img_uri = _encode_unchecked_thumb(_best_thumb_snap(pkt, raw_steps))
                if callable(self._on_unconfirmed):
                    try:
                        self._on_unconfirmed({
                            "preview": preview,
                            "start": pkt.start_prefix_hint,
                            "next": pkt.next_prefix_hint,
                            "speaker": speaker,
                            "img": img_uri,
                        })
                    except Exception:
                        pass
                self._log("w", f"[Always-On] Perlu cek ({speaker}): {preview or '?'} ({pkt.start_prefix_hint} -> {pkt.next_prefix_hint})")
            return
        res = results[0]
        if res.word == self._last_accepted_word:
            return
        speaker = "kamu" if pkt.snapshots[-1].source == "local" else "lawan"
        img_uri = _encode_unchecked_thumb(_best_thumb_snap(pkt, raw_steps), max_w=320, quality=68)
        self._emit_confirmed(res, speaker, pkt.packet_id, img_uri)

    def _worker_loop(self):
        while not self._stop.is_set():
            try:
                pkt = self._turn_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            try:
                if self.enabled:
                    self._ensure_ready()
                    self._process_packet(pkt)
            except Exception:
                pass
            finally:
                self._turn_queue.task_done()

    def _prefix_watch_loop(self):
        """Pemantau cepat kotak 'Starts with' (~40 fps) agar auto-prefix masuk searchbar secepat scan manual."""
        last_thumb = None
        last_emitted = ""
        pending_cand = ""
        last_ocr_ts = 0.0
        with mss.mss() as sct:
            while not self._stop.is_set():
                if not self.enabled or not self.auto_prefix:
                    last_thumb = None
                    last_emitted = ""
                    pending_cand = ""
                    time.sleep(0.15)
                    continue
                if self._reset_ev.is_set():
                    last_thumb = None
                    last_emitted = ""
                    pending_cand = ""
                sw_region = self._get_sw_region()
                if not sw_region or self._ocr is None or not self._get_roblox_rect():
                    time.sleep(0.10)
                    continue
                t0 = time.perf_counter()
                try:
                    shot = np.array(sct.grab(sw_region))[:, :, :3]
                    small = cv2.resize(cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY), (28, 10), interpolation=cv2.INTER_AREA)
                    changed = last_thumb is None or float(np.mean(np.abs(small.astype(np.float32) - last_thumb.astype(np.float32)))) >= 4.5
                    if changed or (pending_cand and t0 - last_ocr_ts >= 0.020):
                        last_thumb = small
                        last_ocr_ts = t0
                        _, norm = extract_starts_with_box(shot)
                        if norm is not None:
                            prefix, conf, _ = self._ocr.read_one(norm, allow_single=True, upper_only=True, urgent=True)
                            if _valid_prompt(prefix, conf):
                                if prefix != last_emitted and (conf >= 0.91 or prefix == pending_cand):
                                    last_emitted = prefix
                                    pending_cand = ""
                                    self._notify_auto_prefix(prefix)
                                    self._log("i", f"[Always-On] Awalan: {prefix}")
                                    self._emit_prefix(prefix)
                                elif prefix != last_emitted:
                                    pending_cand = prefix
                                else:
                                    pending_cand = ""
                            else:
                                pending_cand = ""
                        else:
                            pending_cand = ""
                except Exception:
                    pass
                dt = time.perf_counter() - t0
                if dt < 0.015:
                    time.sleep(0.015 - dt)

    def _capture_loop(self):
        tracker = TurnTracker()
        strikes = StrikeCounter()
        tracked_box = None
        tracked_at = 0.0
        tracked_sig = None
        tracked_changed_at = 0.0
        retry_packet = None
        retry_turn = None
        prompt_read = None
        prompt_turn = None
        clock_read = None
        clock_turn = None
        last_clock_sample = float("-inf")
        last_owner = ""

        def queue_handoff():
            nonlocal retry_packet, retry_turn
            old, new = tracker.previous, tracker.active
            tracker.previous = None
            if old is not None and old.prefix and retry_packet and retry_turn is old:
                retry_packet.next_prefix_hint = old.prefix
                self._turn_queue.put(retry_packet)
                retry_packet = None
            local_typed = self._consume_local_keystrokes() if (old and old.source == "local") else []
            self._set_local_turn_active(new is not None and new.source == "local")
            if old is None or old.strike_count >= 5 or old.timed_out or not old.snapshots:
                return
            self._pkt_seq += 1
            pkt = TurnPacket(
                packet_id=self._pkt_seq,
                snapshots=old.snapshots,
                start_prefix_hint=old.prefix,
                next_prefix_hint=new.prefix if new else "",
                reason="visual_handoff",
                last_strike_snap_idx=old.last_strike,
                strike_count=old.strike_count,
                opening=old.opening,
                next_opening=list(new.opening) if new else [],
                handoff_at=tracker.handoff_at,
                local_typed=local_typed,
            )
            retry_packet = replace(pkt) if (new and not new.prefix) else None
            retry_turn = new
            self._turn_queue.put(pkt)

        with mss.mss() as sct, ThreadPoolExecutor(max_workers=1) as scan_pool:
            while not self._stop.is_set():
                if not self.enabled:
                    time.sleep(0.25)
                    continue
                self._ensure_ready()
                started = time.perf_counter()
                if self._reset_ev.is_set():
                    self._reset_ev.clear()
                    tracker = TurnTracker()
                    strikes = StrikeCounter()
                    tracked_box = None
                    retry_packet = retry_turn = None
                    last_clock_sample = float("-inf")
                    last_owner = ""

                viewport = self._get_roblox_rect()
                sw_region = self._get_sw_region()
                strike_region = self._get_strikes_region()
                crop, gray, box, source = (None, None, None, None)
                if viewport:
                    try:
                        crop, gray, box, source = find_window_bubble(
                            sct, viewport, [sw_region, strike_region],
                            tracked_box if started - tracked_at <= 0.45 else None,
                            ignored_boxes=self._active_false_boxes(started),
                        )
                    except Exception:
                        pass

                if source == "opponent":
                    sig = ink_signature(gray) if gray is not None else None
                    if sig is not None and signatures_differ(tracked_sig, sig):
                        tracked_sig = sig
                        tracked_changed_at = started
                    if tracked_box is not None and started - tracked_changed_at >= 0.55:
                        tracked_box = None
                        tracked_sig = None
                    else:
                        tracked_box, tracked_at = box, started
                    if tracker.active is None or tracker.active.source != "local":
                        self._set_local_turn_active(False)
                elif source == "local":
                    tracked_box = None
                    tracked_sig = None
                    self._set_local_turn_active(True)

                # Sinkronisasi jika user menekan hotkey scan manual (\) atau auto-prefix
                with self._manual_lock:
                    mp = self._manual_prompt
                    self._manual_prompt = None
                if mp is not None:
                    mp_prefix, mp_ts, mp_is_manual = mp
                    if tracker.scan(mp_prefix, source, mp_ts, force_override=mp_is_manual) == "current":
                        if retry_packet and tracker.active is retry_turn and tracker.candidate is None and started - retry_packet.handoff_at <= 3:
                            retry_packet.next_prefix_hint = mp_prefix
                            self._turn_queue.put(retry_packet)
                            retry_packet = None

                if clock_read is not None and clock_read.done():
                    try:
                        secs = clock_read.result()
                        if secs is not None and clock_turn is not None:
                            clock_turn.record_clock(secs)
                    except Exception:
                        pass
                    clock_read = None
                if (viewport and tracker.active is not None and source == tracker.active.source
                        and started - tracker.handoff_at >= 8
                        and started - last_clock_sample >= 0.22 and clock_read is None and self._ocr is not None):
                    last_clock_sample = started
                    try:
                        img = grab_match_clock(sct, viewport)
                        if img is not None:
                            clock_turn = tracker.active
                            clock_read = scan_pool.submit(self._ocr.read_clock, img)
                    except Exception:
                        pass

                if tracker.previous is not None and tracker.candidate_frames >= 2 and tracker.candidate is not None and tracker.candidate.source == source:
                    queue_handoff()

                if strike_region and viewport and tracker.active is not None:
                    try:
                        st_img = np.array(sct.grab(strike_region))[:, :, :3]
                        cnt, prev_cnt = strikes.update(st_img)
                        striker = tracker.active.source
                        if cnt > prev_cnt and (source == striker or cnt == 5):
                            tracker.strike(cnt, striker)
                            if striker == "local" and started - tracker.handoff_at >= 0.45:
                                self._on_local_strike()
                    except Exception:
                        pass

                if prompt_read is not None and prompt_read.done():
                    try:
                        prefix, confidence, _ = prompt_read.result()
                    except Exception:
                        prefix, confidence = "", 0.0
                    valid = prefix if _valid_prompt(prefix, confidence) else ""
                    if tracker.finish_auto_scan(prompt_turn, valid, source, started, confidence):
                        if tracker.previous is not None:
                            queue_handoff()
                        if retry_packet and tracker.active is retry_turn and tracker.candidate is None and started - retry_packet.handoff_at <= 3:
                            retry_packet.next_prefix_hint = valid
                            self._turn_queue.put(retry_packet)
                            retry_packet = None
                        if self.auto_prefix and valid:
                            self._emit_prefix(valid)
                    prompt_read = None

                if viewport and sw_region and prompt_read is None and clock_read is None and self._ocr is not None:
                    turn = tracker.begin_auto_scan(started, source)
                    if turn is not None:
                        try:
                            _, norm = grab_starts_with_box(sct, sw_region)
                            if norm is None:
                                turn.record_auto_prefix("")
                            else:
                                prompt_turn = turn
                                prompt_read = scan_pool.submit(self._ocr.read_one, norm, True, True, True)
                        except Exception:
                            pass

                snap = Snapshot(gray, crop, started, source=source, box=box) if gray is not None else None
                before = tracker.active
                tracker.observe(started, source, snap)
                if tracker.active is not before:
                    strikes = StrikeCounter()
                    queue_handoff()
                    owner = "kamu" if (tracker.active and tracker.active.source == "local") else ("lawan" if tracker.active else "")
                    if owner != last_owner:
                        last_owner = owner
                        self._cur_owner = owner
                        self._emit_state()
                        if owner:
                            self._log("i", f"[Always-On] Giliran: {owner}")

                if tracker.active is not None and started - tracker.last_visible >= 6.0:
                    tracker.active = None
                    strikes = StrikeCounter()
                    self._set_local_turn_active(False)
                    if last_owner != "":
                        last_owner = ""
                        self._cur_owner = ""
                        self._emit_state()

                dt = time.perf_counter() - started
                if dt < 0.03:
                    time.sleep(0.03 - dt)
