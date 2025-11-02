# GIMP Bedrock Erase / Inpaint (GIMP 3.x + AWS Bedrock)

A GIMP plug-in that erases or inpaints parts of an image using **Amazon Bedrock** image models.
You paint a binary mask (white = edit), the plug-in crops a padded region around the mask for context, sends it to Bedrock, and inserts the result back as a new layer at the correct position.

* Helper script: `bedrock_inpaint.py` (Pure Python, Pillow + NumPy + boto3)
* GIMP plug-in: `bedrock_erase.py` (PyGObject, GIMP 3 API)

---

## Features

* **Mask-aware auto-crop**: sends only a tight region around the mask with configurable **padding** and **minimum side** so models have enough context without huge payloads.
* **Exact re-placement**: result reinserted as a new layer at the original canvas offset.
* **Model-aware sizing**: Titan long side clamps; Stability aspect and pixel caps to stay within Bedrock limits.
* **Simple logging**: the helper prints size diagnostics; the plug-in prints the helper’s logs to the GIMP console (the terminal where you launched GIMP).
* **No-destructive**: base image untouched; result added as a new layer you can blend, mask, or edit.

---

## Requirements

* **GIMP** 3.0+
* **Python 3.10+** available to the helper (can be a virtualenv)
* Python libs: `boto3`, `Pillow`, `numpy`
* An AWS account with **Bedrock** access to at least one image model, e.g.:

  * `us.stability.stable-image-erase-object-v1:0` (object erase; ignores prompts)
  * `amazon.titan-image-*` (image generation/edit; prompts supported)

---

## Authenticate to AWS

1. Create or verify `~/.aws/config` with one or more profiles (works with **credentials** or **SSO**).
2. In the terminal **before launching GIMP**, select the profile:

   ```bash
   export AWS_PROFILE=profile_name
   ```
3. Then either:

   * Run SSO:

     ```bash
     aws sso login
     ```
   * Or rely on static credentials present in `~/.aws/credentials`.

> Tip: If you run GIMP from the desktop launcher, it won’t inherit your terminal `AWS_PROFILE`. For development, launch GIMP from a terminal so the env vars carry over:
>
> ```bash
> gimp-3.0
> # or flatpak run org.gimp.GIMP//stable
> ```

---

## Installation

### 1) Copy files to your plug-ins folder

* Typical native install:

  ```
  ~/.config/GIMP/3.0/plug-ins/
  ```
* Flatpak (sandbox) GIMP:

  ```
  ~/.var/app/org.gimp.GIMP/config/GIMP/3.0/plug-ins/
  ```

Place **both** files there (or symlink them during dev):

* `bedrock_erase.py`  ← GIMP plug-in
* `bedrock_inpaint.py` ← helper script (you may keep it elsewhere and point the plug-in to it)

Make sure the two scripts are executable:

```bash
chmod +x ~/.config/GIMP/3.0/plug-ins/bedrock_erase.py
chmod +x /path/to/bedrock_inpaint.py
```

### 2) Python environment for the helper (recommended)

Create a venv and install deps:

```bash
python3 -m venv ~/.venvs/gimp-bedrock
~/.venvs/gimp-bedrock/bin/pip install boto3 pillow numpy
```

You can change the Python interpreter path from the plug-in dialog each run.

---

## Usage

1. Open your **photo** in GIMP.
2. Create a **black** layer above the photo and **paint in white** the regions you want to remove/inpaint.
3. Menu: **Filters → AI → Erase with Bedrock**.
4. Choose options in the dialog:

   * Python interpreter and helper path (if different from defaults).
   * **Model ID** (`us.stability.stable-image-erase-object-v1:0` is a good default).
   * Optional **prompt** / **negative prompt** (ignored by the Stability erase model).
   * **Auto-crop to mask bbox**: ON by default.
   * **Padding (px)**: extra context around your white mask.
   * **Minimum side (px)**: guarantees overall crop size for model context.
   * AWS profile and config file (only needed if not using `AWS_PROFILE` env).
