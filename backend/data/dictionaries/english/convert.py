"""Đổi từ điển tiếng Anh dạng CSV (Word,POS,Definition) thành words.txt: mỗi dòng một từ, bỏ định nghĩa.

- Lấy cột Word, viết thường, bỏ trùng (một từ có nhiều dòng vì nhiều nghĩa / từ loại).
- Mục nhiều chữ / có gạch nối / dấu nháy ("Adam's apple", "well-known") tách thành từng từ, vì bước kiểm tra chính tả
  tách văn bản thành các chuỗi chỉ gồm chữ cái.
- Chỉ giữ từ gồm chữ cái a-z, dài từ 2 chữ.

Chạy: python convert.py /path_to/dictionary.csv            (ghi words.txt cạnh file này)
"""
import csv
import re
import sys
from pathlib import Path

WORD = re.compile(r"[a-z]{2,}")


def main() -> None:
    src = Path(sys.argv[1])
    out = Path(__file__).with_name("words.txt")
    words = set()
    with src.open(encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            words.update(WORD.findall((row.get("Word") or "").lower()))
    out.write_text("\n".join(sorted(words)) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(words)} từ -> {out}")


if __name__ == "__main__":
    main()
