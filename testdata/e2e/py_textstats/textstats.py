"""Thống kê văn bản tiếng Việt đơn giản (thư viện mẫu cho kiểm thử m365-cli)."""
import re
import unicodedata

MAX_WORD_LEN = 40
_WORD_RE = re.compile(r"\S+")


def normalize(text):
    """Chuẩn hóa Unicode NFC và thay mọi khoảng trắng liên tiếp bằng một dấu cách."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def word_count(text):
    """Số từ (chuỗi ký tự không chứa khoảng trắng) trong text."""
    return len(_WORD_RE.findall(text))


def char_freq(text):
    """Tần suất ký tự (không phân biệt hoa thường, bỏ khoảng trắng), dạng {ký tự: số lần}."""
    freq = {}
    for ch in normalize(text).lower():
        if ch.isspace():
            continue
        freq[ch] = freq.get(ch, 0) + 1
    return freq


def longest_word(text):
    """Từ dài nhất (bỏ qua từ dài hơn MAX_WORD_LEN ký tự); chuỗi rỗng nếu không có từ nào."""
    words = [w for w in _WORD_RE.findall(text) if len(w) <= MAX_WORD_LEN]
    return max(words, key=len) if words else ""
