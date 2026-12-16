# AgriAI 07 · Bản thử riêng

Chạy từ thư mục đã giải nén bằng Python 3.12.

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Trang **Theo dõi vườn** mở mặc định. Chọn lô, chọn mức rệp hoặc nhập ghi chú rồi lưu. Ảnh, số đếm tay và AI nằm trong phần mở rộng. Nhật ký mới bắt đầu trống. Hồ sơ nghiên cứu vẫn dùng các mục cũ trong menu.

## Chụp nhiều lá và ghi nhận theo lượt

Chọn lô một lần. Mở **Ảnh theo lượt, số đếm tay và AI** để chụp một ảnh gần có nhiều lá hoặc chọn nhiều ảnh đã chụp trong thư viện điện thoại. Bấm **Lưu ghi nhận** một lần. App lưu cả lượt và bỏ tệp có nội dung trùng trong lượt.

- **Ảnh theo lô.** App đánh số ảnh. Dùng khi một khung có nhiều lá hoặc cây.
- **Mỗi ảnh là một cây khác nhau.** App gán mã C01, C02… theo thứ tự ảnh.
- **Mỗi ảnh là một lá khác nhau trên cùng một cây.** App dùng C01 cho cây của lượt và gán L01, L02… cho lá.

Mã C/L là mã trong từng lượt. Nếu dự án cần nhận ra đúng một cây qua các ngày, cần dùng nhãn hoặc mã cố định ngoài vườn. Khi ảnh có nhiều lá, AI hiển thị số vị trí nghi là rệp trên cả ảnh. Nhập riêng số lá và số rệp đã đếm trong **Đếm theo mẫu để theo dõi mật độ** nếu cần theo dõi con/lá theo thời gian. Giữ cùng cách chọn lá và tránh đếm lại một lá chụp từ nhiều góc.

