# Dự báo giá điện (Tkinter + XGBoost)

Ứng dụng desktop dự báo giá điện theo giờ, dùng mô hình XGBoost huấn luyện trên
dữ liệu năng lượng (`energy_dataset.csv`) và thời tiết (`weather_features.csv`).

## 1. Yêu cầu cài đặt

- Python 3.9+
- Các thư viện: `pandas`, `numpy`, `matplotlib`, `scikit-learn`, `xgboost`
  (`tkinter` đi kèm sẵn trong Python trên Windows).

Cài nhanh bằng pip:

```bash
pip install pandas numpy matplotlib scikit-learn xgboost
```

## 2. Chạy ứng dụng

```bash
python dubao.py
```

## 3. Chuẩn bị dữ liệu đầu vào

Ứng dụng cần 2 file CSV:

- **energy_dataset.csv** — bắt buộc có các cột: `time`, `price actual`,
  `generation biomass`, `generation hydro water reservoir`,
  `generation solar`, `generation wind onshore`.
- **weather_features.csv** — bắt buộc có các cột: `dt_iso`, `temp`,
  `humidity`, `wind_speed`.

Nếu thiếu cột, ứng dụng sẽ báo lỗi rõ tên cột còn thiếu thay vì crash im lặng.

## 4. Các bước sử dụng trong giao diện

1. **Chọn file dữ liệu** — bấm "Chọn energy_dataset.csv" và
   "Chọn weather_features.csv" ở mục 1.
2. **Huấn luyện mô hình** — bấm "🚀 Huấn luyện mô hình" ở mục 2. Quá trình xử
   lý dữ liệu + huấn luyện chạy nền (không đơ giao diện), có thanh tiến trình
   và trạng thái hiển thị. Chỉ cần huấn luyện **một lần** cho một bộ dữ liệu —
   các lượt dự báo sau đó dùng lại mô hình đã huấn luyện, không train lại.
3. **Xem đánh giá mô hình** — sau khi huấn luyện xong, mục 3 hiển thị
   MAE, RMSE, R², MAEP đo trên tập test (20% dữ liệu cuối, theo thời gian) để
   biết độ chính xác của mô hình trước khi tin tưởng vào dự báo.
4. **Dự báo** ở mục 4:
   - "📆 Dự báo 1 ngày (24h)" — dự báo 24 giờ tới, hiển thị biểu đồ theo giờ.
   - "🗓️ Dự báo 1 tháng (30 ngày)" — dự báo 720 giờ tới, hiển thị trung bình
     theo ngày.
   - **Dự báo tùy chỉnh** — nhập số giờ bất kỳ (1–2160) vào ô "Số giờ dự báo
     tùy chỉnh", tick "Hiển thị trung bình theo ngày" nếu muốn gộp theo ngày,
     rồi bấm "🔮 Dự báo tùy chỉnh".
   - Kết quả hiện ra ở cửa sổ biểu đồ matplotlib riêng, kèm hộp thoại báo giá
     điện trung bình dự báo.

Nếu chọn lại file dữ liệu mới, ứng dụng sẽ tự yêu cầu huấn luyện lại (mô hình
cũ không còn hợp lệ với dữ liệu mới).

## 5. Về file `dubao.exe`

File `dubao.exe` đi kèm là bản build cũ (đóng gói bằng PyInstaller) từ phiên
bản `dubao.py` trước khi chỉnh sửa — **chưa phản ánh các thay đổi mới** trong
`dubao.py`. Nếu cần bản .exe mới, đóng gói lại bằng lệnh sau (cần cài
`pyinstaller`: `pip install pyinstaller`):

```bash
pyinstaller --onefile --windowed --name dubao dubao.py
```

File .exe kết quả sẽ nằm trong thư mục `dist/`.

## 6. Những thay đổi so với bản gốc

- Tách rõ bước **huấn luyện** và **dự báo**: trước đây mỗi lần bấm dự báo sẽ
  train lại mô hình từ đầu (rất chậm); nay chỉ train một lần, các lần dự báo
  sau tái sử dụng mô hình.
- Huấn luyện chạy trong **thread nền** kèm thanh tiến trình, giao diện không
  bị đơ trong lúc xử lý dữ liệu/train.
- Hiển thị **chỉ số đánh giá mô hình** (MAE, RMSE, R², MAEP) ngay trên giao
  diện thay vì chỉ có ở notebook.
- Thêm **dự báo tùy chỉnh số giờ** (Spinbox) thay vì chỉ có 2 lựa chọn cố định
  24h/720h, kèm tùy chọn hiển thị trung bình theo ngày.
- **Validate dữ liệu đầu vào**: báo rõ tên cột còn thiếu trong file CSV thay
  vì lỗi khó hiểu giữa chừng.
- Giao diện dùng `ttk` với bố cục theo nhóm (LabelFrame) rõ ràng hơn theo từng
  bước sử dụng.
