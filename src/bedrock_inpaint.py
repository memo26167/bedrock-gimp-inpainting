#!/usr/bin/env python3
import os
import io
import json
import base64
import argparse

import numpy as np
import boto3
from PIL import Image

def image_to_base64(img) -> str:
    if isinstance(img, str):
        if os.path.isfile(img):
            with open(img, "rb") as f:
                return base64.b64encode(f.read()).decode("utf-8")
        else:
            raise FileNotFoundError(f"File {img} does not exist")
    elif isinstance(img, Image.Image):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")
    else:
        raise ValueError(f"Expected str (filename) or PIL Image. Got {type(img)}")

def get_binary_mask(mask_img: Image.Image) -> Image.Image:
    if mask_img.mode != "L":
        mask_img = mask_img.convert("L")
    x = np.array(mask_img)
    y = (np.round(x / 255.0) * 255).astype("uint8")
    return Image.fromarray(y, mode="L")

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
    err = payload.get("error")
    if err:
        raise RuntimeError(f"Image generation error from model: {err}")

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
    args = ap.parse_args()

    # Load and prepare
    img = Image.open(args.image).convert("RGBA")
    mask = Image.open(args.mask)
    mask = get_binary_mask(mask)

    # Ensure same size
    if mask.size != img.size:
        mask = mask.resize(img.size, Image.NEAREST)

    body = {
        "image": image_to_base64(img),
        "mask": image_to_base64(mask),
    }
    if args.prompt:
        body["prompt"] = args.prompt
    if args.negative_prompt:
        body["negative_prompt"] = args.negative_prompt

    image_bytes = generate_image(args.model_id, body, profile=args.aws_profile, aws_config=args.aws_config)

    out_img = Image.open(io.BytesIO(image_bytes)).convert("RGBA")
    out_img.save(args.out, "PNG")

if __name__ == "__main__":
    main()
