"""Nhận biết văn bản hành chính (Nghị định 30/2020/NĐ-CP) và vai trò từng phần trên bố cục trang.

Không dùng model: văn bản hành chính có các thành phần bắt buộc với chữ gần như cố định (quốc hiệu, tiêu ngữ,
số và ký hiệu, địa danh - ngày tháng, tên loại, nơi nhận, chữ ký), nên chấm điểm theo các dấu hiệu đó.
So khớp trên chữ đã bỏ dấu và viết hoa để không trượt vì lỗi OCR ("CONG HOA XA HOI...").

Kết quả:
- classify(pages) -> thông tin cả tài liệu: loại (van_ban_hanh_chinh / van_ban_dang / khac), tên loại
  (28 loại có tên loại, hoặc Công văn), điểm, các dấu hiệu tìm thấy;
- với văn bản hành chính / văn bản của Đảng: gán vai trò (roles) vào bố cục, dạng [[đầu, cuối, vai trò]]
  như marks, để khi xuất Word / PDF áp đúng cỡ chữ, đậm / nghiêng, chữ hoa theo thể thức.

Vai trò: quoc_hieu, tieu_ngu, tieu_de_dang, co_quan_chu_quan, co_quan, so_ky_hieu, trich_yeu_cv,
dia_danh_ngay, ten_loai, trich_yeu, tham_quyen, tieu_de_noi_dung ("QUYẾT ĐỊNH:" trước các điều), noi_nhan_tieu_de,
noi_nhan, chuc_vu_ky, ho_ten_ky.
Phần còn lại là nội dung (không gán vai trò).
"""
from __future__ import annotations

import re
import unicodedata

# 28 loại văn bản hành chính có tên loại (Nghị định 30/2020/NĐ-CP, Phụ lục III)
TEN_LOAI = [
    "Nghị quyết", "Quyết định", "Chỉ thị", "Quy chế", "Quy định", "Thông cáo", "Thông báo", "Hướng dẫn",
    "Chương trình", "Kế hoạch", "Phương án", "Đề án", "Dự án", "Báo cáo", "Biên bản", "Tờ trình", "Hợp đồng",
    "Công điện", "Bản ghi nhớ", "Bản thỏa thuận", "Giấy ủy quyền", "Giấy mời", "Giấy giới thiệu",
    "Giấy nghỉ phép", "Phiếu gửi", "Phiếu chuyển", "Phiếu báo", "Thư công",
]
CONG_VAN = "Công văn"     # công văn không có tên loại: nhận qua trích yếu "V/v"

ROLES = (
    "quoc_hieu", "tieu_ngu", "tieu_de_dang", "co_quan_chu_quan", "co_quan", "so_ky_hieu", "trich_yeu_cv",
    "dia_danh_ngay", "ten_loai", "trich_yeu", "tham_quyen", "tieu_de_noi_dung", "noi_nhan_tieu_de", "noi_nhan",
    "chuc_vu_ky", "ho_ten_ky",
)

# Điểm từng dấu hiệu
WEIGHTS = {"quoc_hieu": 3, "tieu_ngu": 3, "dang": 3, "so_ky_hieu": 2, "dia_danh_ngay": 2, "ten_loai": 2,
           "trich_yeu_cv": 1, "noi_nhan": 2, "chu_ky": 1}
MIN_SCORE = 6


def fold(text: str) -> str:
    """Bỏ dấu, viết hoa, giữ nguyên độ dài (vị trí ký tự khớp chữ gốc): "Số: 12/QĐ" -> "SO: 12/QD"."""
    out = []
    for ch in text:
        if ch in "đĐ":
            out.append("D")
        elif ch in "–—−":
            out.append("-")
        else:
            base = unicodedata.normalize("NFD", ch)[0] if ch else ch
            up = base.upper()
            out.append(up if len(up) == 1 else base)
    return "".join(out)


