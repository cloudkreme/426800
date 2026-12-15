"""
Deteksi & normalisasi kotak/bubble ketikan yang bebas warna & bebas skin (skin-agnostic).

Bekerja untuk:
- Kotak putih bawaan (Normal)
- Kotak hitam / gelap (mis. Kucing)
- Kotak berwarna solid (mis. Es Krim, Hiu, Jagung, Sahara, Senjata, Anggur, Kapibara, Apel, Sakura)
- Kotak bergradasi vertikal / horizontal / diagonal & huruf bergaris tepi putih
  (mis. Nanas, Strawberry, Blueberry, Peony, Sovereign, Aurora, Frost, Witch, VIP, dll.)
- Skin baru apa pun yang mungkin dirilis di masa depan
- Tahan terhadap stiker/ikon dekorasi di pojok kiri-atas bubble
- Penghitung 5 indikator silang merah (X X X X X) untuk deteksi salah jawab & ganti giliran 5/5
"""
from __future__ import annotations

import cv2
import numpy as np
import mss


# =============================================================================
# 1. Helper Validasi Kotak Putih (Jalur Cepat untuk Skin Normal)
# =============================================================================
def is_white_prompt_box(g: np.ndarray) -> bool:
    """Pastikan potongan gambar benar-benar kotak putih berhuruf gelap tajam."""
    if g is None or getattr(g, "ndim", 0) != 2:
        return False
    h, w = g.shape
    if h < 14 or w < 12:
        return False
    w225 = float((g >= 225).mean())
    d115 = float((g <= 115).mean())
    mid = float(((g > 120) & (g < 215)).mean())
    bh = max(1, h // 8)
    tb = float((np.vstack([g[:bh, :], g[-bh:, :]]) >= 220).mean())
    return w225 >= 0.42 and 0.025 <= d115 <= 0.62 and mid <= 0.32 and tb >= 0.60


def _has_dark_outline(gray: np.ndarray, x: int, y: int, w: int, h: int) -> bool:
    H, W = gray.shape
    if w >= W * 0.94 and h >= H * 0.94:
        return False
    ring = max(3, min(8, h // 8))
    samples = []
    if y >= ring:
        samples.append(gray[y - ring : y, x + w // 6 : x + w - w // 6].ravel())
    if y + h + ring <= H:
        samples.append(gray[y + h : y + h + ring, x + w // 6 : x + w - w // 6].ravel())
    if x >= ring:
        samples.append(gray[y + h // 6 : y + h - h // 6, x - ring : x].ravel())
    if x + w + ring <= W:
        samples.append(gray[y + h // 6 : y + h - h // 6, x + w : x + w + ring].ravel())
    if not samples:
        return True
    border_px = np.concatenate(samples)
    if border_px.size == 0:
        return True
    return float((border_px <= 135).mean()) >= 0.18


def _mask_excluded_regions(shot: np.ndarray, grab_reg: dict, excludes: list[dict] | None):
    """Tutup area lain (mis. kotak 'Starts with') bila tumpang tindih dengan Area Kotak Ketikan."""
    if not excludes:
        return
    H, W = shot.shape[:2]
    gl, gt = grab_reg["left"], grab_reg["top"]
    for ex in excludes:
        if not ex:
            continue
        x0 = max(0, ex["left"] - gl)
        y0 = max(0, ex["top"] - gt)
        x1 = min(W, ex["left"] + ex["width"] - gl)
        y1 = min(H, ex["top"] + ex["height"] - gt)
        if x1 > x0 and y1 > y0:
            shot[y0:y1, x0:x1] = 0


# =============================================================================
# 2. Normalisasi Teks Bebas Warna (CIELAB Background Distance + Hapus Stiker)
# =============================================================================
def _estimate_row_bg_lab(crop_bgr: np.ndarray) -> tuple[np.ndarray, float]:
    """
    Estimasi warna latar per baris & kolom dari strip tepi dalam bubble di ruang BGR
    (sesuai ruang warna gradasi UI Roblox), lalu konversi ke CIELAB agar gradasi
    vertikal, horizontal, maupun diagonal bernilai dE ~ 0 di seluruh latar.
    """
    H, W = crop_bgr.shape[:2]
    bgr_f = crop_bgr.astype(np.float32)
    sw = max(2, min(14, int(round(W * 0.11))))
    off = 1 if W >= 24 else 0

    right_strip = bgr_f[:, W - sw - off : W - off, :]
    left_strip = bgr_f[:, off : off + sw, :]

    bg_r = np.median(right_strip, axis=1)  # (H, 3)
    bg_l = np.median(left_strip, axis=1)   # (H, 3)

    if right_strip.shape[1] >= 3:
        h_diff = float(np.abs(np.diff(right_strip, n=2, axis=1)).mean())
    elif right_strip.shape[1] == 2:
        h_diff = float(np.abs(np.diff(right_strip, axis=1)).mean())
    else:
        h_diff = 0.0
    v_diff = float(np.abs(np.diff(bg_r, n=2, axis=0)).mean()) if H >= 4 else 0.0
    roughness = (h_diff + 0.5 * v_diff) * 0.5

    half = max(1, H // 2)
    diff_lr = bg_l - bg_r
    base_lr = np.median(diff_lr[half:, :], axis=0)
    dev_l = np.linalg.norm(diff_lr - base_lr, axis=1)

    if float(np.median(dev_l[half:])) > 28.0:
        bg_l_clean = bg_r.copy()
    else:
        bg_l_clean = bg_l.copy()
        polluted = dev_l > 28.0
        if np.any(polluted):
            bg_l_clean[polluted] = bg_r[polluted] + base_lr

    if H >= 5:
        k = np.array([0.25, 0.5, 0.25], dtype=np.float32)
        for ch in range(3):
            bg_r[:, ch] = np.convolve(np.pad(bg_r[:, ch], 1, mode="edge"), k, mode="valid")
            bg_l_clean[:, ch] = np.convolve(np.pad(bg_l_clean[:, ch], 1, mode="edge"), k, mode="valid")

    xl = off + (sw - 1) * 0.5
    xr = (W - off - 1) - (sw - 1) * 0.5
    t = ((np.arange(W, dtype=np.float32) - xl) / max(xr - xl, 1.0))[None, :, None]
    bg_bgr = np.clip((1.0 - t) * bg_l_clean[:, None, :] + t * bg_r[:, None, :], 0, 255).astype(np.uint8)
    bg_lab = cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    return bg_lab, roughness


def _clean_and_count_glyphs(de: np.ndarray) -> tuple[np.ndarray, int]:
    """
    1. Hapus artefak stiker pojok kiri-atas atau serpihan garis tepi yang menyentuh pinggir crop.
    2. Hitung berapa banyak komponen huruf yang mengambang bersih di dalam interior.
    """
    H, W = de.shape
    p95 = float(np.percentile(de, 95))
    if p95 < 15.0:
        return de, 0
    thr = max(16.0, p95 * 0.32)
    fg = (de >= thr).astype(np.uint8)
    n, labels, st, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    if n < 2:
        return de, 0

    out = de.copy()
    glyph_count = 0

    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in st[i])
        touch_l = x <= 1
        touch_t = y <= 1
        touch_r = (x + cw) >= W - 2
        touch_b = (y + ch) >= H - 2

        if touch_l or touch_t or touch_r or touch_b:
            is_thin_border = (
                ((touch_t or touch_b) and ch <= max(3, int(H * 0.14)))
                or ((touch_l or touch_r) and cw <= max(3, int(W * 0.10)))
            )
            is_topleft_sticker = (
                (touch_l and touch_t)
                or (touch_l and y + ch <= int(H * 0.65) and x + cw <= int(W * 0.45))
                or (touch_t and x + cw <= int(W * 0.45) and y + ch <= int(H * 0.55))
            )
            cy = y + ch / 2.0
            off_center_edge = (cy < H * 0.22 or cy > H * 0.80) and ch < H * 0.45
            if is_thin_border or is_topleft_sticker or off_center_edge:
                out[labels == i] = 0.0
            continue

        if (
            area >= max(16, int(H * H * 0.015))
            and (H * 0.20) <= ch <= (H * 0.88)
            and cw >= max(3, int(H * 0.07))
            and (y + ch / 2.0) >= H * 0.25
            and (y + ch / 2.0) <= H * 0.78
        ):
            glyph_count += 1

    return out, glyph_count


def normalize_bubble_for_ocr(crop_bgr: np.ndarray) -> tuple[np.ndarray, dict]:
    """
    Ubah potongan bubble BGR (skin apa pun) menjadi gambar abu-abu bersih
    (tinta huruf gelap tajam di latar putih bersih) siap OCR + metrik validasi.
    """
    H, W = crop_bgr.shape[:2]
    lab = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    bg_field, roughness = _estimate_row_bg_lab(crop_bgr)

    diff = lab - bg_field
    de = np.sqrt(diff[:, :, 0] ** 2 + 1.6 * (diff[:, :, 1] ** 2) + 1.6 * (diff[:, :, 2] ** 2))
    de, glyph_count = _clean_and_count_glyphs(de)

    y0, y1 = max(1, int(H * 0.12)), min(H - 1, int(H * 0.88))
    mid_de = de[y0:y1, :] if y1 > y0 else de

    p95 = float(np.percentile(mid_de, 95))
    p99 = float(np.percentile(mid_de, 99))
    bg_frac = float((de <= 18.0).mean())
    ink_thr = max(20.0, min(32.0, p95 * 0.42))
    ink_frac = float((mid_de >= ink_thr).mean())

    bh = max(1, int(H * 0.10))
    bw = max(1, int(W * 0.08))
    bot_clean = float((de[-bh:, :] <= 22.0).mean())
    right_clean = float((de[:, -bw:] <= 22.0).mean())
    top_right_clean = float((de[:bh, W // 2 :] <= 22.0).mean()) if W >= 8 else 1.0

    lo = max(9.0, float(np.percentile(de, 40)) + 4.0)
    hi = max(lo + 14.0, min(p99, max(p95 * 1.15, 36.0)))
    norm = np.clip((de - lo) / max(hi - lo, 1.0), 0.0, 1.0)
    norm = np.power(norm, 0.85)
    norm_gray = (255.0 * (1.0 - norm)).astype(np.uint8)

    metrics = {
        "roughness": roughness,
        "p95_de": p95,
        "bg_frac": bg_frac,
        "ink_frac": ink_frac,
        "bot_clean": bot_clean,
        "right_clean": right_clean,
        "top_right_clean": top_right_clean,
        "glyph_count": glyph_count,
    }
    return norm_gray, metrics


def _metrics_look_like_bubble(m: dict) -> bool:
    """Verifikasi ketat agar latar 3D saat kamera bergeser selalu ditolak (0 false positive)."""
    return (
        m["glyph_count"] >= 1
        and m["roughness"] <= 6.5
        and m["p95_de"] >= 28.0
        and m["bg_frac"] >= 0.34
        and 0.03 <= m["ink_frac"] <= 0.68
        and m["bot_clean"] >= 0.65
        and m["right_clean"] >= 0.70
        and m["top_right_clean"] >= 0.60
    )


def split_bubble_glyphs(gray: np.ndarray) -> list[np.ndarray]:
    height, width = gray.shape
    mask = (gray < 150).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    letters = sorted((x, y, w, h) for x, y, w, h, area in stats[1:count]
                     if area >= max(8, height * height * .008) and .27 * height <= h <= .87 * height
                     and y > 0 and y + h < height and x > 0 and x + w < width
                     and abs(y + h / 2 - height / 2) <= .17 * height)
    if not 3 <= len(letters) <= 24:
        return []
    previous_right = 0
    for x, y, w, h in letters:
        if x < previous_right:
            return []
        previous_right = x + w
    heights = [h for _, _, _, h in letters]
    if min(heights) < .72 * max(heights):
        return []
    return [np.pad(gray[y:y + h, x:x + w], 5, constant_values=255) for x, y, w, h in letters]


# =============================================================================
# 3. Detektor Kotak / Bubble Multi-Skin (Putih + Berwarna + Gelap + Gradasi)
# =============================================================================
def _color_edges(bgr: np.ndarray) -> np.ndarray:
    """Deteksi tepi multi-kanal di ruang CIELAB (tajam pada border warna-ke-warna seperti Sakura/Jagung)."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    e0 = cv2.Canny(lab[:, :, 0], 45, 130)
    e1 = cv2.Canny(lab[:, :, 1], 30, 95)
    e2 = cv2.Canny(lab[:, :, 2], 30, 95)
    return cv2.bitwise_or(e0, cv2.bitwise_or(e1, e2))


def _border_support(edges: np.ndarray, x: int, y: int, w: int, h: int) -> tuple[float, float, float, float]:
    H, W = edges.shape
    band = max(2, min(4, int(round(h * 0.08))))

    def h_cov(yc: int, x0: int, x1: int) -> float:
        ya, yb = max(0, yc - band), min(H, yc + band + 1)
        xa, xb = max(0, x0), min(W, x1)
        if yb <= ya or xb <= xa:
            return 0.0
        return float((edges[ya:yb, xa:xb].max(axis=0) > 0).mean())

    def v_cov(xc: int, y0: int, y1: int) -> float:
        xa, xb = max(0, xc - band), min(W, xc + band + 1)
        ya, yb = max(0, y0), min(H, y1)
        if yb <= ya or xb <= xa:
            return 0.0
        return float((edges[ya:yb, xa:xb].max(axis=1) > 0).mean())

    tx0, tx1 = x + int(w * 0.25), x + int(w * 0.88)
    bx0, bx1 = x + int(w * 0.14), x + int(w * 0.86)
    ly0, ly1 = y + int(h * 0.30), y + int(h * 0.86)
    ry0, ry1 = y + int(h * 0.16), y + int(h * 0.84)

    return (
        h_cov(y, tx0, tx1),
        h_cov(y + h - 1, bx0, bx1),
        v_cov(x, ly0, ly1),
        v_cov(x + w - 1, ry0, ry1),
    )


def _refine_box_from_edges(edges: np.ndarray, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
    """Rapatkan sisi atas/kiri bila kontur luar ikut merangkul stiker di pojok kiri-atas."""
    H, W = edges.shape
    x0, y0, x1, y1 = max(0, x), max(0, y), min(W - 1, x + w), min(H - 1, y + h)
    bw, bh = x1 - x0, y1 - y0
    if bw < 16 or bh < 16:
        return x, y, w, h

    sub_top = edges[y0 : y0 + int(bh * 0.40), x0 + int(bw * 0.35) : x1 - max(2, int(bw * 0.12))]
    if sub_top.size > 0:
        row_cov = (sub_top > 0).mean(axis=1)
        strong_rows = np.where(row_cov >= 0.45)[0]
        if strong_rows.size > 0 and strong_rows[0] > 2:
            y0 = y0 + int(strong_rows[0])

    bh2 = y1 - y0
    if bh2 >= 14:
        sub_left = edges[y0 + int(bh2 * 0.35) : y1 - max(2, int(bh2 * 0.12)), x0 : x0 + int(bw * 0.40)]
        if sub_left.size > 0:
            col_cov = (sub_left > 0).mean(axis=0)
            strong_cols = np.where(col_cov >= 0.45)[0]
            if strong_cols.size > 0 and strong_cols[0] > 2:
                x0 = x0 + int(strong_cols[0])

    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def _extract_white_box(
    bgr: np.ndarray,
    require_outline: bool,
) -> tuple[np.ndarray | None, np.ndarray | None, bool, tuple[int, int, int, int] | None]:
    """Jalur super cepat untuk kotak putih standar (skin Normal & kotak 'Starts with')."""
    H, W = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    spread = np.max(bgr, axis=2).astype(np.int16) - np.min(bgr, axis=2).astype(np.int16)

    min_h = max(28, int(H * 0.26)) if require_outline else 18
    min_w = max(24, int(H * 0.22)) if require_outline else 14
    min_fill = 0.66 if require_outline else 0.55

    best = None
    for g_thr, s_thr in ((210, 48), (235, 35)):
        mask = ((gray >= g_thr) & (spread <= s_thr)).astype(np.uint8) * 255
        n, _, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        if n < 2:
            continue
        order = np.argsort(-st[1:, cv2.CC_STAT_AREA]) + 1
        for i in order[:10]:
            x, y, w, h, area = (int(v) for v in st[i])
            if h < min_h or w < min_w:
                continue
            ar = w / max(h, 1)
            if not (0.58 <= ar <= 18.0):
                continue
            fill = area / max(w * h, 1)
            if fill < min_fill:
                continue
            if require_outline and not _has_dark_outline(gray, x, y, w, h):
                continue

            pad = max(1, h // 32)
            y0, y1 = min(y + pad, H - 1), max(y + h - pad, y + pad + 1)
            x0, x1 = min(x + pad, W - 1), max(x + w - pad, x + pad + 1)
            crop_g = gray[y0:y1, x0:x1]
            if not is_white_prompt_box(crop_g):
                continue
            crop_bgr = bgr[y0:y1, x0:x1]
            touch_lr = (x <= 2) or (x + w >= W - 2)
            cx, cy = x + w / 2.0, y + h / 2.0
            dist_center = abs(cx - W / 2.0) / max(W, 1) + abs(cy - H / 2.0) / max(H, 1)
            score = (area / max(W * H, 1)) * 2.0 + fill - dist_center * 0.8
            if best is None or score > best[0]:
                best = (score, crop_bgr, crop_g, touch_lr, (x, y, w, h))
        if best is not None:
            break

    if best is None:
        return None, None, False, None
    _, crop_bgr, crop_g, touch_lr, bbox = best
    return crop_bgr, crop_g, touch_lr, bbox


def _extract_any_skin_box(
    bgr: np.ndarray,
    require_outline: bool = True,
    min_box_h: int | None = None,
    max_scale_h: int = 68,
) -> tuple[np.ndarray | None, np.ndarray | None, bool, tuple[int, int, int, int] | None]:
    """
    Detektor universal bebas warna & bebas skin (untuk bubble hitam, warna solid, gradasi, stiker, dll.).
    """
    H, W = bgr.shape[:2]
    if H < 22 or W < 22:
        return None, None, False, None

    sc = min(1.0, float(max_scale_h) / H) if H > max_scale_h + 12 else 1.0
    small = cv2.resize(bgr, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA) if sc < 1.0 else bgr
    sH, sW = small.shape[:2]

    edges = _color_edges(small)
    closed = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))

    if min_box_h is not None:
        min_fh = max(18, int(min_box_h))
        min_fw = max(16, int(round(min_fh * 0.72)))
    else:
        min_fh = max(32, int(H * 0.28)) if require_outline else 18
        min_fw = max(26, int(H * 0.24)) if require_outline else 14
    min_h = max(10, int(round(min_fh * sc)))
    min_w = max(8, int(round(min_fw * sc)))

    def collect_candidates(edge_map: np.ndarray, mode: int) -> list[tuple[int, int, int, int]]:
        cnts, _ = cv2.findContours(edge_map, mode, cv2.CHAIN_APPROX_SIMPLE)
        out = []
        for cnt in cnts:
            x, y, w, h = cv2.boundingRect(cnt)
            if h < min_h or w < min_w or (w >= sW * 0.96 and h >= sH * 0.96):
                continue
            ar = w / max(h, 1)
            if not (0.58 <= ar <= 18.0):
                continue
            area = cv2.contourArea(cnt)
            if area / max(w * h, 1) < 0.42:
                continue
            out.append((x, y, w, h))
        return out

    raw_boxes = collect_candidates(closed, cv2.RETR_LIST)

    def evaluate_boxes(boxes: list[tuple[int, int, int, int]]):
        if not boxes:
            return None
        boxes.sort(key=lambda b: -(b[2] * b[3]))
        pre_scored = []
        seen = []
        for sx, sy, sw, sh in boxes:
            if any(abs(sx - ax) <= 3 and abs(sy - ay) <= 3 and abs(sw - aw) <= 5 and abs(sh - ah) <= 5 for ax, ay, aw, ah in seen):
                continue
            seen.append((sx, sy, sw, sh))
            rx, ry, rw, rh = _refine_box_from_edges(closed, sx, sy, sw, sh)
            if rh < min_h or rw < min_w:
                continue
            ar = rw / max(rh, 1)
            if not (0.58 <= ar <= 18.0):
                continue
            t_cov, b_cov, l_cov, r_cov = _border_support(closed, rx, ry, rw, rh)
            strong_sides = sum(1 for c in (t_cov, b_cov, l_cov, r_cov) if c >= 0.48)
            if b_cov < 0.50 or r_cov < 0.44 or strong_sides < 3:
                continue
            border_avg = (t_cov + b_cov + l_cov + r_cov) * 0.25
            pre_scored.append((border_avg * (rw * rh), border_avg, rx, ry, rw, rh))

        if not pre_scored:
            return None

        pre_scored.sort(key=lambda item: -item[0])
        best = None
        inv_sc = 1.0 / sc

        for _ps, border_avg, rx, ry, rw, rh in pre_scored[:8]:
            fx = max(0, int(round(rx * inv_sc)))
            fy = max(0, int(round(ry * inv_sc)))
            fw = min(W - fx, int(round(rw * inv_sc)))
            fh = min(H - fy, int(round(rh * inv_sc)))
            if fh < min_fh or fw < min_fw:
                continue

            pad_y = max(3, int(round(fh * 0.085)))
            pad_x = max(3, int(round(min(fh * 0.085, fw * 0.09))))
            y0, y1 = min(fy + pad_y, H - 1), max(fy + fh - pad_y, fy + pad_y + 1)
            x0, x1 = min(fx + pad_x, W - 1), max(fx + fw - pad_x, fx + pad_x + 1)
            if (y1 - y0) < 16 or (x1 - x0) < 14:
                continue

            inner_bgr = bgr[y0:y1, x0:x1]
            norm_gray, metrics = normalize_bubble_for_ocr(inner_bgr)
            if not _metrics_look_like_bubble(metrics):
                continue

            touch_lr = (fx <= 3) or (fx + fw >= W - 3)
            cx, cy = fx + fw / 2.0, fy + fh / 2.0
            dist_center = abs(cx - W / 2.0) / max(W, 1) + abs(cy - H / 2.0) / max(H, 1)
            area_frac = (fw * fh) / max(W * H, 1)
            contrast_bonus = min(metrics["p95_de"] / 80.0, 1.0) * 0.5
            score = border_avg * 1.4 + area_frac * 1.5 + contrast_bonus - dist_center * 0.9

            if best is None or score > best[0]:
                best = (score, inner_bgr, norm_gray, touch_lr, (fx, fy, fw, fh))
        return best

    best = evaluate_boxes(raw_boxes)

    if best is None:
        kh_len = max(8, int(round(min(sW * 0.12, 22 * sc))))
        kv_len = max(7, int(round(min(sH * 0.25, 16 * sc))))
        h_lines = cv2.morphologyEx(closed, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (kh_len, 1)))
        v_lines = cv2.morphologyEx(closed, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, kv_len)))
        hv = cv2.dilate(cv2.bitwise_or(h_lines, v_lines), np.ones((3, 3), np.uint8))
        hv_boxes = collect_candidates(hv, cv2.RETR_EXTERNAL)
        best = evaluate_boxes(hv_boxes)

    if best is None:
        return None, None, False, None
    _, inner_bgr, norm_gray, touch_lr, bbox = best
    return inner_bgr, norm_gray, touch_lr, bbox


def extract_typing_box(
    bgr: np.ndarray,
    require_outline: bool = True,
) -> tuple[np.ndarray | None, np.ndarray | None, bool, tuple[int, int, int, int] | None]:
    """
    Cari kotak/bubble ketikan (skin apa pun) di dalam gambar BGR.
    Mengembalikan (crop_bgr, norm_gray_for_ocr, touch_left_or_right, bbox(x,y,w,h)).
    """
    if bgr is None or bgr.size == 0:
        return None, None, False, None

    crop_bgr, crop_g, touch_lr, bbox = _extract_white_box(bgr, require_outline=require_outline)
    if crop_g is not None:
        return crop_bgr, crop_g, touch_lr, bbox

    return _extract_any_skin_box(bgr, require_outline=require_outline)


def _find_local_typing_row(shot):
    """Find the centered white letter tiles shown during the local turn."""
    height, width = shot.shape[:2]
    top = round(height * .67)
    band = shot[top:round(height * .79)]
    white = cv2.inRange(band, (238, 238, 238), (255, 255, 255))
    contours, _ = cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tiles = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (.034 * height <= h <= .085 * height and .78 <= w / h <= 1.22
                and cv2.contourArea(contour) >= .79 * w * h):
            tiles.append((x, y, w, h))
    tiles.sort()
    visible_box = None
    for anchor in sorted(tiles, key=lambda box: abs(box[0] + box[2] / 2 - width / 2)):
        ax, y, w, h = anchor
        aligned = [tile for tile in tiles if abs(tile[1] - y) <= h * .10
                   and abs(tile[2] - w) <= w * .14 and abs(tile[3] - h) <= h * .14]
        row = [anchor]
        for tile in reversed([tile for tile in aligned if tile[0] < ax]):
            if not 1.02 * w <= row[0][0] - tile[0] <= 1.42 * w:
                break
            row.insert(0, tile)
        for tile in [tile for tile in aligned if tile[0] > ax]:
            if not 1.02 * w <= tile[0] - row[-1][0] <= 1.42 * w:
                break
            row.append(tile)
        x0, x1 = row[0][0], row[-1][0] + row[-1][2]
        if abs((x0 + x1) / 2 - width / 2) > w * .45:
            continue
        box = (x0, top + y, x1 - x0, h)
        if visible_box is None:
            visible_box = box
        glyphs = []
        for x, ty, tw, th in row:
            pad = max(2, round(th * .12))
            gray = cv2.cvtColor(band[ty + pad:ty + th - pad, x + pad:x + tw - pad], cv2.COLOR_BGR2GRAY)
            dark = gray < 140
            if not .045 <= dark.mean() <= .65:
                break
            glyphs.append(cv2.resize(np.where(dark, 0, 255).astype(np.uint8), (32, 36)))
        if len(glyphs) == len(row):
            gray = np.pad(np.hstack(glyphs), 5, constant_values=255)
            return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), gray, box
    return None, None, visible_box


def _box_matches_ignored(box: tuple[int, int, int, int], ignored_boxes: list[tuple[int, int, int, int]] | None) -> bool:
    if not ignored_boxes:
        return False
    x, y, w, h = box
    cx, cy = x + w * 0.5, y + h * 0.5
    for ix, iy, iw, ih in ignored_boxes:
        icx, icy = ix + iw * 0.5, iy + ih * 0.5
        if abs(cy - icy) <= max(24.0, ih * 0.65) and abs(cx - icx) <= max(48.0, iw * 0.45):
            return True
        x0, y0 = max(x, ix), max(y, iy)
        x1, y1 = min(x + w, ix + iw), min(y + h, iy + ih)
        if x1 > x0 and y1 > y0:
            inter = (x1 - x0) * (y1 - y0)
            union = w * h + iw * ih - inter
            if union > 0 and inter / union >= 0.25:
                return True
    return False


def find_window_bubble(sct, window, excludes=None, tracked_box=None, ignored_boxes=None):
    """Cari bubble di beberapa pita sekitar posisi avatar, dalam koordinat jendela."""
    shot = np.array(sct.grab(window))[:, :, :3]
    _mask_excluded_regions(shot, window, excludes)
    crop, gray, box = _find_local_typing_row(shot)
    if box is not None:
        x, y, w, h = box
        return crop, gray, (window["left"] + x, window["top"] + y, w, h), "local"
    height, width = shot.shape[:2]
    left, right = round(width * .08), round(width * .92)
    top = round(height * .13)
    search = shot[top:round(height * .47), left:right]
    if search.size == 0:
        return None, None, None, None
    small = cv2.resize(search, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    white = cv2.inRange(small, (224, 224, 224), (255, 255, 255))
    dark = cv2.inRange(small, (0, 0, 0), (34, 34, 34))
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    pink = cv2.inRange(hsv, (132, 55, 45), (179, 255, 255))
    pale_pink = cv2.inRange(hsv, (135, 20, 185), (174, 115, 255))
    # The grape skin is an opaque purple tile, including when it is square.
    purple = cv2.inRange(hsv, (130, 140, 95), (154, 255, 210))
    # Hanya emas terang (V >= 155) agar latar 3D cokelat/rambut/kayu + mahkota tidak tertangkap.
    gold = cv2.inRange(hsv, (16, 130, 155), (30, 255, 240))
    # Skin terang/pastel (mis. krem/kuning pucat BGR 206,248,255, mint, biru muda, dll.)
    pastel = cv2.inRange(hsv, (0, 10, 215), (179, 95, 255))
    contours = []
    for mask in (white, dark, gold, pale_pink, purple, pastel):
        closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        found, _ = cv2.findContours(closed, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        contours.extend((contour, mask is white, mask is dark, mask is pale_pink or mask is purple or mask is pastel, mask is pastel, mask is gold) for contour in found)
    candidates = []
    search_gray = None
    for contour, is_white, is_dark, is_pink, is_pastel, is_gold in contours:
        x, y, w, h = cv2.boundingRect(contour)
        near_center = abs(2 * x + w - search.shape[1] / 2) <= width * .18
        # Short colored bubbles can be square. Restrict them to the avatar area.
        min_ratio = .82 if near_center else 1.25
        if not (height * .015 <= h <= height * .090 and min_ratio <= w / max(h, 1) <= 14):
            continue
        minimum_fill = .84 if (is_pastel and w <= 1.35 * h) else (.72 if (is_dark or is_pink) and near_center and w <= 1.6 * h else .80)
        if cv2.contourArea(contour) < minimum_fill * w * h:
            continue
        if (is_white and w < 1.25 * h) or is_gold:
            if search_gray is None:
                search_gray = cv2.cvtColor(search, cv2.COLOR_BGR2GRAY)
            if not _has_dark_outline(search_gray, 2 * x, 2 * y, 2 * w, 2 * h):
                continue
        if not near_center:
            continue
        abs_box = (window["left"] + left + 2 * x, window["top"] + top + 2 * y, 2 * w, 2 * h)
        if _box_matches_ignored(abs_box, ignored_boxes):
            continue
        center_x = abs_box[0] + w
        center_y = abs_box[1] + h
        # Utamakan bubble lebar/nyata daripada lencana statis kecil (mis. "cf"/"jcf")
        # yang kebetulan lebih dekat ke garis tengah.
        score = abs(2 * x + w - search.shape[1] / 2) - min(w, int(width * .24)) * 1.35
        if w < height * .045:
            score += 180.0
        if is_gold:
            score += 45.0
        if tracked_box is not None:
            tx, ty, tw, th = tracked_box
            distance = abs(center_x - (tx + tw / 2)) + abs(center_y - (ty + th / 2))
            if distance <= max(2.5 * th, width * .18):
                score -= 55.0
        candidates.append((score, x, y, w, h, is_dark, is_pink))
    for _, x, y, w, h, is_dark, is_pink in sorted(candidates)[:6]:
        pad = max(3, round(h * .13))
        side_pad = max(2, round(h * .07)) if is_pink or w >= 1.6 * h else pad
        crop = search[2 * y + pad:2 * (y + h) - pad, 2 * x + side_pad:2 * (x + w) - side_pad]
        if crop.size:
            gray, metrics = normalize_bubble_for_ocr(crop)
            if is_dark and w <= 1.25 * h and not _metrics_look_like_bubble(metrics):
                # The avatar's ornament can cover the upper left corner of a
                # short dark bubble. Validate the text in the centered interior.
                inset = round(h * .24)
                inner = search[2 * y + inset:2 * (y + h) - inset,
                               2 * x + inset:2 * (x + w) - inset]
                gray, metrics = normalize_bubble_for_ocr(inner)
                crop = inner
            if is_pink and not _metrics_look_like_bubble(metrics):
                # Rounded colored bottoms can admit a strip of the game scene.
                trimmed = crop[:-max(2, round(h * .10))]
                gray, metrics = normalize_bubble_for_ocr(trimmed)
                crop = trimmed
            if _metrics_look_like_bubble(metrics):
                return crop, gray, (window["left"] + left + 2 * x, window["top"] + top + 2 * y, 2 * w, 2 * h), "opponent"
    pink_boxes, _ = cv2.findContours(pink, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(pink_boxes, key=cv2.contourArea, reverse=True)[:4]:
        x, y, w, h = cv2.boundingRect(contour)
        if w < width * .035 or h < height * .012 or w / h < 1.6:
            continue
        # Skin gradasi memudar ke putih di bawah; mask warna hanya menangkap bagian atas.
        bottom = min(search.shape[0], 2 * y + max(2 * h, round(height * .078)))
        abs_box = (window["left"] + left + 2 * x, window["top"] + top + 2 * y, 2 * w, bottom - 2 * y)
        if _box_matches_ignored(abs_box, ignored_boxes):
            continue
        crop = search[2 * y:bottom, 2 * x + 4:2 * (x + w) - 4]
        if crop.size:
            gray, metrics = normalize_bubble_for_ocr(crop)
            if _metrics_look_like_bubble(metrics):
                return crop, gray, abs_box, "opponent"
    # Detektor bentuk universal (100% bebas warna/skin): mendeteksi kotak bertepi tajam
    # di sekitar avatar untuk semua skin (solid, gradasi, gelap, terang, maupun skin baru).
    center = search.shape[1] // 2
    bands = []
    if tracked_box is not None:
        tx, ty, tw, th = tracked_box
        rel_y = ty - (window["top"] + top)
        y0 = max(0, rel_y - max(28, round(th * 1.25)))
        y1 = min(search.shape[0], rel_y + th + max(28, round(th * 1.25)))
        if y1 - y0 >= max(24, th):
            bands.append((0, y0, search[y0:y1, :]))
    half = round(min(center, width * .36))
    origin = center - half
    bands.append((origin, 0, search[:, origin:center + half]))
    if origin > 0:
        bands.append((0, 0, search))
    for bx, by, body in bands:
        crop, gray, clipped, box = _extract_any_skin_box(
            body,
            require_outline=False,
            min_box_h=max(22, int(height * 0.025)),
            max_scale_h=110,
        )
        if gray is None or box is None:
            continue
        x, y, w, h = box
        if clipped and bx > 0:
            continue
        absolute_x = window["left"] + left + bx + x
        absolute_y = window["top"] + top + by + y
        abs_box = (absolute_x, absolute_y, w, h)
        if _box_matches_ignored(abs_box, ignored_boxes):
            continue
        near_avatar = abs(bx + x + w / 2 - center) <= width * .20
        size_ok = height * .028 <= h <= height * .18 and .65 <= w / h <= 15
        if near_avatar and size_ok:
            if tracked_box is not None:
                tx, ty, tw, th = tracked_box
                distance = abs(absolute_x + w / 2 - tx - tw / 2) + abs(absolute_y + h / 2 - ty - th / 2)
                if distance > max(2.8 * th, width * .20):
                    continue
            return crop, gray, abs_box, "opponent"
    return None, None, None, None


def grab_typing_box(
    sct: mss.mss,
    region: dict,
    excludes: list[dict] | None = None,
) -> tuple[np.ndarray | None, np.ndarray | None, tuple[int, int, int, int] | None]:
    """
    Tangkap area ketikan; otomatis lebarkan kiri-kanan bila bubble memanjang sampai menyentuh tepi.
    Mengembalikan `bbox` dalam koordinat layar absolut (screen_x, screen_y, w, h).
    """
    shot = np.array(sct.grab(region))[:, :, :3]
    _mask_excluded_regions(shot, region, excludes)
    crop_bgr, norm_gray, touch_lr, bbox = extract_typing_box(shot, require_outline=True)
    abs_bbox = (
        (region["left"] + bbox[0], region["top"] + bbox[1], bbox[2], bbox[3])
        if bbox is not None
        else None
    )
    if norm_gray is None or not touch_lr:
        return crop_bgr, norm_gray, abs_bbox

    mon = sct.monitors[0]
    for ex in (0.5, 1.2, 2.2):
        l = max(int(region["left"] - region["width"] * ex), mon["left"])
        r = min(int(region["left"] + region["width"] * (1 + ex)), mon["left"] + mon["width"])
        if r - l <= region["width"]:
            break
        exp_reg = {"left": l, "top": region["top"], "width": r - l, "height": region["height"]}
        shot2 = np.array(sct.grab(exp_reg))[:, :, :3]
        _mask_excluded_regions(shot2, exp_reg, excludes)
        cb2, ng2, touch2, bbox2 = extract_typing_box(shot2, require_outline=True)
        if ng2 is not None and ng2.shape[1] >= norm_gray.shape[1]:
            crop_bgr, norm_gray = cb2, ng2
            if bbox2 is not None:
                abs_bbox = (exp_reg["left"] + bbox2[0], exp_reg["top"] + bbox2[1], bbox2[2], bbox2[3])
            if not touch2:
                break
    return crop_bgr, norm_gray, abs_bbox


def extract_starts_with_box(
    shot: np.ndarray,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Read only a bordered white prompt from an already-captured BGR frame."""
    gray = cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    white = cv2.inRange(shot, (235, 235, 235), (255, 255, 255))
    contours, _ = cv2.findContours(white, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (max(18, .40 * height) <= h and .75 <= w / h <= 12.0):
            continue
        if cv2.contourArea(contour) < .78 * w * h:
            continue
        # The actual tile has a thin continuous outline. Wide 5-7 letter prompts
        # can reach the left/right edge of the configured region, so check every
        # side that lies inside the frame rather than rejecting edge-touching boxes.
        dx, dy = max(1, w // 4), max(1, h // 4)
        sides = []
        if y >= 2:
            sides.append(gray[y - 2:y, x + dx:x + w - dx])
        if y + h + 2 <= height:
            sides.append(gray[y + h:y + h + 2, x + dx:x + w - dx])
        if x >= 2:
            sides.append(gray[y + dy:y + h - dy, x - 2:x])
        if x + w + 2 <= width:
            sides.append(gray[y + dy:y + h - dy, x + w:x + w + 2])
        min_sides = 2 if len(sides) <= 2 else 3
        if len(sides) < 2 or sum((side < 150).mean() >= .50 for side in sides) < min_sides:
            continue
        crop = shot[y + 1:y + h - 1, x + 1:x + w - 1]
        ink = gray[y + 1:y + h - 1, x + 1:x + w - 1]
        if is_white_prompt_box(ink):
            candidates.append((h, w, crop, ink))
    if not candidates:
        return None, None
    _, _, crop, ink = max(candidates, key=lambda item: (item[0] * item[1], item[0]))
    ink = cv2.copyMakeBorder(ink, 4, 4, 4, 4, cv2.BORDER_REPLICATE)
    return crop, ink


def grab_starts_with_box(
    sct: mss.mss,
    region: dict,
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Read only a bordered white prompt inside the configured region."""
    shot = np.array(sct.grab(region))[:, :, :3]
    return extract_starts_with_box(shot)


def grab_match_clock(sct, window):
    """Find the saturated timer digits beside the stopwatch in the HUD."""
    w, h = window["width"], window["height"]
    region = {"left": window["left"] + round(w * .586),
              "top": window["top"] + round(h * .945),
              "width": round(w * .081), "height": round(h * .050)}
    crop = np.array(sct.grab(region))[:, :, :3]
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (20, 145, 175), (90, 255, 255))
    mask |= cv2.inRange(hsv, (0, 200, 220), (16, 255, 255))
    mask |= cv2.inRange(hsv, (169, 200, 220), (179, 255, 255))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    centers = []
    for i in range(1, count):
        x, y, width, height, area = stats[i]
        if 12 <= height <= region["height"] * .75 and 5 <= width <= 40 and area >= 30:
            centers.append((i, x, y, width, height))
    if len(centers) < 2:
        return None
    bottom = max(y + height for _, _, y, _, height in centers)
    row = [component for component in centers if abs(component[2] + component[4] - bottom) <= 4]
    if not 2 <= len(row) <= 4:
        return None
    left, right = min(item[1] for item in row), max(item[1] + item[3] for item in row)
    top = min(item[2] for item in row)
    if not 1.0 <= (right - left) / max(1, bottom - top) <= 5:
        return None
    return cv2.copyMakeBorder(mask[top:bottom, left:right], 5, 5, 5, 5, cv2.BORDER_CONSTANT, value=0)


# =============================================================================
# 4. Penghitung 5 Indikator Silang Merah (X X X X X) & Perubahan Visual Tinta
# =============================================================================
class StrikeCounter:
    """
    Memantau baris 5 lingkaran silang merah (X X X X X) di bawah 'Match Time'.
    - 0/5 : semua 5 slot redup/transparan.
    - 1..4: slot kiri menyala merah terang satu per satu tiap pemain Enter kata salah.
    - 5/5 : semua 5 slot menyala -> giliran gagal & langsung berpindah ke pemain berikutnya.
    """

    def __init__(self):
        self.count = 0
        self._cand_count = 0
        self._cand_frames = 0

    @staticmethod
    def _raw_count(crop_bgr: np.ndarray) -> int:
        if crop_bgr is None or crop_bgr.size == 0:
            return 0
        height, width = crop_bgr.shape[:2]
        if height < 10 or width < 35:
            return 0
        lit = cv2.inRange(crop_bgr, (0, 0, 200), (65, 65, 255))
        _, labels, stats, _ = cv2.connectedComponentsWithStats(lit, connectivity=8)
        crosses = []
        for index, (x, y, w, h, _) in enumerate(stats[1:], start=1):
            if not (.24 * height <= h <= .85 * height and .65 <= w / h <= 1.5
                    and y > 0 and y + h < height and x > 0 and x + w < width):
                continue
            component = (labels[y:y + h, x:x + w] == index).astype(np.uint8)
            pattern = cv2.resize(component.astype(np.float32), (11, 11), interpolation=cv2.INTER_AREA)
            corners = [pattern[:4, :4], pattern[:4, -4:], pattern[-4:, :4], pattern[-4:, -4:]]
            arms = [pattern[:3, 4:7], pattern[-3:, 4:7], pattern[4:7, :3], pattern[4:7, -3:]]
            if (pattern[4:7, 4:7].mean() >= .55 and all(corner.mean() >= .24 for corner in corners)
                    and all(arm.mean() <= .50 for arm in arms)):
                crosses.append((x + w / 2, y + h / 2))
        if not crosses:
            return 0
        crosses.sort()
        first_x, first_y = crosses[0]
        if first_x > width * .24:
            return 0
        count = 1
        for (previous_x, _), (x, y) in zip(crosses, crosses[1:]):
            if abs(y - first_y) > .23 * height or not (.11 * width <= x - previous_x <= .24 * width):
                break
            count += 1
        return min(count, 5)

    def snapshot_count(self, crop_bgr: np.ndarray) -> int:
        """Uji sekali baca jumlah X menyala (tanpa mengubah state debounce)."""
        return self._raw_count(crop_bgr)

    def update(self, crop_bgr: np.ndarray) -> tuple[int, int]:
        """
        Perbarui pembacaan 5-X dari frame terbaru.
        Mengembalikan `(count_sekarang, count_sebelumnya)`.
        """
        prev = self.count
        raw = self._raw_count(crop_bgr)
        if raw == self.count:
            self._cand_count = raw
            self._cand_frames = 0
            return self.count, prev

        if raw == 5 and self.count < 4:
            self._cand_frames = 0
            return self.count, prev

        # Transisi 4 -> 5 langsung dipercaya 1 frame agar kilatan X ke-5 sebelum reset tidak terlewat
        needed = 1 if (self.count == 4 and raw == 5) else 2
        if raw == self._cand_count:
            self._cand_frames += 1
        else:
            self._cand_count = raw
            self._cand_frames = 1

        if self._cand_frames >= needed:
            self.count = raw
            self._cand_frames = 0
        return self.count, prev


def ink_signature(norm_gray: np.ndarray, target_h: int = 28) -> tuple[np.ndarray, int]:
    """Potong rapat ke tinta huruf gelap lalu normalkan tinggi (kebal goyangan 1-2 piksel kamera 3D)."""
    ink = norm_gray <= 155
    ys, xs = np.where(ink)
    if ys.size < 8:
        small = cv2.resize(norm_gray, (24, target_h), interpolation=cv2.INTER_AREA)
        return small, 0
    y0, y1 = max(0, int(ys.min()) - 2), min(norm_gray.shape[0], int(ys.max()) + 3)
    x0, x1 = max(0, int(xs.min()) - 2), min(norm_gray.shape[1], int(xs.max()) + 3)
    tight = norm_gray[y0:y1, x0:x1]
    th, tw = tight.shape[:2]
    nw = max(6, min(420, int(round(tw * (target_h / max(th, 1))))))
    sig = cv2.resize(tight, (nw, target_h), interpolation=cv2.INTER_AREA)
    sig = cv2.GaussianBlur(sig, (3, 3), 0)
    return sig, nw


def signatures_differ(sig_a: tuple[np.ndarray, int] | None, sig_b: tuple[np.ndarray, int]) -> bool:
    if sig_a is None:
        return True
    img_a, wa = sig_a
    img_b, wb = sig_b
    if abs(wa - wb) >= 3:
        return True
    if img_a.shape != img_b.shape:
        img_a = cv2.resize(img_a, (img_b.shape[1], img_b.shape[0]), interpolation=cv2.INTER_AREA)
    mad = float(np.mean(np.abs(img_a.astype(np.float32) - img_b.astype(np.float32))))
    if mad >= 13.5:
        return True
    ba = img_a < 155
    bb = img_b < 155
    return float(np.logical_xor(ba, bb).mean()) >= 0.055
