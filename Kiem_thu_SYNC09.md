# Kiểm thử AgriAI 09 Sync - 16/12/2026

Lệnh: `python -m py_compile *.py`, `python -m unittest -v`.

Kết quả: **36 ca, 34 đạt, 2 bỏ qua** do Streamlit chưa cài trong môi trường đóng gói. 25 ca đạt của 09 trước vẫn đạt; 9 ca mới đạt.

| Kiểm tra mới | Kết quả |
|---|---|
| Sửa số đếm 30 -> 20 ngay cả khi chưa kịp ghi snapshot: các view/Engine đọc tổng 90, trung bình 18, tỷ lệ 80% | Đạt |
| Chọn cùng cấu hình đã lưu thay vì ngưỡng slider mặc định | Đạt |
| Số đếm tay không rò sang lượt khác có cùng ảnh | Đạt |
| Lượt 08 chỉ xem trước, không tự đưa vào lịch sử nếu chưa lưu cấu hình | Đạt |
| API trả phí mặc định tắt kể cả có key | Đạt |
| Dùng lại chính ảnh gốc và kết quả nhận diện cùng cấu hình, không gọi API lại | Đạt |
| ZIP chung gồm dữ liệu/ảnh vườn và ZIP nghiên cứu riêng | Đạt |
| Checkpoint nghiên cứu đọc lại sau mở kho, kiểm tra hash, chặn mã sai | Đạt |
| Ghi nhận một ảnh dùng cùng kết quả AI đã chọn ở các view | Đạt |

Chưa chạy: 2 ca Streamlit AppTest từ bản cũ; chưa thao tác UI thực tế của các trang mới; chưa xác minh kết nối Supabase, Roboflow hay OpenAI thật. Không khẳng định đã deploy. Mã nguồn/logic kiểm thử không xác nhận độ chính xác sinh học, hiệu năng tại vườn rộng hay hiệu quả chế phẩm. Các số liệu chỉ là dữ liệu minh họa.

Phần nghiên cứu giữ metadata SQLite và sao lưu/khôi phục chủ động; không có đồng bộ metadata tự động giữa server. Bản 09 Sync là ứng viên triển khai thử. Không xóa hoặc thay đổi dữ liệu thật.