_SEP = r"[\s\-_.,]*"
QUOC_HIEU = re.compile(r"CONG\s*HOA\s*XA\s*HOI\s*CHU\s*NGHIA\s*VIET\s*NAM")
TIEU_NGU = re.compile(r"DOC\s*LAP" + _SEP + r"TU\s*DO" + _SEP + r"HANH\s*PHUC")
DANG = re.compile(r"DANG\s*CONG\s*SAN\s*VIET\s*NAM")
# "Số: 125/QĐ-UBND", "Số:    /TTr-UBND" (chưa điền số), "Số 12-NQ/TU" (văn bản của Đảng)
SO_KY_HIEU = re.compile(r"\bSO\s*[:.]?\s*[0-9.…_ ]{0,12}[/\-]\s*[A-Z][A-Z0-9]*(?:\s*[\-/.]\s*[A-Z0-9]+)*")
# "Hà Nội, ngày 12 tháng 3 năm 2024", "..., ngày ... tháng ... năm 20.."
DIA_DANH_NGAY = re.compile(r"(?:[A-Z][A-Z .'\-]{0,40},\s*)?NGAY\s*[0-9.…_ ]{0,10}\s*THANG\s*[0-9.…_ ]{0,10}\s*NAM\s*[0-9.…_ ]{2,10}")
TRICH_YEU_CV = re.compile(r"(?:^|\s)V\s*/\s*V\s")
NOI_NHAN = re.compile(r"^\s*NOI\s*NHAN\s*:?")
# Quyền hạn ký: TM., KT., TL., TUQ., Q. (có thể viết T/M, K/T)
QUYEN_HAN = re.compile(r"^\s*(?:T\s*/?\s*M|K\s*/?\s*T|T\s*L|T\s*U\s*Q|Q)\s*[./]\s*\S")
BODY_START = re.compile(r"^\s*(?:CAN\s*CU|KINH\s*GUI|THUC\s*HIEN|THEO\s*DE\s*NGHI|XET\s|HOM\s*NAY|DIEU\s*\d|CHUONG\s|PHAN\s|I\.\s|1\.\s)")
_TEN_LOAI_FOLD = sorted(((fold(t), t) for t in TEN_LOAI), key=lambda x: -len(x[0]))
_NOTE = re.compile(r"^\s*\(.*\)\s*$")        # "(Đã ký)", "(Ký, ghi rõ họ tên, đóng dấu)"


# Đơn vị chữ: một dòng của khối chữ, một mục danh sách, một ô bảng


class Unit:
    __slots__ = ("page", "block", "where", "text", "folded", "bbox", "order")

    def __init__(self, page: int, block: dict, where: tuple, text: str, order: int):
        self.page, self.block, self.where, self.text, self.order = page, block, where, text, order
        self.folded = fold(text)
        self.bbox = block.get("bbox")

    # Vị trí ngang (0-1000); None nếu không có bbox
    @property
    def center_x(self) -> float | None:
        if not self.bbox:
            return None
        if self.where[0] == "cell":
            # Ô bảng: ước lượng theo cột
            _, r, c, n = self.where
            x0, x1 = self.bbox[0], self.bbox[2]
            return x0 + (x1 - x0) * (c + 0.5) / max(n, 1)
        return (self.bbox[0] + self.bbox[2]) / 2

    def marks(self) -> list:
        kind = self.where[0]
        if kind == "line":
            return (self.block.get("marks") or [[]] * len(self.block["lines"]))[self.where[1]] or []
        if kind == "item":
            return self.block["items"][self.where[1]].get("marks") or []
        _, r, c, _ = self.where
        return self.block["rows"][r][c].get("marks") or []

    def roles(self) -> list:
        kind = self.where[0]
        if kind == "line":
            roles = self.block.setdefault("roles", [[] for _ in self.block["lines"]])
            return roles[self.where[1]]
        if kind == "item":
            return self.block["items"][self.where[1]].setdefault("roles", [])
        _, r, c, _ = self.where
        return self.block["rows"][r][c].setdefault("roles", [])

    def has_role(self) -> bool:
        return any(self.peek_roles())

    def peek_roles(self) -> list:
        kind = self.where[0]
        if kind == "line":
            return (self.block.get("roles") or [[]] * len(self.block["lines"]))[self.where[1]] or []
        if kind == "item":
            return self.block["items"][self.where[1]].get("roles") or []
        _, r, c, _ = self.where
        return self.block["rows"][r][c].get("roles") or []


