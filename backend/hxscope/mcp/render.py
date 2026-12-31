"""Pure-NumPy + stdlib PNG renderer for XIC and MS1 isotopic envelope inspection by vision models.

Produces high-contrast, clean publication-style diagnostic plots with zero external
plotting dependencies (no matplotlib or Pillow required).
"""

from __future__ import annotations

import base64
import math
import struct
import zlib
from typing import Any, Optional

import numpy as np

# Compact 5x7 ASCII bitmap font (uppercase/lowercase/digits/punctuation used in spectrum labels)
_FONT_5X7: dict[str, tuple[str, ...]] = {
    " ": ("00000", "00000", "00000", "00000", "00000", "00000", "00000"),
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("01110", "10000", "11110", "10001", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
    "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
    "B": ("11110", "10001", "10001", "11110", "10001", "10001", "11110"),
    "C": ("01110", "10001", "10000", "10000", "10000", "10001", "01110"),
    "D": ("11100", "10010", "10001", "10001", "10001", "10010", "11100"),
    "E": ("11111", "10000", "10000", "11110", "10000", "10000", "11111"),
    "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
    "G": ("01110", "10001", "10000", "10111", "10001", "10001", "01110"),
    "H": ("10001", "10001", "10001", "11111", "10001", "10001", "10001"),
    "I": ("01110", "00100", "00100", "00100", "00100", "00100", "01110"),
    "J": ("00111", "00010", "00010", "00010", "10010", "10010", "01100"),
    "K": ("10001", "10010", "10100", "11000", "10100", "10010", "10001"),
    "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
    "M": ("10001", "11011", "10101", "10101", "10001", "10001", "10001"),
    "N": ("10001", "11001", "10101", "10011", "10001", "10001", "10001"),
    "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
    "P": ("11110", "10001", "10001", "11110", "10000", "10000", "10000"),
    "Q": ("01110", "10001", "10001", "10001", "10101", "10010", "01101"),
    "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
    "S": ("01111", "10000", "10000", "01110", "00001", "00001", "11110"),
    "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
    "U": ("10001", "10001", "10001", "10001", "10001", "10001", "01110"),
    "V": ("10001", "10001", "10001", "10001", "10001", "01010", "00100"),
    "W": ("10001", "10001", "10001", "10101", "10101", "11011", "10001"),
    "X": ("10001", "10001", "01010", "00100", "01010", "10001", "10001"),
    "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
    "Z": ("11111", "00001", "00010", "00100", "01000", "10000", "11111"),
    ".": ("00000", "00000", "00000", "00000", "00000", "01100", "01100"),
    ",": ("00000", "00000", "00000", "00000", "00110", "00100", "01000"),
    ":": ("00000", "01100", "01100", "00000", "01100", "01100", "00000"),
    "-": ("00000", "00000", "00000", "11111", "00000", "00000", "00000"),
    "+": ("00000", "00100", "00100", "11111", "00100", "00100", "00000"),
    "=": ("00000", "00000", "11111", "00000", "11111", "00000", "00000"),
    "/": ("00001", "00010", "00010", "00100", "01000", "01000", "10000"),
    "%": ("11001", "11010", "00010", "00100", "01000", "01011", "10011"),
    "(": ("00010", "00100", "01000", "01000", "01000", "00100", "00010"),
    ")": ("01000", "00100", "00010", "00010", "00010", "00100", "01000"),
    "[": ("01110", "01000", "01000", "01000", "01000", "01000", "01110"),
    "]": ("01110", "00010", "00010", "00010", "00010", "00010", "01110"),
    "|": ("00100", "00100", "00100", "00100", "00100", "00100", "00100"),
    "#": ("01010", "11111", "01010", "01010", "11111", "01010", "00000"),
    "_": ("00000", "00000", "00000", "00000", "00000", "00000", "11111"),
}

# Light high-contrast palette optimized for multimodal LLM legibility
_BG = (250, 251, 253)
_PANEL_BG = (255, 255, 255)
_BORDER = (203, 213, 225)
_GRID = (232, 237, 243)
_TEXT = (24, 32, 46)
_MUTED = (100, 116, 139)
_BLUE = (37, 99, 235)
_REF_GRAY = (148, 163, 184)
_GREEN = (22, 163, 74)
_AMBER = (217, 119, 6)
_RED = (220, 38, 38)
_PURPLE = (147, 51, 234)
_WIN_FILL = (219, 234, 254)
_MASK_FILL = (254, 226, 226)
_RAW_TRACE = (148, 163, 184)


def encode_png_rgb(img: np.ndarray) -> bytes:
    """Encode an HxWx3 uint8 RGB numpy array as a standard PNG byte string."""
    h, w, c = img.shape
    if c != 3 or img.dtype != np.uint8:
        raise ValueError("Expected HxWx3 uint8 RGB array")

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    # Prepend filter byte 0 to each scanline
    raw = np.zeros((h, w * 3 + 1), dtype=np.uint8)
    raw[:, 1:] = img.reshape(h, w * 3)
    compressed = zlib.compress(raw.tobytes(), level=6)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", compressed) + _chunk(b"IEND", b"")
    )


