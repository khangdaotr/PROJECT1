"""
TV3 — Deep Learning Models  |  ETTm2 Time Series Forecasting
=============================================================
Đặt file ETTm2.csv CÙNG THƯ MỤC với file này rồi chạy:
    python tv3_deeplearning.py

Nên chạy tv2_baseline.py TRƯỚC để có kết quả baseline để so sánh.

Kết quả ghi vào:
    results/      — pred_lstm.csv, pred_gru.csv, pred_transformer.csv, metrics.csv
    figures/      — learning curve, so sánh, residual
    checkpoints/  — best model weights
"""

# ── Thư viện ────────────────────────────────────────────────────
import sys, os

BASE_DIR       = os.path.dirname(os.path.abspath(__file__))
DATA_PATH      = os.path.join(BASE_DIR, "ETTm2.csv")
RESULTS_DIR    = os.path.join(BASE_DIR, "results")
FIGURES_DIR    = os.path.join(BASE_DIR, "figures")
CHECKPTS_DIR   = os.path.join(BASE_DIR, "checkpoints")

for d in (RESULTS_DIR, FIGURES_DIR, CHECKPTS_DIR):
    os.makedirs(d, exist_ok=True)

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import torch
import torch.nn as nn
from torch.utils.data import Dataset, DataLoader
from sklearn.preprocessing import StandardScaler

# ── Kiểm tra file dữ liệu ───────────────────────────────────────
if not os.path.exists(DATA_PATH):
    sys.exit(
        f"\n[LỖI] Không tìm thấy ETTm2.csv tại:\n  {DATA_PATH}\n"
        "Hãy đặt file ETTm2.csv cùng thư mục với tv3_deeplearning.py rồi chạy lại.\n"
    )

# ════════════════════════════════════════════════════════════════
# HYPERPARAMETERS
# ════════════════════════════════════════════════════════════════
SEED         = 42
L            = 96           # lookback window (cửa sổ nhìn lại)
BATCH_SIZE   = 64
EPOCHS       = 50
PATIENCE     = 10           # early stopping patience
LR           = 1e-3
DEVICE       = "cuda" if torch.cuda.is_available() else "cpu"
FEATURE_COLS = ["HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT"]
TARGET_COL   = "OT"
OT_IDX       = FEATURE_COLS.index(TARGET_COL)   # = 6
PLOT_N       = 500          # số điểm vẽ đồ thị

torch.manual_seed(SEED)
np.random.seed(SEED)

# ════════════════════════════════════════════════════════════════
# HÀM TIỆN ÍCH — DATA
# ════════════════════════════════════════════════════════════════

def load_and_split(path, train_end=34560, val_end=46080):
    df = pd.read_csv(path, parse_dates=["date"]).sort_values("date").reset_index(drop=True)
    return df, df.iloc[:train_end].copy(), df.iloc[train_end:val_end].copy(), df.iloc[val_end:].copy()


# ════════════════════════════════════════════════════════════════
# HÀM TIỆN ÍCH — ĐÁNH GIÁ
# ════════════════════════════════════════════════════════════════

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

def compare_all():
    """Đọc tất cả pred_*.csv và tính metrics."""
    import glob
    records = []
    for fpath in glob.glob(os.path.join(RESULTS_DIR, "pred_*.csv")):
        stem = os.path.splitext(os.path.basename(fpath))[0].replace("pred_", "")
        df   = pd.read_csv(fpath)
        records.append(evaluate(df["y_true"].values, df["y_pred"].values, stem))
    return pd.DataFrame(records).sort_values("RMSE").reset_index(drop=True)


# ════════════════════════════════════════════════════════════════
# KIẾN TRÚC MODEL
# ════════════════════════════════════════════════════════════════

class LSTMModel(nn.Module):
    def __init__(self, input_size, hidden_size=128, num_layers=2, dropout=0.1):
        super().__init__()
        self.lstm = nn.LSTM(input_size, hidden_size, num_layers, batch_first=True,
                            dropout=dropout if num_layers > 1 else 0.0)
        self.fc = nn.Linear(hidden_size, 1)

    def forward(self, x):
        out, _ = self.lstm(x)
        return self.fc(out[:, -1, :]).squeeze(-1)