def _units(pages: list[list[dict]]) -> list[Unit]:
    out = []
    for p, blocks in enumerate(pages):
        for b in blocks:
            if b["type"] == "image":
                continue
            if b["type"] == "text":
                spots = [(("line", i), t) for i, t in enumerate(b["lines"])]
            elif b["type"] == "list":
                spots = [(("item", i), it["text"]) for i, it in enumerate(b["items"])]
            else:
                spots = []
                for r, row in enumerate(b["rows"]):
                    for c, cell in enumerate(row):
                        spots.append((("cell", r, c, len(row)), cell["text"]))
            for where, text in spots:
                if text.strip():
                    out.append(Unit(p, b, where, text, len(out)))
    return out


def _is_upper(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 2 and sum(c.isupper() for c in letters) >= 0.85 * len(letters)


def _is_name(text: str) -> bool:
    """Họ tên người ký: 2-6 từ viết hoa chữ đầu, không có số ("Nguyễn Văn A")."""
    words = text.strip().rstrip(".").split()
    return (2 <= len(words) <= 6 and len(text) <= 45 and not any(ch.isdigit() for ch in text)
            and all(w[0].isupper() for w in words if w[0].isalpha()) and not _is_upper(text))


def _bold_share(unit: Unit) -> float:
    marks = unit.marks()
    n = sum(1 for ch in unit.text if not ch.isspace())
    bold = sum(1 for s, e, k in marks if "b" in k.split("+") for ch in unit.text[s:e] if not ch.isspace())
    return bold / n if n else 0.0


def _so_ky_hieu(unit: Unit):
    """"Số: 12/QĐ-UBND" ở đầu đơn vị (hoặc ngay sau tên cơ quan chữ hoa trong cùng ô); không nhận
    "... Công văn số 456/UBND-VP ..." giữa câu."""
    for m in SO_KY_HIEU.finditer(unit.folded):
        before = unit.text[:m.start()]
        if not before.strip() or _is_upper(before):
            return m
    return None


def _bold_at(unit: Unit, start: int, end: int) -> int | None:
    """Vị trí chữ đậm đầu tiên trong [start, end); None nếu không có."""
    best = None
    for s, e, k in unit.marks():
        if "b" in k.split("+") and s < end and e > start:
            pos = max(s, start)
            while pos < min(e, end) and unit.text[pos].isspace():
                pos += 1
            if pos < min(e, end):
                best = pos if best is None else min(best, pos)
    return best


def _ten_loai(unit: Unit) -> str | None:
    """Tên loại nếu cả đơn vị là tên loại (dòng chữ hoa ngắn, không kết thúc bằng ":")."""
    t = unit.folded.strip()
    if not t or t.endswith(":") or not _is_upper(unit.text) or len(t.split()) > 8:
        return None
    for f, name in _TEN_LOAI_FOLD:
        if t == f or t.startswith(f + " "):
            return name
    return None


# Gán vai trò


def _covered(spans: list, n: int) -> list[bool]:
    out = [False] * n
    for s, e, _ in spans:
        for k in range(max(0, s), min(e, n)):
            out[k] = True
    return out


def _add(unit: Unit, start: int, end: int, role: str) -> None:
    """Gán vai trò cho đoạn [start, end) (bỏ khoảng trắng hai đầu, không đè vai trò đã có)."""
    text = unit.text
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start >= end:
        return
    spans = unit.roles()
    taken = _covered(spans, len(text))
    k = start
    while k < end:
        if taken[k]:
            k += 1
            continue
        j = k
        while j < end and not taken[j]:
            j += 1
        a, b = k, j
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b - 1].isspace():
            b -= 1
        if a < b:
            spans.append([a, b, role])
        k = j
    spans.sort()


def _gaps(unit: Unit) -> list[tuple[int, int]]:
    """Các đoạn chưa có vai trò (có chữ)."""
    taken = _covered(unit.peek_roles(), len(unit.text))
    out, k = [], 0
    while k < len(unit.text):
        if taken[k]:
            k += 1
            continue
        j = k
        while j < len(unit.text) and not taken[j]:
            j += 1
        if unit.text[k:j].strip():
            out.append((k, j))
        k = j
    return out


