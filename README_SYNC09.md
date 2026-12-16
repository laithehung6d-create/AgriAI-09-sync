# AgriAI 09 Sync - Huong dan trien khai va Engine

Bản ứng viên đồng bộ, ngày 16/12/2026. Giữ nguyên bản 08 và bản 09 cũ làm dự phòng. Không chứa dữ liệu khảo sát thật hoặc khóa API. Không thay đổi website của người dùng trong quá trình đóng gói.

## A. Cập nhật web

1. Từ web đang hoạt động, vào Dữ liệu & sao lưu, tải ZIP nghiên cứu. Nếu đã có dữ liệu vườn trên Supabase, không xóa bảng hoặc bucket. Dùng CLI backup theo Huong_dan_AgriAI07.md nếu cần bản sao độc lập đầy đủ trước khi thử.
2. Giải nén AgriAI_09_SYNC.zip. Tạo repository GitHub riêng tư mới (ví dụ AgriAI-09-sync). Tải các tệp trong thư mục AgriAI_09_SYNC lên thư mục gốc, không tải nguyên ZIP. Không tải .env, secrets.toml, dữ liệu SQLite, uploads hoặc khóa API.
3. Streamlit Community Cloud: tạo app thử từ repo mới, branch main, Main file path app.py. Chọn Python 3.12 nếu có. Nếu dùng app cũ, cần backup trước và lưu bản commit cũ để quay lại. Tốt nhất dùng repo/app thử riêng.
4. Chép cấu hình Secrets đã hoạt động từ bản 08 (thực hiện riêng tư). Giữ nguyên AGRIAI_BACKEND, SUPABASE_URL, SUPABASE_SECRET_KEY, SUPABASE_BUCKET, AGRIAI_ACCESS_CODE, ROBOFLOW_API_KEY, ROBOFLOW_MODEL_ID, ROBOFLOW_APHID_CLASSES và các cấu hình model trước/candidate nếu đang dùng. Không đổi tên bảng hay bucket. Không chạy lại SQL nếu bản 08 đã hoạt động. Nếu tạo project Supabase thử mới, chạy supabase.sql một lần rồi dùng URL/key riêng.
5. Thêm duy nhất dòng sau vào Secrets (nếu đã có biến cùng tên, sửa dòng cũ; không khai báo trùng):

```toml
AGRIAI_ENABLE_PAID_ANALYSIS = "false"
```

OpenAI tắt mặc định kể cả còn khóa cũ. Không cần huấn luyện Engine, tạo API mới, cài riêng một mô hình ngôn ngữ hay nạp tiền OpenAI. Có thể xóa OPENAI_API_KEY và OPENAI_MODEL khỏi Secrets; thu hồi khóa đã lộ nếu có. Chỉ Roboflow nhận diện ảnh vẫn có thể tính phí hoặc dùng hạn mức.

6. Save / Deploy. Dấu hiệu nhận biết: tiêu đề AgriAI 09 Sync, thanh bên AgriAI Engine: thuật toán nội bộ, OpenAI tùy chọn: Tắt. Không khẳng định triển khai thành công cho tới khi tự kiểm tra thật.
7. Nếu dùng chung Supabase với 08, chỉ một phiên bản ghi/chỉnh dữ liệu tại một thời điểm; ưu tiên lô thử riêng. Không xóa web cũ. Khi thử ổn mới chuyển phiên bản chính thức.

## B. Dùng Engine

1. Theo dõi vườn -> tạo lô TEST-09-SYNC -> chọn 5 ảnh của 5 lá khác nhau, chụp cùng vùng lá theo một quy trình nhất quán. Chọn chế độ mỗi ảnh một lá trong lô hoặc một cây. Với một cây, ghi mã cây cố định. Nhập mã quy trình (ví dụ P1-MATDUOI). Đây là mã do người dùng quy định, không phải mô hình tự nhận biết cây.
2. Bấm Lưu & phân tích ngay để dùng Roboflow. Nếu muốn thử không gọi API nhận diện, chọn Lưu ghi nhận rồi nhập số đếm tay cho từng ảnh. Trong Kiểm tra ảnh và sửa số đếm / Gợi ý ngưỡng từ ảnh đếm tay, chọn ảnh và lưu số. Số 0 là hợp lệ.
3. Kết quả từng lá: với bộ số minh họa 5,15,30,0,50 -> tổng 100, trung bình 20, cao nhất 50, tỷ lệ lá có rệp 80%. Sửa 30 thành 20 -> tổng 90, trung bình 18. Đây là bộ số kiểm thử giả định, không phải số liệu khảo nghiệm; chỉ dùng lô test, không trộn hồ sơ khoa học.
4. Sang Thư viện ảnh, Phân tích ảnh rệp, Đánh giá mức độ rệp -> chọn nguồn Khảo sát vườn, cùng lô và lượt. Sang Tổng quan -> chọn cùng lô và lượt. Đối chiếu ảnh, số đếm, mật độ. Các màn hình đọc cùng hồ sơ, không cần tải lại ảnh hoặc nhận diện lại chỉ để xem. Thay đổi ngưỡng chỉ áp dụng khi bấm phân tích và lưu. Các kết quả đã nhận diện đúng model/ngưỡng/lớp được tái sử dụng.
5. Diễn biến mật độ trong Theo dõi vườn, Tổng quan, Đánh giá mức độ rệp tự dùng Engine thuật toán, không gọi OpenAI. Một lượt đủ số đếm cho mật độ; cần ít nhất hai mốc độc lập cùng quy trình, nguồn số đếm, cấu hình AI (nếu dùng AI) để tính biến động theo ngày. Ngoại suy 24 giờ chỉ hiện nếu có ít nhất 4 mốc, 4 ngày khác nhau, trải ít nhất 3 ngày, R² >= 0,5. Không tạo mốc giả để đủ dự báo; thời gian đang dùng là lúc lưu lượt. Màu 10/30 là minh họa, không phải ngưỡng xử lý đã kiểm chứng. Không kết luận hiệu lực từ khảo sát vườn không đối chứng.
6. Ảnh bản 08: nếu chưa lưu cấu hình tổng hợp, mở Phân tích ảnh rệp, bổ sung mã quy trình đúng và chọn Lưu tổng hợp từ kết quả đã có nếu đủ dữ liệu. Không tự coi ảnh nhiều lá là một lá; ảnh trùng, mờ hoặc sai vùng cần xác nhận loại. Kết quả chưa có không phải 0.

