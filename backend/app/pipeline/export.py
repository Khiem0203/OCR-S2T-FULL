"""Xuất kết quả ra .docx / .pdf, dựng lại gần nhất với văn bản gốc.

Đầu vào là HTML từng trang (pages[].html). HTML được đọc lại thành bố cục (parse_layout) nên chỉ giữ
những gì backend hiểu: tiêu đề, đoạn văn (căn lề, xuống dòng), danh sách, bảng (ô gộp, hàng tiêu đề),
chữ đậm / nghiêng / gạch chân / chỉ số trên, dưới, vị trí khối (data-bbox), phông và cỡ chữ nhận được
(data-font, data-size), vai trò thể thức (data-role). Mỗi trang gốc bắt đầu một trang mới.

Khổ A4, lề trên / dưới 20 mm, trái 30 mm, phải 15 mm.
- Văn bản hành chính / văn bản của Đảng (có vai trò, hoặc nhận ra khi xuất): Times New Roman; cỡ chữ, đậm /
  nghiêng, chữ hoa từng thành phần theo Nghị định 30/2020/NĐ-CP (ROLE_STYLES); nội dung cỡ 13 / 14, căn đều.
- Văn bản khác: phông và cỡ chữ nhận được trên bản scan (nếu có), không thì Times New Roman 13.
- Hai khối nằm cạnh nhau (trái / phải, theo data-bbox), vd tên cơ quan và quốc hiệu: dựng thành bảng 2 cột không viền.
- Ảnh cắt từ trang (con dấu, chữ ký, hình; <img src> trong HTML): rộng theo bbox. Ảnh nằm đè lên chữ (vd con dấu đè chức vụ
  người ký) được đặt nổi, lệch so với khối chữ đó đúng như trên bản gốc, nền giấy trong suốt; ảnh khác đặt vào dòng.
"""
import base64
import io
import logging
import os
import re
import statistics
from pathlib import Path

from . import vbhc
from .fonts import FAMILY_NAMES, display_name
from .layout import _esc, _ORDER, _char_fmts, blocks_html, parse_layout

log = logging.getLogger("ocr.export")

FORMATS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
MARGINS_MM = {"top": 20, "bottom": 20, "left": 30, "right": 15}
FONT_SIZE = 13
HEADING_SIZES = {"h1": 16, "h2": 14}
DEFAULT_FONT = "Times New Roman"
FIRST_LINE_CM = 1.27      # lùi đầu dòng phần nội dung (NĐ 30: 1 - 1,27 cm)
# Bảng 2 cột (phần đầu / chữ ký) lấn ra lề trái / phải (mm): rộng ~175 mm như mẫu, quốc hiệu đủ một dòng
COLUMNS_EXTRA_MM = (8, 2)
HEADER_SHARE = 0.38

# Thể thức từng thành phần (Nghị định 30/2020/NĐ-CP; tiêu đề "ĐẢNG CỘNG SẢN VIỆT NAM" theo Hướng dẫn 36-HD/VPTW).
# size: (nhỏ nhất, lớn nhất) - lấy cỡ nội dung rồi kẹp vào khoảng này; b / i: True bật, False tắt, không ghi = giữ
# như OCR đọc; upper: viết hoa; align: căn lề đoạn.
ROLE_STYLES = {
    "quoc_hieu": {"size": (12, 13), "b": True, "i": False, "upper": True, "align": "center"},
    "tieu_ngu": {"size": (13, 14), "b": True, "i": False, "align": "center"},
    "tieu_de_dang": {"size": (15, 15), "b": True, "i": False, "upper": True, "align": "center"},
    "co_quan_chu_quan": {"size": (12, 13), "b": False, "i": False, "upper": True, "align": "center"},
    "co_quan": {"size": (12, 13), "b": True, "i": False, "upper": True, "align": "center"},
    "so_ky_hieu": {"size": (13, 13), "b": False, "i": False, "align": "center"},
    "trich_yeu_cv": {"size": (12, 13), "b": False, "i": False, "align": "center"},
    "dia_danh_ngay": {"size": (13, 14), "b": False, "i": True, "align": "center"},
    "ten_loai": {"size": (13, 14), "b": True, "i": False, "upper": True, "align": "center"},
    "trich_yeu": {"size": (13, 14), "b": True, "i": False, "align": "center"},
    "tham_quyen": {"size": (13, 14), "b": True, "i": False, "upper": True, "align": "center"},
    "tieu_de_noi_dung": {"size": (13, 14), "b": True, "i": False, "upper": True, "align": "center"},
    "noi_nhan_tieu_de": {"size": (12, 12), "b": True, "i": True, "align": "left"},
    "noi_nhan": {"size": (11, 11), "b": False, "i": False, "align": "left"},
    "chuc_vu_ky": {"size": (13, 14), "b": True, "i": False, "upper": True, "align": "center"},
    "ho_ten_ky": {"size": (13, 14), "b": True, "i": False, "align": "center"},
}
# Vai trò ở phần đầu / phần cuối văn bản: bảng chứa chúng là bảng bố cục, không kẻ viền
_LAYOUT_ROLES = set(ROLE_STYLES) - {"ten_loai", "trich_yeu", "tham_quyen", "tieu_de_noi_dung"}

# Phông cho PDF: (thường, đậm, nghiêng, đậm nghiêng). Lấy bộ đầu tiên có đủ file.
_FONT_SETS = [
    ("C:/Windows/Fonts", ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf")),
    ("/usr/share/fonts/truetype/msttcorefonts", ("Times_New_Roman.ttf", "Times_New_Roman_Bold.ttf",
                                                 "Times_New_Roman_Italic.ttf", "Times_New_Roman_Bold_Italic.ttf")),
    ("/usr/share/fonts/truetype/liberation", ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf",
                                              "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf")),
    ("/usr/share/fonts/truetype/liberation2", ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf",
                                               "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf")),
    ("/usr/share/fonts/truetype/dejavu", ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf",
                                          "DejaVuSerif-Italic.ttf", "DejaVuSerif-BoldItalic.ttf")),
    ("/usr/share/fonts/truetype/noto", ("NotoSerif-Regular.ttf", "NotoSerif-Bold.ttf",
                                        "NotoSerif-Italic.ttf", "NotoSerif-BoldItalic.ttf")),
]
_STYLE_DIRS = ("regular", "bold", "italic", "bold_italic")
_UNICODE_FAMILY = {name: fam for fam, name in FAMILY_NAMES.items()}


def page_layouts(pages_html: list[str]) -> list[list[dict]]:
    return [parse_layout(h or "") for h in pages_html]


# Cách trình bày cả tài liệu


class DocStyle:
    """Văn bản hành chính hay không, cỡ chữ nội dung; tính một lần cho cả tài liệu."""

    def __init__(self, pages: list[list[dict]], detect: bool = True, body_size: float = 0):
        if detect and not vbhc.has_roles(pages):
            # HTML cũ chưa có vai trò: nhận ngay lúc xuất
            vbhc.classify(pages)
        self.official = vbhc.has_roles(pages)
        sizes = [b["size"] for blocks in pages for b in blocks
                 if b.get("size") and b["type"] == "text" and not any(b.get("roles") or [])]
        if self.official:
            if body_size:
                self.body = float(body_size)
            elif sizes:
                self.body = 13.0 if statistics.median(sizes) < 13.5 else 14.0
            else:
                self.body = 14.0
        else:
            self.body = float(FONT_SIZE)

    def body_paragraph(self, block: dict, roles: list, align: str | None, in_columns: bool) -> bool:
        """Đoạn nội dung của văn bản hành chính (lùi đầu dòng 1,27 cm): không vai trò, căn đều / trái, không phải tiêu đề."""
        return (self.official and not in_columns and not any(roles) and align in ("justify", "left", None)
                and block.get("tag") == "p")

    def role_size(self, role: str) -> float:
        lo, hi = ROLE_STYLES[role]["size"]
        return float(min(max(self.body, lo), hi))

    def font(self, block: dict) -> str:
        if self.official:
            return DEFAULT_FONT
        return display_name(block.get("font")) or DEFAULT_FONT

    def size(self, block: dict) -> float | None:
        """Cỡ chữ mặc định của khối (None: theo kiểu đoạn)."""
        if self.official:
            return self.body
        size = block.get("size")
        if isinstance(size, (int, float)) and 8 <= size <= 28:
            return round(size * 2) / 2
        return None

    def align(self, block: dict, roles_lists: list, in_columns: bool = False) -> str | None:
        """Căn lề đoạn: OCR đọc được thì giữ; văn bản hành chính: theo vai trò, nội dung căn đều
        (trong bảng 2 cột phần đầu / chữ ký: căn giữa)."""
        if block.get("align"):
            return block["align"]
        if not self.official:
            return None
        found = [ROLE_STYLES[r]["align"] for roles in roles_lists for _, _, r in roles or [] if r in ROLE_STYLES]
        if found:
            return max(set(found), key=found.count)
        return "center" if in_columns else "justify"