class _Canvas:
    """Minimal fast RGB drawing surface backed by numpy uint8 array."""

    def __init__(self, width: int, height: int, bg: tuple[int, int, int] = _BG) -> None:
        self.w = int(width)
        self.h = int(height)
        self.buf = np.empty((self.h, self.w, 3), dtype=np.uint8)
        self.buf[:, :] = bg

    def fill_rect(
        self,
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        color: tuple[int, int, int],
        alpha: float = 1.0,
    ) -> None:
        ix0 = max(0, min(self.w, int(min(x0, x1))))
        ix1 = max(0, min(self.w, int(max(x0, x1))))
        iy0 = max(0, min(self.h, int(min(y0, y1))))
        iy1 = max(0, min(self.h, int(max(y0, y1))))
        if ix1 <= ix0 or iy1 <= iy0:
            return
        if alpha >= 0.999:
            self.buf[iy0:iy1, ix0:ix1] = color
        else:
            src = np.asarray(color, dtype=np.float32)
            dst = self.buf[iy0:iy1, ix0:ix1].astype(np.float32)
            self.buf[iy0:iy1, ix0:ix1] = np.clip(dst * (1.0 - alpha) + src * alpha, 0, 255).astype(
                np.uint8
            )

    def stroke_rect(self, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int]) -> None:
        self.fill_rect(x0, y0, x1, y0 + 1, color)
        self.fill_rect(x0, y1 - 1, x1, y1, color)
        self.fill_rect(x0, y0, x0 + 1, y1, color)
        self.fill_rect(x1 - 1, y0, x1, y1, color)

    def draw_line(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
        color: tuple[int, int, int],
        thickness: int = 1,
        dashed: bool = False,
    ) -> None:
        dx = x1 - x0
        dy = y1 - y0
        steps = max(1, int(math.hypot(dx, dy) * 1.2))
        half = thickness // 2
        for i in range(steps + 1):
            if dashed and ((i // 4) % 2 == 1):
                continue
            t = i / steps
            px = int(round(x0 + dx * t))
            py = int(round(y0 + dy * t))
            if thickness <= 1:
                if 0 <= px < self.w and 0 <= py < self.h:
                    self.buf[py, px] = color
            else:
                self.fill_rect(px - half, py - half, px + half + 1, py + half + 1, color)

    def draw_polyline(
        self,
        xs: list[float],
        ys: list[float],
        color: tuple[int, int, int],
        thickness: int = 1,
        dashed: bool = False,
    ) -> None:
        for i in range(len(xs) - 1):
            self.draw_line(xs[i], ys[i], xs[i + 1], ys[i + 1], color, thickness, dashed)

    def draw_dot(self, cx: float, cy: float, r: int, color: tuple[int, int, int]) -> None:
        ix, iy = int(round(cx)), int(round(cy))
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    px, py = ix + dx, iy + dy
                    if 0 <= px < self.w and 0 <= py < self.h:
                        self.buf[py, px] = color

    def draw_text(
        self,
        x: int,
        y: int,
        text: str,
        color: tuple[int, int, int] = _TEXT,
        scale: int = 1,
    ) -> None:
        cx = int(x)
        cy = int(y)
        s = max(1, int(scale))
        for ch in text.replace("–", "-").upper():
            glyph = _FONT_5X7.get(ch)
            if glyph is None:
                cx += 4 * s
                continue
            for ry, row in enumerate(glyph):
                for rx, bit in enumerate(row):
                    if bit == "1":
                        self.fill_rect(
                            cx + rx * s,
                            cy + ry * s,
                            cx + (rx + 1) * s,
                            cy + (ry + 1) * s,
                            color,
                        )
            cx += 6 * s


def _conf_color(conf: str) -> tuple[int, int, int]:
    if conf == "high":
        return _GREEN
    if conf == "medium":
        return _AMBER
    if conf == "low":
        return _RED
    return _MUTED


def _draw_row_panel(
    cv: _Canvas,
    ox: int,
    oy: int,
    row_w: int,
    row_h: int,
    row: dict[str, Any],
    title_prefix: str = "",
) -> None:
    """Draw a single timepoint row: header bar + left XIC panel + right MS1 Envelope panel."""
    m = row["measurement"]
    xic = row.get("xic") or {}
    env = row.get("envelope") or {}
    conf = str(m.get("confidence", "low"))

    cv.fill_rect(ox, oy, ox + row_w, oy + row_h, _PANEL_BG)
    cv.stroke_rect(ox, oy, ox + row_w, oy + row_h, _BORDER)

    # Row header strip
    hdr_h = 26
    cv.fill_rect(ox + 1, oy + 1, ox + row_w - 1, oy + hdr_h, (244, 247, 251))
    cv.fill_rect(ox + 1, oy + hdr_h, ox + row_w - 1, oy + hdr_h + 1, _BORDER)

    # Confidence indicator dot + concise diagnostic title
    cv.draw_dot(ox + 12, oy + 13, 4, _conf_color(conf))
    label = str(row.get("label") or f"file {m.get('file_id')}")
    fid = m.get("file_id")
    r2 = float(m.get("r2") or 0.0)
    cos = float(m.get("cosine") or 0.0)
    snr = float(m.get("snr") or 0.0)
    rt_s = float(m.get("rt_start_min") or 0.0)
    rt_e = float(m.get("rt_end_min") or 0.0)
    up_da = m.get("uptake_da")
    up_str = f"{float(up_da):.2f}D" if up_da is not None else "REF"
    masked = m.get("masked_channels") or []
    mask_str = f" MASK={','.join(str(k) for k in masked)}" if masked else ""
    pfnet_env = env.get("pfnet")
    pf_str = (
        f" PF_AE={float(pfnet_env['ae']):.2f}"
        if isinstance(pfnet_env, dict) and pfnet_env.get("ae") is not None
        else ""
    )
    hdr_text = (
        f"{title_prefix}[F{fid}] {label} | {conf.upper()} | "
        f"RT {rt_s:.2f}-{rt_e:.2f} | R2={r2:.2f} COS={cos:.2f} SNR={snr:.1f} | "
        f"{up_str}{mask_str}{pf_str}"
    )
    cv.draw_text(ox + 22, oy + 6, hdr_text[:106], _TEXT, scale=2)

    # Split content area into left XIC (44%) and right MS1 Envelope (56%)
    pad_top = oy + hdr_h + 25
    pad_bot = oy + row_h - 30
    plot_h = max(40, pad_bot - pad_top)

    xic_x0 = ox + 38
    xic_x1 = ox + int(row_w * 0.44) - 10
    env_x0 = ox + int(row_w * 0.44) + 34
    env_x1 = ox + row_w - 14

    # --- LEFT PANEL: XIC ---
    cv.stroke_rect(xic_x0, pad_top, xic_x1, pad_bot, _BORDER)
    cv.draw_text(xic_x0 + 4, oy + hdr_h + 4, "XIC (MIN)", _MUTED, scale=2)

    rts = [float(v) for v in (xic.get("rts") or [])]
    ints = [float(v) for v in (xic.get("intensities") or [])]
    ref_rts = [float(v) for v in (xic.get("ref_rts") or [])]
    ref_ints = [float(v) for v in (xic.get("ref_intensities") or [])]

    all_rts = rts + ref_rts + [rt_s, rt_e]
    if all_rts:
        r_min = min(all_rts)
        r_max = max(all_rts)
        if r_max <= r_min + 1e-4:
            r_min -= 0.5
            r_max += 0.5
        y_max = max([1.0] + ints)

        def _x_rt(v: float) -> float:
            return xic_x0 + 2 + ((v - r_min) / (r_max - r_min)) * (xic_x1 - xic_x0 - 4)

        def _y_xic(v: float) -> float:
            return pad_bot - 2 - (max(0.0, min(y_max, v)) / y_max) * (plot_h - 4)

        # Shaded integration window
        wx0 = int(round(_x_rt(rt_s)))
        wx1 = int(round(_x_rt(rt_e)))
        cv.fill_rect(wx0, pad_top + 1, wx1, pad_bot - 1, _WIN_FILL, alpha=0.8)
        cv.draw_line(wx0, pad_top + 1, wx0, pad_bot - 1, _BLUE, thickness=1)
        cv.draw_line(wx1, pad_top + 1, wx1, pad_bot - 1, _BLUE, thickness=1)

        # Expected RT dashed line
        exp_rt = m.get("expected_rt_min")
        if exp_rt is not None and r_min <= float(exp_rt) <= r_max:
            ex_x = _x_rt(float(exp_rt))
            cv.draw_line(ex_x, pad_top + 1, ex_x, pad_bot - 1, _AMBER, thickness=1, dashed=True)

        # Reference 0s XIC scaled to y_max
        if len(ref_rts) > 1 and ref_ints:
            rmax_i = max(1.0, max(ref_ints))
            rxs = [_x_rt(v) for v in ref_rts]
            rys = [_y_xic((v / rmax_i) * y_max * 0.85) for v in ref_ints]
            cv.draw_polyline(rxs, rys, _REF_GRAY, thickness=1, dashed=True)

        # Sample XIC trace
        if len(rts) > 1 and len(ints) == len(rts):
            sxs = [_x_rt(v) for v in rts]
            sys_ = [_y_xic(v) for v in ints]
            cv.draw_polyline(sxs, sys_, _BLUE, thickness=2)

        # X-axis RT ticks
        for frac in (0.0, 0.5, 1.0):
            tv = r_min + frac * (r_max - r_min)
            tx = int(round(_x_rt(tv)))
            cv.draw_line(tx, pad_bot, tx, pad_bot + 3, _MUTED)
            cv.draw_text(tx - 20, pad_bot + 6, f"{tv:.1f}", _MUTED, scale=2)

    # --- RIGHT PANEL: MS1 ISOTOPIC ENVELOPE ---
    cv.stroke_rect(env_x0, pad_top, env_x1, pad_bot, _BORDER)
    cv.draw_text(
        env_x0 + 4,
        oy + hdr_h + 4,
        f"MS1 ENVELOPE ({str(m.get('fit_mode', 'unimodal')).upper()})",
        _MUTED,
        scale=2,
    )

    iso_mzs = [float(v) for v in (env.get("isotope_mzs") or [])]
    obs_ints = [float(v) for v in (env.get("observed_intensities") or [])]
    fit_ints = [float(v) for v in (env.get("fitted_intensities") or [])]
    raw_mz = [float(v) for v in (env.get("raw_mz") or [])]
    raw_int = [float(v) for v in (env.get("raw_intensity") or [])]
    masked_set = {int(k) for k in (env.get("masked_channels") or [])}

    if iso_mzs and obs_ints:
        m_min = min(iso_mzs) - 0.35
        m_max = max(iso_mzs) + 0.35
        if m_max <= m_min:
            m_max = m_min + 1.0

        # Scale Y to unmasked channels (with fallback to all channels) so spikes don't crush envelope
        unmasked_obs = [v for idx, v in enumerate(obs_ints) if idx not in masked_set]
        pf_ints = (
            [float(v) for v in pfnet_env.get("intensities", [])] if isinstance(pfnet_env, dict) else []
        )
        y_peak = max([1.0] + (unmasked_obs or obs_ints) + fit_ints + pf_ints) * 1.12

        def _x_mz(v: float) -> float:
            return env_x0 + 6 + ((v - m_min) / (m_max - m_min)) * (env_x1 - env_x0 - 12)

        def _y_env(v: float) -> float:
            return pad_bot - 2 - (max(0.0, min(y_peak, v)) / y_peak) * (plot_h - 4)

        # Light horizontal 50% gridline
        mid_y = int(round(_y_env(y_peak * 0.5)))
        cv.draw_line(env_x0 + 1, mid_y, env_x1 - 1, mid_y, _GRID, thickness=1, dashed=True)

        # Raw MS1 trace (if present)
        if len(raw_mz) > 1 and len(raw_int) == len(raw_mz):
            r_scale = max(1.0, max(raw_int))
            obs_max = max(1.0, max(unmasked_obs or obs_ints))
            factor = obs_max / r_scale
            rxs = [_x_mz(v) for v in raw_mz if m_min <= v <= m_max]
            rys = [_y_env(ri * factor) for rm, ri in zip(raw_mz, raw_int) if m_min <= rm <= m_max]
            if len(rxs) > 1:
                cv.draw_polyline(rxs, rys, _RAW_TRACE, thickness=1)

        # Masked channel highlight bands + observed isotope sticks
        n_ch = len(iso_mzs)
        step_px = (env_x1 - env_x0 - 12) / max(1, n_ch)
        bar_half = max(1, min(4, int(step_px * 0.22)))
        for idx, (mz, oi) in enumerate(zip(iso_mzs, obs_ints)):
            cx = int(round(_x_mz(mz)))
            cy = int(round(_y_env(oi)))
            is_masked = idx in masked_set
            if is_masked:
                cv.fill_rect(
                    cx - bar_half - 2,
                    pad_top + 1,
                    cx + bar_half + 2,
                    pad_bot - 1,
                    _MASK_FILL,
                    alpha=0.65,
                )
            col = _RED if is_masked else _BLUE
            cv.fill_rect(cx - bar_half, cy, cx + bar_half + 1, pad_bot - 1, col)
            # Channel index label for every 2nd (or every) channel
            if idx % max(1, math.ceil(30 / step_px)) == 0:
                cv.draw_text(
                    cx - 6 * len(str(idx)), pad_bot + 6, str(idx), _RED if is_masked else _MUTED, scale=2
                )

        # Fitted envelope curve (green)
        if len(fit_ints) == n_ch:
            fxs = [_x_mz(v) for v in iso_mzs]
            fys = [_y_env(v) for v in fit_ints]
            cv.draw_polyline(fxs, fys, _GREEN, thickness=2)
            for fx, fy in zip(fxs, fys):
                cv.draw_dot(fx, fy, 2, _GREEN)

        # PFNet predicted overlay (purple dashed)
        if len(pf_ints) == n_ch:
            pxs = [_x_mz(v) for v in iso_mzs]
            pys = [_y_env(v) for v in pf_ints]
            cv.draw_polyline(pxs, pys, _PURPLE, thickness=2, dashed=True)

        # Observed centroid marker (vertical amber tick at top)
        obs_c = env.get("observed_centroid_mz")
        if obs_c is not None and m_min <= float(obs_c) <= m_max:
            cx_c = _x_mz(float(obs_c))
            cv.draw_line(cx_c, pad_top + 1, cx_c, pad_top + 16, _AMBER, thickness=2)

        # Legend in top-right of MS1 panel
        cv.draw_text(env_x1 - 286, oy + hdr_h + 4, "OBS:B FIT:G MASK:R PF:P", _MUTED, scale=2)


def render_peptide_rows_png(
    detail: dict[str, Any],
    file_ids: Optional[list[int]] = None,
    max_rows: int = 6,
) -> tuple[bytes, list[int]]:
    """Render up to ``max_rows`` XIC + MS1 envelope panels for a peptide into one crisp PNG.

    Returns ``(png_bytes, rendered_file_ids)``.
    """
    all_rows: list[dict[str, Any]] = list(detail.get("rows") or [])
    if file_ids:
        want = set(int(f) for f in file_ids)
        rows = [r for r in all_rows if int(r["file"]["file_id"]) in want]
    else:
        # Prioritize flagged (low/medium/excluded) rows + reference row for context
        flagged = [
            r for r in all_rows if r["measurement"]["confidence"] in {"low", "medium", "excluded"}
        ]
        if flagged:
            ref_rows = [r for r in all_rows if r["file"]["role"] == "reference"][:1]
            seen = {int(r["file"]["file_id"]) for r in ref_rows}
            rows = list(ref_rows) + [r for r in flagged if int(r["file"]["file_id"]) not in seen]
        else:
            rows = all_rows
    rows = rows[: max(1, min(8, int(max_rows)))]

    pep = detail.get("peptide") or {}
    row_w = 1320
    row_h = 280
    margin = 12
    top_banner = 38
    gap = 10
    total_h = top_banner + margin + len(rows) * row_h + max(0, len(rows) - 1) * gap + margin
    total_w = row_w + margin * 2

    cv = _Canvas(total_w, total_h)
    banner = (
        f"{peptide_label(pep)} "
        f"(+{pep.get('charge', '')}) | QC={str(detail.get('peptide_qc', '')).upper()} "
        f"| SHOWING {len(rows)}/{len(all_rows)} ROWS"
    )
    cv.draw_text(margin, 11, banner[:140], _TEXT, scale=2)

    for idx, row in enumerate(rows):
        oy = top_banner + idx * (row_h + gap)
        _draw_row_panel(cv, margin, oy, row_w, row_h, row)

    rendered_ids = [int(r["file"]["file_id"]) for r in rows]
    return encode_png_rgb(cv.buf), rendered_ids


def render_preview_comparison_png(
    detail: dict[str, Any],
    file_id: int,
    preview_resp: dict[str, Any],
) -> bytes:
    """Render a stacked BEFORE vs PREVIEW comparison PNG for one measurement row."""
    orig_row = next(
        (r for r in (detail.get("rows") or []) if int(r["file"]["file_id"]) == int(file_id)),
        None,
    )
    if orig_row is None:
        raise ValueError(f"File {file_id} not found in peptide detail")

    after_row = {
        **orig_row,
        "measurement": preview_resp["measurement"],
        "envelope": {
            **preview_resp["envelope"],
            "raw_mz": orig_row.get("envelope", {}).get("raw_mz", []),
            "raw_intensity": orig_row.get("envelope", {}).get("raw_intensity", []),
        },
    }

    row_w = 1320
    row_h = 280
    margin = 12
    top_banner = 38
    gap = 10
    cv = _Canvas(row_w + margin * 2, top_banner + 2 * row_h + gap + margin * 2)
    pep = detail.get("peptide") or {}
    cv.draw_text(
        margin,
        10,
        f"DRY-RUN PREVIEW | {peptide_label(pep)} (+{pep.get('charge', '')})",
        _TEXT,
        scale=2,
    )
    _draw_row_panel(cv, margin, top_banner, row_w, row_h, orig_row, title_prefix="BEFORE: ")
    _draw_row_panel(
        cv, margin, top_banner + row_h + gap, row_w, row_h, after_row, title_prefix="PREVIEW: "
    )
    return encode_png_rgb(cv.buf)


def png_to_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def peptide_label(pep: dict) -> str:
    seq = pep.get("sequence", "")
    if len(seq) > 15:
        seq = seq[:6] + "..." + seq[-6:]
    if pep.get("start") is None or pep.get("end") is None:
        return seq
    return f"{pep['start']}–{pep['end']} {seq}"


def render_uptake_png(detail: dict, unit: str) -> tuple[bytes, dict]:
    """Draw measured points, state means and predictions on a shared logarithmic time axis."""
    pep = detail["peptide"]
    raw = detail["raw_uptake"]
    field = "uptake_" + unit
    points = [
        p
        for p in raw["points"]
        if p["role"] == "deuterated"
        and p["confidence"] != "excluded"
        and p["timepoint_sec"] > 0
        and p[field] is not None
    ]
    states = sorted({p["state"] for p in raw["points"] if p["role"] == "deuterated"})
    palette = (
        [_BLUE, _GREEN]
        if len(states) == 2
        else [_BLUE, _AMBER, (46, 125, 50), _RED, (0, 131, 143), (154, 103, 0)]
    )
    fd = detail.get("fd_uptake_da")
    measured = fd is not None and fd > 0
    fd_line = (fd if unit == "da" else 100.0) if measured else None
    denom = fd if measured else pep["max_exchangeable"] * detail["config"]["d2o_fraction"]
    groups = detail.get("fd_by_group") or {}
    curve = [
        (p["timepoint_sec"], p["uptake_da"] if unit == "da" else p["uptake_da"] * 100 / denom)
        for p in raw.get("pfnet_curve", [])
        if p["timepoint_sec"] > 0 and (unit == "da" or denom > 0)
    ]
    times = detail.get("project_time_range") or [p["timepoint_sec"] for p in points] or [1, 100]
    left = math.log10(min(times)) - 0.12
    right = max(math.log10(max(times)) + 0.12, left + 1)
    curve = [(t, v) for t, v in curve if left <= math.log10(t) <= right]
    vals = [p[field] for p in points] + [v for _, v in curve] + [0, fd_line or 0]
    low = min(0, min(vals) * 1.1)
    high = max(1 if unit == "da" else 100, max(vals) * 1.13)

    def x(t):
        return 108 + (math.log10(t) - left) * 1040 / (right - left)

    def y(v):
        return 504 - (v - low) * 405 / (high - low)

    cv = _Canvas(1200, 592 + 26 * ((len(states) + 3) // 4))
    cv.draw_text(
        28,
        22,
        f"UPTAKE {'#D' if unit == 'da' else '%D'}  |  "
        f"{peptide_label(pep)} (+{pep['charge']})",
        _TEXT,
        3,
    )
    cv.draw_text(28, 60, "DOTS = REPLICATES    LINES = STATE MEANS", _MUTED, 2)
    if curve:
        cv.draw_text(580, 60, "PFNET", _PURPLE, 2)
    if measured:
        cv.draw_text(800, 60, f"FD MEAN {fd:.2f} D" if unit == "da" else "FD 100%", _MUTED, 2)
    cv.fill_rect(108, 99, 1148, 505, _PANEL_BG)
    for v in np.linspace(low, high, 6):
        cv.draw_line(108, y(v), 1148, y(v), _GRID)
        label = f"{v:.2f}" if high < 10 else f"{v:.1f}"
        cv.draw_text(94 - 12 * len(label), round(y(v)) - 7, label, _MUTED, 2)
    prev = -100
    for power in range(math.floor(left), math.ceil(right) + 1):
        for factor in (1, 2, 5):
            t = factor * 10.0**power
            pos = round(x(t))
            if 108 <= pos <= 1148 and pos - prev >= 105:
                cv.draw_line(pos, 99, pos, 504, _GRID)
                label = f"{t:g}"
                cv.draw_text(pos - 6 * len(label), 520, label, _MUTED, 2)
                prev = pos
    cv.draw_text(466, 554, "QUENCH TIME (S) - LOG SCALE", _TEXT, 2)
    if fd_line is not None:
        cv.draw_line(108, y(fd_line), 1148, y(fd_line), _REF_GRAY, 2, True)
    if curve:
        cv.draw_polyline([x(t) for t, _ in curve], [y(v) for _, v in curve], _PURPLE, 2, True)
    for i, state in enumerate(states):
        color = palette[i % len(palette)]
        cv.draw_text(108 + 270 * (i % 4), 586 + 26 * (i // 4), state[:20] or "DEFAULT", color, 2)
        group = [p for p in points if p["state"] == state]
        ts = sorted({p["timepoint_sec"] for p in group})
        means = [float(np.mean([p[field] for p in group if p["timepoint_sec"] == t])) for t in ts]
        cv.draw_polyline([x(t) for t in ts], [y(v) for v in means], color, 2)
        for p in group:
            cx, cy = x(p["timepoint_sec"]), y(p[field])
            cv.draw_dot(cx, cy, 8, _PANEL_BG)
            cv.draw_dot(cx, cy, 6, color)
    if not points:
        cv.draw_text(406, 260, "NO ELIGIBLE UPTAKE POINTS", _MUTED, 2)
    return encode_png_rgb(cv.buf), {
        "peptide_id": pep["peptide_id"],
        "unit": unit,
        "fd_line": fd_line,
        "fd_by_group": groups,
        "pfnet_drawn": len(curve) > 1,
        "points": [
            {k: p[k] for k in ("file_id", "state", "timepoint_sec", "replicate", field)} for p in points
        ],
    }
