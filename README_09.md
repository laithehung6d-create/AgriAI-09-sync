> Tài liệu lịch sử bản 09 trước khi đồng bộ. Khi triển khai bản này, ưu tiên README_SYNC09.md (mặc định tắt OpenAI và dùng kho ảnh chung).

# 🌿 AgriAI 09 — Bản nâng cấp thử nghiệm

Ngày đóng gói: 16/12/2026. Dựa trên `AgriAI_07_chup_luot_va_goi_y_nguong.zip` (bản thử 08 đang triển khai). Không xóa hoặc sửa trực tiếp website, repository hay Supabase đang chạy. Không chứa khóa API, mật khẩu hoặc dữ liệu khảo sát thật.

## 1. Cập nhật web an toàn

**Khuyến nghị:** sao lưu bản 08 và dữ liệu trước khi triển khai. Nếu có thể, tạo repo/app 09 riêng để thử; dùng Supabase thử riêng nếu không muốn bản thử đụng tới dữ liệu đang dùng. Nếu sử dụng chính Supabase hiện có, không cho hai phiên bản cùng sửa một lượt ghi nhận. Khi đã kiểm tra 09 ổn, cập nhật repo đang dùng hoặc dừng bản 08. Không xóa bản cũ trong lúc thử.

1. Giải nén ZIP. Mở thư mục `AgriAI_09`.
2. GitHub → repository riêng đang dùng cho AgriAI 08 (hoặc tạo repo `AgriAI-09`) → Add file → Upload files. Kéo **các file bên trong** thư mục lên thư mục gốc. Đảm bảo `app.py`, `requirements.txt`, `trial_features.py`, `trial_store.py`, `trial_ui.py`, `smart09.py`, `smart_ui09.py` cùng cấp. Commit changes. Nếu repo cũ, thay phiên bản file cùng tên; không xóa file dữ liệu của nhóm.
3. Streamlit Community Cloud: app cũ sẽ nhận commit hoặc dùng Manage app → Reboot. App mới chọn repo mới, nhánh main, Main file path `app.py`, Python 3.12 nếu có. Dùng cùng cấu hình Secrets **của tài khoản mình** (không gửi khóa qua chat, không tải Secrets lên GitHub).
4. Cấu hình Supabase hiện có giữ nguyên: `AGRIAI_BACKEND = "supabase"`, URL, secret key, `SUPABASE_BUCKET = "agriai07-private"`, access code. Bản 09 sử dụng bảng `agriai07_records` và kho ảnh cũ, bổ sung trường JSON trong ghi nhận và hồ sơ ảnh; **không cần chạy SQL lại** nếu bản 08 đã hoạt động. Nếu dùng project thử mới, chạy `supabase.sql` một lần rồi đặt URL/key riêng.
5. Giữ các cấu hình Roboflow đang hoạt động. Nếu sử dụng mô hình khác, tiếp tục quy trình thử/duyệt mô hình bản 08. `ROBOFLOW_APHID_CLASSES` phải đúng lớp của model. Không thay đổi cùng lúc nhiều cấu hình khi thử.
6. Tùy chọn AI phân tích nâng cao: đặt `OPENAI_API_KEY` và `OPENAI_MODEL` (mã model API thực sự được tài khoản cấp quyền; mặc định theo mã nguồn 08). Không có key hoặc gọi thất bại thì phần tính toán và nhận định mẫu vẫn chạy. API có hạn mức/chi phí riêng.

Cấu hình mẫu (giữ nguyên giá trị thực tế của bạn, không dán chuỗi placeholder):

```toml
AGRIAI_BACKEND = "supabase"
SUPABASE_URL = "https://PROJECT.supabase.co"
SUPABASE_SECRET_KEY = "SERVER_SECRET"
SUPABASE_BUCKET = "agriai07-private"
AGRIAI_ACCESS_CODE = "YOUR_PRIVATE_ACCESS_CODE"
ROBOFLOW_API_KEY = "YOUR_ROBOFLOW_KEY"
ROBOFLOW_MODEL_ID = "aphids-svqjl/1"
ROBOFLOW_APHID_CLASSES = "aphid,rệp,rep"
# OPENAI_API_KEY = "YOUR_OPENAI_KEY"
# OPENAI_MODEL = "MODEL_ID_YOUR_ACCOUNT_CAN_USE"
```

## 2. Luồng khảo sát nhanh