def _signals(units: list[Unit]) -> dict[str, int]:
    """Dấu hiệu -> vị trí đơn vị đầu tiên có dấu hiệu đó."""
    found: dict[str, int] = {}

    def mark(name: str, i: int) -> None:
        found.setdefault(name, i)

    for i, u in enumerate(units):
        f = u.folded
        if QUOC_HIEU.search(f):
            mark("quoc_hieu", i)
        if TIEU_NGU.search(f):
            mark("tieu_ngu", i)
        if DANG.search(f):
            mark("dang", i)
        if _so_ky_hieu(u) is not None:
            mark("so_ky_hieu", i)
        m = DIA_DANH_NGAY.search(f)
        if m and (m.end() - m.start() >= 0.6 * len(f.strip()) or "," in f[m.start():m.end()]):
            mark("dia_danh_ngay", i)
        if TRICH_YEU_CV.search(f + " "):
            mark("trich_yeu_cv", i)
        if _ten_loai(u):
            mark("ten_loai", i)
        if NOI_NHAN.search(f):
            mark("noi_nhan", i)
        if QUYEN_HAN.search(f) and _is_upper(u.text):
            mark("chu_ky", i)
    return found


def classify(pages: list[list[dict]], assign: bool = True) -> dict:
    """Nhận loại tài liệu (cả tài liệu, nhiều trang); assign=True thì gán vai trò vào bố cục (sửa tại chỗ)."""
    units = _units(pages)
    found = _signals(units)
    score = sum(WEIGHTS[k] for k in found)
    has_header = "quoc_hieu" in found or "tieu_ngu" in found
    if has_header and score >= MIN_SCORE:
        kind = "van_ban_hanh_chinh"
    elif "dang" in found and any(k in found for k in ("so_ky_hieu", "ten_loai", "noi_nhan")):
        kind = "van_ban_dang"
    else:
        kind = "khac"
    ten_loai = _ten_loai(units[found["ten_loai"]]) if "ten_loai" in found else (
        CONG_VAN if "trich_yeu_cv" in found and kind != "khac" else None)
    info = {"type": kind, "ten_loai": ten_loai if kind != "khac" else None, "score": score,
            "signals": sorted(found, key=found.get)}
    if kind == "van_ban_hanh_chinh":
        info["standard"] = "Nghị định 30/2020/NĐ-CP"
    if assign and kind != "khac":
        _assign(units, found)
    return info


def _assign(units: list[Unit], found: dict[str, int]) -> None:
    anchors = [found[k] for k in ("quoc_hieu", "tieu_ngu", "dang", "so_ky_hieu") if k in found]
    first = min(anchors) if anchors else 0
    page = units[first].page if units else 0
    on_page = [i for i, u in enumerate(units) if u.page == page]
    # Phần đầu: trước tên loại; không có tên loại thì trước câu mở đầu nội dung (Căn cứ, Kính gửi...)
    end = found["ten_loai"] if "ten_loai" in found and units[found["ten_loai"]].page == page else None
    if end is None:
        end = next((i for i in on_page if i > first and (BODY_START.search(units[i].folded) or len(units[i].text) > 160)),
                   on_page[-1] + 1 if on_page else 0)
    header = [i for i in on_page if i < end]
    _assign_header([units[i] for i in header])
    body_from = end
    if "ten_loai" in found and units[found["ten_loai"]].page == page:
        tl = found["ten_loai"]
        _add(units[tl], 0, len(units[tl].text), "ten_loai")
        body_from = _assign_trich_yeu(units, tl + 1)
    _assign_body_titles(units, body_from)
    _assign_footer(units, body_from)


# "QUYẾT ĐỊNH:", "QUYẾT NGHỊ:", "CHỈ THỊ:" ... đứng riêng một dòng trước các điều
_BODY_TITLES = {fold(t).upper() for t in TEN_LOAI} | {"QUYET NGHI", "KET LUAN", "THONG QUA"}


def _assign_body_titles(units: list[Unit], body_from: int) -> None:
    for u in units[body_from:]:
        t = u.folded.strip().rstrip(":").strip()
        if t in _BODY_TITLES and _is_upper(u.text) and not u.has_role():
            _add(u, 0, len(u.text), "tieu_de_noi_dung")


