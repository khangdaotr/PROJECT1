"""
Ứng dụng Dự báo giá điện (XGBoost) - giao diện Tkinter.

Quy trình sử dụng:
  1. Chọn file energy_dataset.csv và weather_features.csv.
  2. Bấm "Huấn luyện mô hình" (chỉ cần làm 1 lần cho mỗi bộ dữ liệu).
  3. Xem chỉ số đánh giá mô hình (MAE/RMSE/R²/MAEP).
  4. Dự báo nhanh 1 ngày / 1 tháng, hoặc nhập số giờ tùy chỉnh rồi bấm Dự báo.
     Mỗi lần dự báo sẽ dùng lại mô hình đã huấn luyện, không train lại từ đầu.
"""

import os
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import matplotlib
matplotlib.use('TkAgg')  # đảm bảo dùng backend hỗ trợ cửa sổ ngoài
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.preprocessing import MinMaxScaler
from xgboost import XGBRegressor

LAGS = [1, 2, 3, 24, 48, 168]
ROLLING_WINDOWS = [24, 48, 168]

REQUIRED_ENERGY_COLS = {
    'time', 'price actual', 'generation biomass',
    'generation hydro water reservoir', 'generation solar',
    'generation wind onshore',
}
REQUIRED_WEATHER_COLS = {'dt_iso', 'temp', 'humidity', 'wind_speed'}


# ---------------------------------------------------------------------------
# Xử lý dữ liệu & mô hình (không đụng tới Tkinter/matplotlib GUI ở đây,
# để có thể chạy an toàn trong thread nền)
# ---------------------------------------------------------------------------

def load_and_engineer_features(file1_path, file2_path):
    energy_df = pd.read_csv(file1_path)
    weather_df = pd.read_csv(file2_path)

    missing_energy = REQUIRED_ENERGY_COLS - set(energy_df.columns)
    missing_weather = REQUIRED_WEATHER_COLS - set(weather_df.columns)
    if missing_energy:
        raise ValueError(
            f"File energy_dataset.csv thiếu cột bắt buộc: {', '.join(sorted(missing_energy))}")
    if missing_weather:
        raise ValueError(
            f"File weather_features.csv thiếu cột bắt buộc: {', '.join(sorted(missing_weather))}")

    energy_df['time'] = pd.to_datetime(energy_df['time'], utc=True)
    weather_df['dt_iso'] = pd.to_datetime(weather_df['dt_iso'], utc=True)
    energy_df.rename(columns={'time': 'datetime'}, inplace=True)
    weather_df.rename(columns={'dt_iso': 'datetime'}, inplace=True)
    weather_avg = weather_df.groupby('datetime').mean(numeric_only=True).reset_index()
    df = pd.merge(energy_df, weather_avg, on='datetime', how='inner')

    df = df[['datetime', 'price actual', 'generation biomass',
              'generation hydro water reservoir', 'generation solar',
              'generation wind onshore', 'temp', 'humidity', 'wind_speed']]
    df = df.dropna(subset=['datetime'])
    df['datetime'] = pd.to_datetime(df['datetime'], utc=True)
    df.set_index('datetime', inplace=True)
    df.sort_index(inplace=True)
    df.interpolate(method='time', inplace=True)
    df.fillna(method='bfill', inplace=True)
    df.dropna(inplace=True)

    df['hour'] = df.index.hour
    df['dayofweek'] = df.index.dayofweek
    df['month'] = df.index.month
    df['hour_sin'] = np.sin(2 * np.pi * df['hour'] / 24)
    df['hour_cos'] = np.cos(2 * np.pi * df['hour'] / 24)
    df['dow_sin'] = np.sin(2 * np.pi * df['dayofweek'] / 7)
    df['dow_cos'] = np.cos(2 * np.pi * df['dayofweek'] / 7)

    for lag in LAGS:
        df[f'lag_{lag}'] = df['price actual'].shift(lag)
    for window in ROLLING_WINDOWS:
        df[f'rolling_mean_{window}'] = df['price actual'].rolling(window=window).mean()
        df[f'rolling_std_{window}'] = df['price actual'].rolling(window=window).std()

    df.dropna(inplace=True)

    if len(df) < 200:
        raise ValueError(
            "Dữ liệu sau khi xử lý còn quá ít dòng để huấn luyện mô hình đáng tin cậy.")

    return df