## C. Nghiên cứu và sao lưu

- Các trang nghiên cứu vẫn dùng metadata SQLite riêng (nhóm, lần lặp, công thức, mốc). Đây là giới hạn cần xử lý tiếp sau khi bản thử ổn định. Không tự trộn số liệu vườn vào thí nghiệm. Dữ liệu và ảnh cũ không bị xóa hoặc tự chuyển đổi.
- Tải ảnh theo thời điểm có mục Dùng lại ảnh đã khảo sát vườn: chỉ chọn khi ảnh thật sự thuộc đúng mẫu nghiên cứu. Xác nhận đúng mã lá, nhóm, mốc, lần lặp; các ảnh khác lá phải tạo lượt riêng. Số đếm tay của lượt vườn không tự ghi đè số đếm đã xác nhận trong hồ sơ nghiên cứu. Cùng ảnh gốc dùng chung SHA-256; mới tải ảnh nghiên cứu hoặc phân tích lại ảnh cũ sẽ lưu/dùng kho ảnh chung. Khung và kết quả Roboflow được tái dùng nếu cùng cấu hình; kết quả đã chốt của thí nghiệm được lưu riêng để kiểm chứng.
- Dữ liệu & sao lưu -> Tạo ZIP toàn hệ thống (tối đa 100 MiB, gồm garden/ và research.zip). Tải về máy. Kho lớn sử dụng CLI backup và backup-research theo hướng dẫn cũ. Tạm ngừng ghi khi sao lưu. Khôi phục garden/ bằng trial_commands.py restore, research.zip qua UI sao lưu nghiên cứu. CLI restore thêm bản ghi chưa tồn tại, không ghi đè bản đang có; kiểm tra trước khi khôi phục.
- Dữ liệu & sao lưu -> Lưu điểm khôi phục nghiên cứu để lưu ZIP nghiên cứu riêng tư vào kho chung, nhận mã 64 ký tự. Giữ mã ở nơi an toàn và tải ZIP về máy. Khi web mất dữ liệu SQLite, nhập mã -> Lấy ZIP từ điểm khôi phục -> tải ZIP -> kiểm tra/sao lưu trạng thái hiện tại -> khôi phục ZIP nghiên cứu nếu đúng. Đây là lưu chủ động, KHÔNG tự đồng bộ metadata giữa hai server hoặc hai lần deploy. Lưu sau mỗi buổi chỉnh sửa; dùng dung lượng lưu trữ; giới hạn tạo 100 MiB, giới hạn giải nén nghiên cứu 250 MB. Kho lớn ưu tiên tải xuống máy và CLI.

## D. Kiểm thử thực tế trước chung khảo

- Kiểm tra lô test 5 lá; số 0; sửa 30 -> 20; loại ảnh; xem cùng lượt ở bốn mục.
- Reboot app và xác nhận vườn/ảnh/khung còn nguyên trong Supabase. Nếu cần giữ hồ sơ nghiên cứu, kiểm thử sao lưu và khôi phục trên app thử, không ghi đè bản thật.
- Xác nhận OpenAI tắt ngay cả khi có khóa cũ. Thử lưu ảnh, nhận diện thật, kiểm tra điện thoại. Tăng dần số ảnh, không thử 100 ảnh trong lần đầu.
- Kiểm tra cùng ảnh/model/ngưỡng/lớp chỉ dùng lại kết quả đã lưu. Lỗi API phải báo rõ, không biến thành số 0.
- Các ca kiểm thử logic chạy bằng ảnh tổng hợp/AI mô phỏng. Chưa chạy trình duyệt Streamlit và API thật trong môi trường đóng gói. Chi tiết Kiem_thu_SYNC09.md.

## E. Hướng phát triển sau cuộc thi

Sau khi có bộ dữ liệu thực nghiệm đủ và độc lập: phát triển Machine Learning dự báo từ mật độ theo ngày, thời tiết, loại cây/giai đoạn, công thức/nồng độ, thời điểm xử lý, mật độ sau xử lý, tổn thương lá. Thử hồi quy, Random Forest, XGBoost; đánh giá trên bộ kiểm thử tách theo cây/lô/thời gian, chọn mô hình bằng sai số và kiểm chứng thực địa. Đây là hướng tương lai, chưa huấn luyện. Tiếp tục hoàn thiện metadata nghiên cứu lưu bền tự động, phân quyền từng nông hộ, phân vùng nhiều lá trong ảnh, quy mô tải ảnh và kiểm thử hiệu năng thực địa.
