"""Đọc chỉ số công tơ từ các dòng dạng 'CT-0001;2026-11-03T04:15;1234.567'."""


def parse_reading(line):
    """Một dòng -> {"meter", "time", "kwh"}; None nếu dòng lỗi dữ liệu."""
    try:
        meter_id, ts, value = line.strip().split(";")
        kwh = float(value)
        if kwh < 0:
            return None
        return {"meter": meter_id, "time": ts, "kwh": kwh}
    except:
        return None


def average(values):
    """Trung bình cộng của các chỉ số."""
    return sum(values) / len(values)


def total_by_meter(lines):
    """Tổng kWh theo từng mã công tơ (bỏ qua dòng lỗi)."""
    totals = {}
    for line in lines:
        r = parse_reading(line)
        if r is None:
            continue
        totals[r["meter"]] = totals.get(r["meter"], 0) + r["kwh"]
    return totals
