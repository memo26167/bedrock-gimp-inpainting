#!/usr/bin/env python3
import os
import io
import json
import base64
import argparse

import numpy as np
import boto3
from PIL import Image

# -------- limits from AWS docs --------
TITAN_MAX_LONG_SIDE = 1408                    # Titan G1 inpaint/erase
TITAN_MAX_PROMPT_CHARS = 512

STABILITY_MAX_PIXELS = 6_000_000
STABILITY_MAX_ASPECT = 2.5
STABILITY_MAX_PROMPT_CHARS = 10_000           # generous, but keep payload small

def model_is_stability_erase(model_id: str) -> bool:
    return model_id.startswith("us.stability.stable-image-erase-object")

def clamp_prompt(s: str | None, limit: int) -> str | None:
    if not s:
        return None
    s = s.strip()
    return s[:limit] if len(s) > limit else s

def image_to_base64(img: Image.Image, *, fmt: str, **save_kwargs) -> str:
    """Encode a PIL Image to base64 with explicit format."""
    buf = io.BytesIO()
    img.save(buf, format=fmt, **save_kwargs)
    return bytes_b64(buf.getvalue())

def ensure_bw_mask(mask_img: Image.Image) -> Image.Image:
    """Make sure mask is strictly 0 or 255, single channel."""
    if mask_img.mode != "L":
        mask_img = mask_img.convert("L")
    x = np.array(mask_img, dtype=np.uint8)
    y = (x >= 128).astype(np.uint8) * 255
    return Image.fromarray(y, mode="L")

def downscale_for_model(img: Image.Image, model_id: str) -> Image.Image:
    w, h = img.size
    if model_id.startswith("amazon.titan-image-"):
        # Titan: cap longest side to 1408
        long_side = max(w, h)
        if long_side > TITAN_MAX_LONG_SIDE:
            scale = TITAN_MAX_LONG_SIDE / float(long_side)
            new_size = (max(1, int(w*scale)), max(1, int(h*scale)))
            img = img.resize(new_size, Image.LANCZOS)
    else:
        # Stability: cap total pixels and extreme aspect ratios
        # First fix absurd aspect ratios
        aspect = max(w, h) / float(min(w, h)) if min(w, h) else 1.0
        if aspect > STABILITY_MAX_ASPECT:
            # constrain the long side so ratio <= 2.5:1
            if w >= h:
                # w/h <= 2.5 -> w <= 2.5*h
                w = int(min(w, STABILITY_MAX_ASPECT * h))
            else:
                h = int(min(h, STABILITY_MAX_ASPECT * w))
            img = img.resize((max(1, w), max(1, h)), Image.LANCZOS)
            w, h = img.size

        # Now cap pixel count
        pixels = w * h
        if pixels > STABILITY_MAX_PIXELS:
            scale = (STABILITY_MAX_PIXELS / float(pixels)) ** 0.5
            new_size = (max(1, int(w*scale)), max(1, int(h*scale)))
            img = img.resize(new_size, Image.LANCZOS)

    return img

def bytes_b64(b: bytes) -> str:
    return base64.b64encode(b).decode("utf-8")

def generate_image(model_id: str, body: dict, profile: str | None = None, aws_config: str | None = None) -> bytes:
    if profile:
        os.environ["AWS_PROFILE"] = profile
    if aws_config:
        os.environ["AWS_CONFIG_FILE"] = aws_config

    client = boto3.client(service_name="bedrock-runtime")
    response = client.invoke_model(
        body=json.dumps(body),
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

    return base64.b64decode(b64.encode("ascii"))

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
    args = ap.parse_args()

    # Load and prepare
    base = Image.open(args.image).convert("RGB")
    mask = Image.open(args.mask)
    mask = ensure_bw_mask(mask)

    # Resize per model
    base = downscale_for_model(base, args.model_id)
    if mask.size != base.size:
        mask = mask.resize(base.size, Image.NEAREST)

    # Encode compactly
    base_b64 = image_to_base64(base, fmt="JPEG", quality=92, optimize=True)
    mask_b64 = image_to_base64(mask, fmt="PNG")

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
    else:
        # Example for other models (e.g., Titan inpaint) that DO accept prompts
        if args.model_id.startswith("amazon.titan-image-"):
            prompt = clamp_prompt(args.prompt, TITAN_MAX_PROMPT_CHARS)
            neg    = clamp_prompt(args.negative_prompt, TITAN_MAX_PROMPT_CHARS)
        else:
            prompt = args.prompt
            neg    = args.negative_prompt
        body = {"image": base_b64, "mask": mask_b64}
        if prompt:
            body["prompt"] = prompt
        if neg:   
            body["negative_prompt"] = neg
        # You may also set model-specific output knobs here if available

    img_bytes = generate_image(args.model_id, body, profile=args.aws_profile, aws_config=args.aws_config)

    out_img = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
    out_img.save(args.out, "PNG")

if __name__ == "__main__":
    main()
