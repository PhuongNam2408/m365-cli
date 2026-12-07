"""ss29: a Shift-JIS (cp932) + CRLF file edited in place: same encoding, CRLF everywhere, only the value changed."""
import sys

import _check_common as c

ORIGINAL = ["; 電力量計 設定ファイル (meter config)", "[Meter]", "MeterId=JP-0042", "PollIntervalSec=900",
            "; 通信設定", "BaudRate=9600", "Location=東京都港区", ""]
WANT = [x.replace("PollIntervalSec=900", "PollIntervalSec=300") for x in ORIGINAL]
path = sys.argv[1] if len(sys.argv) > 1 else "config/meter_jp.ini"
with open(path, "rb") as f:
    data = f.read()
c.expect(not data.startswith(b"\xef\xbb\xbf"), "file có BOM UTF-8")
try:
    data.decode("utf-8")
    c.FAILS.append("file đã bị đổi sang UTF-8 (phải giữ Shift-JIS)")
except UnicodeDecodeError:
    pass
c.expect(data.count(b"\n") == data.count(b"\r\n") and b"\r\n" in data, "xuống dòng không còn toàn bộ là CRLF")
try:
    lines = data.decode("cp932").split("\r\n")
    c.eq(lines, WANT, "nội dung (chỉ PollIntervalSec đổi thành 300)")
except UnicodeDecodeError as ex:
    c.FAILS.append(f"không đọc được bằng cp932: {ex}")
c.finish("sjis_ini")
