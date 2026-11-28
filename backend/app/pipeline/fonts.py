"""Nhận diện phông chữ từng khối trên ảnh trang bằng model của font-detector, ước lượng cỡ chữ.

Bật bằng FONT_DETECTOR_DIR (thư mục font-detector, có fontdet/) và FONT_DETECT_CKPT (best.pt).
Mỗi khối có bbox (thang 0-1000, Chandra trả) được cắt từ ảnh trang, model chấm các ô 96x96 rồi lấy
trung bình; kết quả ghi vào khối:
- "font": họ phông (vd "times_new_roman", "vntime") khi độ tin cậy của họ phông đủ ngưỡng;
- "font_confidence": độ tin cậy (tổng xác suất mọi kiểu chữ của họ đó);
- "size": cỡ chữ ước lượng (pt) từ chiều cao dòng, coi trang là khổ A4.
Không bật / lỗi nạp model thì bỏ qua, không ảnh hưởng OCR.
"""
from __future__ import annotations

import base64
import io
import logging
import statistics
import sys
import threading
from pathlib import Path

log = logging.getLogger("ocr.fonts")

# Họ phông của model -> tên phông dùng khi dựng Word / PDF.
# Phông cũ (TCVN3 .Vn*, VNI-*) dựng lại bằng phông Unicode cùng nét.
FAMILY_NAMES = {
    "times_new_roman": "Times New Roman", "arial": "Arial", "tahoma": "Tahoma", "calibri": "Calibri",
    "cambria": "Cambria", "courier_new": "Courier New", "verdana": "Verdana",
}
_LEGACY = [
    ("vntime", "Times New Roman"), ("vni_times", "Times New Roman"), ("vnitimes", "Times New Roman"),
    ("vnarial", "Arial"), ("vnhelve", "Arial"), ("vni_helve", "Arial"), ("vnihelve", "Arial"),
    ("vncourier", "Courier New"), ("vni_couri", "Courier New"), ("vntahoma", "Tahoma"),
]
A4_LONG_PT = 297 / 25.4 * 72          # cạnh dài khổ A4 (pt)
INK_TO_EM = 1.15                      # chiều cao nét một dòng tiếng Việt (dấu + chữ hoa + chân chữ) so với cỡ chữ
_SPLIT_PAD = 0.75                     # split_lines thêm 1/6 chiều cao mỗi phía: ảnh dòng = nét / 0,75


def display_name(family: str | None) -> str | None:
    """Họ phông của model -> tên phông Word / PDF; None nếu không có."""
    if not family:
        return None
    if family in FAMILY_NAMES:
        return FAMILY_NAMES[family]
    for prefix, name in _LEGACY:
        if family.startswith(prefix):
            return name
    return " ".join(w.capitalize() for w in family.split("_"))


class FontService:
    """Model nạp một lần mỗi tiến trình; gọi từ nhiều thread thì chạy lần lượt."""

    def __init__(self, detector_dir: str, ckpt: str, device: str = "", min_confidence: float = 0.5, batch: int = 256):
        self.detector_dir, self.ckpt = detector_dir, ckpt
        self.device, self.min_confidence, self.batch = device or None, min_confidence, batch
        self._det = None
        self._failed = False
        self._lock = threading.Lock()

    def _load(self):
        if self._det is not None or self._failed:
            return self._det
        try:
            if self.detector_dir and self.detector_dir not in sys.path:
                sys.path.insert(0, self.detector_dir)
            from fontdet.common import split_lines  # noqa: F401
            from fontdet.detector import FontDetector

            self._det = FontDetector(self.ckpt, self.device)
            log.info("font detector loaded: %d classes on %s", len(self._det.classes), self._det.device)
        except Exception:
            self._failed = True
            log.exception("could not load font detector (FONT_DETECTOR_DIR / FONT_DETECT_CKPT); font detection is off")
        return self._det

    @staticmethod
    def _family(cls: str) -> str:
        return cls.partition("__")[0]

    def annotate_b64(self, jpeg_b64: str, blocks: list[dict]) -> None:
        from PIL import Image

        if not any(b.get("bbox") for b in blocks):
            return
        img = Image.open(io.BytesIO(base64.b64decode(jpeg_b64))).convert("L")
        self.annotate(img, blocks)

    def annotate(self, img, blocks: list[dict]) -> None:
        """Ghi font / font_confidence / size vào các khối có bbox (sửa tại chỗ)."""
        det = self._load()
        if det is None:
            return
        import torch
        from fontdet.common import split_lines

        w, h = img.size
        px_per_pt = max(w, h) / A4_LONG_PT
        crops, owners = [], []
        for b in blocks:
            box = b.get("bbox")
            if not box:
                continue
            x0, y0, x1, y1 = (box[0] * w / 1000, box[1] * h / 1000, box[2] * w / 1000, box[3] * h / 1000)
            pad = 0.004 * max(w, h)
            crop = img.crop((max(0, int(x0 - pad)), max(0, int(y0 - pad)), min(w, int(x1 + pad)), min(h, int(y1 + pad))))
            if crop.width < 8 or crop.height < 8:
                continue
            try:
                lines = split_lines(crop)
            except Exception:
                lines = []
            if lines:
                ink = statistics.median(line.height for line in lines) * _SPLIT_PAD
                size = ink / px_per_pt / INK_TO_EM
                if 6 <= size <= 40:
                    b["size"] = round(size * 2) / 2
            cells = det.block_patches(crop)
            if cells:
                crops.append(cells)
                owners.append(b)
        if not crops:
            return
        flat = [c for cells in crops for c in cells]
        with self._lock, torch.no_grad():
            probs = []
            for i in range(0, len(flat), self.batch):
                x = torch.stack([det.transform(c) for c in flat[i:i + self.batch]]).to(det.device)
                probs.append(torch.softmax(det.model(x).float(), dim=1).cpu())
        probs = torch.cat(probs)
        families = sorted({self._family(c) for c in det.classes})
        fam_index = {f: [i for i, c in enumerate(det.classes) if self._family(c) == f] for f in families}
        pos = 0
        for cells, b in zip(crops, owners):
            mean = probs[pos:pos + len(cells)].mean(0)
            pos += len(cells)
            scores = {f: float(mean[idx].sum()) for f, idx in fam_index.items()}
            family = max(scores, key=scores.get)
            b["font_confidence"] = round(scores[family], 3)
            if scores[family] >= self.min_confidence:
                b["font"] = family


_services: dict[tuple, FontService] = {}
_services_lock = threading.Lock()


def get_font_service(settings) -> FontService | None:
    """FontService theo cấu hình; None nếu chưa bật (thiếu FONT_DETECT_CKPT hoặc file không có)."""
    ckpt = getattr(settings, "font_detect_ckpt", "")
    if not ckpt:
        return None
    if not Path(ckpt).is_file():
        log.warning("FONT_DETECT_CKPT=%s not found; font detection is off", ckpt)
        return None
    key = (settings.font_detector_dir, ckpt, settings.font_detect_device, settings.font_detect_min_confidence)
    with _services_lock:
        if key not in _services:
            _services[key] = FontService(*key)
        return _services[key]