def segments(text: str, marks: list | None, roles: list | None, style: DocStyle, base_size: float | None) -> list[tuple]:
    """Chữ -> các đoạn (chữ, tập kiểu b/i/u/sup/sub, cỡ chữ) sau khi áp thể thức theo vai trò."""
    if not text:
        return []
    if style.official and roles:
        text = _with_breaks(text, roles)
    fmts, rls = _char_fmts(text, marks), _char_fmts(text, roles)
    out, start, prev_role = [], 0, ""
    for i in range(1, len(text) + 1):
        if i < len(text) and fmts[i] == fmts[start] and rls[i] == rls[start]:
            continue
        piece = text[start:i]
        role = rls[start] if style.official else ""
        rs = ROLE_STYLES.get(role)
        kinds = set(fmts[start].split("+")) - {""}
        size = base_size
        if rs:
            for k in ("b", "i"):
                if rs.get(k) is True:
                    kinds.add(k)
                elif rs.get(k) is False:
                    kinds.discard(k)
            if role == "tieu_de_dang":
                kinds.add("u")
            if rs.get("upper"):
                piece = piece.upper()
            size = style.role_size(role)
        if role:
            # Ô bảng / dòng gộp nhiều thành phần (vd "TM. UBND CHỦ TỊCH Nguyễn Văn A"): mỗi thành phần một dòng
            if prev_role and role != prev_role and out:
                piece = "\n" + piece.lstrip()
                if out[-1][0].endswith(" "):
                    out[-1] = (out[-1][0].rstrip(), out[-1][1], out[-1][2])
            prev_role = role
        elif piece.strip():
            prev_role = ""
        out.append((piece, frozenset(kinds), size))
        start = i
    return out


# Xuống dòng trong thành phần bị gộp một dòng: nơi nhận ("- Như trên; - Lưu: VT."), quyền hạn ký ("TM. UBND CHỦ TỊCH")
_NL_SPACES = re.compile(r"\n[ \t]*")
_LIST_BREAK = re.compile(r"\s+(?=[-+•]\s)")
_TITLE = re.compile(r"\s+(?=(?:PHÓ\s+|TỔNG\s+)?(?:CHỦ TỊCH|GIÁM ĐỐC|TRƯỞNG|BÍ THƯ|CHÁNH|HIỆU TRƯỞNG|THỦ TRƯỞNG|TỔNG)\b)")
_SIGN_ABBR = re.compile(r"^\s*(?:T/?M|K/?T|TL|TUQ|Q)\.?\s*$")


def _break_points(role: str, text: str) -> list[tuple[int, int]]:
    """Khoảng trắng cần đổi thành xuống dòng trong một thành phần bị gộp một dòng: nơi nhận ("- Như trên; - Lưu: VT."),
    chức vụ ký ("TM. ỦY BAN NHÂN DÂN CHỦ TỊCH" -> "TM. ỦY BAN NHÂN DÂN" / "CHỦ TỊCH"; "KT. GIÁM ĐỐC" giữ nguyên)."""
    if role == "noi_nhan":
        return [(m.start(), m.end()) for m in _LIST_BREAK.finditer(text) if m.start() > 0]
    if role != "chuc_vu_ky":
        return []
    out = []
    upper = text.upper()
    for m in _TITLE.finditer(upper):
        before = upper[:m.start()]
        words = before.split()
        if not words or _SIGN_ABBR.match(before) or words[-1] in ("PHÓ", "TỔNG"):
            continue
        out.append((m.start(), m.end()))
    return out


def _with_breaks(text: str, roles: list) -> str:
    """Đổi khoảng trắng ở chỗ cần xuống dòng thành "\n" (giữ nguyên độ dài để vị trí marks / roles không lệch)."""
    chars = list(text)
    for s, e, role in roles:
        for a, b in _break_points(role, text[s:e]):
            chars[s + a] = "\n"
            for k in range(s + a + 1, s + b):
                chars[k] = " "
    return "".join(chars)


_PAGE_MARK_LABELS = ("page-header", "page-footer")
_DASH = re.compile(r"^\s*[-–+•]\s")


_IMG_URI = re.compile(r"^data:image/(png|jpeg);base64,(.+)$", re.S)
PAGE_W_MM, PAGE_H_MM = 210.0, 297.0     # bbox của Chandra tính trên cả trang; coi trang gốc là A4


def image_data(block: dict) -> bytes | None:
    """Ảnh của khối ảnh (giải data URI); None nếu không có / hỏng."""
    m = _IMG_URI.match(block.get("src") or "")
    if not m:
        return None
    try:
        return base64.b64decode(m.group(2), validate=True)
    except ValueError:
        return None


def image_mm(block: dict) -> tuple[float, float]:
    """Kích thước ảnh khi in (mm): rộng theo bbox, cao theo tỉ lệ ảnh."""
    x0, y0, x1, y1 = block["bbox"]
    w = max(5.0, (x1 - x0) / 1000 * PAGE_W_MM)
    size = block.get("_px")
    if size is None:
        try:
            from PIL import Image

            size = Image.open(io.BytesIO(image_data(block) or b"")).size
        except Exception:
            size = None
        block["_px"] = size
    h = w * size[1] / size[0] if size and size[0] else (y1 - y0) / 1000 * PAGE_H_MM
    return min(w, _text_width() + sum(COLUMNS_EXTRA_MM)), h


def transparent_png(data: bytes) -> bytes:
    """Ảnh đè lên chữ (con dấu) -> PNG nền trong suốt, không che chữ.

    Ảnh màu (dấu đỏ, mực xanh): chỉ giữ điểm có màu, bỏ cả nền giấy lẫn chữ đen in bên dưới (đã có trong văn bản
    dựng lại, giữ thì chữ hiện hai lần). Ảnh xám / đen trắng: chỉ bỏ nền sáng."""
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGBA")
    px = list(img.getdata())

    def colored(r, g, b):
        return max(r, g, b) - min(r, g, b) > 60 and max(r, g, b) > 150   # mực màu tươi; chữ đen (kể cả ám màu dấu) thì tối

    keep_color = sum(colored(r, g, b) for r, g, b, _ in px) > 0.02 * len(px)
    if keep_color:
        img.putdata([(r, g, b, a if colored(r, g, b) else 0) for r, g, b, a in px])
    else:
        img.putdata([(r, g, b, 0 if min(r, g, b) > 205 else a) for r, g, b, a in px])
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _overlap(a: list, b: list) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def _place_images(blocks: list[dict]) -> list[dict]:
    """Ảnh đè lên chữ (>= 5% diện tích ảnh nằm trên một khối chữ, vd con dấu chờm lên chức vụ): gắn vào khối chữ đó (anchor["_overlays"]) kèm độ
    lệch (mm), bỏ khỏi dòng chảy; ảnh không có dữ liệu bị bỏ; ảnh khác giữ nguyên chỗ."""
    texts = [b for b in blocks if b["type"] in ("text", "list") and b.get("bbox")]
    out = []
    for b in blocks:
        if b["type"] != "image":
            out.append(b)
            continue
        if not b.get("bbox") or image_data(b) is None:
            continue
        box = b["bbox"]
        area = max(1, (box[2] - box[0]) * (box[3] - box[1]))
        best = max(texts, key=lambda t: _overlap(box, t["bbox"]), default=None)
        if best is not None and _overlap(box, best["bbox"]) >= 0.05 * area:
            # Ngang: vị trí tuyệt đối trên trang (như bản gốc); dọc: lệch so với đầu khối chữ bị đè
            x = box[0] / 1000 * PAGE_W_MM
            dy = (box[1] - best["bbox"][1]) / 1000 * PAGE_H_MM
            best.setdefault("_overlays", []).append({**b, "x": x, "dy": dy})
            continue
        out.append(b)
    return out


def _image_align(group: list[dict], in_columns: bool) -> str:
    if in_columns:
        return "center"
    cx = sum((b["bbox"][0] + b["bbox"][2]) / 2 for b in group) / len(group)
    return "center" if abs(cx - 500) < 120 else ("right" if cx > 500 else "left")


