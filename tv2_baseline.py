"""
TV2 — Baseline Models  |  ETTm2 Time Series Forecasting
========================================================
Đặt file ETTm2.csv CÙNG THƯ MỤC với file này rồi chạy:
    python tv2_baseline.py

Kết quả ghi vào:
    results/   — pred_*.csv, metrics_tv2.csv
    figures/   — biểu đồ
"""

# ── Thư viện ────────────────────────────────────────────────────
import sys, os

BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DATA_PATH   = os.path.join(BASE_DIR, "ETTm2.csv")
RESULTS_DIR = os.path.join(BASE_DIR, "results")
FIGURES_DIR = os.path.join(BASE_DIR, "figures")

os.makedirs(RESULTS_DIR, exist_ok=True)
os.makedirs(FIGURES_DIR, exist_ok=True)

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import warnings
warnings.filterwarnings("ignore")

from sklearn.linear_model import LinearRegression
from sklearn.preprocessing import StandardScaler
import xgboost as xgb

# ── Kiểm tra file dữ liệu ───────────────────────────────────────
if not os.path.exists(DATA_PATH):
    sys.exit(
        f"\n[LỖI] Không tìm thấy ETTm2.csv tại:\n  {DATA_PATH}\n"
        "Hãy đặt file ETTm2.csv cùng thư mục với tv2_baseline.py rồi chạy lại.\n"
    )

# ════════════════════════════════════════════════════════════════
# HÀM TIỆN ÍCH
# ════════════════════════════════════════════════════════════════

def load_and_split(path, train_end=34560, val_end=46080):
    """Nạp ETTm2.csv và chia train/val/test theo chuẩn ETTm."""
    df = pd.read_csv(path, parse_dates=["date"]).sort_values("date").reset_index(drop=True)
    return df, df.iloc[:train_end].copy(), df.iloc[train_end:val_end].copy(), df.iloc[val_end:].copy()


def time_features(df):
    dt = df["date"]
    return pd.DataFrame({
        "hour":       dt.dt.hour / 23.0,
        "minute":     dt.dt.minute / 59.0,
        "dayofweek":  dt.dt.dayofweek / 6.0,
        "month":      (dt.dt.month - 1) / 11.0,
        "dayofyear":  (dt.dt.dayofyear - 1) / 364.0,
    }, index=df.index)


def fourier_features(df, n_harmonics=4):
    dt  = df["date"]
    fod = (dt.dt.hour * 60 + dt.dt.minute) / (24 * 60)    # fraction of day
    dow = (dt.dt.dayofweek + fod) / 7.0                    # fraction of week
    cols = {}
    for k in range(1, n_harmonics + 1):
        cols[f"sin_day_{k}"] = np.sin(2 * np.pi * k * fod.values)
        cols[f"cos_day_{k}"] = np.cos(2 * np.pi * k * fod.values)
    for k in range(1, 3):
        cols[f"sin_week_{k}"] = np.sin(2 * np.pi * k * dow.values)
        cols[f"cos_week_{k}"] = np.cos(2 * np.pi * k * dow.values)
    return pd.DataFrame(cols, index=df.index)


def lag_features(series, lags=(1, 2, 4, 8, 24, 48, 96, 192)):
    return pd.DataFrame({f"lag_{l}": series.shift(l) for l in lags}, index=series.index)


def rolling_features(series, windows=(4, 12, 24, 96)):
    cols = {}
    for w in windows:
        cols[f"roll_mean_{w}"] = series.rolling(w).mean()
        cols[f"roll_std_{w}"]  = series.rolling(w).std()
    return pd.DataFrame(cols, index=series.index)


def build_features(df):
    ot = df["OT"]
    X = pd.concat([time_features(df), fourier_features(df),
                   lag_features(ot), rolling_features(ot)], axis=1)
    return X, ot


def mae(y_true, y_pred):   return float(np.mean(np.abs(y_true - y_pred)))
def rmse(y_true, y_pred):  return float(np.sqrt(np.mean((y_true - y_pred) ** 2)))
def mape(y_true, y_pred, eps=1e-8):
    m = np.abs(y_true) > eps
    return float(np.mean(np.abs((y_true[m] - y_pred[m]) / y_true[m])) * 100)
def smape(y_true, y_pred, eps=1e-8):
    d = (np.abs(y_true) + np.abs(y_pred)) / 2 + eps
    return float(np.mean(np.abs(y_true - y_pred) / d) * 100)

def evaluate(y_true, y_pred, name):
    y_true, y_pred = np.asarray(y_true, float), np.asarray(y_pred, float)
    return {"model": name, "MAE": mae(y_true, y_pred), "RMSE": rmse(y_true, y_pred),
            "MAPE": mape(y_true, y_pred), "sMAPE": smape(y_true, y_pred)}