- Mở **Theo dõi vườn** → chọn hoặc tạo lô → chọn nhiều ảnh từ điện thoại (tối đa 100 ảnh, tổng 120 MiB; nên thử 5–10 ảnh trước). Một ảnh tối đa 15 MiB. Dùng ảnh đủ rõ, không giảm kích thước quá mức khiến rệp mất chi tiết.
- Chọn **Mỗi ảnh là một lá khác nhau trên cùng một cây** nếu cùng cây; nhập mã cây cố định lấy từ nhãn thật nếu theo dõi qua ngày. Chọn **Mỗi ảnh là một lá khác nhau trong lô (nhiều cây)** nếu khảo sát lấy mẫu đại diện nhiều cây. Chỉ dùng khi mỗi ảnh bao quát cùng vùng lá đã quy định và mỗi lá xuất hiện một lần. Lá chụp nhiều góc cần loại ảnh lặp khỏi thống kê.
- Mã quy trình (ví dụ `Tuyen-A-mat-duoi`) chỉ dùng chung khi cách chọn lá, vùng quan sát và phương pháp đếm tương đương. Để trống nếu chưa xây dựng quy trình. App gợi ý mã lần trước; đổi mã khi thay đổi quy trình. Mã lá tự sinh chỉ dùng trong lượt; mã cây cố định do người dùng cung cấp, không tự nhận diện cây từ ảnh.
- Bấm **Lưu & phân tích ngay**. Ảnh được lưu trước, AI xử lý theo nhóm nhỏ và lưu từng kết quả. Nếu lỗi, mở lượt → bấm **Phân tích cả lượt ảnh** để dùng lại các kết quả phù hợp đã lưu. Không cần cộng số rệp hoặc nhập tổng và số lá thủ công.
- **Kết quả khảo sát từng lá** hiển thị ảnh thu nhỏ thật, số rệp, thanh màu, tổng, trung bình, thấp nhất, trung vị, cao nhất, tỷ lệ lá có rệp. Ảnh chưa xử lý hiển thị dấu gạch, không tính thành 0. Nếu có ảnh chưa có số đếm, thống kê tạm chỉ tính ảnh có dữ liệu, chưa ghi vào chuỗi lịch sử. Tải CSV nếu cần.
- **Kiểm tra ảnh và sửa số đếm** → chọn ảnh → mở ảnh đầy đủ → nhập số đếm tay ở **Gợi ý ngưỡng từ ảnh đếm tay**. Số tay được ưu tiên, số AI giữ nguyên. Bỏ số tay nếu muốn trở lại AI. Cảnh báo ảnh tối/sáng/ít chi tiết/giống nhau chỉ là heuristic; kiểm tra rồi chọn ảnh loại trừ trong **Quy trình, mã cây và loại ảnh không hợp lệ**. Ảnh gốc không bị xóa. Không dùng ảnh loại để hiệu chỉnh ngưỡng.
- Với ảnh chứa cả cụm nhiều lá/cây, chọn chế độ theo lô hoặc mỗi ảnh một cây. App chỉ thống kê số vị trí trên ảnh; **không suy ra số rệp trên từng lá** hoặc mật độ con/lá. Có thể dùng mục mẫu đếm tay thủ công nếu có tổng số rệp và số lá thực đếm.

## 3. AI phân tích, mật độ và hiệu chỉnh

**Diễn biến mật độ & AI phân tích** tự cập nhật từ tổng hợp đã lưu. Chọn chuỗi theo cùng lô, quy trình, kiểu chụp, mã cây (nếu theo cây), nguồn số đếm và model/ngưỡng/lớp. Mẫu đếm thủ công tổng hợp là chuỗi riêng. Chuỗi dùng tối đa 100 lượt gần nhất, bỏ mốc có ảnh gốc trùng nội dung; thời điểm là lúc lưu lượt, không phải EXIF. Nếu khảo sát cũ được tải lên muộn, không xem đó là mốc thời gian thực nếu chưa ghi đúng ngày; hiện chưa có chỉnh thời điểm khảo sát.

Biến động = chênh lệch mật độ / khoảng thời gian theo ngày; không tính phần trăm khi mốc trước bằng 0. Ngoại suy 24 giờ chỉ hiện khi đủ ít nhất 4 mốc, 4 ngày khác nhau, trải ít nhất 3 ngày và R² từ 0,5. Đây là minh họa tuyến tính, không phải mô hình dự báo sinh học đã kiểm chứng. Màu xanh/vàng/đỏ (dưới 10 / 10–29 / từ 30 con/lá) là mốc thử nghiệm, không phải ngưỡng phun. Đếm trên ảnh không khẳng định số rệp sống/chết, hiệu lực, loài hoặc tốc độ sinh sản.