5. Click **OK**. The result is added as a **new layer** at the top.
6. If you need to, **increase the minimum side** when models need more context to inpaint seamlessly.
7. On errors, check:

   * The **terminal/console** where GIMP was launched (helper logs are printed).
   * The temporary folder created by GIMP (e.g. `/tmp/gimp_bedrock_XXXXXXX`) which contains `base.png`, `mask.png`, `out.png`, and `meta.json`.

---

## How it works (under the hood)

* The plug-in exports:

  * the visible base layer (`base.png`)
  * the mask layer (`mask.png`) as a binary image (white = edit)
* The helper:

  1. Makes mask strictly 0/255.
  2. Finds the **mask’s bounding box**, expands by your **padding**, and enforces a **minimum side**; crops both base and mask to that region.
  3. Resizes according to model limits (Titan long-side cap, Stability aspect and pixel caps).
  4. Encodes base as JPEG and mask as PNG, builds the Bedrock payload, and calls `invoke_model`.
  5. Saves the PNG result and a `meta.json` with the original **crop offset**.
* The plug-in imports the result as a new layer and sets **layer offsets** from `meta.json` so it lands exactly over the edited region.

---

## Model notes

* **Stability erase object** (`us.stability.stable-image-erase-object-v1:0`)

  * Designed for **object removal** with a binary mask.
  * **Ignores prompts**. Use padding/min-side for context control.
  * Optional `--grow-mask` exists in the helper if you want server-side dilation, but the padded crop usually suffices.

* **Amazon Titan image** (`amazon.titan-image-*`)

  * Prompts supported, but strings are clamped to **512 chars**.
  * Long side is clamped to **1408 px** by the helper to match service limits.

---

## Logging

* The **helper** prints structured logs (payload sizes, resizes, final bytes).
* The **plug-in** captures those logs and **prints them to the GIMP console** (the terminal from which you launched GIMP).
* If a run fails, a short message appears in GIMP, and the terminal shows the full `stdout`/`stderr` and the exact command used.

---

## Troubleshooting

* **“Model returned no image.”**
  Check Bedrock permissions and chosen model ID. Verify the region in your AWS config matches where the model is offered.

* **Large images fail or are slow.**
  Keep **Auto-crop** ON. Increase padding or minimum side only as needed.

* **Credentials errors.**
  Ensure you exported `AWS_PROFILE` in the same shell session that launches GIMP:

  ```bash
  export AWS_PROFILE=your_profile
  aws sso login   # if using SSO
  gimp-3.0
  ```

* **Flatpak can’t see your Python or files.**
  Flatpak GIMP is sandboxed. Prefer native GIMP for development, or grant Flatpak file access and point the plug-in dialog to paths inside your home.

* **Nothing prints to console.**
  Start GIMP from a **terminal** so `print()` output from the plug-in is visible:

  ```bash
  gimp-3.0
  # or: flatpak run org.gimp.GIMP//stable
  ```

* **Where are the temp files?**
  Look for a folder like `/tmp/gimp_bedrock_iwhap70y`. It contains:

  * `base.png`  — exported visible base
  * `mask.png`  — exported mask
  * `out.png`   — returned result
  * `meta.json` — crop offset and size

---

## Configuration reference

You can override defaults in the plug-in dialog at run time.

**Helper flags (automatically set by the plug-in):**

* `--image`, `--mask`, `--out`
* `--model-id`
* `--prompt`, `--negative-prompt` *(ignored by Stability erase)*
* `--auto-crop` *(recommended ON)*
* `--pad <px>` *(default 96)*
* `--min-side <px>` *(default 512)*
* `--meta-out <path>`
* `--aws-profile`, `--aws-config`
* `--log-level {DEBUG,INFO,WARNING,ERROR}`

---

## Uninstall

Delete the plug-in file(s) from your plug-ins directory and restart GIMP:

```
~/.config/GIMP/3.0/plug-ins/bedrock_erase.py
```

If you also placed the helper there, delete it too.

---

## Acknowledgments

* GIMP team and the GEGL project for the powerful image graph.
* Amazon Bedrock image models (Stability AI & Titan) for the inpainting/erase capabilities.

Happy inpainting!
