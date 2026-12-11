"""
Pixel-level Alpha Matting (with enclosed pure-black hole punching),
9:16 TikTok LIVE Safe-Zone Verification, Major-Part & Topology Counting,
and 64-bit Perceptual Hash (pHash).
"""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter


def _flood_external_black_mask(rgb_small: np.ndarray, black_thresh: int = 24) -> np.ndarray:
    """
    Flood-fill from the four corners and outer border to detect external
    black background (#000000), preventing dark internal materials from being punched.
    Returns boolean mask where True = external background.
    """
    h, w, _ = rgb_small.shape
    brightness = rgb_small.max(axis=2)
    is_dark = brightness <= black_thresh

    visited = np.zeros((h, w), dtype=bool)
    queue: deque[tuple[int, int]] = deque()

    for x in range(w):
        for y in (0, h - 1):
            if is_dark[y, x] and not visited[y, x]:
                visited[y, x] = True
                queue.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if is_dark[y, x] and not visited[y, x]:
                visited[y, x] = True
                queue.append((y, x))

    while queue:
        cy, cx = queue.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and is_dark[ny, nx]:
                visited[ny, nx] = True
                queue.append((ny, nx))

    return visited


def _find_enclosed_pitch_black_holes(
    rgb_small: np.ndarray,
    ext_bg_mask: np.ndarray,
    pitch_thresh: int = 10,
    max_chroma: int = 8,
    min_hole_area: int = 180,
) -> np.ndarray:
    """
    Detect enclosed pure pitch-black background pockets (such as inside a teapot
    handle loop or ring) without touching colored dark materials (e.g. navy enamel #0B132B).
    """
    h, w, _ = rgb_small.shape
    rgb_i16 = rgb_small.astype(np.int16)
    max_ch = rgb_i16.max(axis=2)
    min_ch = rgb_i16.min(axis=2)
    is_pitch_neutral = (max_ch <= pitch_thresh) & ((max_ch - min_ch) <= max_chroma) & (~ext_bg_mask)

    visited = np.zeros((h, w), dtype=bool)
    hole_mask = np.zeros((h, w), dtype=bool)

    for y in range(h):
        for x in range(w):
            if is_pitch_neutral[y, x] and not visited[y, x]:
                q = deque([(y, x)])
                visited[y, x] = True
                coords: list[tuple[int, int]] = []
                while q:
                    cy, cx = q.popleft()
                    coords.append((cy, cx))
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < h and 0 <= nx < w and is_pitch_neutral[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
                if len(coords) >= min_hole_area:
                    for py, px in coords:
                        hole_mask[py, px] = True

    return hole_mask


def extract_clean_alpha_png(
    raw_path: str | Path,
    alpha_path: str | Path,
    work_size: int = 512,
    black_thresh: int = 24,
) -> dict[str, Any]:
    """
    Extract a clean transparent PNG from a pure-black-background render,
    punching both exterior black background and enclosed pitch-black loops,
    feathering alpha edges, and de-fringing dark halo artifacts.
    """
    raw_path = Path(raw_path)
    alpha_path = Path(alpha_path)
    alpha_path.parent.mkdir(parents=True, exist_ok=True)

    img = Image.open(raw_path).convert("RGB")
    orig_w, orig_h = img.size

    small = img.resize((work_size, work_size), Image.Resampling.BILINEAR)
    rgb_small = np.asarray(small, dtype=np.uint8)
    ext_bg_small = _flood_external_black_mask(rgb_small, black_thresh=black_thresh)
    interior_holes_small = _find_enclosed_pitch_black_holes(rgb_small, ext_bg_small)
    bg_mask_small = ext_bg_small | interior_holes_small

    fg_small = (~bg_mask_small).astype(np.uint8) * 255
    mask_img = Image.fromarray(fg_small, mode="L")
    mask_img = mask_img.filter(ImageFilter.GaussianBlur(radius=1.1))
    alpha_full = mask_img.resize((orig_w, orig_h), Image.Resampling.BICUBIC)
    alpha_arr = np.asarray(alpha_full, dtype=np.float32)

    rgb_arr = np.asarray(img, dtype=np.float32)
    max_ch = rgb_arr.max(axis=2)

    alpha_arr = np.where((alpha_arr < 32) & (max_ch < 22), 0.0, alpha_arr)
    alpha_arr = np.clip((alpha_arr - 18.0) / (238.0 - 18.0) * 255.0, 0.0, 255.0)

    a_norm = np.clip(alpha_arr / 255.0, 0.0, 1.0)
    edge_band = (a_norm > 0.04) & (a_norm < 0.88)
    for c in range(3):
        ch = rgb_arr[:, :, c]
        boosted = ch / np.maximum(a_norm, 0.25)
        rgb_arr[:, :, c] = np.where(edge_band, np.clip(boosted, 0.0, 255.0), ch)

    rgba = np.dstack([rgb_arr.astype(np.uint8), alpha_arr.astype(np.uint8)])
    out_img = Image.fromarray(rgba, mode="RGBA")
    out_img.save(alpha_path, format="PNG")

    fg_pixels = int((alpha_arr > 30).sum())
    total_pixels = orig_w * orig_h
    return {
        "orig_size": [orig_w, orig_h],
        "foreground_coverage_ratio": round(fg_pixels / max(total_pixels, 1), 4),
        "interior_holes_punched": bool(interior_holes_small.any()),
    }


def punch_interior_holes_on_existing_alpha(
    alpha_path: str | Path,
    work_size: int = 512,
    pitch_thresh: int = 14,
    max_chroma: int = 12,
    min_hole_area: int = 120,
) -> bool:
    """
    Post-process an existing RGBA asset (e.g. Dallah coffee pot) to punch out
    any enclosed pitch-black (#000000) pockets left behind by outer flood-fill.
    """
    p = Path(alpha_path)
    im = Image.open(p).convert("RGBA")
    orig_w, orig_h = im.size
    arr = np.asarray(im, dtype=np.uint8).copy()

    small = im.resize((work_size, work_size), Image.Resampling.BILINEAR)
    s_arr = np.asarray(small, dtype=np.uint8)
    ext_bg = s_arr[:, :, 3] <= 35
    holes_small = _find_enclosed_pitch_black_holes(
        s_arr[:, :, :3],
        ext_bg_mask=ext_bg,
        pitch_thresh=pitch_thresh,
        max_chroma=max_chroma,
        min_hole_area=min_hole_area,
    )
    if not holes_small.any():
        return False

    hole_keep_small = (~holes_small).astype(np.uint8) * 255
    keep_mask = Image.fromarray(hole_keep_small, mode="L").filter(ImageFilter.GaussianBlur(radius=1.0))
    keep_full = np.asarray(keep_mask.resize((orig_w, orig_h), Image.Resampling.BICUBIC), dtype=np.float32) / 255.0

    arr[:, :, 3] = np.clip(arr[:, :, 3].astype(np.float32) * keep_full, 0.0, 255.0).astype(np.uint8)
    Image.fromarray(arr, mode="RGBA").save(p, format="PNG")
    return True


def count_foreground_components(alpha_path: str | Path, grid_size: int = 192) -> int:
    """Count disconnected foreground clusters on a downsampled mask."""
    img = Image.open(alpha_path).convert("RGBA").resize((grid_size, grid_size), Image.Resampling.BILINEAR)
    alpha = np.asarray(img, dtype=np.uint8)[:, :, 3]
    fg = alpha > 70
    visited = np.zeros_like(fg, dtype=bool)
    h, w = fg.shape
    components = 0
    min_cluster_area = 18

    for y in range(h):
        for x in range(w):
            if fg[y, x] and not visited[y, x]:
                q = deque([(y, x)])
                visited[y, x] = True
                area = 0
                while q:
                    cy, cx = q.popleft()
                    area += 1
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < h and 0 <= nx < w and fg[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
                if area >= min_cluster_area:
                    components += 1
    return components


def count_major_parts(alpha_path: str | Path, grid_size: int = 192, min_part_ratio: float = 0.03) -> int:
    """
    Count major disconnected foreground parts whose pixel area >= min_part_ratio (default 3%)
    of total foreground area. Prevents scattered multi-piece props (>3 major parts) from passing.
    """
    img = Image.open(alpha_path).convert("RGBA").resize((grid_size, grid_size), Image.Resampling.BILINEAR)
    alpha = np.asarray(img, dtype=np.uint8)[:, :, 3]
    fg = alpha > 70
    fg_total = max(int(fg.sum()), 1)
    min_area = max(12, int(round(fg_total * min_part_ratio)))

    visited = np.zeros_like(fg, dtype=bool)
    h, w = fg.shape
    major_parts = 0

    for y in range(h):
        for x in range(w):
            if fg[y, x] and not visited[y, x]:
                q = deque([(y, x)])
                visited[y, x] = True
                area = 0
                while q:
                    cy, cx = q.popleft()
                    area += 1
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < h and 0 <= nx < w and fg[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
                if area >= min_area:
                    major_parts += 1
    return major_parts


def count_interior_holes(alpha_path: str | Path, grid_size: int = 256) -> int:
    """Count enclosed interior transparent holes inside the foreground silhouette."""
    img = Image.open(alpha_path).convert("RGBA").resize((grid_size, grid_size), Image.Resampling.BILINEAR)
    alpha = np.asarray(img, dtype=np.uint8)[:, :, 3]
    bg = alpha <= 70
    h, w = bg.shape
    visited = np.zeros((h, w), dtype=bool)

    ext_q: deque[tuple[int, int]] = deque()
    for x in range(w):
        for y in (0, h - 1):
            if bg[y, x] and not visited[y, x]:
                visited[y, x] = True
                ext_q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if bg[y, x] and not visited[y, x]:
                visited[y, x] = True
                ext_q.append((y, x))
    while ext_q:
        cy, cx = ext_q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and bg[ny, nx] and not visited[ny, nx]:
                visited[ny, nx] = True
                ext_q.append((ny, nx))

    holes = 0
    for y in range(h):
        for x in range(w):
            if bg[y, x] and not visited[y, x]:
                q = deque([(y, x)])
                visited[y, x] = True
                area = 0
                while q:
                    cy, cx = q.popleft()
                    area += 1
                    for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                        if 0 <= ny < h and 0 <= nx < w and bg[ny, nx] and not visited[ny, nx]:
                            visited[ny, nx] = True
                            q.append((ny, nx))
                if area >= 6:
                    holes += 1
    return holes


def compose_foreground_from_layers(
    layer_paths: list[str | Path],
    alpha_out_path: str | Path,
    out_size: int = 1024,
) -> dict[str, Any] | None:
    """
    Filter Seedream 5.5 layer_decomposition outputs for true RGBA foreground layers,
    composite them cleanly, crop tight bbox, and center-fit into out_size x out_size.
    Note: Seedream layer_decomposition performs generative layer re-synthesis and may
    slightly alter fine details compared to raw image.
    """
    fg_layers: list[Image.Image] = []
    for lp in layer_paths:
        p = Path(lp)
        if not p.exists():
            continue
        im = Image.open(p)
        if im.mode != "RGBA":
            continue
        arr = np.asarray(im, dtype=np.uint8)
        corners = [
            int(arr[0, 0, 3]),
            int(arr[0, -1, 3]),
            int(arr[-1, 0, 3]),
            int(arr[-1, -1, 3]),
        ]
        if max(corners) < 30 and int((arr[:, :, 3] > 30).sum()) > 1000:
            fg_layers.append(im)

    if not fg_layers:
        return None

    base_w, base_h = fg_layers[0].size
    composed = Image.new("RGBA", (base_w, base_h), (0, 0, 0, 0))
    for layer in fg_layers:
        if layer.size != (base_w, base_h):
            layer = layer.resize((base_w, base_h), Image.Resampling.LANCZOS)
        composed.alpha_composite(layer)

    arr = np.asarray(composed, dtype=np.uint8)
    ys, xs = np.where(arr[:, :, 3] > 15)
    if len(xs) == 0:
        return None
    x1, x2 = int(xs.min()), int(xs.max())
    y1, y2 = int(ys.min()), int(ys.max())
    cropped = composed.crop((x1, y1, x2 + 1, y2 + 1))

    max_target = int(round(out_size * 0.82))
    scale = min(max_target / max(cropped.width, 1), max_target / max(cropped.height, 1))
    new_w = max(1, int(round(cropped.width * scale)))
    new_h = max(1, int(round(cropped.height * scale)))
    resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (out_size, out_size), (0, 0, 0, 0))
    canvas.alpha_composite(resized, ((out_size - new_w) // 2, (out_size - new_h) // 2))
    alpha_out_path = Path(alpha_out_path)
    alpha_out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(alpha_out_path, format="PNG")

    out_arr = np.asarray(canvas, dtype=np.uint8)
    fg_cov = float((out_arr[:, :, 3] > 30).sum()) / (out_size * out_size)
    return {
        "orig_size": [out_size, out_size],
        "foreground_coverage_ratio": round(fg_cov, 4),
        "source": "seedream_layer_decomposition",
    }


def evaluate_9x16_safe_zone(
    alpha_path: str | Path,
    gift_tier: str,
    rules_baseline: dict[str, Any],
) -> dict[str, Any]:
    """
    Evaluate:
    1. 2K source canvas edge truncation (border_bleed_ratio <= 0.02)
    2. Projection onto 1080x1920 TikTok LIVE 9:16 viewport according to gift_tier
       anchor, measuring overlap with top 12% host UI, bottom 28% chat UI,
       and right 15% action buttons.
    """
    img = Image.open(alpha_path).convert("RGBA")
    probe = img.resize((360, 360), Image.Resampling.BILINEAR)
    alpha = np.asarray(probe, dtype=np.uint8)[:, :, 3]
    fg = alpha > 35
    h, w = fg.shape

    fg_total = int(fg.sum())
    if fg_total == 0:
        return {
            "border_bleed_ratio": 1.0,
            "top_host_ui_intrusion": 1.0,
            "bottom_chat_ui_intrusion": 1.0,
            "right_action_ui_intrusion": 1.0,
            "bbox_norm_1000": [0, 0, 1000, 1000],
            "viewport_anchor": rules_baseline["tier_anchors"].get(gift_tier, rules_baseline["tier_anchors"]["Mid"]),
            "is_within_safe_zone": False,
            "fail_reason": "ERR_EMPTY_FOREGROUND",
        }

    margin = max(2, int(round(w * 0.02)))
    border_mask = np.zeros_like(fg, dtype=bool)
    border_mask[:margin, :] = True
    border_mask[-margin:, :] = True
    border_mask[:, :margin] = True
    border_mask[:, -margin:] = True
    border_bleed_ratio = float((fg & border_mask).sum()) / fg_total

    ys, xs = np.where(fg)
    x1, x2 = int(xs.min()), int(xs.max())
    y1, y2 = int(ys.min()), int(ys.max())
    bbox_norm_1000 = [
        int(round(x1 / w * 1000)),
        int(round(y1 / h * 1000)),
        int(round(x2 / w * 1000)),
        int(round(y2 / h * 1000)),
    ]

    vp_w, vp_h = 270, 480
    anchors = rules_baseline["tier_anchors"]
    anchor = anchors.get(gift_tier, anchors["Mid"])
    target_w = max(20, int(round(vp_w * anchor["width_ratio"])))
    target_h = target_w

    fg_cropped = fg[y1 : y2 + 1, x1 : x2 + 1]
    crop_h, crop_w = fg_cropped.shape
    scale = min(target_w / max(crop_w, 1), target_h / max(crop_h, 1))
    proj_w = max(1, int(round(crop_w * scale)))
    proj_h = max(1, int(round(crop_h * scale)))

    fg_pil = Image.fromarray((fg_cropped.astype(np.uint8) * 255), mode="L").resize(
        (proj_w, proj_h), Image.Resampling.NEAREST
    )
    proj_arr = np.asarray(fg_pil, dtype=np.uint8) > 127

    cx = int(round(vp_w * anchor["center_x"]))
    cy = int(round(vp_h * anchor["center_y"]))
    left = max(0, cx - proj_w // 2)
    top = max(0, cy - proj_h // 2)

    vp_canvas = np.zeros((vp_h, vp_w), dtype=bool)
    paste_w = min(proj_w, vp_w - left)
    paste_h = min(proj_h, vp_h - top)
    if paste_w > 0 and paste_h > 0:
        vp_canvas[top : top + paste_h, left : left + paste_w] = proj_arr[:paste_h, :paste_w]

    vp_fg_total = max(int(vp_canvas.sum()), 1)
    sz = rules_baseline["safe_zone_9x16"]
    top_cut = int(round(vp_h * sz["top_host_ui_ratio"]))
    bot_cut = int(round(vp_h * (1.0 - sz["bottom_chat_ui_ratio"])))
    right_cut = int(round(vp_w * (1.0 - sz["right_action_ui_ratio"])))

    top_intrusion = float(vp_canvas[:top_cut, :].sum()) / vp_fg_total
    bot_intrusion = float(vp_canvas[bot_cut:, :].sum()) / vp_fg_total
    right_intrusion = float(vp_canvas[:, right_cut:].sum()) / vp_fg_total

    fail_reason = "NONE"
    if border_bleed_ratio > sz["max_border_bleed_ratio"]:
        fail_reason = "ERR_BORDER_CLIPPED"
    elif bot_intrusion > sz["max_bottom_intrusion"]:
        fail_reason = "ERR_SAFEZONE_BOTTOM_CHAT_INTRUSION"
    elif right_intrusion > sz["max_right_intrusion"]:
        fail_reason = "ERR_SAFEZONE_RIGHT_UI_INTRUSION"
    elif top_intrusion > sz["max_top_intrusion"]:
        fail_reason = "ERR_SAFEZONE_TOP_HOST_INTRUSION"

    return {
        "border_bleed_ratio": round(border_bleed_ratio, 4),
        "top_host_ui_intrusion": round(top_intrusion, 4),
        "bottom_chat_ui_intrusion": round(bot_intrusion, 4),
        "right_action_ui_intrusion": round(right_intrusion, 4),
        "bbox_norm_1000": bbox_norm_1000,
        "viewport_anchor": anchor,
        "projected_bounds_norm": {
            "x1": round(left / vp_w, 3),
            "y1": round(top / vp_h, 3),
            "x2": round((left + paste_w) / vp_w, 3),
            "y2": round((top + paste_h) / vp_h, 3),
        },
        "is_within_safe_zone": fail_reason == "NONE",
        "fail_reason": fail_reason,
    }


def apply_top_feather_gradient(
    raw_path: str | Path,
    alpha_path: str | Path,
    out_size: tuple[int, int] = (1080, 1024),
    top_clear_ratio: float = 0.03,
    top_feather_ratio: float = 0.25,
) -> dict[str, Any]:
    """
    Process a unified high-tier 3D micro-scene gift render by cropping/fitting to
    out_size (default 1080x1024 -> 53.3% height of a 1080x1920 9:16 viewport) and
    applying a C1-smooth cosine top-feather alpha gradient so the upper sky dissolves
    seamlessly into live/PK video with zero opaque occlusion above the lower stage.
    """
    raw_path = Path(raw_path)
    alpha_path = Path(alpha_path)
    alpha_path.parent.mkdir(parents=True, exist_ok=True)

    img = Image.open(raw_path).convert("RGB")
    orig_w, orig_h = img.size
    out_w, out_h = out_size
    target_aspect = out_w / max(out_h, 1)
    src_aspect = orig_w / max(orig_h, 1)

    if src_aspect > target_aspect:
        new_w = int(round(orig_h * target_aspect))
        left = max(0, (orig_w - new_w) // 2)
        cropped = img.crop((left, 0, left + new_w, orig_h))
    else:
        new_h = int(round(orig_w / target_aspect))
        # Preserve lower micro-scene stage + upper dark sky band via lower-biased vertical crop
        top = max(0, int(round((orig_h - new_h) * 0.62)))
        cropped = img.crop((0, top, orig_w, top + new_h))

    resized = cropped.resize((out_w, out_h), Image.Resampling.LANCZOS)
    rgb_arr = np.asarray(resized, dtype=np.uint8)

    u = np.linspace(0.0, 1.0, out_h, dtype=np.float32)
    alpha_1d = np.ones(out_h, dtype=np.float32)
    clear_mask = u <= top_clear_ratio
    feather_mask = (u > top_clear_ratio) & (u < top_feather_ratio)
    alpha_1d[clear_mask] = 0.0
    if feather_mask.any():
        t = (u[feather_mask] - top_clear_ratio) / max(top_feather_ratio - top_clear_ratio, 1e-6)
        alpha_1d[feather_mask] = 0.5 * (1.0 - np.cos(np.pi * t))

    alpha_2d = np.repeat((np.clip(alpha_1d * 255.0, 0.0, 255.0).round().astype(np.uint8))[:, None], out_w, axis=1)
    rgba = np.dstack([rgb_arr, alpha_2d])
    Image.fromarray(rgba, mode="RGBA").save(alpha_path, format="PNG")

    fg_pixels = int((alpha_2d > 30).sum())
    total_pixels = out_w * out_h
    core_start = int(out_h * max(top_feather_ratio + 0.05, 0.35))
    return {
        "mode": "unified_micro_scene_top_feather",
        "orig_size": [orig_w, orig_h],
        "output_size": [out_w, out_h],
        "top_clear_ratio": round(float(top_clear_ratio), 4),
        "top_feather_ratio": round(float(top_feather_ratio), 4),
        "foreground_coverage_ratio": round(fg_pixels / max(total_pixels, 1), 4),
        "top_row_max_alpha": int(alpha_2d[0, :].max()),
        "bottom_core_mean_alpha": round(float(alpha_2d[core_start:, :].mean()) / 255.0, 4),
        "interior_holes_punched": False,
    }


def evaluate_pk_micro_scene_safe_zone(
    alpha_path: str | Path,
    gift_tier: str,
    rules_baseline: dict[str, Any],
) -> dict[str, Any]:
    """
    Validate a bottom-anchored unified micro-scene grand gift on a 9:16 TikTok LIVE
    single-host / PK dual-host split-screen viewport:
      - Upper 0%-45% (top UI + PK dual-host face safe zone) MUST have 0.0% opaque occlusion
      - Opaque core (alpha >= 128) MUST stay strictly inside bottom 48%-100%
      - Scene bottom height ratio MUST stay within configured [0.45, 0.56] (target 48%-55%)
      - Top edge MUST exhibit a monotonic soft-feather gradient starting at alpha == 0
    """
    img = Image.open(alpha_path).convert("RGBA")
    img_w, img_h = img.size
    vp_w, vp_h = 270, 480

    anchors = rules_baseline["tier_anchors"]
    anchor = anchors.get(gift_tier, anchors.get("High", anchors["Mid"]))
    sz = rules_baseline["safe_zone_9x16"]

    proj_w = vp_w
    proj_h = max(1, int(round(vp_w * (img_h / max(img_w, 1)))))
    scene_height_ratio = proj_h / float(vp_h)

    scaled_alpha = np.asarray(
        img.split()[3].resize((proj_w, min(proj_h, vp_h)), Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )

    vp_alpha = np.zeros((vp_h, vp_w), dtype=np.uint8)
    paste_h = min(proj_h, vp_h)
    top = max(0, vp_h - paste_h)
    vp_alpha[top : top + paste_h, :proj_w] = scaled_alpha[:paste_h, :proj_w]

    top_cut = int(round(vp_h * sz.get("top_host_ui_ratio", 0.12)))
    pk_cut = int(round(vp_h * sz.get("pk_face_zone_y_max", 0.45)))
    opaque_y_min_cut = int(round(vp_h * sz.get("micro_scene_opaque_y_min", 0.48)))

    top_host_ui_intrusion = float((vp_alpha[:top_cut, :] > 20).sum()) / max(top_cut * vp_w, 1)
    pk_face_opaque_intrusion = float((vp_alpha[:pk_cut, :] > 20).sum()) / max(pk_cut * vp_w, 1)
    upper_48_opaque_intrusion = float((vp_alpha[:opaque_y_min_cut, :] >= 128).sum()) / max(opaque_y_min_cut * vp_w, 1)

    asset_alpha = np.asarray(img.split()[3], dtype=np.uint8)
    top_2pct = max(1, int(round(img_h * 0.02)))
    mid_feather_row = min(img_h - 1, int(round(img_h * 0.14)))
    core_row = min(img_h - 1, int(round(img_h * 0.65)))
    feather_band_top_alpha = round(float(asset_alpha[:top_2pct, :].mean()), 2)
    top_row_alpha = int(asset_alpha[0, :].max())
    mid_row_alpha = float(asset_alpha[mid_feather_row, :].mean())
    core_row_alpha = float(asset_alpha[core_row, :].mean())
    feather_band_monotonic = (top_row_alpha <= 5) and (20.0 <= mid_row_alpha <= 235.0) and (core_row_alpha >= 245.0)

    ys, xs = np.where(vp_alpha >= 128)
    if len(ys) > 0:
        opaque_core_bounds = {
            "x1": round(int(xs.min()) / vp_w, 3),
            "y1": round(int(ys.min()) / vp_h, 3),
            "x2": round((int(xs.max()) + 1) / vp_w, 3),
            "y2": round((int(ys.max()) + 1) / vp_h, 3),
        }
    else:
        opaque_core_bounds = {"x1": 0.0, "y1": 1.0, "x2": 1.0, "y2": 1.0}

    h_min = sz.get("micro_scene_height_min", 0.45)
    h_max = sz.get("micro_scene_height_max", 0.56)

    fail_reason = "NONE"
    if pk_face_opaque_intrusion > 0.0 or upper_48_opaque_intrusion > 0.0:
        fail_reason = "ERR_PK_FACE_ZONE_OCCLUSION"
    elif not feather_band_monotonic or feather_band_top_alpha > 10.0:
        fail_reason = "ERR_TOP_FEATHER_MISSING"
    elif scene_height_ratio < h_min or scene_height_ratio > h_max:
        fail_reason = "ERR_SCENE_HEIGHT_OUT_OF_RANGE"

    return {
        "mode": "pk_micro_scene_safe_zone",
        "border_bleed_ratio": 0.0,
        "top_host_ui_intrusion": round(top_host_ui_intrusion, 4),
        "pk_face_opaque_intrusion": round(pk_face_opaque_intrusion, 4),
        "upper_48_opaque_intrusion": round(upper_48_opaque_intrusion, 4),
        "bottom_chat_ui_intrusion": 0.0,
        "right_action_ui_intrusion": 0.0,
        "scene_height_ratio": round(scene_height_ratio, 4),
        "feather_band_top_alpha": feather_band_top_alpha,
        "feather_band_monotonic": feather_band_monotonic,
        "bbox_norm_1000": [0, int(round(top / vp_h * 1000)), 1000, 1000],
        "viewport_anchor": anchor,
        "projected_bounds_norm": {
            "x1": 0.0,
            "y1": round(top / vp_h, 3),
            "x2": 1.0,
            "y2": 1.0,
        },
        "opaque_core_bounds_norm": opaque_core_bounds,
        "is_within_safe_zone": fail_reason == "NONE",
        "fail_reason": fail_reason,
    }


def evaluate_panel_icon_readability(
    icon_alpha_path: str | Path,
    out_48_path: str | Path | None = None,
    tray_bg_rgb: tuple[int, int, int] = (43, 43, 43),
) -> dict[str, Any]:
    """
    Downscale a standalone transparent hero icon to exact 48x48px and audit its
    silhouette coverage, contrast against TikTok's dark #2B2B2B gift tray,
    edge clipping, and disconnected major parts count.
    """
    icon_alpha_path = Path(icon_alpha_path)
    im = Image.open(icon_alpha_path).convert("RGBA")
    icon_48 = im.resize((48, 48), Image.Resampling.LANCZOS)
    if out_48_path is not None:
        out_p = Path(out_48_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        icon_48.save(out_p, format="PNG")

    arr = np.asarray(icon_48, dtype=np.uint8)
    alpha = arr[:, :, 3]
    fg_mask = alpha > 64
    fg_count = int(fg_mask.sum())
    fg_cov = fg_count / float(48 * 48)

    if fg_count == 0:
        return {
            "tray_bg_hex": "#2B2B2B",
            "fg_coverage_48px": 0.0,
            "contrast_luma_delta": 0.0,
            "peak_luma_p90": 0.0,
            "major_parts_48px": 0,
            "border_clip_48px": 0.0,
            "readability_score_5": 1,
            "is_readable_48px": False,
            "fail_reason": "ERR_PANEL_ICON_EMPTY",
        }

    bg_canvas = Image.new("RGBA", (48, 48), (*tray_bg_rgb, 255))
    bg_canvas.alpha_composite(icon_48)
    comp = np.asarray(bg_canvas.convert("RGB"), dtype=np.float32)
    luma = 0.299 * comp[:, :, 0] + 0.587 * comp[:, :, 1] + 0.114 * comp[:, :, 2]
    tray_luma = 0.299 * tray_bg_rgb[0] + 0.587 * tray_bg_rgb[1] + 0.114 * tray_bg_rgb[2]

    fg_luma = luma[fg_mask]
    mean_delta = float(fg_luma.mean() - tray_luma)
    peak_p90 = float(np.percentile(fg_luma, 90))

    border = np.zeros((48, 48), dtype=bool)
    border[0, :] = True
    border[-1, :] = True
    border[:, 0] = True
    border[:, -1] = True
    border_clip = float((fg_mask & border).sum()) / max(fg_count, 1)

    major_parts = count_major_parts(icon_alpha_path, grid_size=96, min_part_ratio=0.04)

    fail_reason = "NONE"
    if fg_cov < 0.15 or fg_cov > 0.88:
        fail_reason = "ERR_PANEL_ICON_COVERAGE"
    elif mean_delta < 38.0 and peak_p90 < 135.0:
        fail_reason = "ERR_PANEL_ICON_LOW_CONTRAST"
    elif major_parts > 3:
        fail_reason = "ERR_PANEL_ICON_SCATTERED"
    elif border_clip > 0.12:
        fail_reason = "ERR_PANEL_ICON_CLIPPED"

    if fail_reason != "NONE":
        score_5 = 2
    elif mean_delta >= 75.0 and major_parts <= 2 and 0.24 <= fg_cov <= 0.72:
        score_5 = 5
    else:
        score_5 = 4

    return {
        "tray_bg_hex": "#2B2B2B",
        "fg_coverage_48px": round(fg_cov, 4),
        "contrast_luma_delta": round(mean_delta, 2),
        "peak_luma_p90": round(peak_p90, 2),
        "major_parts_48px": major_parts,
        "border_clip_48px": round(border_clip, 4),
        "readability_score_5": score_5,
        "is_readable_48px": fail_reason == "NONE",
        "fail_reason": fail_reason,
    }


def compute_phash(image_path: str | Path) -> str:
    """Compute 64-bit Perceptual Hash (pHash) via 32x32 grayscale 2D-DCT."""
    img = Image.open(image_path).convert("L").resize((32, 32), Image.Resampling.BICUBIC)
    pixels = np.asarray(img, dtype=np.float64)

    n = 32
    k = np.arange(n)[:, None]
    i = np.arange(n)[None, :]
    dct_mat = np.cos(np.pi * (2 * i + 1) * k / (2 * n))
    dct_2d = dct_mat @ pixels @ dct_mat.T

    low_freq = dct_2d[:8, :8].flatten()
    ac_terms = low_freq[1:]
    med = np.median(ac_terms)
    bits = (low_freq > med).astype(np.uint8)

    val = 0
    for b in bits:
        val = (val << 1) | int(b)
    return f"{val:016x}"


def phash_similarity(hex_a: str, hex_b: str) -> float:
    """Return normalized Hamming similarity in [0.0, 1.0]."""
    if not hex_a or not hex_b:
        return 0.0
    xor_val = int(hex_a, 16) ^ int(hex_b, 16)
    dist = bin(xor_val).count("1")
    return round(1.0 - dist / 64.0, 4)