Bấm **Phân tích chuyên sâu bằng OpenAI** nếu có cấu hình. AI nhận số liệu đã tính và diễn giải xu hướng, giới hạn, việc cần kiểm tra. Không gửi ảnh hoặc ghi chú tự do qua nút này; mã quy trình có thể được gửi. AI không thay đổi số liệu. Nhận định cần đối chiếu thực địa. Chức năng giải thích định tính cũ vẫn giữ, có thể gửi ghi chú nếu người dùng chủ động chọn chế độ OpenAI cũ.

Hiệu chỉnh ngưỡng vẫn dựa trên ảnh mẫu đếm tay, ưu tiên số đếm chính xác; từ ít hơn 3 ảnh chỉ coi là gợi ý tạm. Trang Rà soát ảnh AI / So sánh mô hình thêm Precision, Recall, F1 trên bộ khung đã duyệt, IoU ≥ 0,5; không huấn luyện lại tự động. Số AI và số tay có thể khác; hai nguồn được phân biệt. Mốc hỗn hợp AI+tay có thể bị sai lệch nếu tỷ lệ ảnh kiểm tra tay khác nhau.

Trang **So sánh công thức** giữ phân tích nghiên cứu cũ, bổ sung máy tính chi phí trên 100 m² cho cả đợt; chỉ hiện tỷ lệ tiết kiệm khi người dùng xác nhận hiệu quả tương đương và đã đánh giá tổn thương lá. Chưa tích hợp chi phí thành hồ sơ lưu dài hạn hoặc AI phân tích hồ sơ hóa sinh tự động.

## 4. Kiểm tra sau khi deploy (bắt buộc trước khi dùng thật)

1. Đăng nhập bằng access code đã đặt. Chọn lô thử riêng `TEST-09`.
2. Tải 5 ảnh lá khác nhau, chọn đúng chế độ, mã quy trình. Bấm Lưu & phân tích ngay. Kiểm tra 5 ảnh thu nhỏ và 5 số đếm. Không cần nhập tổng thủ công.
3. Đếm tay kiểm tra từng ảnh. Ví dụ số 5,15,30,0,50 phải cho tổng 100, trung bình 20, tỷ lệ có rệp 80%, lá lớn nhất 50. Đây là dữ liệu minh họa, không phải kết quả thí nghiệm dự án.
4. Loại một ảnh trùng, xác nhận thống kê thay đổi đúng và ảnh gốc vẫn còn. Thử số tay bằng 0. Thử thay ngưỡng và chạy lại. Nếu lỗi API, kiểm tra cấu hình và tiếp tục lượt, không tạo lượt mới chỉ để sửa lỗi.
5. Khởi động lại Streamlit, đăng nhập lại và kiểm tra ảnh + kết quả + mã quy trình còn nguyên. Kiểm tra dữ liệu Supabase thật. Thử điện thoại, 10 ảnh rồi mới tăng dần.
6. Nếu có OpenAI key, chạy AI phân tích và đối chiếu với bảng số liệu. Nếu lỗi, đọc cảnh báo, kiểm tra quyền model và hạn mức. Không gửi khóa khi báo lỗi.

## 5. Kiểm thử và các giới hạn

Chạy trên máy có Python 3.12:

```bash
python -m pip install -r requirements.txt
python -m unittest -v
python -m streamlit run app.py
```

Môi trường đóng gói chỉ chạy kiểm thử tính toán, lưu trữ SQLite, mô phỏng Supabase/Roboflow/OpenAI; không cài được Streamlit và inference SDK để chạy giao diện trực tiếp. Không khẳng định hiệu năng vườn thật hay kết nối API thật. Xem `Kiem_thu_09.md`.

Chưa có: mô hình tách nhiều lá trong một ảnh, kiểm tra che khuất chuyên biệt, tự nhận diện cùng cây/lá qua thời gian, máy quét QR trong ứng dụng, tài khoản và phân quyền từng nông hộ, dự báo sinh học đã kiểm chứng, và tự huấn luyện lại model. Mã truy cập chung chỉ phù hợp nhóm thử. Phần nghiên cứu cũ vẫn dùng SQLite/thư mục riêng; phải sao lưu riêng nếu chạy trên ổ tạm. Dữ liệu cũ không tự chuyển thành lịch sử mật độ: mở từng lượt đã có kết quả, bổ sung quy trình (và mã cây nếu cần), dùng **Lưu tổng hợp từ kết quả đã có** hoặc phân tích lượt. Cẩn thận không nhầm kết quả ảnh cũ với khảo sát mới.

Sao lưu theo hướng dẫn bản trước `Huong_dan_AgriAI07.md`. CLI giữ định dạng sao lưu cũ, chứa cả trường JSON 09. Tạm ngừng ghi dữ liệu trong quá trình sao lưu. Hướng dẫn bản 07 chỉ dùng cho cấu hình và công cụ sao lưu; giao diện khảo sát đã đổi ở 09.