Trong **Lịch sử ghi nhận**, chọn **Ngưỡng tin cậy chung (%)** và bấm **Phân tích cả lượt ảnh** một lần. App gửi các ảnh còn thiếu kết quả theo nhóm nhỏ, giữ nguyên ảnh gốc và lưu kết quả của từng ảnh. Khi tăng ngưỡng, app lọc lại khung theo điểm tin cậy đã lưu nếu chúng thuộc cùng mô hình và bộ nhãn. Nếu hạ thấp hơn ngưỡng đã lưu, chỉ ảnh thiếu kết quả ở ngưỡng thấp mới được gửi lại. Một lượt vẫn có thể cần vài yêu cầu Roboflow, tùy số ảnh và phiên bản API. [Tải nhiều ảnh trong Streamlit](https://docs.streamlit.io/develop/api-reference/widgets/st.file_uploader)

Trong **Gợi ý ngưỡng từ ảnh đếm tay**, chọn một vài ảnh mẫu trong lượt và nhập số rệp thực đếm được trên từng ảnh, kể cả 0. Bấm **Gợi ý ngưỡng cho lượt** để thử các mức từ 5% đến 95% theo bước 5 điểm phần trăm, kèm ngưỡng đang dùng. AgriAI chọn ngưỡng có sai lệch số đếm trung bình thấp nhất. Nếu nhiều ngưỡng cùng đạt, ưu tiên mức gần ngưỡng đang dùng. Sau khi đối chiếu, bấm **Dùng ngưỡng gợi ý cho lượt** rồi phân tích các ảnh còn lại. Gợi ý từ một ảnh mang tính tạm thời. Số đếm gần nhau vẫn cần kiểm tra các khung nếu muốn đánh giá nhận diện. [Điểm và ngưỡng tin cậy trong Roboflow](https://blog.roboflow.com/map-0-5-vs-map-0-5-0-95/)

Ngưỡng được lưu theo lượt và mô hình. Để nâng cấp mô hình bằng huấn luyện, nhóm vẫn cần duyệt các khung như quy trình bên dưới.

## Chọn chỗ lưu bền

**Máy có ổ bền.** Đặt `AGRIAI_DATA_DIR` bằng đường dẫn tuyệt đối tới thư mục đã gắn trên ổ bền. Ví dụ `/data/agriai`. Khi triển khai lại, phải gắn đúng ổ đó vào bản chạy mới. Dữ liệu thí nghiệm cũ nằm trong `agriai_demo.sqlite3`, `uploads/` và `weights/`. Nhật ký vườn, ảnh và kết quả nhiều mô hình nằm trong `agriai07_trial/`.

**Máy chỉ có ổ tạm.** Chạy `supabase.sql` trong SQL Editor của dự án Supabase thử nghiệm. Sau đó đặt các biến sau trong mục Secrets của Streamlit hoặc môi trường máy chủ.

```toml
AGRIAI_BACKEND = "supabase"
SUPABASE_URL = "https://TEN-DU-AN.supabase.co"
SUPABASE_SECRET_KEY = "KHÓA_MÁY_CHỦ"
SUPABASE_BUCKET = "agriai07-private"
AGRIAI_ACCESS_CODE = "MẬT_MÃ_DÀNH_CHO_NHÓM_THỬ"
```

Có thể dùng `SUPABASE_SERVICE_ROLE_KEY` nếu dự án còn dùng khóa máy chủ cũ. Bản thử Supabase dùng một kho ảnh riêng tư và một mã truy cập chung cho nhóm thử. Các lô được chia sẻ trong nhóm đó. Chế độ này giữ **nhật ký vườn, kho ảnh bản thử và kết quả AI** bên ngoài máy web. Hồ sơ nghiên cứu cũ dùng ổ bền hoặc bản sao riêng bên dưới. [Khóa API của Supabase](https://supabase.com/docs/guides/getting-started/api-keys)

Để kiểm tra trên máy chủ thật, lưu một ghi chú kèm ảnh, ghi lại tên lô, triển khai lại app và mở lô đó. Tải ảnh gốc lên máy để đối chiếu với tệp đã tải ban đầu.

## Sao lưu và khôi phục

Chạy lệnh trên máy có quyền truy cập dữ liệu và đặt thư mục sao lưu ngoài ổ tạm của web. Đặt cùng biến môi trường như app nếu app dùng ổ bền hoặc Supabase. Nếu chỉ thiết lập bằng Streamlit Secrets, cung cấp các biến đó cho tiến trình CLI trên máy bảo trì. Khi sao lưu, tạm dừng thêm ảnh và sửa nhãn để bản sao nhất quán.

```sh
python trial_commands.py backup ./sao-luu-07
python trial_commands.py restore ./sao-luu-07
python trial_commands.py backup-research ./sao-luu-nghien-cuu
```

Lệnh `backup` ghi từng tệp vào thư mục, gồm nhật ký, ảnh gốc, ảnh thu nhỏ, kết quả AI và nhãn đã duyệt. Lệnh `restore` kiểm tra bản sao trước khi nhập, rồi chỉ bổ sung các hồ sơ còn thiếu. Cách này đã được thử trên kho ảnh lớn hơn giới hạn 250 MiB của ZIP cũ.

Để khôi phục hồ sơ nghiên cứu cũ theo thư mục, đặt `AGRIAI_DATA_DIR` thành thư mục trống trên ổ bền rồi chạy `python trial_commands.py restore-research ./sao-luu-nghien-cuu`. Mục ZIP cũ trong app vẫn dùng được cho bản sao nhỏ.

Có thể chủ động nhập nhật ký từ bản 07 trước đây bằng `python trial_commands.py import-v07 /duong/dan/agriai_demo.sqlite3`. Lệnh chỉ đọc bảng nhật ký vườn cũ. Dữ liệu thử của bản 06 nên lưu riêng hoặc dùng làm mẫu có ghi nhãn.

## Giải thích kết quả

Nút **Giải thích kết quả** dùng mẫu cục bộ ngay khi chạy. Phần này xem tối đa năm lần ghi gần nhất, trích nguyên văn ghi chú của người dùng và đối chiếu hai lần có cùng loại thông tin nếu đủ dữ liệu.

Để tính **mức đổi mật độ theo ngày**, mở **Đếm theo mẫu để theo dõi mật độ** và nhập mã cách lấy mẫu, số lá đã đếm cùng tổng số rệp trên các lá đó. Chỉ dùng chung mã cho các lần lấy mẫu có thể so sánh. Số đếm trên một ảnh dùng rà soát AI vẫn ở ô riêng.

Ứng dụng chia tổng số rệp cho số lá ở mỗi mốc, rồi chia chênh lệch mật độ cho số ngày thực tế giữa hai mốc có cùng mã. Ví dụ, mật độ từ 2 lên 6 con/lá sau 2 ngày cho mức đổi +2 con/lá/ngày. Đây là mức đổi mật độ quan sát. Nếu mật độ tăng, ứng dụng nhắc kiểm tra lại lô. Quyết định xử lý cần căn cứ vào ngưỡng phù hợp với cây trồng. Khi phải sử dụng thuốc bảo vệ thực vật, làm theo hướng dẫn trên nhãn. [Quản lý dịch hại tổng hợp](https://www.epa.gov/safepestcontrol/integrated-pest-management-ipm-principles) · [Hướng dẫn của Trung tâm Khuyến nông Quốc gia](https://khuyennongvn.gov.vn/portals/0/tailieu/2021/05/hangweb/lesson_3_utilization_of_chemicals_and_pesticides_vn_da_chuyen_doi_da_nen.pdf#page=30)

Đặt `OPENAI_API_KEY` trong Secrets nếu muốn chọn GPT‑6 Luna. Mã mặc định là `gpt-6-luna`, có thể đặt `OPENAI_MODEL` nếu tài khoản dùng cấu hình khác. Chỉ gửi ghi nhận bằng văn bản khi chọn GPT‑6 Luna và bấm nút. GPT sắp xếp các nhận xét đã được ứng dụng tính và kiểm tra. Khi yêu cầu lỗi, ứng dụng dùng mẫu cục bộ. [Mô hình GPT‑6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna)

## Mô hình nhận diện và dữ liệu huấn luyện

1. Đặt `ROBOFLOW_API_KEY` và `ROBOFLOW_CANDIDATE_MODEL_ID` để thử mô hình của nhóm. Mã công khai ban đầu là `aphids-svqjl/1`. Nếu mô hình dùng tên lớp khác, ghi các tên lớp cần nhận diện vào `ROBOFLOW_APHID_CLASSES`, phân cách bằng dấu phẩy.
2. Tải ảnh kèm số đếm tay của chính vùng lá trong ảnh. Nếu số AI lệch, ảnh vào **Rà soát ảnh AI**. Nhóm sửa khung theo tọa độ ảnh, xem lại ảnh và duyệt với mã cây, tên người duyệt và tập dữ liệu. Có thể tải về ảnh gốc để kiểm tra rệp nhỏ.
3. Xuất bộ COCO đã duyệt bằng `python trial_commands.py export-roboflow ./bo-anh-huan-luyen`. Nhập thư mục `train/` vào dự án Roboflow và huấn luyện theo từng đợt. Ảnh kiểm tra phải đến từ cây đã giữ riêng, kể cả trong dữ liệu dùng huấn luyện bên ngoài AgriAI.
4. Trong **So sánh mô hình**, chạy hai phiên bản ở cùng ngưỡng. Bảng hiển thị số ảnh được đối chiếu, sai lệch tuyệt đối trung bình, rệp bỏ sót và khung nhận nhầm. Sau khi nhóm duyệt bảng, đặt `ROBOFLOW_MODEL_ID` bằng mã mới và `ROBOFLOW_PREVIOUS_MODEL_ID` bằng mã trước. Để chuyển lại, đặt `ROBOFLOW_MODEL_ID` bằng mã trước đã duyệt hoặc mã ban đầu. [Chạy mô hình trên Roboflow](https://inference.roboflow.com/quickstart/roboflow_ecosystem/)

Kiểm tra cục bộ bằng `python -m unittest -v`. Xem **Ket_qua_kiem_tra.md** để biết phần nào đã được thử thực tế hoặc bằng dữ liệu mô phỏng.
