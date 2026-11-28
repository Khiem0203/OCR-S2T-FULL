"""Bố cục trang từ HTML của Chandra: đoạn văn, danh sách, bảng (giữ colspan / rowspan), định dạng trong dòng.

Text để sửa chính tả lấy từ bố cục theo quy tắc cố định:
- mỗi khối cách nhau một dòng trống;
- đoạn văn: mỗi dòng (<br>) một dòng; danh sách: mỗi mục một dòng;
- bảng: mỗi hàng một dòng, các ô cách nhau " | ".
Nhờ vậy sau khi sửa chính tả (giữ nguyên số dòng) dựng lại được HTML với đúng cấu trúc ban đầu.

Định dạng trong dòng (đậm, nghiêng, gạch chân, chỉ số trên / dưới) lưu riêng ở "marks": danh sách
[đầu, cuối, kiểu] theo vị trí ký tự của dòng, kiểu là "b", "i", "u", "sup", "sub" nối bằng "+" (vd "b+i").
Căn lề (giữa / phải / đều hai bên) lưu ở "align" của khối hoặc ô bảng.

Thông tin thêm của khối (đọc từ HTML của Chandra hoặc HTML sạch do backend tạo, ghi lại khi dựng HTML):
- "bbox": [x0, y0, x1, y1] vị trí khối trên trang, thang 0-1000 (data-bbox của Chandra);
- "font": họ phông nhận được trên ảnh (vd "times_new_roman"), "size": cỡ chữ ước lượng (pt);
- "label": nhãn khối của Chandra viết thường (vd "text", "table", "list-group", "page-header");
- khối ảnh {"type": "image", "bbox", "alt", "src"}: con dấu, chữ ký, hình (khối Image / Figure hoặc <img> của Chandra);
  "src" là ảnh cắt từ trang theo bbox (data URI), backend thêm khi OCR. Khối ảnh không có chữ, không vào text;
- "roles" (khối chữ: theo từng dòng; mục danh sách / ô bảng: "roles" riêng): vai trò thể thức văn bản hành chính,
  cùng dạng với marks: [[đầu, cuối, vai trò]] (vd "quoc_hieu", "so_ky_hieu"), ghi trong HTML bằng <span data-role>.
"""
import difflib
import html
import logging
import re
import unicodedata
from html.parser import HTMLParser

log = logging.getLogger("ocr.layout")

_SKIP_LABELS = {"figure", "image"}       # khối ảnh: bỏ chữ mô tả bên trong, giữ thành khối "image"
# Ảnh cắt từ trang (do backend tạo): chỉ nhận data URI PNG / JPEG, tối đa ~6 MB
_DATA_URI = re.compile(r"^data:image/(?:png|jpeg);base64,[A-Za-z0-9+/]+=*$")
_MAX_DATA_URI = 8_000_000
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_TEXT_BLOCKS = _HEADINGS | {"p", "div", "pre", "blockquote", "section", "hr"}
_SPACE_CHARS = " \t\xa0\r"
_SPACES = re.compile(r"[ \t\xa0\r]+")
SEP = " | "

# Thẻ định dạng trong dòng -> kiểu
_INLINE = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "ins": "u", "sup": "sup", "sub": "sub"}
_ORDER = ("b", "i", "u", "sup", "sub")
_ALIGNS = {"center": "center", "right": "right", "justify": "justify"}
_TEXT_ALIGN = re.compile(r"text-align\s*:\s*([a-z]+)", re.IGNORECASE)


def _clean(text: str) -> str:
    return unicodedata.normalize("NFC", _SPACES.sub(" ", text).strip())


def _span(attrs: dict, name: str) -> int:
    try:
        return max(1, min(int(attrs.get(name) or 1), 100))
    except ValueError:
        return 1


_ROLE_NAME = re.compile(r"^[a-z_]{1,40}$")
_FONT_NAME = re.compile(r"^[a-z0-9_\-]{1,60}$")
_LABEL_NAME = re.compile(r"^[a-z][a-z\-]{0,40}$")


