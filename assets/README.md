# Thay Tư Liệu Riêng Của Shop

## 1. Thay giọng đọc (`assets/voice_samples/`)
- Thả **1 file `.wav` sạch** (dài 10–30 giây, không nhạc nền, ít tiếng ồn) vào thư mục `assets/voice_samples/`.
- Khởi động lại `.\scripts\start-stage1.ps1` → server `VieNeu-TTS` sẽ **tự động phát hiện và clone** file `.wav` đầu tiên (theo tên A→Z).
- Nếu muốn dùng giọng có sẵn khác (không thả `.wav`), đặt biến môi trường `VIENEU_DEFAULT_VOICE` (ví dụ `"Mai Anh"`, `"Thùy Dung"`, `"Hải Đăng"`, `"Ngọc Huyền"`, `"Ngọc Trân"`). Xem toàn bộ danh sách tại `http://127.0.0.1:8080/voices`.

## 2. Thay video mặt MC (`assets/host_video/`)
- Quay 1 video **30–60 giây** (1080p hoặc 720p, **25 fps**, ánh sáng đều, mặt nhìn thẳng, không che miệng bằng tay, có thể gật đầu/cười nhẹ).
- Đặt tên ví dụ `shop_mc.mp4` trong `assets/host_video/`.
- Chạy 1 lệnh duy nhất để chuẩn hóa 25fps và tạo dữ liệu khuôn mặt (pre-bake, chỉ làm 1 lần):
  ```powershell
  .\scripts\rebuild-avatar.ps1 -Video ".\assets\host_video\shop_mc.mp4"
  ```
- Khởi động lại `.\scripts\start-stage1.ps1` là xong!