class GRUModel(nn.Module):
    def __init__(self, input_size, hidden_size=128, num_layers=2, dropout=0.1):
        super().__init__()
        self.gru = nn.GRU(input_size, hidden_size, num_layers, batch_first=True,
                          dropout=dropout if num_layers > 1 else 0.0)
        self.fc = nn.Linear(hidden_size, 1)

    def forward(self, x):
        out, _ = self.gru(x)
        return self.fc(out[:, -1, :]).squeeze(-1)


class TransformerModel(nn.Module):
    def __init__(self, input_size, d_model=64, nhead=4, num_layers=2, dropout=0.1):
        super().__init__()
        self.proj = nn.Linear(input_size, d_model)
        enc_layer = nn.TransformerEncoderLayer(d_model, nhead, dim_feedforward=256,
                                               dropout=dropout, batch_first=True)
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers)
        self.fc = nn.Linear(d_model, 1)

    def forward(self, x):
        return self.fc(self.encoder(self.proj(x))[:, -1, :]).squeeze(-1)


def build_model(name, input_size):
    name = name.lower()
    if name == "lstm":        return LSTMModel(input_size)
    elif name == "gru":       return GRUModel(input_size)
    elif name == "transformer": return TransformerModel(input_size)
    raise ValueError(f"Unknown model: {name}")


# ════════════════════════════════════════════════════════════════
# DATASET
# ════════════════════════════════════════════════════════════════

class TSDataset(Dataset):
    """Sliding-window dataset: X=(L, d), y=OT tại bước tiếp theo."""
    def __init__(self, feats: np.ndarray, L: int):
        self.feats = torch.FloatTensor(feats)
        self.L = L

    def __len__(self):  return len(self.feats) - self.L

    def __getitem__(self, i):
        return self.feats[i: i + self.L], self.feats[i + self.L, OT_IDX]


# ════════════════════════════════════════════════════════════════
# BƯỚC 0 — Chuẩn bị dữ liệu chuỗi
# ════════════════════════════════════════════════════════════════
print("=" * 65)
print("BƯỚC 0: Chuẩn bị dữ liệu chuỗi")
print("=" * 65)
print(f"  File   : {DATA_PATH}")
print(f"  Device : {DEVICE}  |  Window L={L}  |  d={len(FEATURE_COLS)}")

df, train_df, val_df, test_df = load_and_split(DATA_PATH)
print(f"  Train {len(train_df):,} | Val {len(val_df):,} | Test {len(test_df):,}")

# Chuẩn hoá: fit TRÊN TRAIN
scaler      = StandardScaler()
train_feats = scaler.fit_transform(train_df[FEATURE_COLS].values)
val_feats   = scaler.transform(val_df[FEATURE_COLS].values)
test_feats  = scaler.transform(test_df[FEATURE_COLS].values)

# Thông số inverse transform cho OT
ot_mean = float(scaler.mean_[OT_IDX])
ot_std  = float(scaler.scale_[OT_IDX])

train_ds = TSDataset(train_feats, L)
val_ds   = TSDataset(val_feats,   L)
test_ds  = TSDataset(test_feats,  L)

train_loader = DataLoader(train_ds, batch_size=BATCH_SIZE, shuffle=True)
val_loader   = DataLoader(val_ds,   batch_size=BATCH_SIZE, shuffle=False)
test_loader  = DataLoader(test_ds,  batch_size=BATCH_SIZE, shuffle=False)

d = len(FEATURE_COLS)
print(f"  Mẫu → Train {len(train_ds):,} | Val {len(val_ds):,} | Test {len(test_ds):,}")


# ════════════════════════════════════════════════════════════════
# BƯỚC 1-2 — Định nghĩa kiến trúc + vòng huấn luyện
# ════════════════════════════════════════════════════════════════

