"""sk06: textstats.word_count does not count tokens without any letter or digit."""
import _check_common as c

word_count, = c.need("textstats", "word_count")
for text, want in (("Xin chào — thế giới ... !!", 4), ("a. 3 v2 -", 3), ("", 0), ("— ... !!", 0),
                   ("Công tơ điện tử ba pha", 6), ("   ", 0)):
    c.eq(c.call(word_count, text), want, f"word_count({text!r})")
c.finish("word_count")
