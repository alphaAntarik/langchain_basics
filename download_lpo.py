"""
Updated LPO download + PDF->RGB image script.

Features:
- Downloads PDFs from S3 URLs found in Orders.json
- Uses a lowered DPI (default 200) to avoid huge pixel dimensions
- Converts images to RGB (3 channels)
- Resizes images so the longest side <= TARGET_MAX_SIDE (default 512)
- Saves images under OUTPUT_FOLDER/<sanitized_customer_name>/<object_id>[_pageX].png
- Optionally save all pages (SAVE_ALL_PAGES)
"""

import json
import os
import re
import requests
from pdf2image import convert_from_bytes
from PIL import Image
from pathlib import Path
import sys
import traceback

# ---------------- CONFIG ----------------
S3_BASE_URL = "https://traderz-bucket-production.s3.ap-south-1.amazonaws.com/"
JSON_FILE_NAME = "Orders.json"   # relative to DATA_FOLDER
DATA_FOLDER = "data"
OUTPUT_FOLDER = "lpo_data"

# IMPORTANT TWEAKS (change as needed)
DPI_SETTING = 300               # lowered from 400 => much smaller images
TARGET_MAX_SIDE = 2048           # longest side after resizing (512 is safe; use 384/256 if memory limited)
SAVE_ALL_PAGES = False          # if True, saves each page as separate file: <object_id>_page1.png, etc.
OVERWRITE_EXISTING = False      # if True, will overwrite files if they exist
REQUEST_TIMEOUT = 60            # seconds
# ----------------------------------------

def get_base_directory():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.getcwd()

def sanitize_filename(name):
    """Make a safe folder/file name from arbitrary input."""
    if not name:
        return "unknown"
    # remove weird characters, keep unicode letters/digits/space/hyphen/underscore
    name = re.sub(r'[^\w\s\-]', '', str(name)).strip()
    # normalize spaces/hyphens -> underscore
    name = re.sub(r'[\s\-]+', '_', name)
    # clamp length
    return name[:200]

def ensure_dir(path):
    Path(path).mkdir(parents=True, exist_ok=True)

def download_pdf(url):
    """Download PDF bytes. Raises requests exceptions on failure."""
    resp = requests.get(url, stream=True, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.content

def convert_pdf_bytes_to_images(pdf_bytes, dpi=DPI_SETTING):
    """
    Returns list of PIL.Image objects (page images).
    convert_from_bytes uses poppler under the hood.
    """
    images = convert_from_bytes(pdf_bytes, dpi=dpi)
    return images

def rgb_and_resize(img: Image.Image, max_side=TARGET_MAX_SIDE):
    """
    Convert to RGB and resize in-place using thumbnail() (keeps aspect ratio).
    Returns a PIL.Image in RGB mode with longest side <= max_side.
    """
    if img.mode != "RGB":
        img = img.convert("RGB")
    # If very large, thumbnail will reduce memory usage by resizing in-place
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    return img

def save_image(img: Image.Image, out_path: Path, optimize=True):
    """Save image as PNG. Creates parent dir if needed."""
    ensure_dir(out_path.parent)
    # If file exists and overwrite disabled -> skip
    if out_path.exists() and not OVERWRITE_EXISTING:
        return False
    # Save PNG (RGB) — optimize flag helps reduce size
    img.save(out_path, format="PNG", optimize=optimize)
    return True

def process_orders_json(json_file_path, base_output_folder, s3_base_url=S3_BASE_URL):
    print(f"Loading JSON from: {json_file_path}")
    try:
        with open(json_file_path, "r", encoding="utf8") as f:
            orders = json.load(f)
    except Exception as e:
        print("Failed to read JSON:", e)
        return

    print(f"Found {len(orders)} orders. Output -> {base_output_folder}")
    ensure_dir(base_output_folder)

    for idx, order in enumerate(orders):
        try:
            order_number = order.get("order_number", f"order_{idx+1}")
            # extract object id
            oid = None
            _id = order.get("_id") or {}
            if isinstance(_id, dict) and "$oid" in _id:
                oid = _id["$oid"]
            # fallback: generate id from index
            if not oid:
                oid = f"auto_{idx+1}"

            # customer folder
            raw_customer = order.get("customer_name") or (order.get("customer_details") or {}).get("legal_name") or "unknown_customer"
            cust_safe = sanitize_filename(raw_customer)

            # lpo path fragment from order_lpo_details.lpo_url
            lpo_fragment = (order.get("order_lpo_details") or {}).get("lpo_url")
            if not lpo_fragment:
                print(f"Skipping {order_number} ({oid}) — no order_lpo_details.lpo_url")
                continue

            # construct URL: join S3 base and fragment safely
            frag = str(lpo_fragment).lstrip("/").strip()
            s3_base = s3_base_url.rstrip("/")
            full_url = f"{s3_base}/{frag}"

            # create output folder per customer
            customer_dir = Path(base_output_folder) / cust_safe
            ensure_dir(customer_dir)

            print(f"[{idx+1}/{len(orders)}] {order_number} ({oid}) -> downloading {full_url} ...")
            pdf_bytes = download_pdf(full_url)

            # convert to images (pages)
            pages = convert_pdf_bytes_to_images(pdf_bytes, dpi=DPI_SETTING)
            if not pages:
                print(f"  -> No pages extracted for {order_number} ({oid}).")
                continue

            # handle pages
            for p_i, page_img in enumerate(pages, start=1):
                # convert to RGB and resize
                img_rgb = rgb_and_resize(page_img, max_side=TARGET_MAX_SIDE)

                if SAVE_ALL_PAGES:
                    out_name = f"{oid}_page{p_i}.png"
                else:
                    out_name = f"{oid}.png"  # only first page
                out_path = customer_dir / out_name

                saved = save_image(img_rgb, out_path)
                if saved:
                    print(f"  ✓ Saved: {out_path} (size {img_rgb.size})")
                else:
                    print(f"  - Skipped (exists): {out_path}")

                # if not saving all pages, break after first
                if not SAVE_ALL_PAGES:
                    break

        except requests.exceptions.RequestException as re:
            print(f"  ✖ Download error for order {order_number} ({oid}): {re}")
        except Exception as e:
            print(f"  ✖ Unexpected error processing order {order_number} ({oid}): {e}")
            traceback.print_exc()

if __name__ == "__main__":
    base_dir = get_base_directory()
    json_path = os.path.join(base_dir, DATA_FOLDER, JSON_FILE_NAME)
    out_root = os.path.join(base_dir, OUTPUT_FOLDER)
    process_orders_json(json_path, out_root)