def train_and_evaluate(df):
    """Huấn luyện & trả về (metrics, model_du_bao, scaler_du_bao, X_columns).

    - Một mô hình được train trên 80% dữ liệu đầu (theo thời gian) và đánh giá
      trên 20% còn lại để tính chỉ số MAE/RMSE/R²/MAEP.
    - Một mô hình khác (model_du_bao) được train trên toàn bộ dữ liệu, dùng để
      dự báo tương lai (tận dụng dữ liệu gần nhất).
    """
    X = df.drop(columns=['price actual'])
    y = df['price actual']
    X_columns = X.columns.tolist()

    split_index = int(len(df) * 0.8)
    X_train, X_test = X.iloc[:split_index], X.iloc[split_index:]
    y_train, y_test = y.iloc[:split_index], y.iloc[split_index:]

    eval_scaler = MinMaxScaler()
    X_train_scaled = eval_scaler.fit_transform(X_train)
    X_test_scaled = eval_scaler.transform(X_test)

    eval_model = XGBRegressor(n_estimators=200, max_depth=8, learning_rate=0.05, random_state=42)
    eval_model.fit(X_train_scaled, y_train)
    y_pred = eval_model.predict(X_test_scaled)

    mae = mean_absolute_error(y_test, y_pred)
    rmse = float(np.sqrt(mean_squared_error(y_test, y_pred)))
    r2 = r2_score(y_test, y_pred)
    maep = mae / np.mean(y_test) * 100

    metrics = {
        'mae': mae, 'rmse': rmse, 'r2': r2, 'maep': maep,
        'n_train': len(X_train), 'n_test': len(X_test),
    }

    # Mô hình cuối dùng cho dự báo: train trên toàn bộ dữ liệu
    forecast_scaler = MinMaxScaler()
    X_scaled = forecast_scaler.fit_transform(X)
    forecast_model = XGBRegressor(n_estimators=200, max_depth=8, learning_rate=0.05, random_state=42)
    forecast_model.fit(X_scaled, y)

    return metrics, forecast_model, forecast_scaler, X_columns


def forecast_rolling(model, scaler, df, X_columns, so_gio):
    future_predictions = []
    future_index = []
    last_row = df.iloc[-1:].copy()

    for _ in range(so_gio):
        input_row = last_row[X_columns]
        input_scaled = scaler.transform(input_row)
        pred = model.predict(input_scaled)[0]

        new_time = last_row.index[0] + pd.Timedelta(hours=1)
        future_predictions.append(pred)
        future_index.append(new_time)

        new_row = last_row.copy()
        new_row.index = [new_time]
        new_row['price actual'] = pred

        for lag in LAGS:
            new_row[f'lag_{lag}'] = last_row['price actual'].values[0]
        for window in ROLLING_WINDOWS:
            new_row[f'rolling_mean_{window}'] = (
                np.mean(future_predictions[-window:]) if len(future_predictions) >= window else np.nan)
            new_row[f'rolling_std_{window}'] = (
                np.std(future_predictions[-window:]) if len(future_predictions) >= window else np.nan)

        new_row['hour'] = new_time.hour
        new_row['dayofweek'] = new_time.dayofweek
        new_row['month'] = new_time.month
        new_row['hour_sin'] = np.sin(2 * np.pi * new_time.hour / 24)
        new_row['hour_cos'] = np.cos(2 * np.pi * new_time.hour / 24)
        new_row['dow_sin'] = np.sin(2 * np.pi * new_time.dayofweek / 7)
        new_row['dow_cos'] = np.cos(2 * np.pi * new_time.dayofweek / 7)
        last_row = new_row.fillna(method='bfill')

    future_df = pd.DataFrame({'datetime': future_index, 'forecast_price': future_predictions})
    future_df.set_index('datetime', inplace=True)
    return future_df


# ---------------------------------------------------------------------------
# Giao diện Tkinter
# ---------------------------------------------------------------------------

