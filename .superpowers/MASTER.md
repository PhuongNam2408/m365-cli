# MASTER — kế hoạch làm việc đêm 2026-12-06 (đọc file này đầu tiên khi tự dậy)

Người dùng: Phương Nam. Yêu cầu: test copilot-cli THẬT KỸ với Copilot thật, sửa mọi bug CLI tìm ra.
Quy tắc người dùng đặt: KHÔNG bỏ dở việc này để chạy việc khác; test TẤT CẢ case từ đầu đến cuối; dùng
superpowers (subagent-driven-development) để implement; trả lời tiếng Việt.

## Thứ tự công việc (làm tuần tự, cập nhật trạng thái ngay tại đây)
1. [ ] Plan v2 (docs + coding scale) — SDD ledger: `.superpowers/sdd/2026-12-06-docs-and-coding-scale/progress.md`
       Task 1 ✅, Task 2 ✅, Task 3 (đang chạy), Task 4, Task 5, rồi final review.
2. [ ] E2E thật kịch bản gốc: (a) bootloader W25Q trên W25Q_Test_Lib, (b) 10 câu hỏi tài liệu TIS.
3. [ ] 20 test case RouterOS → GD32+LTE (project `gd32f303_xjob`, đã có quyền: C:\Users\Admin\NamNP33\GD32_Workspace\gd32f303_xjob).
       Tài liệu 20 chủ đề RouterOS tải bằng curl (device_bash) vào `M365_Github_Copilot_CLI_DIY\testdata\routeros_docs`.
       Mỗi case: CLI đọc tài liệu chủ đề → thiết kế kiến trúc + viết tài liệu → code cho GD32+LTE → build thật bằng arm-none-eabi-gcc (container) → nếu kém thì sửa CLI.
4. [ ] 20 test case port GD32 lên Zephyr (W25Q32, LTE module, ...). Zephyr clone ở `/home/claude/zephyrproject-rtos/zephyr`.
       Verify bằng `west build` thật (ZEPHYR_TOOLCHAIN_VARIANT=gnuarmemb, arm-none-eabi-gcc 13.2 có sẵn) + native_sim khi chạy được.
5. [ ] Báo cáo `docs/test-report.md` + chép CLI bản cuối vào C:\Users\Admin\NamNP33\M365_Github_Copilot_CLI_DIY (device_commit_files).

## Hạ tầng test thật
- Copilot thật: trình duyệt tích hợp (tab `seed`, đã đăng nhập, model Opus 5.5). Runbook relay: `.superpowers/sdd/2026-12-06-docs-and-coding-scale/e2e-runbook.md`; harness JS: `.../harness.js`.
- Subagent dùng được công cụ trình duyệt (đã thử). Copilot có thể throttle (~100 lượt rồi chặn ~1 giờ) → giãn nhịp.
- Dữ liệu: `/home/claude/data/W25Q_Test_Lib`, `/home/claude/data/tis_doc_2025_04` (bản sao từ máy anh).

## Giới hạn sử dụng Claude
Phiên 5 giờ của người dùng reset 16:30 (Asia/Bangkok) ngày 06/12. Đã đặt tin nhắn tự dậy (send_later). Khi tự dậy:
đọc file này + ledger + `git -C /home/claude/copilot-cli log --oneline`, làm tiếp đúng mục đang dở.
