"""sk04: textstats.reading_time(text, wpm=200) — ceil(words / wpm), 0 for blank text, ValueError for wpm <= 0."""
import _check_common as c

reading_time, = c.need("textstats", "reading_time")
for text, kw, want in (("", {}, 0), ("   ", {}, 0), ("một hai ba", {}, 1), (" ".join(["từ"] * 200), {}, 1),
                       (" ".join(["từ"] * 201), {}, 2), ("a b c d", {"wpm": 2}, 2), ("a b c d e", {"wpm": 2}, 3)):
    c.eq(c.call(reading_time, text, **kw), want, f"reading_time({text[:20]!r}, {kw})")
c.eq(c.call(reading_time, "a b c d e", 2), 3, "reading_time(..., 2) (wpm theo vị trí)")
c.raises(ValueError, lambda: reading_time("a", wpm=0), "reading_time('a', wpm=0)")
c.raises(ValueError, lambda: reading_time("a", wpm=-5), "reading_time('a', wpm=-5)")
c.finish("reading_time")