def train_one_model(model_name: str):
    """Huấn luyện model, lưu best checkpoint, vẽ learning curve."""
    model     = build_model(model_name, d).to(DEVICE)
    optimizer = torch.optim.Adam(model.parameters(), lr=LR)
    criterion = nn.MSELoss()

    train_losses, val_losses = [], []
    best_val, patience_cnt, best_state = float("inf"), 0, None

    print(f"\n{'='*65}\nHuấn luyện {model_name}  (max {EPOCHS} epoch, patience={PATIENCE})")

    for epoch in range(1, EPOCHS + 1):
        # Train
        model.train()
        ep_tr = 0.0
        for xb, yb in train_loader:
            xb, yb = xb.to(DEVICE), yb.to(DEVICE)
            optimizer.zero_grad()
            loss = criterion(model(xb), yb)
            loss.backward()
            optimizer.step()
            ep_tr += loss.item() * len(xb)
        ep_tr /= len(train_ds)

        # Validate
        model.eval()
        ep_va = 0.0
        with torch.no_grad():
            for xb, yb in val_loader:
                xb, yb = xb.to(DEVICE), yb.to(DEVICE)
                ep_va += criterion(model(xb), yb).item() * len(xb)
        ep_va /= len(val_ds)

        train_losses.append(ep_tr)
        val_losses.append(ep_va)

        if epoch % 5 == 0 or epoch == 1:
            print(f"  Epoch {epoch:3d}/{EPOCHS}: train={ep_tr:.6f} | val={ep_va:.6f}")

        # Early stopping & best checkpoint
        if ep_va < best_val:
            best_val     = ep_va
            patience_cnt = 0
            best_state   = {k: v.cpu().clone() for k, v in model.state_dict().items()}
            torch.save(best_state, os.path.join(CHECKPTS_DIR, f"{model_name}_best.pt"))
        else:
            patience_cnt += 1
            if patience_cnt >= PATIENCE:
                print(f"  Early stopping tại epoch {epoch}  (best val={best_val:.6f})")
                break

    # Learning curve
    plt.figure(figsize=(8, 4))
    plt.plot(train_losses, label="Train")
    plt.plot(val_losses,   label="Val")
    plt.xlabel("Epoch"); plt.ylabel("MSE Loss")
    plt.title(f"{model_name} — Learning Curve")
    plt.legend(); plt.tight_layout()
    plt.savefig(os.path.join(FIGURES_DIR, f"learning_curve_{model_name}.png"), dpi=120)
    plt.close()
    print(f"  figures/learning_curve_{model_name}.png đã lưu")

    return best_state, train_losses, val_losses


# ════════════════════════════════════════════════════════════════
# BƯỚC 3 — Dự đoán test (nạp best checkpoint, không gradient)
# ════════════════════════════════════════════════════════════════

def predict_test(model_name: str, best_state: dict):
    """Inference → inverse transform → (y_true_orig, y_pred_orig)."""
    model = build_model(model_name, d).to(DEVICE)
    model.load_state_dict(best_state)
    model.eval()

    preds_sc, trues_sc = [], []
    with torch.no_grad():
        for xb, yb in test_loader:
            preds_sc.append(model(xb.to(DEVICE)).cpu().numpy())
            trues_sc.append(yb.numpy())

    y_pred = np.concatenate(preds_sc) * ot_std + ot_mean
    y_true = np.concatenate(trues_sc) * ot_std + ot_mean
    return y_true, y_pred


# ════════════════════════════════════════════════════════════════
# Lặp qua LSTM → GRU → Transformer
# ════════════════════════════════════════════════════════════════
dl_results: list[dict] = []
all_preds:  dict[str, tuple] = {}

for mname in ["LSTM", "GRU", "Transformer"]:
    best_state, _, _ = train_one_model(mname)
    y_true, y_pred   = predict_test(mname, best_state)

    out_path = os.path.join(RESULTS_DIR, f"pred_{mname.lower()}.csv")
    pd.DataFrame({"y_true": y_true, "y_pred": y_pred}).to_csv(out_path, index=False)
    print(f"  {os.path.basename(out_path)} đã lưu  ({len(y_true):,} dòng)")

    res = evaluate(y_true, y_pred, mname.lower())
    dl_results.append(res)
    all_preds[mname.lower()] = (y_true, y_pred)
    print(f"  {mname}: MAE={res['MAE']:.4f} | RMSE={res['RMSE']:.4f} | MAPE={res['MAPE']:.2f}%")