def _bbox(attrs: dict) -> list[int] | None:
    """data-bbox="x0 y0 x1 y1" (thang 0-1000) -> [x0, y0, x1, y1]; sai dạng thì None."""
    try:
        box = [int(round(float(v))) for v in (attrs.get("data-bbox") or "").replace(",", " ").split()]
    except ValueError:
        return None
    if len(box) != 4 or box[2] <= box[0] or box[3] <= box[1]:
        return None
    return [max(0, min(1000, v)) for v in box]


def _size(attrs: dict) -> float | None:
    try:
        size = float(attrs.get("data-size") or "")
    except ValueError:
        return None
    return round(size, 1) if 4 <= size <= 72 else None


def _meta(attrs: dict) -> dict:
    """Thông tin khối đọc từ thuộc tính: vị trí, phông, cỡ chữ, vai trò (chỉ nhận giá trị đúng dạng)."""
    font = (attrs.get("data-font") or "").lower()
    role = (attrs.get("data-role") or "").lower()
    label = (attrs.get("data-label") or "").strip().lower()
    return {"align": _align(attrs), "bbox": _bbox(attrs), "size": _size(attrs),
            "font": font if _FONT_NAME.match(font) else None, "role": role if _ROLE_NAME.match(role) else "",
            "label": label if _LABEL_NAME.match(label) else None}


def _align(attrs: dict) -> str | None:
    """Căn lề từ thuộc tính align hoặc style="text-align: ..."; căn trái (mặc định) trả None."""
    value = (attrs.get("align") or "").lower()
    found = _TEXT_ALIGN.search(attrs.get("style") or "")
    if found:
        value = found.group(1).lower()
    return _ALIGNS.get(value)


def fmt_of(kinds) -> str:
    """Tập kiểu -> chuỗi kiểu theo thứ tự cố định ("b+i")."""
    return "+".join(k for k in _ORDER if k in kinds)


# Dòng có định dạng: chuỗi + mảng kiểu từng ký tự


def drop_kind(marks: list, kind: str) -> list:
    """Bỏ một kiểu khỏi marks (vd đậm trong tiêu đề: tiêu đề vốn đã đậm)."""
    out = []
    for start, end, k in marks or []:
        rest = "+".join(x for x in k.split("+") if x != kind)
        if rest:
            out.append([start, end, rest])
    return out


def _runs(fmts: list[str]) -> list[list]:
    """Mảng kiểu từng ký tự -> marks [[đầu, cuối, kiểu]] (bỏ đoạn không định dạng)."""
    marks, start = [], 0
    for i in range(1, len(fmts) + 1):
        if i == len(fmts) or fmts[i] != fmts[start]:
            if fmts[start]:
                marks.append([start, i, fmts[start]])
            start = i
    return marks


def _char_fmts(text: str, marks: list | None) -> list[str]:
    fmts = [""] * len(text)
    for start, end, kind in marks or []:
        for k in range(max(0, start), min(end, len(text))):
            fmts[k] = kind
    return fmts


