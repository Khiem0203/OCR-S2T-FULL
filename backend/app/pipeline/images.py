"""Cắt ảnh (con dấu, chữ ký, hình) từ ảnh trang theo bbox của Chandra, gắn vào khối ảnh dạng data URI.

Khối ảnh của bố cục ({"type": "image", "bbox": [x0, y0, x1, y1]} thang 0-1000) được cắt từ chính ảnh trang
gửi cho Chandra, thu nhỏ nếu quá lớn, nén JPEG rồi ghi vào "src". Khi xuất Word / PDF ảnh được đặt lại theo bbox.
Tắt bằng IMAGE_CROPS=false.
"""
from __future__ import annotations

import base64
import io
import logging

log = logging.getLogger("ocr.images")

MAX_SIDE = 900          # cạnh dài nhất của ảnh cắt (px): đủ nét khi in, không làm kết quả quá nặng
JPEG_QUALITY = 85
PAD = 4                 # chừa thêm (px) quanh bbox để không cụt mép con dấu


def crop_images(jpeg_b64: str, blocks: list[dict]) -> int:
    """Gắn "src" cho các khối ảnh chưa có ảnh; trả số ảnh đã cắt."""
    todo = [b for b in blocks if b.get("type") == "image" and b.get("bbox") and not b.get("src")]
    if not todo:
        return 0
    from PIL import Image

    page = Image.open(io.BytesIO(base64.b64decode(jpeg_b64))).convert("RGB")
    w, h = page.size
    done = 0
    for b in todo:
        x0, y0, x1, y1 = b["bbox"]
        box = (max(0, int(x0 * w / 1000) - PAD), max(0, int(y0 * h / 1000) - PAD),
               min(w, int(x1 * w / 1000) + PAD), min(h, int(y1 * h / 1000) + PAD))
        if box[2] - box[0] < 4 or box[3] - box[1] < 4:
            continue
        crop = page.crop(box)
        if max(crop.size) > MAX_SIDE:
            crop.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
        buf = io.BytesIO()
        crop.save(buf, "JPEG", quality=JPEG_QUALITY, optimize=True)
        b["src"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        done += 1
    return done