def image_groups(items: list[dict]) -> list:
    """Gộp các khối ảnh liền nhau nằm cùng hàng (theo bbox) thành một nhóm [ảnh...]; khối khác giữ nguyên."""
    out: list = []
    for b in items:
        if b["type"] == "image" and out and isinstance(out[-1], list):
            last = out[-1][-1]["bbox"]
            if min(last[3], b["bbox"][3]) > max(last[1], b["bbox"][1]):
                out[-1].append(b)
                continue
        out.append([b] if b["type"] == "image" else b)
    return out


def _block_text(block: dict) -> str:
    if block["type"] == "image":
        return ""
    if block["type"] == "text":
        return " ".join(block["lines"])
    if block["type"] == "list":
        return " ".join(it["text"] for it in block["items"])
    return " ".join(c["text"] for row in block["rows"] for c in row)


def dash_list(block: dict) -> bool:
    """Danh sách mà mục nào cũng tự có gạch đầu dòng ("- Như trên;"): dựng thành các dòng, không thêm dấu đầu dòng."""
    return block["type"] == "list" and bool(block["items"]) and all(_DASH.match(it["text"]) for it in block["items"])


def _join_soft_wraps(block: dict) -> list[dict]:
    """Đoạn nội dung bị ngắt dòng theo bản scan (<br> giữa câu): nối dòng bắt đầu bằng chữ thường vào dòng trước,
    mỗi câu còn lại thành một đoạn riêng (như văn bản gõ: "Căn cứ ...", "Xét đề nghị ...")."""
    marks = block.get("marks") or [[] for _ in block["lines"]]
    merged: list[list] = []
    for line, m in zip(block["lines"], marks):
        first = next((c for c in line if c.isalpha()), "")
        if merged and first and first.islower():
            text, mk = merged[-1]
            shift = len(text) + 1
            merged[-1] = [text + " " + line, mk + [[a + shift, b + shift, k] for a, b, k in m or []]]
        else:
            merged.append([line, list(m or [])])
    out = []
    for text, mk in merged:
        nb = {k: v for k, v in block.items() if k not in ("lines", "marks")}
        nb["lines"] = [text]
        if mk:
            nb["marks"] = [mk]
        out.append(nb)
    return out


def prepare(blocks: list[dict], style: "DocStyle") -> list[dict]:
    """Bố cục một trang trước khi dựng file:
    - bỏ số trang / số tờ lưu trữ ở lề (khối Page-Header / Page-Footer không có chữ cái, vd "01 01");
    - văn bản hành chính: nối các dòng bị ngắt giữa câu trong đoạn nội dung, mỗi câu một đoạn."""
    out = []
    boxes = [b["bbox"] for b in blocks if b.get("bbox")]
    left, right = (min(x[0] for x in boxes), max(x[2] for x in boxes)) if boxes else (0, 1000)
    for b in blocks:
        if b["type"] != "image" and b.get("label") in _PAGE_MARK_LABELS and not any(c.isalpha() for c in _block_text(b)):
            continue
        if b["type"] == "table" and b.get("bbox") and b.get("label") not in (None, "table") and right - left > 100:
            # Bảng không viền (danh sách xếp cột): giữ vị trí lùi vào và bề rộng như bản gốc
            x0, _, x1, _ = b["bbox"]
            b = {**b, "place": (max(0.0, (x0 - left) / (right - left)), min(1.0, (x1 - x0) / (right - left)))}
        if (style.official and b["type"] == "text" and b.get("tag") == "p" and len(b["lines"]) > 1
                and not any(b.get("roles") or [])):
            out.extend(_join_soft_wraps(b))
            continue
        out.append(b)
    return _place_images(out)


def _side(block: dict) -> str | None:
    """Khối nằm ở nửa trái ("L") / nửa phải ("R") trang theo bbox; None nếu rộng hoặc nằm giữa."""
    if block["type"] not in ("text", "list", "image") or not block.get("bbox"):
        return None
    x0, _, x1, _ = block["bbox"]
    center = (x0 + x1) / 2
    if x1 - x0 > 650 or abs(center - 500) < 90:
        return None
    if center < 500 and x1 <= 560:
        return "L"
    if center >= 500 and x0 >= 400:
        return "R"
    return None


def pair_columns(blocks: list[dict]) -> list[dict]:
    """Các khối liền nhau nằm ở nửa trái / nửa phải trang, cùng vùng theo chiều dọc (vd tên cơ quan / quốc hiệu,
    nơi nhận / chữ ký) -> một khối "columns" (bảng 2 cột không viền). rows: [[khối trái...], [khối phải...]]."""
    out: list[dict] = []
    i = 0
    while i < len(blocks):
        j = i
        while j < len(blocks) and _side(blocks[j]) is not None:
            j += 1
        run = blocks[i:j]
        left = sorted((b for b in run if _side(b) == "L"), key=lambda b: b["bbox"][1])
        right = sorted((b for b in run if _side(b) == "R"), key=lambda b: b["bbox"][1])
        if left and right:
            top = max(min(b["bbox"][1] for b in left), min(b["bbox"][1] for b in right))
            bottom = min(max(b["bbox"][3] for b in left), max(b["bbox"][3] for b in right))
            if bottom > top:
                out.append({"type": "columns", "rows": [[left, right]]})
                i = j
                continue
        out.append(blocks[i])
        i += 1
    return out


def _left_share(block: dict) -> float:
    """Bề rộng cột trái của bảng 2 cột: theo bbox, kẹp trong 35-50% (phần đầu văn bản hành chính ~ 40/60)."""
    header = {"quoc_hieu", "tieu_ngu", "tieu_de_dang"}
    if any(r in header for row in block["rows"] for blk in row[1] for roles in blk.get("roles") or [] for _, _, r in roles or []):
        return HEADER_SHARE
    right_edge = max(blk["bbox"][2] for row in block["rows"] for blk in row[0])
    return max(min(right_edge / 1000, 0.5), 0.3)


def _layout_table(block: dict) -> bool:
    """Bảng chỉ để dàn trang (phần đầu / chữ ký của văn bản hành chính): không kẻ viền."""
    return any(r in _LAYOUT_ROLES for row in block["rows"] for c in row for _, _, r in c.get("roles") or [])


def borderless(block: dict, style: "DocStyle") -> bool:
    """Bảng không kẻ viền: bảng dàn trang của văn bản hành chính, hoặc Chandra không gắn nhãn Table (vd danh sách
    xếp cột - List-Group, biểu mẫu): bản gốc không có đường kẻ."""
    return (style.official and _layout_table(block)) or block.get("label") not in (None, "table")


# Word


def _add_segments(para, segs: list[tuple], font: str | None = None, bold: bool = False, mono: bool = False) -> None:
    for text, kinds, size in segs:
        for n, piece in enumerate(text.split("\n")):
            if n:
                para.add_run().add_break()
                piece = piece.lstrip()
            if piece:
                _run(para, piece, kinds, size, "Courier New" if mono else font, bold)


def _run(para, piece: str, kinds: frozenset, size: float | None, name: str | None, bold: bool) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run = para.add_run(piece)
    run.bold = bold or "b" in kinds or None
    run.italic = "i" in kinds or None
    run.underline = "u" in kinds or None
    if "sup" in kinds:
        run.font.superscript = True
    if "sub" in kinds:
        run.font.subscript = True
    if size:
        run.font.size = Pt(size)
    if name and name != DEFAULT_FONT:
        run.font.name = name
        run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:cs"), name)


def _add_runs(para, text: str, marks: list | None, bold: bool = False, size: float | None = None, mono: bool = False) -> None:
    """Giữ cho mã cũ: chữ có định dạng, không vai trò."""
    _add_segments(para, segments(text, marks, None, DocStyle([], detect=False), size), None, bold, mono)


def _float_picture(run, x_mm: float, dy_mm: float) -> None:
    """Đổi ảnh vừa chèn (inline) thành ảnh nổi, không chiếm chỗ: cách mép trái trang x mm, lệch dy mm so với đoạn chứa nó."""
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn

    inline = run._r.xpath(".//wp:inline")[0]
    extent = inline.find(qn("wp:extent"))
    anchor = parse_xml(
        f'<wp:anchor {nsdecls("wp")} distT="0" distB="0" distL="0" distR="0" simplePos="0" relativeHeight="251659264" '
        f'behindDoc="0" locked="0" layoutInCell="0" allowOverlap="1"><wp:simplePos x="0" y="0"/>'
        f'<wp:positionH relativeFrom="page"><wp:posOffset>{int(x_mm * 36000)}</wp:posOffset></wp:positionH>'
        f'<wp:positionV relativeFrom="paragraph"><wp:posOffset>{int(dy_mm * 36000)}</wp:posOffset></wp:positionV>'
        f'<wp:extent cx="{extent.get("cx")}" cy="{extent.get("cy")}"/><wp:effectExtent l="0" t="0" r="0" b="0"/>'
        f"<wp:wrapNone/></wp:anchor>")
    anchor.append(inline.find(qn("wp:docPr")))
    anchor.append(parse_xml(f'<wp:cNvGraphicFramePr {nsdecls("wp")}/>'))
    anchor.append(inline.find(qn("a:graphic")))
    inline.getparent().replace(inline, anchor)


