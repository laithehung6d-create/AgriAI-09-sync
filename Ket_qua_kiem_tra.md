# Kết quả kiểm tra AgriAI 07 bản thử

Mã nền là `AgriAI_07_app.py` phiên bản 0 đã lưu trong Library. Bản thử dùng dữ liệu kiểm tra riêng. Các số đếm trên ảnh giả dưới đây chỉ dùng để kiểm tra phần mềm.

| Phần | Cách đã kiểm tra | Kết quả |
|---|---|---|
| Nhật ký và giao diện | Chromium cục bộ ở chiều rộng 400 px và Streamlit AppTest. Tạo lô, lưu mức, lưu ghi chú riêng, nhập số 0, tải ảnh. | Đạt. Ghi chú và mức rệp được lưu riêng. Số 0 hiển thị đúng. |
| Triển khai lại với ổ bền | Lưu bằng trình duyệt trên máy chủ Streamlit thứ nhất. Tắt máy chủ, xóa thư mục triển khai thứ nhất và chạy bản sao mã ở thư mục khác, giữ nguyên ổ dữ liệu. | Đạt cục bộ. Mở lại được lô, ghi chú, số 0 và tải về ảnh gốc trùng từng byte với tệp ban đầu. |
| Tiết kiệm dung lượng | Gắn cùng một tệp ảnh vào hai ghi nhận và chạy hai phiên bản mô hình mô phỏng trên cùng ảnh. | Đạt. Một ảnh gốc và một ảnh thu nhỏ. Hai bản dự đoán cùng tham chiếu mã ảnh gốc. |
| Sao lưu và khôi phục | Sao lưu thư mục, khôi phục sang kho khác. Kiểm tra 18 ảnh gốc với tổng dung lượng 260,8 MiB và 18 ghi nhận. Đối chiếu SHA-256 từng ảnh. | Đạt, vượt mốc 250 MiB của ZIP cũ. Đã kiểm tra nhập lặp mà giữ dữ liệu có sẵn, và chặn bản sao hỏng trước khi nhập. |
| Giải thích theo mẫu | Bấm nút trên trình duyệt và kiểm tra trường hợp chỉ ghi chú cùng số 0. | Đạt. Hiển thị “chưa ghi mức rệp”. Ghi chú được dẫn là lời của người quan sát. Dữ liệu thiếu hiện rõ. |
| GPT‑6 Luna | Mô phỏng API Responses, gồm kết quả đúng định dạng và phản hồi thứ tự không hợp lệ. | Đạt mô phỏng. App giữ nội dung từ dữ liệu gốc và có mẫu cục bộ để dùng khi API lỗi. Cần khóa OpenAI để thử yêu cầu thật. |
| Roboflow và rà soát | Tải ảnh trên giao diện kiểm thử, giả lập Roboflow trả khung, kiểm tra số đếm lưu, danh sách ảnh lệch, duyệt nhãn và so sánh hai mô hình trên cùng ảnh giữ riêng. | Đạt mô phỏng. Đổi mặc định cần mã đã được duyệt. Đã thử chuyển lại mã trước, chặn tách ảnh cùng cây vào hai tập và loại ảnh kiểm tra khỏi bộ COCO huấn luyện. |
| Supabase | Mô phỏng giao thức HTTP riêng cho bảng và kho ảnh, tạo kết nối mới rồi đọc lại ảnh và nhật ký. | Đạt mô phỏng. Cần dự án Supabase thật và quyền triển khai để kiểm chứng việc lưu ngoài máy web. |
| Hồ sơ nghiên cứu | Mở Tổng quan từ cùng mã nền. Thử nhập nhật ký 07 trước đây theo lựa chọn, sao lưu và khôi phục hồ sơ nghiên cứu theo thư mục. | Đạt. Nhật ký mới khởi tạo trống. Khôi phục hồ sơ nghiên cứu kiểm tra thư mục đích trống. |

Bộ kiểm thử của bản chụp theo lượt và gợi ý ngưỡng chạy đạt **14/14** bằng `python -m unittest -v`.

- **Lưu ảnh theo lượt.** Kiểm tra lưu một ghi nhận cho nhiều ảnh, bỏ ảnh trùng nội dung và đặt mã cây/lá đúng chế độ đã chọn.
- **Phân tích theo nhóm.** Hai ảnh trong phép thử được gửi vào cùng một lần gọi SDK mô phỏng. Khi API trả sai số lượng kết quả, app chưa lưu kết quả của nhóm đó.
- **Gợi ý và lưu ngưỡng.** Thử ghi một số đếm tay, lấy gợi ý, áp dụng và mở lại ứng dụng. App giữ ngưỡng theo lượt. Kiểm tra tăng ngưỡng bằng cách lọc lại các khung đã lưu, không phát sinh thêm lần gọi SDK.
- **Theo dõi mật độ.** Kiểm tra chuẩn hóa khi số lá thay đổi, loại cặp khác cách lấy mẫu hoặc trùng thời điểm, chấp nhận mốc 0 và giữ số đếm tay trên ảnh độc lập với tổng rệp trên mẫu.

Các lượt kiểm tra trình duyệt sau triển khai lại và sao lưu ảnh lớn trong bảng được thực hiện trên bản thử nền. Tải ảnh theo lượt, phân tích theo nhóm và gợi ý ngưỡng được thử cục bộ. Roboflow được mô phỏng nên tốc độ xử lý trên vườn thật còn cần đo sau khi triển khai.

## Còn chờ kiểm tra trực tuyến

- Cấu hình một bản thử trên máy chủ của nhóm. Chọn ổ bền hoặc Supabase thật rồi lặp lại bước triển khai lại.
- Nhập mã mô hình riêng và khóa Roboflow đã cấp quyền, chạy lại trên ảnh lá thật, duyệt khung và ghi bảng sai số thật.
- Nhập khóa OpenAI nếu nhóm muốn thử GPT‑6 Luna trên ghi nhận được phép gửi.
