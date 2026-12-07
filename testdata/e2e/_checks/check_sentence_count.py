"""sk20: textstats.sentence_count(text) for Vietnamese text (rules in the request)."""
import _check_common as c

sentence_count, = c.need("textstats", "sentence_count")
for text, want in (("", 0), ("   ", 0), ("Xin chào.", 1), ("Xin chào. Bạn khỏe không? Tôi khỏe!", 3),
                   ("Chờ đã... Được rồi", 2), ("Chờ đã… Được rồi.", 2), ("Thật sao?! Ừ.", 2), ("Một câu không dấu", 1)):
    c.eq(c.call(sentence_count, text), want, f"sentence_count({text!r})")
c.finish("sentence_count")