def _docx_overlays(para, block: dict) -> None:
    """Ảnh đè lên khối chữ này (con dấu...): ảnh nổi, nền trong suốt, đúng độ lệch như bản gốc."""
    from docx.shared import Mm

    for img in block.get("_overlays") or []:
        w, _ = image_mm(img)
        run = para.add_run()
        run.add_picture(io.BytesIO(transparent_png(image_data(img))), width=Mm(w))
        _float_picture(run, img["x"], img["dy"])


def _column_left_mm(share: float, right: bool) -> float:
    """Mép trái (mm, tính từ mép trang) của cột trái / phải trong bảng 2 cột."""
    left = MARGINS_MM["left"] - COLUMNS_EXTRA_MM[0]
    return left + _columns_width() * share if right else left


def _image_indent(group: list[dict], col_left_mm: float | None) -> float | None:
    """Ảnh trong cột: lùi vào (mm) để ảnh đầu nằm đúng vị trí ngang theo bbox; None nếu không ở trong cột."""
    if col_left_mm is None:
        return None
    return max(0.0, group[0]["bbox"][0] / 1000 * PAGE_W_MM - col_left_mm)


def _docx_images(container, group: list[dict], first_para=None, in_columns: bool = False,
                 col_left_mm: float | None = None):
    """Nhóm ảnh cùng hàng -> một đoạn, mỗi ảnh rộng theo bbox (trong cột: đúng vị trí ngang theo bbox)."""
    from docx.shared import Mm, Pt

    para = first_para if first_para is not None else container.add_paragraph()
    indent = _image_indent(group, col_left_mm)
    if indent is not None:
        _align(para, "left")
        para.paragraph_format.left_indent = Mm(indent)
    else:
        _align(para, _image_align(group, in_columns))
    para.paragraph_format.space_after = Pt(0)
    for img in group:
        w, _ = image_mm(img)
        para.add_run().add_picture(io.BytesIO(image_data(img)), width=Mm(w))
    return para


def _align(para, align: str | None) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    value = {"center": WD_ALIGN_PARAGRAPH.CENTER, "right": WD_ALIGN_PARAGRAPH.RIGHT,
             "justify": WD_ALIGN_PARAGRAPH.JUSTIFY, "left": WD_ALIGN_PARAGRAPH.LEFT}.get(align or "")
    if value is not None:
        para.alignment = value


def _grid(rows: list[list[dict]]) -> tuple[list[tuple[int, int, int, int, dict]], int, int]:
    """Đặt ô HTML vào lưới (thuật toán bảng HTML): [(hàng, cột, số hàng, số cột, ô)], số hàng, số cột."""
    taken, placed = set(), []
    n_rows = len(rows)
    for r, row in enumerate(rows):
        c = 0
        for cell in row:
            while (r, c) in taken:
                c += 1
            rs = max(1, min(cell.get("rowspan", 1), n_rows - r))
            cs = max(1, cell.get("colspan", 1))
            # Ô gộp đè lên ô đã đặt (HTML sai): thu nhỏ lại
            while cs > 1 and any((r + dr, c + cs - 1) in taken for dr in range(rs)):
                cs -= 1
            while rs > 1 and any((r + rs - 1, c + dc) in taken for dc in range(cs)):
                rs -= 1
            for dr in range(rs):
                for dc in range(cs):
                    taken.add((r + dr, c + dc))
            placed.append((r, c, rs, cs, cell))
            c += cs
    n_cols = max((c + cs for _, c, _, cs, _ in placed), default=0)
    return placed, n_rows, n_cols


def _set_widths(table, widths_mm: list[float]) -> None:
    from docx.shared import Mm

    widths = [Mm(w) for w in widths_mm]
    for row in table.rows:
        for i, cell in enumerate(row.cells[:len(widths)]):
            cell.width = widths[i]
    for i, col in enumerate(table.columns):
        if i < len(widths):
            col.width = widths[i]


def _text_width() -> float:
    return 210 - MARGINS_MM["left"] - MARGINS_MM["right"]


def _columns_width() -> float:
    return _text_width() + sum(COLUMNS_EXTRA_MM)