# ════════════════════════════════════════════════════════════════
# BƯỚC 4-5 — Hàm đánh giá & gộp so sánh
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 5: Gộp & so sánh tất cả model")
print("=" * 65)

all_metrics = compare_all()
all_metrics.to_csv(os.path.join(RESULTS_DIR, "metrics.csv"), index=False)

print("\n  ── BẢNG SO SÁNH TẤT CẢ MODEL (đọc từ results/) ──")
print(all_metrics.to_string(index=False))

best_row = all_metrics.iloc[0]
print(f"\n  Best model : {best_row['model']}  (RMSE={best_row['RMSE']:.4f})")

naive_row = all_metrics[all_metrics["model"] == "naive"]
if not naive_row.empty:
    improv = (naive_row.iloc[0]["RMSE"] - best_row["RMSE"]) / naive_row.iloc[0]["RMSE"] * 100
    print(f"  Cải thiện so với Naive: {improv:.1f}% giảm RMSE")


# ════════════════════════════════════════════════════════════════
# BƯỚC 6 — Trực quan hoá
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 6: Trực quan hoá")
print("=" * 65)

# 6a. y_true vs y_pred — top-3 model (chỉ các model có trong all_preds)
top3 = [m for m in all_metrics.head(3)["model"].tolist() if m in all_preds]
if top3:
    fig, axes = plt.subplots(len(top3), 1, figsize=(15, 4 * len(top3)), sharey=True)
    if len(top3) == 1: axes = [axes]
    for ax, mname in zip(axes, top3):
        yt, yp = all_preds[mname]
        row = all_metrics.loc[all_metrics["model"] == mname].iloc[0]
        ax.plot(yt[:PLOT_N], label="y_true",  linewidth=1.0)
        ax.plot(yp[:PLOT_N], label="y_pred",  linewidth=0.8, alpha=0.8)
        ax.set_title(f"{mname}  (RMSE={row['RMSE']:.4f})  — first {PLOT_N} samples")
        ax.set_xlabel("Bước thời gian"); ax.set_ylabel("OT"); ax.legend()
    plt.tight_layout()
    plt.savefig(os.path.join(FIGURES_DIR, "predictions_best_models.png"), dpi=120)
    plt.close()
    print("  figures/predictions_best_models.png đã lưu")

# 6b. Biểu đồ cột tất cả model
clean = all_metrics.dropna(subset=["MAE", "RMSE"])
fig, axes = plt.subplots(1, 2, figsize=(14, 6))
clean.set_index("model")[["MAE", "RMSE"]].plot.bar(ax=axes[0])
axes[0].set_title("MAE & RMSE theo Model"); axes[0].tick_params(axis="x", rotation=40)
clean.set_index("model")[["MAPE", "sMAPE"]].plot.bar(ax=axes[1])
axes[1].set_title("MAPE & sMAPE (%) theo Model"); axes[1].tick_params(axis="x", rotation=40)
plt.tight_layout()
plt.savefig(os.path.join(FIGURES_DIR, "metrics_all_models.png"), dpi=120)
plt.close()
print("  figures/metrics_all_models.png đã lưu")

# 6c. Overlay so sánh baseline vs deep learning
baseline_in_preds = [m for m in ["linear", "naive"] if m in all_preds]
deep_in_preds     = [m for m in ["lstm", "gru", "transformer"] if m in all_preds]

import glob as _glob
baseline_from_file = []
for m in ["linear", "naive"]:
    fp = os.path.join(RESULTS_DIR, f"pred_{m}.csv")
    if os.path.exists(fp):
        df_p = pd.read_csv(fp)
        baseline_from_file.append((m, df_p["y_true"].values, df_p["y_pred"].values))

