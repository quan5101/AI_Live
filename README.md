# Shopee Vid AI — Alpha Books AI Livestream Studio

Hệ thống MC Livestream AI chạy cục bộ (Windows) cho **Nhà sách Alpha Books**:
- **Hình ảnh MC nhép môi thời gian thực** (LiveTalking + MuseTalk 1.5, Kho 10 clip chuyển động tự đảo mượt).
- **Giọng đọc tiếng Việt (6 hãng tùy chọn):** **VieNeu-TTS** (local 0đ + Clone giọng), **Edge-TTS** (Microsoft Neural 0đ), **ElevenLabs** (nữ miền Bắc), **MiniMax Speech** (`speech-02-turbo`/`hd`/`2.5`), **Vbee AIVoice**, và **OpenAI-Compatible TTS** (`gpt-4o-mini-tts` / Relay). Toàn bộ tự chuẩn hóa `16 kHz -14 LUFS`, Dynamic Emotion TTS, tự lùi về VieNeu nếu API lỗi.
- **Bộ não AI (5 hãng chính thống + Relay + MCP Server):** Hỗ trợ gắn trực tiếp **DeepSeek**, **Google Gemini**, **OpenAI**, **Anthropic Claude** (`claude-haiku-4-5`/`sonnet`) hoặc API Relay tùy chỉnh; đồng thời tích hợp **MCP Server chuẩn JSON-RPC 2.0** (`stdio` & `http://127.0.0.1:8090/mcp`, 10 công cụ điều khiển phiên live từ Claude Desktop / Gemini CLI / ChatGPT / Cursor).
- **Kết nối gian hàng Shopee & TikTok** (Tiện ích Chrome đọc bình luận & Giỏ Live + cổng Shopee Open Platform API v2 + TikTokLive).
- **Tự đọc thông số máy & tối ưu cấu hình** (tự chỉnh `batch_size`, `fps`, số clip MC theo đúng GPU/VRAM/RAM máy đang chạy).

---

## 1. Yêu cầu trên máy mới (Windows 10/11 64-bit)

- **Kiểm tra nhanh trước khi tải về:** Gửi riêng file **`KiemTraCauHinhAILive.exe`** *(~40 KB, không cần cài Python)* cho máy kia bấm đúp để chấm điểm GPU/VRAM/RAM/ổ đĩa/công cụ phụ và copy báo cáo ngay.
- **Bắt buộc:** Python **3.10 – 3.12** (khuyến nghị **Python 3.12**, tick *Add python.exe to PATH*), **Git**, **FFmpeg**, **OBS Studio**.
- **GPU khuyến nghị:** Card NVIDIA hỗ trợ CUDA:
  - **Máy mạnh (RTX ≥ 12GB VRAM, RAM ≥ 24GB):** Tự bật `batch_size=16`, `25fps`, trọn **10/10 clip** cử chỉ MC.
  - **Máy trung (NVIDIA 8GB VRAM, RAM ≥ 16GB):** Tự bật `batch_size=8`, `25fps`, **6 clip** chủ lực.
  - **Máy phổ thông (NVIDIA 4–6GB VRAM):** Tự bật `batch_size=4`, `20fps`, **3 clip** nhẹ.
  - **Máy không có GPU NVIDIA (< 4GB VRAM):** Tự cảnh báo chỉ chạy chế độ **Brain + Giọng nói + OBS Overlay** (không bật nhép miệng real-time).

---

## 2. Cài đặt trên máy mới (3 bước)

1. **Tải dự án về máy:**
   ```powershell
   git clone https://github.com/quan5101/AI_Live.git "Shopee Vid AI"
   cd "Shopee Vid AI"
   ```
2. **Bấm đúp `CAI_DAT_LAN_DAU.bat`** *(lần đầu mất ~12–20 phút tùy mạng)*:
   - Tự quét cấu hình máy (GPU/VRAM/RAM/CPU) và lưu mức tối ưu vào `livetalking/config.yaml` + `livetalking/motion_pool.json`.
   - Tự tải `mediamtx.exe` và ~3,8 GB model MuseTalk 1.5 từ HuggingFace.
   - Tự tạo 3 môi trường Python sạch (`brain/.venv`, `tts-server/.venv`, `livetalking/.venv`) theo đúng bản CUDA của máy.
   - Tự dựng sẵn (pre-bake) đúng số clip MC (3 / 6 / 10 clip) phù hợp sức máy và tạo shortcut **Alpha Books AI Live** ngoài Desktop.