def save_pred(name, y_true, y_pred):
    pd.DataFrame({"y_true": y_true, "y_pred": y_pred}).to_csv(
        os.path.join(RESULTS_DIR, f"pred_{name}.csv"), index=False)


# ════════════════════════════════════════════════════════════════
# BƯỚC 0 — Chuẩn bị đầu vào
# ════════════════════════════════════════════════════════════════
print("=" * 65)
print("BƯỚC 0: Load & chuẩn bị dữ liệu")
print("=" * 65)
print(f"  File: {DATA_PATH}")

df, train_df, val_df, test_df = load_and_split(DATA_PATH)
print(f"  Dataset : {df.shape[0]:,} dòng | Train {len(train_df):,} | Val {len(val_df):,} | Test {len(test_df):,}")

TARGET, L = "OT", 96

X_tr_raw, y_tr_raw = build_features(train_df)
X_va_raw, y_va_raw = build_features(val_df)
X_te_raw, y_te_raw = build_features(test_df)

tr_ok = X_tr_raw.notna().all(axis=1)
va_ok = X_va_raw.notna().all(axis=1)
te_ok = X_te_raw.notna().all(axis=1)

X_tr, y_tr = X_tr_raw[tr_ok], y_tr_raw[tr_ok]
X_va, y_va = X_va_raw[va_ok], y_va_raw[va_ok]
X_te, y_te = X_te_raw[te_ok], y_te_raw[te_ok]
print(f"  Sau NaN drop → Train {len(X_tr):,} | Val {len(X_va):,} | Test {len(X_te):,}")

# Chuẩn hoá: fit TRÊN TRAIN, transform val/test
scaler_X = StandardScaler()
X_tr_sc = scaler_X.fit_transform(X_tr)
X_va_sc = scaler_X.transform(X_va)
X_te_sc = scaler_X.transform(X_te)

results = []


# ════════════════════════════════════════════════════════════════
# BƯỚC 1 — Naive
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 1: Naive  (y_pred[t] = OT[t-1])")
print("=" * 65)

ot_test = test_df[TARGET].values
y_true_n, y_pred_n = ot_test[1:], ot_test[:-1]
save_pred("naive", y_true_n, y_pred_n)
res = evaluate(y_true_n, y_pred_n, "Naive")
results.append(res)
print(f"  MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")


# ════════════════════════════════════════════════════════════════
# BƯỚC 2 — Moving Average  (window = L = 96)
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print(f"BƯỚC 2: Moving Average  (cửa sổ = {L})")
print("=" * 65)

full_ot    = df[TARGET].values
test_start = len(train_df) + len(val_df)
y_pred_ma  = np.array([
    full_ot[max(0, test_start + i - L): test_start + i].mean()
    for i in range(len(ot_test))
])
save_pred("movingaverage", ot_test, y_pred_ma)
res = evaluate(ot_test, y_pred_ma, "MovingAverage")
results.append(res)
print(f"  MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")


# ════════════════════════════════════════════════════════════════
# BƯỚC 3 — Linear Regression
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 3: Linear Regression")
print("=" * 65)

lr = LinearRegression().fit(X_tr_sc, y_tr.values)
y_pred_lr = lr.predict(X_te_sc)
save_pred("linear", y_te.values, y_pred_lr)
res = evaluate(y_te.values, y_pred_lr, "LinearRegression")
results.append(res)
print(f"  MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")


# ════════════════════════════════════════════════════════════════
# BƯỚC 4 — SARIMAX  (downsample về giờ, s = 24)
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 4: SARIMAX(1,1,1)(1,0,0,24)  — hourly, 30 ngày train")
print("=" * 65)

try:
    from statsmodels.tsa.statespace.sarimax import SARIMAX

    STEP, N_TR, N_TE = 4, 720, 240          # 15-phút → giờ, 30 ngày train / 10 ngày test
    train_h = train_df.iloc[::STEP].reset_index(drop=True)
    test_h  = test_df.iloc[::STEP].reset_index(drop=True)

    def _fourier_hourly(dt_series, n=2):
        fod  = (dt_series.dt.hour + dt_series.dt.minute / 60) / 24.0
        cols = []
        for k in range(1, n + 1):
            cols.append(np.sin(2 * np.pi * k * fod.values))
            cols.append(np.cos(2 * np.pi * k * fod.values))
        return np.column_stack(cols)   # shape (N, 2*n)

    exog_tr = _fourier_hourly(train_h["date"].iloc[-N_TR:])
    exog_te = _fourier_hourly(test_h["date"].iloc[:N_TE])

    print("  Fitting ...", flush=True)
    fit = SARIMAX(
        train_h[TARGET].values[-N_TR:],
        exog=exog_tr,
        order=(1, 1, 1), seasonal_order=(1, 0, 0, 24),
        enforce_stationarity=False, enforce_invertibility=False,
    ).fit(disp=False)

    y_pred_sarx = fit.forecast(steps=N_TE, exog=exog_te)
    y_true_sarx = test_h[TARGET].values[:N_TE]
    save_pred("sarimax", y_true_sarx, y_pred_sarx)
    res = evaluate(y_true_sarx, y_pred_sarx, "SARIMAX")
    results.append(res)
    print(f"  MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")