def remap_marks(old: str, new: str, marks: list | None) -> list:
    """Chuyển định dạng của dòng cũ sang dòng mới (đã sửa chính tả / đổi mã) theo căn chỉnh ký tự."""
    if not marks:
        return []
    if old == new:
        return marks
    src = _char_fmts(old, marks)
    out = [""] * len(new)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if op == "equal":
            out[j1:j2] = src[i1:i2]
        elif op == "replace":
            for k in range(j1, j2):
                out[k] = src[min(i1 + (k - j1) * (i2 - i1) // (j2 - j1), i2 - 1)]
        elif op == "insert":
            # Chữ chèn thêm thuộc về từ đứng trước (nếu có), không thì từ đứng sau
            if i1 > 0 and not old[i1 - 1].isspace():
                kind = src[i1 - 1]
            elif i1 < len(old):
                kind = src[i1]
            else:
                kind = ""
            out[j1:j2] = [kind] * (j2 - j1)
    return _runs(out)


def segments_to_lines(segs: list[tuple], split: bool = True) -> list[tuple[str, list]]:
    """Các đoạn (chữ, kiểu) -> các dòng (chữ đã gọn khoảng trắng, marks); split=False gộp thành một dòng."""
    return [(t, m) for t, m, _ in segments_to_lines_roles(segs, split)]


def segments_to_lines_roles(segs: list[tuple], split: bool = True) -> list[tuple[str, list, list]]:
    """Các đoạn (chữ, kiểu[, vai trò]) -> các dòng (chữ, marks, roles)."""
    lines: list[tuple[list[str], list[str], list[str]]] = [([], [], [])]
    for seg in segs:
        text, kind, role = seg[0], seg[1], (seg[2] if len(seg) > 2 else "")
        for ch in text:
            if ch == "\n":
                if split:
                    lines.append(([], [], []))
                    continue
                ch = " "
            lines[-1][0].append(ch)
            lines[-1][1].append(kind)
            lines[-1][2].append(role)
    out = []
    for chars, kinds, roles in lines:
        text, fmts, rls = [], [], []
        for ch, kind, role in zip(chars, kinds, roles):
            if ch in _SPACE_CHARS:
                if not text or text[-1] == " ":
                    continue
                ch = " "
            text.append(ch)
            fmts.append(kind)
            rls.append(role)
        while text and text[-1] == " ":
            text.pop()
            fmts.pop()
            rls.pop()
        s = "".join(text)
        marks, role_runs = _runs(fmts), _runs(rls)
        norm = unicodedata.normalize("NFC", s)
        if norm != s:
            marks, role_runs = remap_marks(s, norm, marks), remap_marks(s, norm, role_runs)
        if norm:
            out.append((norm, marks, role_runs))
    return out


def map_text(text: str, marks: list | None, fn) -> tuple[str, list]:
    """Áp fn (vd đổi phông TCVN3 / VNI) cho từng đoạn cùng kiểu, giữ định dạng."""
    if not marks:
        return fn(text), []
    fmts = _char_fmts(text, marks)
    pieces, start = [], 0
    for i in range(1, len(text) + 1):
        if i == len(text) or fmts[i] != fmts[start]:
            pieces.append((fn(text[start:i]), fmts[start]))
            start = i
    new = "".join(p for p, _ in pieces)
    return new, _runs([k for p, kind in pieces for k in [kind] * len(p)])


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.stack: list[str] = []
        self.metas: list[dict] = []   # thông tin từng thẻ trong stack (căn lề, bbox, phông, vai trò)
        self.skip_at = 0          # độ sâu stack khi vào khối Figure / Image (0 = không bỏ)
        self.buf: list[tuple[str, str, str]] = []   # chữ đang gom ngoài bảng: (chữ, kiểu, vai trò)
        self.buf_info: dict = {}  # căn lề / bbox / phông của khối đang gom
        self.tag = "p"            # thẻ khối của buf
        self.lists: list[dict] = []
        self.table: dict | None = None
        self.nested = 0           # bảng lồng trong bảng: lấy chữ, bỏ cấu trúc
        self.cell: dict | None = None
        self.image: dict | None = None   # khối ảnh đang đọc (div Image / Figure)

    def _kind(self) -> str:
        return fmt_of({_INLINE[t] for t in self.stack if t in _INLINE})

    def _nearest(self, key: str):
        return next((m[key] for m in reversed(self.metas) if m[key]), None)

    def _current_align(self) -> str | None:
        return self._nearest("align")

    def _info(self) -> dict:
        """bbox / phông / cỡ chữ của khối tại vị trí hiện tại (thẻ gần nhất có thông tin đó)."""
        return {k: v for k in ("bbox", "font", "size", "label") if (v := self._nearest(k)) is not None}

    def _role(self) -> str:
        return self._nearest("role") or ""

    # Gom chữ

    def _flush(self) -> None:
        lines = segments_to_lines_roles(self.buf)
        info, self.buf, self.buf_info = self.buf_info, [], {}
        if not lines:
            return
        if self.lists:
            level = len(self.lists) - 1
            for text, marks, roles in lines:
                item = {"text": text, "level": level}
                if marks:
                    item["marks"] = marks
                if roles:
                    item["roles"] = roles
                self.lists[0]["items"].append(item)
            return
        if self.tag in _HEADINGS:
            lines = [(t, drop_kind(m, "b"), r) for t, m, r in lines]
        block = {"type": "text", "tag": self.tag, "lines": [t for t, _, _ in lines]}
        if any(m for _, m, _ in lines):
            block["marks"] = [m for _, m, _ in lines]
        if any(r for _, _, r in lines):
            block["roles"] = [r for _, _, r in lines]
        if info.get("align"):
            block["align"] = info["align"]
        block.update({k: v for k, v in info.items() if k != "align"})
        self.blocks.append(block)

    def handle_data(self, data: str) -> None:
        if self.skip_at:
            return
        kind, role = self._kind(), self._role()
        if self.table is not None:
            if self.cell is not None:
                if not self.cell.get("align") and data.strip():
                    self.cell["align"] = self._current_align()
                self.cell["segs"].append((data, kind, role))
            elif self.table.get("in_caption"):
                self.table["caption_segs"].append((data, kind, role))
            return
        if not self.buf and data.strip():
            self.buf_info = {"align": self._current_align(), **self._info()}
        self.buf.append((data, kind, role))

    # Thẻ

    def handle_starttag(self, tag: str, attrs_list) -> None:
        attrs = dict(attrs_list)
        if tag == "img":
            self._img(attrs)
            return
        if tag in ("br", "input", "hr", "meta"):
            self._void(tag)
            return
        self.stack.append(tag)
        meta = _meta(attrs)
        if tag != "span":
            meta["role"] = ""     # vai trò chỉ đọc từ <span data-role>
        self.metas.append(meta)
        if self.skip_at:
            return
        if tag in ("script", "style", "head", "title") or (
                tag == "div" and (attrs.get("data-label") or "").lower() in _SKIP_LABELS):
            self._flush()
            self.skip_at = len(self.stack)
            if tag == "div" and self.table is None:
                label = (attrs.get("data-label") or "").lower()
                self.image = {"type": "image", "bbox": _bbox(attrs), "label": label, "alt": ""}
            return
        if self.table is not None:
            self._table_start(tag, attrs)
            return
        if tag == "table":
            self._flush()
            self.table = {"type": "table", "caption_segs": [], "rows": [], "info": self._info()}
        elif tag in ("ul", "ol"):
            self._flush()
            self.lists.append({"type": "list", "ordered": tag == "ol", "items": [], **self._info()})
        elif tag == "li" or tag in _TEXT_BLOCKS:
            self._flush()
            if tag in _HEADINGS or tag == "pre":
                self.tag = tag
            elif tag != "div":
                self.tag = "p"

    def _img(self, attrs: dict) -> None:
        """<img>: trong khối Image / Figure thì lấy mô tả; đứng riêng (vd chữ ký trong khối Text, hoặc ảnh trong HTML sạch)
        thì thành một khối ảnh. Ảnh trong bảng bị bỏ."""
        alt = _clean(attrs.get("alt") or "")[:300]
        if self.image is not None:
            self.image["alt"] = self.image["alt"] or alt
            self.image["bbox"] = self.image["bbox"] or _bbox(attrs)
            return
        if self.skip_at or self.table is not None:
            return
        box = _bbox(attrs) or self._nearest("bbox")
        src = attrs.get("src") or ""
        if not box and not src:
            return
        self._flush()
        block = {"type": "image", "bbox": box, "alt": alt}
        if src and len(src) <= _MAX_DATA_URI and _DATA_URI.match(src):
            block["src"] = src
        label = (attrs.get("data-label") or "").strip().lower() or "image"
        block["label"] = label if _LABEL_NAME.match(label) else "image"
        self.blocks.append({k: v for k, v in block.items() if v is not None})

    def _void(self, tag: str) -> None:
        if self.skip_at or tag != "br":
            return
        if self.cell is not None:
            self.cell["segs"].append((" ", "", ""))
        elif self.table is None:
            self.buf.append(("\n", "", ""))

    def _table_start(self, tag: str, attrs: dict) -> None:
        t = self.table
        if tag == "table":
            self.nested += 1
        elif self.nested:
            return
        elif tag == "caption":
            t["in_caption"] = True
        elif tag == "tr":
            t["rows"].append([])
        elif tag in ("td", "th"):
            if not t["rows"]:
                t["rows"].append([])
            self.cell = {"segs": [], "th": tag == "th", "colspan": _span(attrs, "colspan"), "rowspan": _span(attrs, "rowspan")}
            t["rows"][-1].append(self.cell)

    def handle_endtag(self, tag: str) -> None:
        if tag not in self.stack:
            return
        while self.stack:
            top = self.stack.pop()
            self._end(top)
            self.metas.pop()
            if top == tag:
                break

    def _end(self, tag: str) -> None:
        if self.skip_at:
            if len(self.stack) < self.skip_at:
                self.skip_at = 0
                if self.image is not None:
                    image, self.image = self.image, None
                    if image["bbox"]:
                        self.blocks.append(image)
            return
        if self.table is not None:
            if tag == "table" and self.nested:
                self.nested -= 1
            elif tag == "table":
                self._table_end()
            elif tag in ("td", "th") and not self.nested:
                self.cell = None
            elif tag == "caption":
                self.table["in_caption"] = False
            return
        if tag in ("ul", "ol"):
            self._flush()
            done = self.lists.pop() if self.lists else None
            if done and not self.lists and done["items"]:
                self.blocks.append(done)
        elif tag == "li" or tag in _TEXT_BLOCKS:
            self._flush()
            self.tag = "p"

    def _table_end(self) -> None:
        t = self.table
        self.table, self.cell = None, None
        rows = []
        for r in t["rows"]:
            if not r:
                continue
            row = []
            for c in r:
                lines = segments_to_lines_roles(c.pop("segs"), split=False)
                text, marks, roles = lines[0] if lines else ("", [], [])
                cell = {"text": text, "th": c["th"], "colspan": c["colspan"], "rowspan": c["rowspan"]}
                if marks:
                    cell["marks"] = marks
                if roles:
                    cell["roles"] = roles
                if c.get("align"):
                    cell["align"] = c["align"]
                row.append(cell)
            rows.append(row)
        if rows:
            caption = segments_to_lines_roles(t["caption_segs"], split=False)
            block = {"type": "table", "caption": caption[0][0] if caption else "", "rows": rows, **t["info"]}
            if caption and caption[0][1]:
                block["caption_marks"] = caption[0][1]
            if caption and caption[0][2]:
                block["caption_roles"] = caption[0][2]
            self.blocks.append(block)

    def close(self) -> None:
        super().close()
        while self.stack:
            self.handle_endtag(self.stack[-1])
        if self.table is not None:
            self._table_end()
        self._flush()
        while self.lists:
            done = self.lists.pop()
            if not self.lists and done["items"]:
                self.blocks.append(done)


def parse_layout(page_html: str) -> list[dict]:
    """HTML của Chandra -> danh sách khối (dict, lưu được dạng JSON)."""
    parser = _Parser()
    parser.feed(page_html or "")
    parser.close()
    return parser.blocks


def _textual(blocks: list[dict]) -> list[dict]:
    """Các khối có chữ (bỏ khối ảnh)."""
    return [b for b in blocks if b["type"] != "image"]


def _block_lines(block: dict) -> list[str]:
    if block["type"] == "image":
        return []
    if block["type"] == "text":
        return list(block["lines"])
    if block["type"] == "list":
        return [it["text"] for it in block["items"]]
    lines = [block["caption"]] if block["caption"] else []
    return lines + [SEP.join(c["text"] for c in row) for row in block["rows"]]


def layout_text(blocks: list[dict]) -> str:
    """Text của trang (để sửa chính tả, tìm kiếm)."""
    return "\n\n".join("\n".join(_block_lines(b)) for b in _textual(blocks))


def map_layout(blocks: list[dict], fn) -> list[dict]:
    """Áp fn cho mọi chữ trong bố cục, giữ định dạng."""
    out = []
    for b in blocks:
        if b["type"] == "image":
            out.append(b)
        elif b["type"] == "text":
            marks = b.get("marks") or [[] for _ in b["lines"]]
            done = [map_text(x, m, fn) for x, m in zip(b["lines"], marks)]
            nb = {**b, "lines": [t for t, _ in done]}
            if "marks" in b:
                nb["marks"] = [m for _, m in done]
            out.append(nb)
        elif b["type"] == "list":
            out.append({**b, "items": [_with_text(it, *map_text(it["text"], it.get("marks"), fn)) for it in b["items"]]})
        else:
            caption, cmarks = map_text(b["caption"], b.get("caption_marks"), fn)
            nb = {**b, "caption": caption, "rows": [[_with_text(c, *map_text(c["text"], c.get("marks"), fn)) for c in r] for r in b["rows"]]}
            if cmarks:
                nb["caption_marks"] = cmarks
            out.append(nb)
    return out


def _with_text(item: dict, text: str, marks: list) -> dict:
    # Vai trò gán theo chữ cũ: chữ đổi thì bỏ (được gán lại sau khi sửa chính tả)
    out = {k: v for k, v in item.items() if k not in ("marks", "roles")}
    out["text"] = text
    if marks:
        out["marks"] = marks
    return out


# Dựng lại HTML


def _esc(text: str) -> str:
    return html.escape(text, quote=False)


def _retext(item: dict, text: str) -> dict:
    """Thay chữ của mục / ô, chuyển định dạng sang chữ mới."""
    return _with_text(item, text, remap_marks(item["text"], text, item.get("marks")))


def _apply(blocks: list[dict], text: str) -> list[dict]:
    """Đặt chữ đã sửa chính tả vào bố cục; số dòng lệch thì giữ chữ gốc."""
    lines = text.split("\n")
    if len(lines) != len(layout_text(blocks).split("\n")):
        log.warning("corrected text does not match the page layout; table HTML keeps the original text")
        return blocks
    out, pos = [], 0
    for block in blocks:
        if block["type"] == "image":
            out.append(block)
            continue
        n = len(_block_lines(block))
        got, pos = lines[pos : pos + n], pos + n + 1
        if block["type"] == "text":
            nb = {k: v for k, v in block.items() if k != "roles"}
            nb["lines"] = got
            if block.get("marks"):
                nb["marks"] = [remap_marks(o, t, m) for o, t, m in zip(block["lines"], got, block["marks"])]
            out.append(nb)
        elif block["type"] == "list":
            out.append({**block, "items": [_retext(it, t) for it, t in zip(block["items"], got)]})
        else:
            nb = dict(block)
            if block["caption"]:
                caption = got.pop(0)
                nb["caption"] = caption
                if block.get("caption_marks"):
                    nb["caption_marks"] = remap_marks(block["caption"], caption, block["caption_marks"])
            rows = []
            for row, line in zip(block["rows"], got):
                cells = [c.strip() for c in line.split("|")]
                if len(cells) != len(row):
                    cells = [c["text"] for c in row]
                rows.append([_retext(c, t) for c, t in zip(row, cells)])
            nb["rows"] = rows
            out.append(nb)
    return out


def apply_text(blocks: list[dict], text: str) -> list[dict]:
    """Bố cục với chữ đã sửa chính tả (giữ định dạng); số dòng lệch thì giữ chữ gốc."""
    return _apply(blocks, text)


def _fmt_html(text: str, kind: str) -> str:
    tags = [k for k in kind.split("+") if k in _ORDER] if kind else []
    return "".join(f"<{t}>" for t in tags) + _esc(text) + "".join(f"</{t}>" for t in reversed(tags))


def rich_html(text: str, marks: list | None, roles: list | None = None) -> str:
    """Chữ đã escape kèm thẻ định dạng (<b>, <i>, <u>, <sup>, <sub>) và vai trò (<span data-role>)."""
    if not marks and not roles:
        return _esc(text)
    fmts, rls = _char_fmts(text, marks), _char_fmts(text, roles)
    parts, start = [], 0
    for i in range(1, len(text) + 1):
        if i < len(text) and fmts[i] == fmts[start] and rls[i] == rls[start]:
            continue
        piece = _fmt_html(text[start:i], fmts[start])
        role = rls[start]
        parts.append(f'<span data-role="{role}">{piece}</span>' if role and _ROLE_NAME.match(role) else piece)
        start = i
    return "".join(parts)


def _attrs(block: dict, align: str | None = None) -> str:
    """Thuộc tính của khối trong HTML sạch: căn lề, vị trí, phông, cỡ chữ."""
    out = _style(align)
    box = block.get("bbox")
    if isinstance(box, list) and len(box) == 4:
        out += ' data-bbox="%s"' % " ".join(str(int(v)) for v in box)
    font = block.get("font")
    if isinstance(font, str) and _FONT_NAME.match(font):
        out += f' data-font="{font}"'
    size = block.get("size")
    if isinstance(size, (int, float)) and 4 <= size <= 72:
        out += f' data-size="{round(float(size), 1):g}"'
    label = block.get("label")
    # Nhãn "text" (đa số khối) không ghi để HTML gọn; nhãn khác (table, list-group, page-header...) dùng khi xuất file
    if isinstance(label, str) and label != "text" and _LABEL_NAME.match(label):
        out += f' data-label="{label}"'
    return out


def _style(align: str | None) -> str:
    return f' style="text-align:{align}"' if align in _ALIGNS else ""


def _list_html(block: dict) -> str:
    tag = "ol" if block["ordered"] else "ul"
    parts, depth = [], -1
    for it in block["items"]:
        level = max(0, it["level"])
        if level > depth:
            # Danh sách con nằm trong mục đang mở; thẻ ngoài cùng mang thông tin khối
            parts.append((f"<{tag}{_attrs(block)}>" if depth < 0 else f"<{tag}>") + f"<{tag}>" * (level - depth - 1))
        else:
            parts.append("</li>")
            while depth > level:
                parts.append(f"</{tag}></li>")
                depth -= 1
        parts.append(f"<li>{rich_html(it['text'], it.get('marks'), it.get('roles'))}")
        depth = level
    parts.append("</li>")
    while depth > 0:
        parts.append(f"</{tag}></li>")
        depth -= 1
    parts.append(f"</{tag}>")
    return "".join(parts)


def _table_html(block: dict) -> str:
    parts = [f'<table border="1"{_attrs(block)}>']
    if block["caption"]:
        parts.append(f"<caption>{rich_html(block['caption'], block.get('caption_marks'), block.get('caption_roles'))}</caption>")
    for row in block["rows"]:
        cells = []
        for c in row:
            tag = "th" if c["th"] else "td"
            span = (f' colspan="{c["colspan"]}"' if c["colspan"] > 1 else "") +                    (f' rowspan="{c["rowspan"]}"' if c["rowspan"] > 1 else "")
            cells.append(f"<{tag}{span}{_style(c.get('align'))}>{rich_html(c['text'], c.get('marks'), c.get('roles'))}</{tag}>")
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


def _image_html(block: dict) -> str:
    """Khối ảnh: <img> với vị trí, mô tả và ảnh cắt (nếu có)."""
    out = "<img" + _attrs(block)
    out += f' alt="{html.escape(block.get("alt") or "", quote=True)}"'
    src = block.get("src") or ""
    if src and len(src) <= _MAX_DATA_URI and _DATA_URI.match(src):
        out += f' src="{src}"'
    return out + ">"


def blocks_html(blocks: list[dict]) -> str:
    """HTML sạch từ bố cục (chỉ thẻ do backend tạo, chữ đã escape)."""
    out = []
    for b in blocks:
        if b["type"] == "image":
            out.append(_image_html(b))
        elif b["type"] == "table":
            out.append(_table_html(b))
        elif b["type"] == "list":
            out.append(_list_html(b))
        else:
            tag = b["tag"]
            marks = b.get("marks") or [None] * len(b["lines"])
            roles = b.get("roles") or [None] * len(b["lines"])
            out.append(f"<{tag}{_attrs(b, b.get('align'))}>"
                       + "<br>".join(rich_html(x, m, r) for x, m, r in zip(b["lines"], marks, roles)) + f"</{tag}>")
    return "\n".join(out)


def layout_html(blocks: list[dict], text: str | None = None) -> str:
    """HTML sạch của trang; text = chữ đã sửa chính tả (đặt lại vào bố cục, giữ định dạng)."""
    if text is not None:
        blocks = _apply(blocks, text)
    return blocks_html(blocks)


def text_html(text: str) -> str:
    """HTML cho trang không có bố cục (Word, txt, lớp chữ PDF): mỗi đoạn một <p>."""
    paragraphs = [p for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return "\n".join("<p>" + "<br>".join(_esc(x.strip()) for x in p.split("\n") if x.strip()) + "</p>" for p in paragraphs)
