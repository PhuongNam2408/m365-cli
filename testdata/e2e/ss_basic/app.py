"""Đọc chỉ số công tơ (mỗi dòng: <mã công tơ> <kWh>) và in tổng điện năng."""
import sys


def tong_dien_nang(lines):
    tong = 0.0
    for line in lines:
        parts = line.split()
        if len(parts) == 2:
            tong += float(parts[1])
    return tong


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print("Cách dùng: python app.py <tệp chỉ số>")
        return 2
    with open(argv[0], encoding="utf-8") as f:
        print(f"Tổng điện năng: {tong_dien_nang(f):.3f} kWh")
    return 0


if __name__ == "__main__":
    sys.exit(main())