3. **Khởi động & Nhập API Key:**
   - Bấm đúp **`AlphaBooksAILive.exe`** (hoặc `LIVE_AI.bat`).
   - Trình duyệt mở bảng điều khiển **`http://127.0.0.1:8090`** → vào **Cài Đặt & Kết Nối → AI API & Hành vi** để dán API Key AI (DeepSeek / Gemini / Relay) và vào **Nhân vật & Giọng** nếu dùng ElevenLabs. *(Để trống key vẫn chạy được 0 đồng bằng FAQ/Cache + VieNeu local)*.

---

## 3. Kết nối OBS Studio (Khung dọc 9:16 cho Shopee / TikTok)

1. Trong OBS: **Cài đặt → Video** đặt `1080×1920`, `25–30 FPS`.
2. Thêm nguồn **Phương tiện (Media Source)** → bỏ tích *Tập tin cục bộ* → nhập **Input**: `rtmp://127.0.0.1:1935/live/livestream`.
3. Thêm nguồn **Trình duyệt (Browser Source)** đặt trên cùng → URL: `http://127.0.0.1:8090/overlay`, kích thước `1080×1920` (thẻ sách Flash Sale + phụ đề + dải ưu đãi trong suốt).

---

## 4. Kết nối Gian hàng Shopee (Bình luận + Giỏ hàng Live + Giá Sale)

- **Cách nhanh (dùng ngay):** Mở `chrome://extensions` → bật *Chế độ nhà phát triển* → *Tải tiện ích đã giải nén* → chọn thư mục **`shopee-chrome-bridge`** → mở tab Kênh Người Bán / Shopee Live đã đăng nhập.
- **Cách chính thống (Shopee Open Platform API v2):** Vào **Cài Đặt & Kết Nối → Kết nối Gian hàng Shopee** điền `Partner ID`, `Partner Key`, `Shop ID` → bấm **Ủy quyền Shop (OAuth)** → bật tự đồng bộ giá sale & tồn kho mỗi 2–3 phút.

---

## 5. Kết nối Web AI trực tiếp để tự sinh kịch bản nói (`llm-web-bridge`)

Nếu muốn tận dụng tài khoản **Gemini Web, ChatGPT Web, Claude Web, DeepSeek Web, Grok, Perplexity** hoặc bất kỳ web AI nào khác (0đ tiền API) để viết kịch bản nói cuốn chiếu cho **Đạo diễn AI**:
1. Mở `chrome://extensions` → bật *Chế độ nhà phát triển* → *Tải tiện ích đã giải nén* → chọn thư mục **`llm-web-bridge`**.
2. Mở tab web AI bạn đã đăng nhập sẵn (ví dụ `gemini.google.com`, `chatgpt.com`, `claude.ai`, `chat.deepseek.com`), bấm biểu tượng tiện ích → **Ghim tab hiện tại làm Đạo diễn AI**.
3. Trong bảng điều khiển `http://127.0.0.1:8090` → **Kho Sách & Đạo Diễn → Đạo diễn AI & Từ cấm** → chọn nguồn **Cầu nối Web AI** rồi lưu. Quá 45 giây web không phản hồi, hệ thống tự lùi về AI API dự phòng / kịch bản mẫu.

---

## 6. Kết nối MCP Server (Điều khiển phiên live từ Claude / Gemini / ChatGPT)

Hệ thống mở sẵn cổng **MCP Server (JSON-RPC 2.0)** gồm **10 công cụ**: xem trạng thái live & phần cứng, tra sách/web sâu, cho MC nói ngay, chạy Review sâu 4 nhịp, ghim Flash Sale, đổi gợi ý đạo diễn, đổi hãng giọng đọc, xem bình luận/thống kê và đẩy giỏ hàng Shopee.
- **Cổng HTTP:** `http://127.0.0.1:8090/mcp` *(tùy chọn bảo vệ bằng Bearer Token trong **Cài Đặt & Kết Nối → AI API & Hành vi**)*.
- **Cổng `stdio` (Claude Desktop / Gemini CLI / Cursor / Antigravity):** Bấm nút **Copy JSON** ngay trong thẻ **Kết Nối MCP Server** trên giao diện web để dán thẳng vào file cấu hình MCP của nền tảng bạn dùng.

---

## 7. Bảo mật

Mọi file bí mật (`.env`, `data/llm_providers.json`, `data/voice_config.json`, `data/shopee_api.json`, `data/mcp_config.json`) và toàn bộ thư mục nặng (`.venv/`, `livetalking/models/`, `livetalking/data/avatars/`, `mediamtx/mediamtx.exe`) đều đã bị chặn trong `.gitignore`. Không bao giờ commit API Key lên Git.