def _assign_header(header: list[Unit]) -> None:
    patterns = [(QUOC_HIEU, "quoc_hieu"), (TIEU_NGU, "tieu_ngu"), (DANG, "tieu_de_dang"), (DIA_DANH_NGAY, "dia_danh_ngay")]
    for u in header:
        for pattern, role in patterns:
            for m in pattern.finditer(u.folded):
                _add(u, m.start(), m.end(), role)
        m = _so_ky_hieu(u)
        if m:
            _add(u, m.start(), m.end(), "so_ky_hieu")
        m = TRICH_YEU_CV.search(u.folded + " ")
        if m:
            _add(u, m.start(), len(u.text), "trich_yeu_cv")
    # Trích yếu công văn xuống dòng: các dòng chữ thường ngay sau "V/v"
    cv = False
    for u in header:
        if u.has_role() and any(r == "trich_yeu_cv" for _, _, r in u.peek_roles()):
            cv = True
            continue
        if cv and not u.has_role() and not _is_upper(u.text):
            _add(u, 0, len(u.text), "trich_yeu_cv")
        else:
            cv = False
    # Tên cơ quan: chữ hoa còn lại ở phần đầu, trước số ký hiệu / bên trái
    orgs: list[tuple[Unit, int, int]] = []
    seen_so = False
    for u in header:
        cx = u.center_x
        for s, e in _gaps(u):
            if not _is_upper(u.text[s:e]):
                continue
            if cx is not None:
                left = cx < 500 or (u.where[0] == "cell" and u.where[2] == 0)
            else:
                # Không có vị trí: tên cơ quan đứng trước số ký hiệu
                left = not seen_so
            if left:
                orgs.append((u, s, e))
        if any(r == "so_ky_hieu" for _, _, r in u.peek_roles()):
            seen_so = True
    if not orgs:
        return
    # Cơ quan chủ quản (không đậm) đứng trên cơ quan ban hành (đậm): chữ trước chữ đậm đầu tiên là chủ quản.
    # OCR không đọc được chữ đậm nào thì coi cả phần là cơ quan ban hành.
    any_bold = any(_bold_at(u, s, e) is not None for u, s, e in orgs)
    seen_bold = False
    for u, s, e in orgs:
        if not any_bold or seen_bold:
            _add(u, s, e, "co_quan")
            continue
        k = _bold_at(u, s, e)
        if k is None:
            _add(u, s, e, "co_quan_chu_quan")
        else:
            _add(u, s, k, "co_quan_chu_quan")
            _add(u, k, e, "co_quan")
            seen_bold = True


def _assign_trich_yeu(units: list[Unit], start: int) -> int:
    """Trích yếu: tối đa 3 đơn vị ngay sau tên loại; dòng chữ hoa ngắn ngay sau đó là thẩm quyền ban hành.
    Trả vị trí bắt đầu nội dung."""
    i, taken = start, 0
    page = units[start - 1].page if start else 0
    first = None
    while i < len(units) and units[i].page == page and taken < 3:
        u = units[i]
        if BODY_START.search(u.folded) or _is_upper(u.text) or len(u.text) > 200 or u.has_role():
            break
        if first is not None and u.block is not first.block:
            # Sang khối khác: chỉ nhận nếu cùng kiểu đậm với dòng trích yếu đầu và ngắn
            if (_bold_share(u) >= 0.5) != (_bold_share(first) >= 0.5) or len(u.text) > 100:
                break
        _add(u, 0, len(u.text), "trich_yeu")
        first = first or u
        i, taken = i + 1, taken + 1
    # "CHỦ TỊCH ỦY BAN NHÂN DÂN ..." (thẩm quyền ban hành) / "QUYẾT ĐỊNH:"
    while i < len(units) and units[i].page == page and _is_upper(units[i].text) and len(units[i].text) <= 120 \
            and not units[i].has_role() and not BODY_START.search(units[i].folded):
        _add(units[i], 0, len(units[i].text), "tham_quyen")
        i += 1
    return i


