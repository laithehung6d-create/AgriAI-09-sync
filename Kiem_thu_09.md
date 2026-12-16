> Báo cáo kiểm thử lịch sử bản 09 trước khi đồng bộ. Xem Kiem_thu_SYNC09.md cho bản hiện tại.

# Kết quả kiểm thử AgriAI 09 — 16/12/2026

- `python -m py_compile *.py`: thành công.
- `python -m unittest -v`: 27 ca được phát hiện; **25 đạt, 2 bỏ qua** (Streamlit không cài được trong môi trường này).
- 12 ca logic/lưu trữ/hợp đồng API từ bản 08 đều đạt. 13 ca mới của bản 09 đều đạt.

| Ca kiểm thử 09 | Kết quả |
|---|---|
| 5 lá: 5, 15, 30, 0, 50 con; tổng 100, trung bình 20, tỷ lệ 80%, lớn nhất 50; mở lại kho SQLite | Đạt |
| Ảnh chưa có số đếm không được coi là 0; không ghi mốc thiếu vào chuỗi | Đạt |
| Một nhóm API thành công, nhóm sau lỗi; chạy tiếp chỉ xử lý ảnh còn thiếu | Đạt |
| Ảnh cụm lá không bị chia tổng cho số ảnh để tính con/lá | Đạt |
| Sửa số tay bằng 0, loại ảnh, khôi phục số AI và tổng hợp lại | Đạt |
| Mã quy trình thiếu thì không đưa vào lịch sử | Đạt |
| Lịch sử tách theo quy trình và ngưỡng/model; không tính % từ mốc 0; ngoại suy đủ mốc | Đạt |
| Ảnh trùng qua ngày không được tính thành hai mốc độc lập | Đạt |
| 100 ảnh tổng 100 con, 34 nhóm suy luận mô phỏng; chạy lại không gọi suy luận; chặn 101 ảnh | Đạt |
| Cảnh báo chất lượng chỉ để người dùng kiểm tra, không tự loại ảnh | Đạt |
| Hợp đồng OpenAI: dữ liệu tổng hợp, phản hồi có cấu trúc, từ chối phản hồi không hợp lệ | Đạt với mock |
| Chi phí chuẩn hóa; không hiện tỷ lệ tiết kiệm nếu thiếu xác nhận tương đương | Đạt |
| Đọc nhóm ID qua Supabase REST theo từng nhóm nhỏ | Đạt với mock |

## Chưa xác minh

- Hai ca AppTest cũ về luồng giao diện Streamlit chưa chạy được. Giao diện 09 đã kiểm tra cú pháp nhưng **chưa render/kiểm tra tương tác trong trình duyệt**. Cần chạy kiểm thử và checklist trong README sau khi deploy.
- Roboflow, Supabase và OpenAI thật chưa được gọi trong kiểm thử này. Dữ liệu thử là ảnh tổng hợp đơn giản và số dự đoán giả lập. Không phải thí nghiệm sinh học, không phải độ chính xác AI, và không phải benchmark tốc độ ở vườn rộng.
- Không thực hiện triển khai hoặc sửa dữ liệu trên tài khoản của người dùng. Bản 09 là gói ứng viên để thử trước khi dùng chính thức.
- Tệp Ket_qua_kiem_tra.md trong gói là ghi chép lịch sử của bản trước, không phải kết quả của bản 09.
