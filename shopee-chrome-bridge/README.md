# Alpha Books — Shopee Live Bridge (Chrome Extension v1.1)

Tiện ích Chrome chạy **nội bộ trên máy của bạn** để:
1. Đọc bình luận mới theo thời gian thực trên tab Shopee Live / Kênh Người Bán (`banhang.shopee.vn`, `creator.shopee.vn`, `live.shopee.vn`) mà bạn đã tự đăng nhập.
2. Đọc danh sách sản phẩm trong **Giỏ hàng Live**, giá gốc, giá sale, tình trạng hết hàng và sản phẩm đang ghim rồi đẩy về Brain cục bộ (`http://127.0.0.1:8090`).

## Cài đặt trong 30 giây
1. Mở Chrome/Cốc Cốc/Edge, gõ vào thanh địa chỉ: `chrome://extensions`
2. Bật công tắc **Chế độ dành cho nhà phát triển (Developer mode)** ở góc trên bên phải.
3. Bấm **Tải tiện ích đã giải nén (Load unpacked)** → chọn đúng thư mục **`shopee-chrome-bridge`** bên trong thư mục dự án `Shopee Vid AI`.
4. Mở trang quản lý Shopee Live, bấm vào biểu tượng tiện ích → bấm **Lưu & Kiểm tra kết nối** và **Đồng bộ Giỏ hàng Live ngay**.

> **An toàn:** Tiện ích không đọc mật khẩu, không gửi dữ liệu ra máy chủ bên ngoài (chỉ gọi `127.0.0.1:8090`) và không vượt CAPTCHA.
