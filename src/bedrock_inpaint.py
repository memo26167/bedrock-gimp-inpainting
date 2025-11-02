#!/usr/bin/env python3
import os
import io
import json
import base64
import argparse
import logging
from typing import Optional

import numpy as np
import boto3
from PIL import Image

# -------- limits from AWS docs --------
TITAN_MAX_LONG_SIDE = 1408
TITAN_MAX_PROMPT_CHARS = 512

# tightened to help stay under Bedrock's 16 MiB response limit
STABILITY_MAX_PIXELS = 6_000_000
STABILITY_MAX_ASPECT = 2.5

# Make logging line-buffered to stdout so GIMP can read it
logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s"
)
log = logging.getLogger("bedrock_inpaint")

def clamp_prompt(s: Optional[str], limit: int) -> Optional[str]:
    if not s:
        return None
    s = s.strip()
    return s[:limit] if len(s) > limit else s

def human_bytes(n: int) -> str:
    size: float = n
    for unit in ("B","KB","MB","GB","TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} B"


def ensure_bw_mask(mask_img: Image.Image) -> Image.Image:
    """Make mask strictly 0 or 255, single channel."""
    if mask_img.mode != "L":
        mask_img = mask_img.convert("L")
    x = np.array(mask_img, dtype=np.uint8)
    y = (x >= 128).astype(np.uint8) * 255
    return Image.fromarray(y, mode="L")

def mask_bbox(mask_img: Image.Image) -> Optional[tuple[int,int,int,int]]:
    """Find bbox of white (>=128) pixels in mask"""
    m = np.array(mask_img, dtype=np.uint8)
    ys, xs = np.where(m >= 128) # White pixels
    if xs.size == 0 or ys.size == 0:
        return None
    x0, x1 = xs.min(), xs.max()
    y0, y1 = ys.min(), ys.max()
    # to inclusive -> exclusive
    return (int(x0), int(y0), int(x1) + 1, int(y1) + 1)

def expand_bbox(bbox, pad, min_side, w, h):
    """Expand bbox by pad, enforce min_side, clamp to image bounds"""
    x0, y0, x1, y1 = bbox
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    bw = max(min_side, (x1 - x0) + 2*pad)
    bh = max(min_side, (y1 - y0) + 2*pad)
    # center box
    x0n = max(0, cx - bw // 2)
    y0n = max(0, cy - bh // 2)
    x1n = min(w, x0n + bw)
    y1n = min(h, y0n + bh)
    # if clipped on right/bottom, slide back to keep size when possible
    if x1n - x0n < bw:
        x0n = max(0, x1n - bw)
    if y1n - y0n < bh:
        y0n = max(0, y1n - bh)
    return (int(x0n), int(y0n), int(x1n), int(y1n))

def downscale_for_model(img: Image.Image, model_id: str) -> Image.Image:
    w, h = img.size
    if model_id.startswith("amazon.titan-image-"):
        long_side = max(w, h)
        if long_side > TITAN_MAX_LONG_SIDE:
            scale = TITAN_MAX_LONG_SIDE / float(long_side)
            new_size = (max(1, int(w*scale)), max(1, int(h*scale)))
            log.info("Resizing for Titan: %sx%s -> %sx%s",
                     w, h, new_size[0], new_size[1])
            img = img.resize(new_size, Image.LANCZOS)
    else:
        # Stability: constrain aspect then total pixels
        aspect = max(w, h) / float(min(w, h)) if min(w, h) else 1.0
        if aspect > STABILITY_MAX_ASPECT:
            if w >= h:
                w_new = int(min(w, STABILITY_MAX_ASPECT * h))
                h_new = h
            else:
                w_new = w
                h_new = int(min(h, STABILITY_MAX_ASPECT * w))
            log.info("Resizing to tame aspect (<=%.1f): %sx%s -> %sx%s",
                     STABILITY_MAX_ASPECT, w, h, w_new, h_new)
            img = img.resize((max(1, w_new), max(1, h_new)), Image.LANCZOS)
            w, h = img.size

        pixels = w * h
        if pixels > STABILITY_MAX_PIXELS:
            scale = (STABILITY_MAX_PIXELS / float(pixels)) ** 0.5
            new_size = (max(1, int(w*scale)), max(1, int(h*scale)))
            log.info("Resizing to pixel cap: %sx%s (%s px) -> %sx%s (%s px)",
                     w, h, f"{pixels:,}", new_size[0], new_size[1],
                     f"{new_size[0]*new_size[1]:,}")
            img = img.resize(new_size, Image.LANCZOS)
    return img

def bytes_b64(b: bytes) -> str:
    return base64.b64encode(b).decode("utf-8")

def image_to_b64_and_size(img: Image.Image, *, fmt: str, **save_kwargs):
    """Return (base64_str, raw_bytes_len, base64_len)."""
    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kwargs)
    raw = buf.getvalue()
    b64 = base64.b64encode(raw).decode("utf-8")
    return b64, len(raw), len(b64)

def generate_image(model_id: str, body: dict,
                   profile: Optional[str] = None,
                   aws_config: Optional[str] = None) -> bytes:
    if profile:
        os.environ["AWS_PROFILE"] = profile
    if aws_config:
        os.environ["AWS_CONFIG_FILE"] = aws_config

    client = boto3.client(service_name="bedrock-runtime")
    payload_str = json.dumps(body)
    payload_bytes = payload_str.encode("utf-8")
    log.info("TOTAL JSON payload: %s (%s bytes)",
             human_bytes(len(payload_bytes)), len(payload_bytes))

    response = client.invoke_model(
        body=payload_str,
        modelId=model_id,
        accept="application/json",
        contentType="application/json",
    )
    payload = json.loads(response.get("body").read())
    if payload.get("error"):
        raise RuntimeError(f"Model error: {payload['error']}")

    b64 = payload.get("images", [None])[0]
    if not b64:
        raise RuntimeError("Model returned no image.")

    out_bytes = base64.b64decode(b64.encode("ascii"))
    log.info("Response image bytes: %s (%s bytes)",
             human_bytes(len(out_bytes)), len(out_bytes))
    return out_bytes

def model_is_stability_erase(model_id: str) -> bool:
    return model_id.startswith("us.stability.stable-image-erase-object")

# ---------------------- main ----------------------
def main():
    ap = argparse.ArgumentParser(description="Bedrock erase/inpaint helper")
    ap.add_argument("--image", required=True, help="Path to base image (PNG/JPG)")
    ap.add_argument("--mask", required=True, help="Path to binary mask (white=edit)")
    ap.add_argument("--out", required=True, help="Output image path (PNG)")
    ap.add_argument("--prompt", default=None, help="Positive prompt (optional)")
    ap.add_argument("--negative-prompt", default=None, help="Negative prompt (optional)")
    ap.add_argument("--model-id", default="us.stability.stable-image-erase-object-v1:0")
    ap.add_argument("--aws-profile", default=None)
    ap.add_argument("--aws-config", default=None)
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--grow-mask", action="store_true")
    ap.add_argument("--log-level", default="INFO",
                    choices=["DEBUG","INFO","WARNING","ERROR","CRITICAL"])
    ap.add_argument("--auto-crop", action="store_true",
                    help="Crop to mask bbox with padding before sending")
    ap.add_argument("--pad", type=int, default=96,
                    help="Padding (px) around mask bbox when --auto-crop")
    ap.add_argument("--min-side", type=int, default=512,
                    help="Minimum crop width/height for model context")
    ap.add_argument("--meta-out", default=None,
                    help="Write JSON with crop offset/size here")

    args = ap.parse_args()

    logging.getLogger().setLevel(getattr(logging, args.log_level.upper(), logging.INFO))

    # -------- input file sizes --------
    try:
        base_size_fs = os.path.getsize(args.image)
        mask_size_fs = os.path.getsize(args.mask)
        log.info("Input base file: %s (%s bytes)", args.image, base_size_fs)
        log.info("Input mask file: %s (%s bytes)", args.mask, mask_size_fs)
    except OSError:
        pass

    base = Image.open(args.image).convert("RGB")
    mask = Image.open(args.mask)
    log.info("Base image mode: %s, size: %dx%d", base.mode, *base.size)
    log.info("Mask image mode: %s, size: %dx%d", mask.mode, *mask.size)

    mask = ensure_bw_mask(mask)

    crop_rect = None
    if args.auto_crop:
        bb = mask_bbox(mask)
        if bb is None:
            log.warning("Auto-crop requested but mask is empty; skipping crop.")
        else:
            W, H = base.size
            crop_rect = expand_bbox(bb, pad=args.pad, min_side=args.min_side, w=W, h=H)
            x0, y0, x1, y1 = crop_rect
            log.info("Cropping to: x=%d y=%d w=%d h=%d", x0, y0, x1 - x0, y1 - y0)
            base = base.crop((x0, y0, x1, y1))
            mask = mask.crop((x0, y0, x1, y1))

    # Resize per model; report changes
    orig_w, orig_h = base.size
    base = downscale_for_model(base, args.model_id)
    if base.size != (orig_w, orig_h):
        log.info("Base resized to: %dx%d", *base.size)
        # keep mask in lockstep with base after model downscale
        mask = mask.resize(base.size, Image.NEAREST)

    # Encode compactly: base JPEG, mask PNG
    base_b64, base_raw_len, base_b64_len = image_to_b64_and_size(
        base, fmt="JPEG", quality=92, optimize=True
    )
    mask_b64, mask_raw_len, mask_b64_len = image_to_b64_and_size(
        mask, fmt="PNG"
    )

    log.info("Encoded base JPEG: raw %s (%s bytes); base64 %s (~%s payload bytes)",
             human_bytes(base_raw_len), base_raw_len,
             human_bytes(base_b64_len), human_bytes(int(base_b64_len * 3 / 4)))
    log.info("Encoded mask PNG:  raw %s (%s bytes); base64 %s (~%s payload bytes)",
             human_bytes(mask_raw_len), mask_raw_len,
             human_bytes(mask_b64_len), human_bytes(int(mask_b64_len * 3 / 4)))

    # Build body according to model
    if model_is_stability_erase(args.model_id):
        body = {
            "image": base_b64,
            "mask": mask_b64,
            "output_format": "png",
        }
        if args.seed is not None:
            body["seed"] = args.seed
        if args.grow_mask:
            body["grow_mask"] = True
        if args.prompt or args.negative_prompt:
            log.warning("Stability erase-object ignores prompt/negative-prompt.")
    else:
        prompt  = clamp_prompt(args.prompt, TITAN_MAX_PROMPT_CHARS) if args.model_id.startswith("amazon.titan-image-") else args.prompt
        neg     = clamp_prompt(args.negative_prompt, TITAN_MAX_PROMPT_CHARS) if args.model_id.startswith("amazon.titan-image-") else args.negative_prompt
        body = {"image": base_b64, "mask": mask_b64}
        if prompt: body["prompt"] = prompt
        if neg:    body["negative_prompt"] = neg

    payload_bytes = len(json.dumps(body).encode("utf-8"))
    log.info("Final JSON payload size: %s (%s bytes)",
             human_bytes(payload_bytes), payload_bytes)

    img_bytes = generate_image(args.model_id, body,
                               profile=args.aws_profile,
                               aws_config=args.aws_config)

    out_img = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
    out_img.save(args.out, "PNG")
    try:
        out_stat = os.path.getsize(args.out)
        log.info("Saved output PNG: %s (%s bytes)", args.out, out_stat)
    except OSError:
        pass

    if args.meta_out:
        meta = {}
        if crop_rect is not None:
            x0, y0, x1, y1 = crop_rect
            meta["crop"] = {"x": int(x0), "y": int(y0), "w": int(x1 - x0), "h": int(y1 - y0)}
        with open(args.meta_out, "w", encoding="utf-8") as f:
            json.dump(meta, f)
        log.info("Wrote meta: %s", args.meta_out)

if __name__ == "__main__":
    main()