class ForecastApp:
    def __init__(self, root):
        self.root = root
        root.title("Dự báo giá điện (XGBoost)")
        root.geometry("640x640")
        root.resizable(False, False)

        self.file1_path = ""
        self.file2_path = ""
        self.model = None
        self.scaler = None
        self.df = None
        self.X_columns = None

        self._build_ui()

    # ---------- UI ----------
    def _build_ui(self):
        pad = {'padx': 10, 'pady': 6}

        file_frame = ttk.LabelFrame(self.root, text="1. Dữ liệu đầu vào")
        file_frame.pack(fill='x', **pad)

        ttk.Button(file_frame, text="Chọn energy_dataset.csv", command=self.select_file1)\
            .grid(row=0, column=0, padx=6, pady=6, sticky='w')
        self.file1_label = ttk.Label(file_frame, text="(Chưa chọn file)", foreground="gray")
        self.file1_label.grid(row=0, column=1, sticky='w')

        ttk.Button(file_frame, text="Chọn weather_features.csv", command=self.select_file2)\
            .grid(row=1, column=0, padx=6, pady=6, sticky='w')
        self.file2_label = ttk.Label(file_frame, text="(Chưa chọn file)", foreground="gray")
        self.file2_label.grid(row=1, column=1, sticky='w')

        train_frame = ttk.LabelFrame(self.root, text="2. Huấn luyện mô hình")
        train_frame.pack(fill='x', **pad)

        self.train_button = ttk.Button(train_frame, text="🚀 Huấn luyện mô hình", command=self.start_training)
        self.train_button.pack(side='left', padx=6, pady=6)

        self.progress = ttk.Progressbar(train_frame, mode='indeterminate', length=220)
        self.progress.pack(side='left', padx=10)

        self.status_label = ttk.Label(train_frame, text="Chưa huấn luyện", foreground="gray")
        self.status_label.pack(side='left', padx=6)

        metrics_frame = ttk.LabelFrame(self.root, text="3. Đánh giá mô hình (tập test 20%)")
        metrics_frame.pack(fill='x', **pad)

        self.metrics_text = tk.Text(metrics_frame, height=6, state='disabled', wrap='word',
                                     font=("Consolas", 10))
        self.metrics_text.pack(fill='x', padx=6, pady=6)

        forecast_frame = ttk.LabelFrame(self.root, text="4. Dự báo")
        forecast_frame.pack(fill='x', **pad)

        quick_frame = ttk.Frame(forecast_frame)
        quick_frame.pack(fill='x', padx=6, pady=6)
        ttk.Button(quick_frame, text="📆 Dự báo 1 ngày (24h)",
                   command=lambda: self.start_forecast(24, False)).pack(side='left', padx=6)
        ttk.Button(quick_frame, text="🗓️ Dự báo 1 tháng (30 ngày)",
                   command=lambda: self.start_forecast(720, True)).pack(side='left', padx=6)

        custom_frame = ttk.Frame(forecast_frame)
        custom_frame.pack(fill='x', padx=6, pady=6)
        ttk.Label(custom_frame, text="Số giờ dự báo tùy chỉnh:").pack(side='left')
        self.custom_hours_var = tk.StringVar(value="48")
        ttk.Spinbox(custom_frame, from_=1, to=2160, width=8,
                    textvariable=self.custom_hours_var).pack(side='left', padx=6)
        self.daily_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(custom_frame, text="Hiển thị trung bình theo ngày",
                         variable=self.daily_var).pack(side='left', padx=6)
        ttk.Button(custom_frame, text="🔮 Dự báo tùy chỉnh",
                   command=self.start_custom_forecast).pack(side='left', padx=10)

        self.forecast_status = ttk.Label(self.root, text="", foreground="gray")
        self.forecast_status.pack(padx=16, pady=(0, 10), anchor='w')

    # ---------- Chọn file ----------
    def select_file1(self):
        path = filedialog.askopenfilename(
            title="Chọn file energy_dataset.csv", filetypes=[("CSV files", "*.csv")])
        if path:
            self.file1_path = path
            self.file1_label.config(text=os.path.basename(path), foreground="black")
            self._reset_training_state()

    def select_file2(self):
        path = filedialog.askopenfilename(
            title="Chọn file weather_features.csv", filetypes=[("CSV files", "*.csv")])
        if path:
            self.file2_path = path
            self.file2_label.config(text=os.path.basename(path), foreground="black")
            self._reset_training_state()

    def _reset_training_state(self):
        self.model = None
        self.scaler = None
        self.df = None
        self.X_columns = None
        self.status_label.config(text="Chưa huấn luyện (dữ liệu đầu vào đã thay đổi)", foreground="gray")
        self._set_metrics_text("")
        self.forecast_status.config(text="")

    # ---------- Huấn luyện ----------
    def start_training(self):
        if not self.file1_path or not self.file2_path:
            messagebox.showerror("Thiếu dữ liệu", "Vui lòng chọn đủ 2 file CSV trước khi huấn luyện.")
            return

        self.train_button.config(state='disabled')
        self.status_label.config(text="Đang xử lý dữ liệu & huấn luyện mô hình...", foreground="blue")
        self.progress.start(10)
        self._set_metrics_text("")

        threading.Thread(target=self._train_worker, daemon=True).start()

    def _train_worker(self):
        try:
            df = load_and_engineer_features(self.file1_path, self.file2_path)
            metrics, model, scaler, X_columns = train_and_evaluate(df)
        except Exception as e:
            self.root.after(0, self._on_train_error, e)
            return
        self.root.after(0, self._on_train_done, df, metrics, model, scaler, X_columns)

    def _on_train_error(self, error):
        self.progress.stop()
        self.train_button.config(state='normal')
        self.status_label.config(text="❌ Huấn luyện thất bại", foreground="red")
        messagebox.showerror("Lỗi khi huấn luyện", str(error))

    def _on_train_done(self, df, metrics, model, scaler, X_columns):
        self.df = df
        self.model = model
        self.scaler = scaler
        self.X_columns = X_columns

        self.progress.stop()
        self.train_button.config(state='normal')
        self.status_label.config(text=f"✅ Đã huấn luyện xong ({len(df)} dòng dữ liệu)", foreground="green")

        text = (
            f"MAE   : {metrics['mae']:.4f}\n"
            f"RMSE  : {metrics['rmse']:.4f}\n"
            f"R²    : {metrics['r2']:.4f}\n"
            f"MAEP  : {metrics['maep']:.2f}%\n"
            f"Số mẫu train / test: {metrics['n_train']} / {metrics['n_test']}"
        )
        self._set_metrics_text(text)

    def _set_metrics_text(self, text):
        self.metrics_text.config(state='normal')
        self.metrics_text.delete('1.0', tk.END)
        self.metrics_text.insert('1.0', text)
        self.metrics_text.config(state='disabled')

    # ---------- Dự báo ----------
    def start_forecast(self, so_gio, hien_thi_theo_ngay):
        if self.model is None:
            messagebox.showerror("Chưa huấn luyện", "Vui lòng huấn luyện mô hình trước khi dự báo.")
            return
        self.forecast_status.config(text=f"Đang dự báo {so_gio} giờ...", foreground="blue")
        threading.Thread(target=self._forecast_worker, args=(so_gio, hien_thi_theo_ngay), daemon=True).start()

    def start_custom_forecast(self):
        if self.model is None:
            messagebox.showerror("Chưa huấn luyện", "Vui lòng huấn luyện mô hình trước khi dự báo.")
            return
        try:
            so_gio = int(self.custom_hours_var.get())
            if so_gio <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("Giá trị không hợp lệ", "Số giờ dự báo phải là số nguyên dương.")
            return
        self.start_forecast(so_gio, self.daily_var.get())

    def _forecast_worker(self, so_gio, hien_thi_theo_ngay):
        try:
            future_df = forecast_rolling(self.model, self.scaler, self.df, self.X_columns, so_gio)
        except Exception as e:
            self.root.after(0, self._on_forecast_error, e)
            return
        self.root.after(0, self._on_forecast_done, future_df, hien_thi_theo_ngay, so_gio)

    def _on_forecast_error(self, error):
        self.forecast_status.config(text="❌ Dự báo thất bại", foreground="red")
        messagebox.showerror("Lỗi khi dự báo", str(error))

    def _on_forecast_done(self, future_df, hien_thi_theo_ngay, so_gio):
        self.forecast_status.config(text=f"✅ Đã dự báo xong {so_gio} giờ", foreground="green")

        plt.figure(figsize=(12, 5))
        if hien_thi_theo_ngay:
            daily_forecast = future_df.resample('D').mean()
            plt.plot(daily_forecast.index, daily_forecast['forecast_price'], marker='o')
            plt.title(f"📈 Dự báo giá điện trung bình mỗi ngày ({so_gio} giờ)")
            plt.xlabel("Ngày")
            avg_price = daily_forecast['forecast_price'].mean()
        else:
            plt.plot(future_df.index, future_df['forecast_price'], marker='.')
            plt.title(f"🔎 Dự báo giá điện theo giờ ({so_gio} giờ tới)")
            plt.xlabel("Thời gian")
            avg_price = future_df['forecast_price'].mean()

        plt.ylabel("Giá điện dự báo (€/MWh)")
        plt.grid(True)
        plt.tight_layout()
        plt.show(block=False)

        messagebox.showinfo("Giá trung bình", f"Giá điện trung bình dự báo ({so_gio} giờ):\n≈ {avg_price:.2f} €/MWh")


if __name__ == "__main__":
    root = tk.Tk()
    app = ForecastApp(root)
    root.mainloop()