def _assign_footer(units: list[Unit], body_from: int) -> None:
    # Nơi nhận
    nn = next((i for i in range(len(units) - 1, body_from - 1, -1) if NOI_NHAN.search(units[i].folded)), None)
    if nn is not None:
        u = units[nn]
        m = NOI_NHAN.search(u.folded)
        _add(u, m.start(), m.end(), "noi_nhan_tieu_de")
        _add(u, m.end(), len(u.text), "noi_nhan")
        side = u.center_x
        for v in units[nn + 1:]:
            if v.has_role() or QUYEN_HAN.search(v.folded) and _is_upper(v.text):
                break
            starts_list = v.text.lstrip()[:1] in "-+•–"
            same_side = side is None or v.center_x is None or (v.center_x < 500) == (side < 500)
            if not (starts_list or same_side and len(v.text) <= 120):
                break
            if not same_side:
                break
            _add(v, 0, len(v.text), "noi_nhan")
    # Chữ ký: quyền hạn (TM., KT. ...) + chức vụ (chữ hoa), rồi họ tên
    qh = next((i for i in range(len(units) - 1, body_from - 1, -1)
               if QUYEN_HAN.search(units[i].folded) and _is_upper(units[i].text[:12])), None)
    if qh is not None:
        # "TM. ỦY BAN NHÂN DÂN TỈNH" / "KT. CHỦ TỊCH": lấy từ dòng quyền hạn đầu tiên của khối chữ ký
        while qh - 1 >= body_from and QUYEN_HAN.search(units[qh - 1].folded) and _is_upper(units[qh - 1].text[:12]) \
                and units[qh - 1].page == units[qh].page and not units[qh - 1].has_role():
            qh -= 1
    if qh is None:
        qh = _signature_by_position(units, body_from)
    if qh is None:
        return
    i = qh
    u = units[i]
    # Đơn vị đầu có thể gộp cả chức vụ và họ tên ("TM. UBND CHỦ TỊCH Nguyễn Văn A")
    words = list(re.finditer(r"\S+", u.text))
    cut = len(u.text)
    for w in words:
        if not _is_upper(w.group()) and w.group()[0].isalpha():
            cut = w.start()
            break
    _add(u, 0, cut, "chuc_vu_ky")
    if cut < len(u.text) and _is_name(u.text[cut:]):
        _add(u, cut, len(u.text), "ho_ten_ky")
        return
    i += 1
    while i < len(units) and units[i].page == u.page:
        v = units[i]
        if v.has_role():
            i += 1
            continue
        if _NOTE.match(v.text):
            i += 1
            continue
        if _is_upper(v.text) and len(v.text) <= 80:
            _add(v, 0, len(v.text), "chuc_vu_ky")
        elif _is_name(v.text):
            _add(v, 0, len(v.text), "ho_ten_ky")
            break
        else:
            break
        i += 1


def _signature_by_position(units: list[Unit], body_from: int) -> int | None:
    """Không có TM./KT.: chức vụ là dòng chữ hoa ngắn ở nửa phải gần cuối, ngay trên họ tên."""
    if not units:
        return None
    last_page = units[-1].page
    tail = [i for i in range(max(body_from, len(units) - 12), len(units)) if units[i].page == last_page]
    for k, i in enumerate(tail):
        u = units[i]
        cx = u.center_x
        if cx is None or cx < 500 or u.has_role() or not _is_upper(u.text) or len(u.text) > 80:
            continue
        rest = [units[j] for j in tail[k + 1:] if not _NOTE.match(units[j].text)]
        if any(_is_name(v.text) for v in rest[:4]):
            return i
    return None


def strip_roles(pages: list[list[dict]]) -> None:
    """Bỏ mọi vai trò (vd khi người dùng tắt nhận văn bản hành chính)."""
    for blocks in pages:
        for b in blocks:
            b.pop("roles", None)
            b.pop("caption_roles", None)
            for it in b.get("items", []):
                it.pop("roles", None)
            for row in b.get("rows", []):
                for c in row:
                    c.pop("roles", None)


def has_roles(pages: list[list[dict]]) -> bool:
    for blocks in pages:
        for b in blocks:
            if any(b.get("roles") or []) or b.get("caption_roles"):
                return True
            if any(it.get("roles") for it in b.get("items", [])):
                return True
            if any(c.get("roles") for row in b.get("rows", []) for c in row):
                return True
    return False