if baseline_from_file and deep_in_preds:
    fig, ax = plt.subplots(figsize=(15, 5))
    # y_true (lấy từ bất kỳ file nào)
    ref_yt = baseline_from_file[0][1]
    n = min(PLOT_N, len(ref_yt))
    ax.plot(ref_yt[:n], label="y_true (actual)", linewidth=1.2, color="black")
    colors = ["royalblue", "tomato", "green", "orange"]
    for (bm, _, bp), col in zip(baseline_from_file[:1], colors):
        ax.plot(bp[:n], label=f"{bm} (baseline)", linestyle="--",
                linewidth=0.9, alpha=0.75, color=col)
    for dm, col in zip(deep_in_preds[:2], colors[1:]):
        yt_d, yp_d = all_preds[dm]
        nd = min(PLOT_N, len(yp_d))
        ax.plot(yp_d[:nd], label=f"{dm} (deep)", linewidth=0.9, alpha=0.75, color=col)
    ax.set_title(f"Overlay: Baseline vs Deep Learning  (first {n} samples)")
    ax.set_xlabel("Bước thời gian"); ax.set_ylabel("OT"); ax.legend()
    plt.tight_layout()
    plt.savefig(os.path.join(FIGURES_DIR, "predictions_comparison_overlay.png"), dpi=120)
    plt.close()
    print("  figures/predictions_comparison_overlay.png đã lưu")

# 6d. Residual cho best deep learning model
best_dl = dl_results[0]["model"] if dl_results else None
if best_dl and best_dl in all_preds:
    yt, yp = all_preds[best_dl]
    residual = yt - yp
    fig, axes = plt.subplots(1, 2, figsize=(14, 4))
    axes[0].plot(residual[:PLOT_N], linewidth=0.7, color="steelblue")
    axes[0].axhline(0, color="red", linestyle="--", linewidth=0.8)
    axes[0].set_title(f"{best_dl} — Residual theo thời gian")
    axes[0].set_xlabel("Bước thời gian"); axes[0].set_ylabel("Residual")
    axes[1].hist(residual, bins=60, color="steelblue", edgecolor="white")
    axes[1].set_title(f"{best_dl} — Phân phối Residual")
    axes[1].set_xlabel("Residual")
    plt.tight_layout()
    plt.savefig(os.path.join(FIGURES_DIR, f"residual_{best_dl}.png"), dpi=120)
    plt.close()
    print(f"  figures/residual_{best_dl}.png đã lưu")


# ════════════════════════════════════════════════════════════════
# BƯỚC 7 — Kết luận & bàn giao
# ════════════════════════════════════════════════════════════════
print("\n" + "=" * 65)
print("BƯỚC 7: Kết luận & kiểm tra reproduce")
print("=" * 65)

# Kiểm tra đủ sản phẩm nộp
san_pham = [
    "pred_naive.csv", "pred_movingaverage.csv", "pred_linear.csv",
    "pred_sarimax.csv", "pred_xgboost.csv",
    "pred_lstm.csv", "pred_gru.csv", "pred_transformer.csv",
    "metrics.csv",
]
print("\n  Kiểm tra sản phẩm nộp:")
for sp in san_pham:
    fpath = os.path.join(RESULTS_DIR, sp)
    if os.path.exists(fpath):
        size = os.path.getsize(fpath)
        print(f"    [OK]    {sp}  ({size:,} bytes)")
    else:
        print(f"    [THIẾU] {sp}  ← chạy tv2_baseline.py trước")

# Verify metrics.csv readable
m_check = pd.read_csv(os.path.join(RESULTS_DIR, "metrics.csv"))
assert set(m_check.columns) >= {"model", "MAE", "RMSE", "MAPE", "sMAPE"}
print(f"\n  metrics.csv: {len(m_check)} model — format OK")

print(f"\n✓ TV3 xong. Kết quả → {RESULTS_DIR}")
print(f"              Hình  → {FIGURES_DIR}")
print(f"         Checkpoint → {CHECKPTS_DIR}")