def _indent(table, mm: float | None = None) -> None:
    """Lùi bảng vào mm (mặc định ra lề trái COLUMNS_EXTRA_MM[0] mm, tblInd âm)."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    mm = -COLUMNS_EXTRA_MM[0] if mm is None else mm
    ind = OxmlElement("w:tblInd")
    ind.set(qn("w:w"), str(round(mm / 25.4 * 1440)))
    ind.set(qn("w:type"), "dxa")
    table._tbl.tblPr.append(ind)


def _column_widths(table, placed: list, n_cols: int, total: float | None = None) -> None:
    """Chia bề rộng trang cho các cột theo độ dài chữ (Word mặc định chia đều, cột tên bị xuống dòng)."""
    need = [3.0] * n_cols
    for _, c, _, cs, cell in placed:
        longest = max((len(w) for w in cell["text"].split()), default=0)
        want = min(max(len(cell["text"]) * 0.6, longest, 3), 40) / cs
        for dc in range(cs):
            need[c + dc] = max(need[c + dc], want)
    total = total or _text_width()
    _set_widths(table, [total * n / sum(need) for n in need])


def _natural_widths(placed: list, n_cols: int, size: float, limit: float) -> list[float]:
    """Bề rộng cột (mm) vừa đủ chữ dài nhất trong cột (ô không gộp cột), co lại nếu vượt limit."""
    char_mm = size * 0.5 * 25.4 / 72         # bề rộng trung bình một chữ Times ~ 0,5 em
    widths = [6.0] * n_cols
    for _, c, _, cs, cell in placed:
        if cs == 1:
            widths[c] = max(widths[c], len(cell["text"]) * char_mm + 5)   # + lề trong ô của Word
    total = sum(widths)
    return [w * limit / total for w in widths] if total > limit else widths


def _no_borders(table) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        borders.append(el)
    tbl_pr.append(borders)


def _docx_cell_para(para, cell: dict, style: DocStyle, block: dict, th: bool) -> None:
    from docx.shared import Pt

    para.paragraph_format.space_after = Pt(0)
    segs = segments(cell["text"], cell.get("marks"), cell.get("roles"), style, style.size(block))
    _add_segments(para, segs, style.font(block), bold=th)
    align = cell.get("align")
    if not align and style.official and cell.get("roles"):
        align = style.align({}, [cell.get("roles")])
    _align(para, align or ("center" if th else None))


def _docx_table(doc, block: dict, style: DocStyle | None = None) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.shared import Pt

    style = style or DocStyle([], detect=False)
    placed, n_rows, n_cols = _grid(block["rows"])
    if not n_cols:
        return
    layout = style.official and _layout_table(block)
    plain = borderless(block, style)
    if block.get("caption"):
        cap = doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        segs = segments(block["caption"], block.get("caption_marks"), block.get("caption_roles"), style, style.size(block))
        _add_segments(cap, segs, style.font(block), bold=True)
    table = doc.add_table(rows=n_rows, cols=n_cols)
    if layout:
        _no_borders(table)
        shares = [HEADER_SHARE, 1 - HEADER_SHARE] if n_cols == 2 else [1 / n_cols] * n_cols
        _set_widths(table, [_columns_width() * w for w in shares])
        _indent(table)
    elif plain:
        _no_borders(table)
        indent, _ = block.get("place") or (0.0, 1.0)
        indent_mm = _text_width() * min(indent, 0.6) if indent > 0.03 else 0.0
        _set_widths(table, _natural_widths(placed, n_cols, style.body if style.official else FONT_SIZE,
                                           _text_width() - indent_mm))
        if indent_mm:
            _indent(table, indent_mm)
    else:
        table.style = "Table Grid"
        _column_widths(table, placed, n_cols)
    for r, c, rs, cs, cell in placed:
        target = table.cell(r, c)
        if rs > 1 or cs > 1:
            target = target.merge(table.cell(r + rs - 1, c + cs - 1))
        _docx_cell_para(target.paragraphs[0], cell, style, block, cell.get("th", False) and not plain)
    # Các hàng tiêu đề ở đầu bảng (toàn ô th): lặp lại khi bảng sang trang
    for r, row in enumerate(table.rows):
        starts = [c for rr, _, _, _, c in placed if rr == r]
        if layout or not starts or not all(c.get("th") for c in starts):
            break
        row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _docx_text(container, block: dict, style: DocStyle, first_para=None, in_columns: bool = False):
    """Khối chữ -> một đoạn Word (các dòng nối bằng xuống dòng)."""
    from docx.shared import Pt

    para = first_para if first_para is not None else container.add_paragraph()
    heading = block["tag"] in ("h1", "h2", "h3", "h4", "h5", "h6")
    roles = block.get("roles") or [None] * len(block["lines"])
    align = style.align(block, roles, in_columns)
    _align(para, align)
    if style.body_paragraph(block, roles, align, in_columns):
        from docx.shared import Cm

        para.paragraph_format.first_line_indent = Cm(FIRST_LINE_CM)
    marks = block.get("marks") or [None] * len(block["lines"])
    base = style.size(block) or HEADING_SIZES.get(block["tag"])
    if style.official and heading and not any(roles):
        base = HEADING_SIZES.get(block["tag"], style.body)
    for i, (line, m, r) in enumerate(zip(block["lines"], marks, roles)):
        if i:
            para.add_run().add_break()
        _add_segments(para, segments(line, m, r, style, base), style.font(block),
                      bold=heading and not (r and style.official), mono=block["tag"] == "pre")
    if first_para is not None:
        para.paragraph_format.space_after = Pt(2)
    _docx_overlays(para, block)
    return para


def _docx_list(container, block: dict, style: DocStyle, first_para=None, in_columns: bool = False):
    """Danh sách: mục tự có gạch đầu dòng thì mỗi mục một dòng (không thêm dấu), còn lại dùng kiểu List Bullet / Number."""
    from docx.shared import Pt

    plain = dash_list(block)
    anchor = None
    for it in block["items"]:
        if plain:
            para = first_para if first_para is not None else container.add_paragraph()
            first_para = None
            para.paragraph_format.space_after = Pt(0)
            if style.official:
                _align(para, "left" if in_columns else "justify")
        else:
            level = min(max(it["level"], 0), 2)
            list_style = ("List Number" if block["ordered"] else "List Bullet") + (f" {level + 1}" if level else "")
            para = container.add_paragraph(style=list_style)
        _add_segments(para, segments(it["text"], it.get("marks"), it.get("roles"), style, style.size(block)),
                      style.font(block))
        anchor = anchor or para
    if anchor is not None:
        _docx_overlays(anchor, block)
    return first_para


def _docx_columns(doc, block: dict, style: DocStyle) -> None:
    """Các cặp khối trái / phải -> bảng 2 cột không viền."""
    from docx.shared import Pt

    table = doc.add_table(rows=len(block["rows"]), cols=2)
    _no_borders(table)
    left_w = _left_share(block)
    total = _columns_width()
    _set_widths(table, [total * left_w, total * (1 - left_w)])
    _indent(table)
    for r, (left, right) in enumerate(block["rows"]):
        for c, parts in enumerate((left, right)):
            cell = table.cell(r, c)
            first = cell.paragraphs[0]
            for part in image_groups(parts):
                if isinstance(part, list):
                    _docx_images(cell, part, first, in_columns=True, col_left_mm=_column_left_mm(left_w, c == 1))
                    first = None
                elif part["type"] == "list":
                    first = _docx_list(cell, part, style, first, in_columns=True)
                else:
                    _docx_text(cell, part, style, first_para=first if first is not None else cell.add_paragraph(),
                               in_columns=True)
                    first = None
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def to_docx(pages: list[list[dict]], title: str = "", style: DocStyle | None = None) -> bytes:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt

    style = style or DocStyle(pages, detect=False)
    doc = Document()
    doc.core_properties.title = title
    section = doc.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.top_margin, section.bottom_margin = Mm(MARGINS_MM["top"]), Mm(MARGINS_MM["bottom"])
    section.left_margin, section.right_margin = Mm(MARGINS_MM["left"]), Mm(MARGINS_MM["right"])
    normal = doc.styles["Normal"]
    normal.font.name = DEFAULT_FONT
    normal.font.size = Pt(style.body if style.official else FONT_SIZE)
    rfonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), DEFAULT_FONT)
    normal.paragraph_format.space_after = Pt(6)

    for n, blocks in enumerate(pages):
        if n:
            doc.add_page_break()
        for b in image_groups(pair_columns(prepare(blocks, style))):
            if isinstance(b, list):
                _docx_images(doc, b)
            elif b["type"] == "columns":
                _docx_columns(doc, b, style)
            elif b["type"] == "table":
                _docx_table(doc, b, style)
            elif b["type"] == "list":
                _docx_list(doc, b, style)
            else:
                _docx_text(doc, b, style)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# PDF


# Chữ tiếng Việt phông PDF phải có: thiếu thì MuPDF lấy chữ đó từ phông khác (Noto Serif thường), trong cùng một
# từ lẫn hai kiểu chữ (Liberation Serif bản cũ thiếu Ư, Ủ, ộ, ự...)
VN_CHECK = "ĂÂĐÊÔƠƯăâđêôơưẠẢẤẦẨẪẬẮẰẲẴẶẸẺẼẾỀỂỄỆỈỊỌỎỐỒỔỖỘỚỜỞỠỢỤỦỨỪỬỮỰỲỴỶỸạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ"


def covers_vietnamese(files: list[str]) -> bool:
    """Mọi file phông có đủ chữ tiếng Việt có dấu."""
    try:
        import pymupdf

        for f in files:
            font = pymupdf.Font(fontfile=f)
            if any(not font.has_glyph(ord(c)) for c in VN_CHECK):
                return False
        return True
    except Exception:
        log.warning("could not check fonts %s", files, exc_info=True)
        return False


def find_fonts(configured: tuple = (), font_dir: str = "") -> list[str] | None:
    """4 file phông (thường, đậm, nghiêng, đậm nghiêng) đủ chữ tiếng Việt; None nếu không tìm thấy bộ nào.

    Thứ tự: PDF_FONT_FILES; Times New Roman trong PDF_FONT_DIR (<dir>/times_new_roman/<kiểu>/, vd data/fonts của
    font-detector); phông hệ thống (_FONT_SETS). Bộ thiếu chữ tiếng Việt bị bỏ qua."""
    candidates = []
    if configured:
        files = list(configured) + [configured[0]] * (4 - len(configured))
        if all(os.path.isfile(f) for f in files[:4]):
            candidates.append(("PDF_FONT_FILES", files[:4]))
        else:
            log.warning("PDF_FONT_FILES not found; looking for other fonts")
    from_dir = family_fonts(font_dir, "times_new_roman")
    if from_dir:
        candidates.append(("PDF_FONT_DIR", from_dir))
    for folder, names in _FONT_SETS:
        files = [os.path.join(folder, n) for n in names]
        if all(os.path.isfile(f) for f in files):
            candidates.append((folder, files))
    for where, files in candidates:
        if covers_vietnamese(files):
            return files
        log.warning("PDF fonts from %s lack Vietnamese letters; skipped", where)
    return None


def family_fonts(font_dir: str, family: str) -> list[str] | None:
    """Phông của một họ trong thư mục kiểu font-detector: <dir>/<họ>/<regular|bold|italic|bold_italic>/*.ttf.
    Thiếu kiểu nào thì dùng file thường; không có file thường thì None."""
    if not font_dir or not family or not re.fullmatch(r"[a-z0-9_\-]+", family):
        return None
    base = Path(font_dir) / family
    files = []
    for d in _STYLE_DIRS:
        found = sorted(p for p in (base / d).glob("*") if p.suffix.lower() in (".ttf", ".otf")) if (base / d).is_dir() else []
        files.append(str(found[0]) if found else None)
    if not files[0]:
        return None
    return [f or files[0] for f in files]


# MuPDF đặt <caption> dưới bảng: chuyển thành đoạn căn giữa phía trên bảng
_CAPTION = re.compile(r"(<table[^>]*>)<caption>(.*?)</caption>", re.DOTALL)

_PDF_CSS = """
body { font-family: %(family)s; font-size: %(size)spt; line-height: 1.35; }
p, pre, ul, ol { margin: 0 0 6pt 0; }
h1 { font-size: 16pt; margin: 6pt 0; } h2 { font-size: 14pt; margin: 6pt 0; }
h3, h4, h5, h6 { font-size: %(size)spt; margin: 6pt 0; }
pre { font-family: monospace; font-size: 11pt; }
table { border-collapse: collapse; margin: 4pt 0 8pt 0; }
th, td { border: 1px solid black; padding: 2pt 4pt; vertical-align: top; }
th { font-weight: bold; text-align: center; }
table.plain td, table.plain th { border: none; padding: 0 4pt; }
table.plain p { margin: 0 0 2pt 0; }
p.dash { margin: 0 0 4pt 0; }
p.caption { font-weight: bold; text-align: center; margin: 6pt 0 3pt 0; }
"""


_CMAP_SWAP = {b"<00a0>": b"<0020>", b"<00ad>": b"<002d>", b"<037e>": b"<003b>"}


def _fix_cmap_line(line: bytes) -> bytes:
    """Dòng bfchar "<glyph> <00a0>" hoặc bfrange một glyph "<g> <g> <00a0>": đổi sang dấu cách / "-"."""
    tokens = line.split()
    if len(tokens) not in (2, 3) or tokens[-1].lower() not in _CMAP_SWAP:
        return line
    if len(tokens) == 3 and tokens[0].lower() != tokens[1].lower():
        return line
    return b" ".join(tokens[:-1] + [_CMAP_SWAP[tokens[-1].lower()]])


def _fix_to_unicode(doc) -> None:
    """Times New Roman dùng chung glyph cho dấu cách / NBSP, "-" / gạch nối mềm, ";" / dấu hỏi Hy Lạp (U+037E);
    MuPDF ghi bảng ToUnicode theo ký tự sau, nên chép hoặc tìm chữ trong PDF ra ký tự lạ. Sửa lại thành ký tự thường."""
    for xref in range(1, doc.xref_length()):
        try:
            kind, ref = doc.xref_get_key(xref, "ToUnicode")
            if kind != "xref":
                continue
            target = int(ref.split()[0])
            data = doc.xref_stream(target)
            fixed = b"\n".join(_fix_cmap_line(line) for line in data.split(b"\n"))
            if fixed != data:
                doc.update_stream(target, fixed)
        except Exception:
            continue


class _PdfFonts:
    """Các họ phông dùng trong PDF: DocSerif (Times / phông thay thế) + họ nhận được nếu có file trong PDF_FONT_DIR."""

    _WEIGHTS = [("normal", "normal"), ("bold", "normal"), ("normal", "italic"), ("bold", "italic")]

    def __init__(self, base: list[str] | None, font_dir: str = ""):
        self.images: dict[str, bytes] = {}         # tên trong archive -> dữ liệu ảnh
        self.overlays: dict[str, list] = {}        # id khối neo -> [(png, x mm trên trang, dy mm, rộng mm, cao mm)]
        self.font_dir = font_dir
        self.folders: set[str] = set()
        self.faces: list[str] = []
        self.known: dict[str, str | None] = {}
        self.base = "'Charis SIL'"
        if base:
            self._register("DocSerif", base)
            self.base = "DocSerif"

    def _register(self, name: str, files: list[str]) -> None:
        for f, (w, s) in zip(files, self._WEIGHTS):
            folder = str(Path(f).parent)
            self.folders.add(folder)
            # Archive chứa nhiều thư mục: tên file phải phân biệt được -> dùng đường dẫn tương đối theo thư mục
            self.faces.append(f"@font-face {{ font-family: {name}; src: url({Path(f).name}); font-weight: {w}; font-style: {s}; }}\n")

    def image(self, data: bytes, ext: str) -> str:
        name = f"img{len(self.images) + 1}.{ext}"
        self.images[name] = data
        return name

    def anchor_id(self, block: dict) -> str:
        """id cho khối có ảnh đè lên (con dấu): vị trí khối sau khi dựng dùng để đặt ảnh nổi."""
        if not block.get("_overlays"):
            return ""
        key = f"ov{len(self.overlays) + 1}"
        self.overlays[key] = [(transparent_png(image_data(img)), img["x"], img["dy"], *image_mm(img))
                              for img in block["_overlays"]]
        return f' id="{key}"'

    def family(self, block: dict, style: DocStyle) -> str | None:
        """Tên font-family CSS cho khối; None = dùng mặc định của trang."""
        if style.official or not block.get("font") or not self.font_dir:
            return None
        # Phông cũ (.VnTime, VNI-Times) không vẽ được chữ Unicode: dùng phông Unicode cùng nét
        fam = _UNICODE_FAMILY.get(display_name(block["font"]), block["font"])
        if fam not in self.known:
            files = family_fonts(self.font_dir, fam)
            if files and not any(Path(f).name in {Path(x).name for x in self._all()} for f in files):
                name = "F_" + re.sub(r"[^A-Za-z0-9]", "_", fam)
                self._register(name, files)
                self.known[fam] = name
            else:
                self.known[fam] = None
        return self.known[fam]

    def _all(self) -> list[str]:
        out = []
        for face in self.faces:
            m = re.search(r"url\(([^)]+)\)", face)
            if m:
                out.append(m.group(1))
        return out


def _pdf_segments(segs: list[tuple], default_size: float | None) -> str:
    parts = []
    for piece, kinds, size in segs:
        tags = [k for k in _ORDER if k in kinds]
        inner = "".join(f"<{t}>" for t in tags) + _NL_SPACES.sub("<br>", _esc(piece)) + "".join(f"</{t}>" for t in reversed(tags))
        if size and size != default_size:
            inner = f'<span style="font-size:{size:g}pt">{inner}</span>'
        parts.append(inner)
    return "".join(parts)


def _pdf_block_style(block: dict, style: DocStyle, fonts: _PdfFonts, align: str | None, indent: bool = False) -> str:
    css = []
    if align in ("center", "right", "justify", "left"):
        css.append(f"text-align:{align}")
    if indent:
        css.append(f"text-indent:{FIRST_LINE_CM}cm")
    fam = fonts.family(block, style)
    if fam:
        css.append(f"font-family:{fam}")
    size = style.size(block)
    if size and not style.official:
        css.append(f"font-size:{size:g}pt")
    return f' style="{";".join(css)}"' if css else ""


def _pdf_text(block: dict, style: DocStyle, fonts: _PdfFonts, in_columns: bool = False) -> str:
    roles = block.get("roles") or [None] * len(block["lines"])
    marks = block.get("marks") or [None] * len(block["lines"])
    tag = block["tag"]
    base = style.size(block)
    heading = tag in ("h1", "h2", "h3", "h4", "h5", "h6")
    if style.official and heading and not any(roles):
        base = HEADING_SIZES.get(tag, style.body)
    default = base if not style.official else style.body
    lines = [_pdf_segments(segments(x, m, r, style, base), default) for x, m, r in zip(block["lines"], marks, roles)]
    align = style.align(block, roles, in_columns)
    attrs = _pdf_block_style(block, style, fonts, align, style.body_paragraph(block, roles, align, in_columns))
    if heading and style.official and any(roles):
        tag = "p"     # vai trò đã quy định đậm / cỡ chữ: không để thẻ tiêu đề đè lên
    return f"<{tag}{attrs}{fonts.anchor_id(block)}>" + "<br>".join(lines) + f"</{tag}>"


def _pdf_table(block: dict, style: DocStyle, fonts: _PdfFonts) -> str:
    layout = borderless(block, style)
    indent = (block.get("place") or (0.0, 1.0))[0]
    margin = f' style="margin-left:{_text_width() * min(indent, 0.6):.0f}mm"' if layout and indent > 0.03 else ""
    parts = [f'<table class="plain"{margin}>' if layout else "<table>"]
    if block.get("caption"):
        segs = segments(block["caption"], block.get("caption_marks"), block.get("caption_roles"), style, style.size(block))
        parts.append(f"<caption>{_pdf_segments(segs, None)}</caption>")
    for row in block["rows"]:
        cells = []
        for c in row:
            tag = "th" if c["th"] and not layout else "td"
            span = (f' colspan="{c["colspan"]}"' if c["colspan"] > 1 else "") + \
                   (f' rowspan="{c["rowspan"]}"' if c["rowspan"] > 1 else "")
            align = c.get("align") or (style.align({}, [c.get("roles")]) if style.official and c.get("roles") else None)
            css = f' style="text-align:{align}"' if align else ""
            segs = segments(c["text"], c.get("marks"), c.get("roles"), style, style.size(block))
            cells.append(f"<{tag}{span}{css}>{_pdf_segments(segs, style.body if style.official else None)}</{tag}>")
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


def pdf_grid(block: dict, style: DocStyle) -> dict:
    """Bảng có viền -> các ô đặt theo lưới để _Pager tự dàn và kẻ viền (MuPDF không có border-collapse, bảng HTML
    của nó có khe giữa các ô nên viền đứt đoạn). Bề rộng cột theo độ dài chữ như bản Word."""
    placed, n_rows, n_cols = _grid(block["rows"])
    need = [3.0] * n_cols
    for _, c, _, cs, cell in placed:
        longest = max((len(w) for w in cell["text"].split()), default=0)
        want = min(max(len(cell["text"]) * 0.6, longest, 3), 40) / cs
        for dc in range(cs):
            need[c + dc] = max(need[c + dc], want)
    widths = [_text_width() * n / sum(need) for n in need]
    cells = []
    for r, c, rs, cs, cell in placed:
        th = cell.get("th", False)
        align = cell.get("align") or (style.align({}, [cell.get("roles")]) if style.official and cell.get("roles") else None)
        align = align or ("center" if th else "left")
        segs = segments(cell["text"], cell.get("marks"), cell.get("roles"), style, style.size(block))
        body = _pdf_segments(segs, style.body if style.official else None)
        if th:
            body = f"<b>{body}</b>"
        cells.append((r, c, rs, cs, f'<p style="text-align:{align};margin:0">{body or "&nbsp;"}</p>'))
    return {"cells": cells, "rows": n_rows, "widths": widths}


def _pdf_list(block: dict, style: DocStyle, fonts: _PdfFonts) -> str:
    if dash_list(block):
        # Mục tự có gạch đầu dòng: mỗi mục một dòng, không thêm dấu
        attrs = _pdf_block_style(block, style, fonts, "left")
        lines = "<br>".join(
            _pdf_segments(segments(it["text"], it.get("marks"), it.get("roles"), style, style.size(block)), None)
            for it in block["items"])
        return f'<p class="dash"{attrs}{fonts.anchor_id(block)}>{lines}</p>'
    tag = "ol" if block["ordered"] else "ul"
    attrs = _pdf_block_style(block, style, fonts, None)
    items = "".join(
        f'<li style="margin-left:{it["level"] * 18}pt">'
        f'{_pdf_segments(segments(it["text"], it.get("marks"), it.get("roles"), style, style.size(block)), None)}</li>'
        for it in block["items"])
    return f"<{tag}{attrs}{fonts.anchor_id(block)}>{items}</{tag}>"


def _pdf_images(group: list[dict], fonts: _PdfFonts, in_columns: bool = False, col_left_mm: float | None = None) -> str:
    """Nhóm ảnh cùng hàng -> một đoạn ảnh, mỗi ảnh rộng theo bbox (trong cột: đúng vị trí ngang theo bbox)."""
    mm = 72 / 25.4
    parts = []
    for img in group:
        data = image_data(img)
        ext = "png" if data[:4] == b"\x89PNG" else "jpg"
        w, h = image_mm(img)
        parts.append(f'<img src="{fonts.image(data, ext)}" width="{w * mm:.1f}" height="{h * mm:.1f}">')
    indent = _image_indent(group, col_left_mm)
    if indent is not None:
        return f'<p style="text-align:left;margin:0 0 0 {indent:.1f}mm">' + " ".join(parts) + "</p>"
    return f'<p style="text-align:{_image_align(group, in_columns)};margin:0">' + " ".join(parts) + "</p>"


def _pdf_cell(c: dict, block: dict, style: DocStyle) -> str:
    """Ô của bảng bố cục -> đoạn (dùng trong cột PDF)."""
    align = c.get("align") or (style.align({}, [c.get("roles")], True) if c.get("roles") else "center")
    segs = segments(c["text"], c.get("marks"), c.get("roles"), style, style.size(block))
    return f'<p style="text-align:{align}">{_pdf_segments(segs, style.body)}</p>'


def pdf_chunks(blocks: list[dict], style: DocStyle, fonts: _PdfFonts) -> list[tuple]:
    """Bố cục trang -> các phần đặt lần lượt từ trên xuống:
    ("flow", html) chữ chảy bình thường; ("cols", [(html trái, html phải)...], tỉ lệ cột trái) hai cột cạnh nhau.
    MuPDF không theo bề rộng cột của bảng HTML, nên hai cột được đặt vào hai khung riêng."""
    out: list[tuple] = []
    flow: list[str] = []

    def flush() -> None:
        if flow:
            out.append(("flow", _CAPTION.sub(r'<p class="caption">\2</p>\1', "\n".join(flow))))
            flow.clear()

    for b in image_groups(pair_columns(prepare(blocks, style))):
        if isinstance(b, list):
            flow.append(_pdf_images(b, fonts))
            continue
        if b["type"] == "columns":
            flush()
            share = _left_share(b)

            def side(parts: list[dict], right: bool) -> str:
                out = []
                for p in image_groups(parts):
                    if isinstance(p, list):
                        # Khung cột PDF bắt đầu sau mép cột 3 pt (≈ 1 mm)
                        out.append(_pdf_images(p, fonts, True, _column_left_mm(share, right) + (1 if right else 0)))
                    elif p["type"] == "list":
                        out.append(_pdf_list(p, style, fonts))
                    else:
                        out.append(_pdf_text(p, style, fonts, in_columns=True))
                return "".join(out)

            rows = [(side(left, False), side(right, True)) for left, right in b["rows"]]
            out.append(("cols", rows, share))
        elif b["type"] == "table" and style.official and _layout_table(b) \
                and all(len(r) == 2 and all(c["colspan"] == 1 and c["rowspan"] == 1 for c in r) for r in b["rows"]):
            # Bảng dàn trang 2 cột của Chandra (phần đầu / nơi nhận - chữ ký)
            flush()
            rows = [(_pdf_cell(r[0], b, style), _pdf_cell(r[1], b, style)) for r in b["rows"]]
            out.append(("cols", rows, HEADER_SHARE))
        elif b["type"] == "table" and not borderless(b, style) and b["rows"]:
            if b.get("caption"):
                segs = segments(b["caption"], b.get("caption_marks"), b.get("caption_roles"), style, style.size(b))
                flow.append(f'<p class="caption">{_pdf_segments(segs, None)}</p>')
            flush()
            out.append(("grid", pdf_grid(b, style)))
        elif b["type"] == "table":
            flow.append(_pdf_table(b, style, fonts))
        elif b["type"] == "list":
            flow.append(_pdf_list(b, style, fonts))
        else:
            flow.append(_pdf_text(b, style, fonts))
    flush()
    return out


def pdf_html(blocks: list[dict], style: DocStyle, fonts: _PdfFonts) -> str:
    """HTML của cả trang (cột ghép thành bảng); dùng để xem / kiểm tra."""
    parts = []
    for chunk in pdf_chunks(blocks, style, fonts):
        if chunk[0] == "flow":
            parts.append(chunk[1])
        else:
            parts.append('<table class="plain">' + "".join(f"<tr><td>{a}</td><td>{b}</td></tr>" for a, b in chunk[1]) + "</table>")
    return "\n".join(parts)


class _Pager:
    """Đặt các phần của trang lên PDF: chữ chảy sang trang mới khi hết chỗ, hai cột đặt cạnh nhau."""

    GAP = 4   # pt giữa hai phần

    def __init__(self, writer, box, where, css: str, archive, overlays: dict | None = None):
        self.writer, self.box, self.where, self.css, self.archive = writer, box, where, css, archive
        self.device = None
        self.y = where.y0
        self.page = -1
        self.overlays = overlays or {}
        self.placed: list[tuple] = []      # (trang, x, y, rộng, cao, png) của ảnh nổi
        self.borders: list[tuple] = []     # (trang, khung ô) cần kẻ viền

    def _anchors(self, story) -> None:
        """Vị trí các khối neo vừa đặt -> vị trí ảnh nổi (x tuyệt đối trên trang, lệch dy so với đầu khối)."""
        if not self.overlays:
            return
        mm = 72 / 25.4

        def found(pos):
            if pos.id in self.overlays and pos.open_close & 1:
                for png, x, dy, w, h in self.overlays.pop(pos.id):
                    self.placed.append((self.page, x * mm, pos.rect[1] + dy * mm, w * mm, h * mm, png))

        story.element_positions(found)

    def new_page(self) -> None:
        if self.device is not None:
            self.writer.end_page()
        self.device = self.writer.begin_page(self.box)
        self.y = self.where.y0
        self.page += 1

    def close_page(self) -> None:
        if self.device is not None:
            self.writer.end_page()
            self.device = None

    def _story(self, html: str, cell: bool = False):
        import pymupdf

        # Ô bảng: bỏ lề mặc định của body (MuPDF thêm ~1em trên / dưới), chiều cao ô vừa đúng chữ
        css = self.css + ("\nbody { margin: 0; }" if cell else "")
        return pymupdf.Story(html, user_css=css, archive=self.archive)

    def flow(self, html: str) -> None:
        import pymupdf

        story = self._story(html)
        while True:
            rect = pymupdf.Rect(self.where.x0, self.y, self.where.x1, self.where.y1)
            more, filled = story.place(rect)
            self._anchors(story)
            story.draw(self.device)
            if not more:
                self.y = pymupdf.Rect(filled).y1 + self.GAP
                return
            self.new_page()

    PAD = 3      # pt, lề trong ô bảng

    def grid(self, spec: dict) -> None:
        """Bảng có viền: đo chiều cao từng ô, chiều cao hàng = ô cao nhất (ô gộp hàng thì nới hàng cuối), đặt từng ô
        vào khung của nó, kẻ viền theo khung ô. Hết trang thì sang trang mới giữa hai hàng."""
        import pymupdf

        pad = self.PAD
        x0 = self.where.x0
        xs = [x0]
        for w in spec["widths"]:
            xs.append(xs[-1] + w * 72 / 25.4)
        heights = [0.0] * spec["rows"]
        spans = []
        for r, c, rs, cs, html in spec["cells"]:
            width = xs[c + cs] - xs[c] - 2 * pad
            _, filled = self._story(html, cell=True).place(pymupdf.Rect(0, 0, max(width, 10), 100000))
            h = pymupdf.Rect(filled).y1 + 2 * pad + 1      # +1 pt: sai số làm tròn khiến MuPDF bỏ trống ô vừa khít
            if rs == 1:
                heights[r] = max(heights[r], h)
            else:
                spans.append((r, rs, h))
        for r, rs, h in spans:
            short = h - sum(heights[r:r + rs])
            if short > 0:
                heights[r + rs - 1] += short
        by_row: dict[int, list] = {}
        for cell in spec["cells"]:
            by_row.setdefault(cell[0], []).append(cell)
        r = 0
        while r < spec["rows"]:
            # Nhóm hàng không tách được: hàng có ô gộp xuống các hàng dưới thì đi cùng nhau
            end = r + 1
            k = r
            while k < end:
                for cell in by_row.get(k, []):
                    end = max(end, k + cell[2])
                k += 1
            end = min(end, spec["rows"])
            need = sum(heights[r:end])
            if self.y + need > self.where.y1 and self.y > self.where.y0 + 1:
                self.new_page()
            tops = {}
            y = self.y
            for k in range(r, end):
                tops[k] = y
                y += heights[k]
            for k in range(r, end):
                for _, c, rs, cs, html in by_row.get(k, []):
                    rect = pymupdf.Rect(xs[c], tops[k], xs[c + cs], tops[k] + sum(heights[k:k + rs]))
                    story = self._story(html, cell=True)
                    story.place(rect + (pad, pad, -pad, -pad + 2))
                    story.draw(self.device)
                    self.borders.append((self.page, rect))
            self.y = y
            r = end
        self.y += self.GAP

    def columns(self, rows: list[tuple[str, str]], share: float) -> None:
        import pymupdf

        # Bảng 2 cột rộng hơn lề chữ (như mẫu văn bản hành chính) để quốc hiệu nằm trên một dòng
        mm = 72 / 25.4
        x0, x1 = self.where.x0 - COLUMNS_EXTRA_MM[0] * mm, self.where.x1 + COLUMNS_EXTRA_MM[1] * mm
        mid = x0 + (x1 - x0) * share
        for left, right in rows:
            for attempt in range(2):
                stories = [self._story(left or "<p></p>"), self._story(right or "<p></p>")]
                rects = [pymupdf.Rect(x0, self.y, mid - 3, self.where.y1), pymupdf.Rect(mid + 3, self.y, x1, self.where.y1)]
                placed = [st.place(r) for st, r in zip(stories, rects)]
                if any(more for more, _ in placed) and attempt == 0 and self.y > self.where.y0 + 1:
                    self.new_page()      # không đủ chỗ: sang trang rồi đặt lại
                    continue
                for st in stories:
                    self._anchors(st)
                    st.draw(self.device)
                self.y = max(pymupdf.Rect(filled).y1 for _, filled in placed) + self.GAP
                break


def to_pdf(pages: list[list[dict]], title: str = "", fonts: list[str] | None = None,
           style: DocStyle | None = None, font_dir: str = "") -> bytes:
    import pymupdf

    style = style or DocStyle(pages, detect=False)
    if not fonts:
        # Không có phông: dùng Charis SIL có sẵn trong MuPDF (đủ dấu tiếng Việt; "serif" chung thì mất dấu)
        log.warning("no Times New Roman / Liberation / DejaVu / Noto Serif TTF found for PDF export; using built-in Charis SIL")
    pdf_fonts = _PdfFonts(fonts, font_dir)
    # Dựng HTML trước để biết cần nạp những họ phông nào; HTML dựng lại từ bố cục nên chỉ có thẻ an toàn
    pages_chunks = [pdf_chunks(blocks, style, pdf_fonts) or [("flow", "<p></p>")] for blocks in pages or [[]]]
    archive = None
    if pdf_fonts.folders or pdf_fonts.images:
        archive = pymupdf.Archive()
        for folder in sorted(pdf_fonts.folders):
            archive.add(folder)
        for name, data in pdf_fonts.images.items():
            archive.add((data, name))
    css = "".join(pdf_fonts.faces) + _PDF_CSS % {"family": pdf_fonts.base, "size": f"{style.body:g}"}
    mm = 72 / 25.4
    box = pymupdf.paper_rect("a4")
    where = box + (MARGINS_MM["left"] * mm, MARGINS_MM["top"] * mm, -MARGINS_MM["right"] * mm, -MARGINS_MM["bottom"] * mm)
    buf = io.BytesIO()
    writer = pymupdf.DocumentWriter(buf)
    pager = _Pager(writer, box, where, css, archive, pdf_fonts.overlays)
    for chunks in pages_chunks:
        # Mỗi trang gốc bắt đầu trang PDF mới
        pager.new_page()
        for chunk in chunks:
            if chunk[0] == "flow":
                pager.flow(chunk[1])
            elif chunk[0] == "grid":
                pager.grid(chunk[1])
            else:
                pager.columns(chunk[1], chunk[2])
        pager.close_page()
    writer.close()
    doc = pymupdf.open("pdf", buf.getvalue())
    for page, rect in pager.borders:
        # Viền bảng: các ô liền nhau dùng chung cạnh nên nét liền, không đứt
        doc[page].draw_rect(rect, color=(0, 0, 0), width=0.6)
    for page, x, y, w, h, png in pager.placed:
        # Ảnh nổi (con dấu): vẽ đè lên chữ, nền trong suốt
        doc[page].insert_image(pymupdf.Rect(x, y, x + w, y + h), stream=png, overlay=True)
    if title:
        doc.set_metadata({**(doc.metadata or {}), "title": title})
    if pdf_fonts.folders:
        try:
            # Chỉ nhúng các ký tự dùng tới (phông TTF đầy đủ vài MB); phông có sẵn của MuPDF nhỏ, cắt thì hỏng chữ
            doc.subset_fonts()
        except Exception:
            log.warning("could not subset PDF fonts; file is larger")
    _fix_to_unicode(doc)
    return doc.tobytes(garbage=3, deflate=True)


def export(pages_html: list[str], fmt: str, title: str = "", fonts: tuple = (), *, font_dir: str = "",
           detect: bool = True, body_size: float = 0) -> bytes:
    pages = page_layouts(pages_html)
    style = DocStyle(pages, detect, body_size)
    if fmt == "docx":
        return to_docx(pages, title, style)
    if fmt == "pdf":
        return to_pdf(pages, title, find_fonts(fonts, font_dir), style, font_dir)
    raise ValueError(f"unknown format {fmt}")


__all__ = ["FORMATS", "export", "to_docx", "to_pdf", "page_layouts", "find_fonts", "blocks_html", "DocStyle", "ROLE_STYLES"]
