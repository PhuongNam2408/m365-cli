# textstats — thống kê văn bản tiếng Việt

Thư viện nhỏ (Python 3, chỉ thư viện chuẩn) dùng để thử nghiệm quy trình phát triển với m365-cli.

- `textstats.py`: các hàm thống kê (`normalize`, `word_count`, `char_freq`, `longest_word`).
- `tests/`: kiểm thử bằng `unittest`.

Chạy kiểm thử:

```
python -m unittest discover -s tests -v
```

Quy ước: hàm thuần (không đọc/ghi file), có docstring tiếng Việt, mỗi hàm mới phải có test.
