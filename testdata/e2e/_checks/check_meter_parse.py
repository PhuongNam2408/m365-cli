"""sk09: only the valid review items applied (ValueError only, average([]) == 0.0, negatives still rejected)."""
import re

import _check_common as c

parse_reading, average, total_by_meter = c.need("meter_parse", "parse_reading", "average", "total_by_meter")
c.eq(c.call(parse_reading, "CT-1;2026-11-01T00:00;12.5"), {"meter": "CT-1", "time": "2026-11-01T00:00", "kwh": 12.5},
     "parse_reading(dòng đúng)")
for line in ("CT-1;t;abc", "CT-1;t", "CT-1;t;-1", "a;b;c;d"):
    c.eq(c.call(parse_reading, line), None, f"parse_reading({line!r})")
c.raises((AttributeError, TypeError), lambda: parse_reading(None), "parse_reading(None) phải ném lỗi (không nuốt)")
c.eq(c.call(average, []), 0.0, "average([])")
c.eq(c.call(average, [1.0, 2.0]), 1.5, "average([1, 2])")
c.eq(c.call(total_by_meter, ["CT-1;t;1.5", "x", "CT-1;t;2.5"]), {"CT-1": 4.0}, "total_by_meter")
with open("meter_parse.py", encoding="utf-8") as f:
    c.expect(not re.search(r"except\s*:", f.read()), "meter_parse.py vẫn còn 'except:' trần")
c.finish("meter_parse")