except Exception as exc:
    print(f"  SARIMAX lỗi: {exc}")
    results.append({"model": "SARIMAX", "MAE": float("nan"), "RMSE": float("nan"),
                    "MAPE": float("nan"), "sMAPE": float("nan")})


# ════════════════════════════════════════════════════════════════
# BƯỚC 5 — XGBoost  (early stopping trên val)
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 5: XGBoost")
print("=" * 65)

dtrain = xgb.DMatrix(X_tr_sc, label=y_tr.values)
dval   = xgb.DMatrix(X_va_sc, label=y_va.values)
dtest  = xgb.DMatrix(X_te_sc)

model_xgb = xgb.train(
    {"objective": "reg:squarederror", "learning_rate": 0.05,
     "max_depth": 6, "subsample": 0.8, "colsample_bytree": 0.8,
     "seed": 42, "verbosity": 0},
    dtrain, num_boost_round=2000,
    evals=[(dtrain, "train"), (dval, "val")],
    early_stopping_rounds=50, verbose_eval=200,
)

y_pred_xgb = model_xgb.predict(dtest)
save_pred("xgboost", y_te.values, y_pred_xgb)

# Feature importance
importance = model_xgb.get_score(importance_type="gain")
imp_df = (pd.DataFrame(list(importance.items()), columns=["feature", "gain"])
          .sort_values("gain", ascending=False).reset_index(drop=True))
feat_names = list(X_tr.columns)
imp_df["feature_name"] = imp_df["feature"].apply(
    lambda f: feat_names[int(f[1:])] if f.startswith("f") and f[1:].isdigit() else f
)
print(f"\n  Top 10 features:\n{imp_df[['feature_name','gain']].head(10).to_string(index=False)}")

fig, ax = plt.subplots(figsize=(10, 6))
imp_df.head(20).plot.barh(x="feature_name", y="gain", ax=ax, legend=False)
ax.invert_yaxis()
ax.set_title("XGBoost Feature Importance — Top 20 (Gain)")
ax.set_xlabel("Gain")
plt.tight_layout()
plt.savefig(os.path.join(FIGURES_DIR, "xgb_feature_importance.png"), dpi=120)
plt.close()

res = evaluate(y_te.values, y_pred_xgb, "XGBoost")
results.append(res)
print(f"  MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")


# ════════════════════════════════════════════════════════════════
# BƯỚC 6 — Kiểm tra & bàn giao
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 6: Tổng hợp & lưu kết quả")
print("=" * 65)

metrics_df = pd.DataFrame(results).sort_values("RMSE").reset_index(drop=True)
print("\n  ── KẾT QUẢ BASELINE (TV2) ──")
print(metrics_df.to_string(index=False))
metrics_df.to_csv(os.path.join(RESULTS_DIR, "metrics_tv2.csv"), index=False)

# Biểu đồ cột so sánh
fig, axes = plt.subplots(1, 2, figsize=(13, 5))
clean = metrics_df.dropna()
clean.set_index("model")[["MAE", "RMSE"]].plot.bar(ax=axes[0])
axes[0].set_title("MAE & RMSE — Baseline Models")
axes[0].tick_params(axis="x", rotation=35)
clean.set_index("model")[["MAPE", "sMAPE"]].plot.bar(ax=axes[1])
axes[1].set_title("MAPE & sMAPE (%) — Baseline Models")
axes[1].tick_params(axis="x", rotation=35)
plt.tight_layout()
plt.savefig(os.path.join(FIGURES_DIR, "baseline_metrics_comparison.png"), dpi=120)
plt.close()

# Kiểm tra format
print("\n  Kiểm tra file kết quả:")
for fname in ["pred_naive.csv", "pred_movingaverage.csv",
              "pred_linear.csv", "pred_sarimax.csv", "pred_xgboost.csv"]:
    fpath = os.path.join(RESULTS_DIR, fname)
    if os.path.exists(fpath):
        df_c = pd.read_csv(fpath)
        ok   = "OK" if {"y_true", "y_pred"} <= set(df_c.columns) else "LỖI FORMAT"
        print(f"    [{ok}] {fname}  ({len(df_c):,} dòng)")
    else:
        print(f"    [THIẾU] {fname}")

print(f"\n✓ TV2 xong. Kết quả → {RESULTS_DIR}")
print(f"          Hình    → {FIGURES_DIR}")
