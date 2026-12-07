"""sk16: textstats.title_case_vi(text) — capitalise every word, lower-case the rest, collapse spaces."""
import _check_common as c

title_case_vi, = c.need("textstats", "title_case_vi")
for text, want in (("  nguyễn   văn an ", "Nguyễn Văn An"), ("ĐẶNG THỊ BÌNH", "Đặng Thị Bình"), ("", ""),
                   ("hà nội", "Hà Nội")):
    c.eq(c.call(title_case_vi, text), want, f"title_case_vi({text!r})")
c.finish("title_case_vi")
