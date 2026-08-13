"""
Tạo các hình còn thiếu từ pred_*.csv đã có sẵn.
Chạy sau khi tv2_baseline.py và tv3_deeplearning.py đã hoàn thành.
"""

import os
import pandas as pd
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

os.makedirs("figures", exist_ok=True)

# ── Đọc tất cả kết quả dự đoán ─────────────────────────────────
results_dir = "results"
pred_files = {
    os.path.splitext(f)[0].replace("pred_", ""): pd.read_csv(os.path.join(results_dir, f))
    for f in os.listdir(results_dir)
    if f.startswith("pred_") and f.endswith(".csv")
}
print(f"Models có pred file: {sorted(pred_files.keys())}")

# ── Metrics ────────────────────────────────────────────────────
metrics = pd.read_csv("results/metrics.csv")
print("\nBảng metrics:")
print(metrics.to_string(index=False))

PLOT_N = 500

# ── 1. y_true vs y_pred cho top-3 model (theo RMSE) ───────────
top3 = metrics.head(3)["model"].tolist()
plot_models = [m for m in top3 if m in pred_files]
print(f"\nVẽ top-3 models: {plot_models}")

if plot_models:
    fig, axes = plt.subplots(len(plot_models), 1,
                             figsize=(15, 4 * len(plot_models)), sharey=True)
    if len(plot_models) == 1:
        axes = [axes]
    for ax, mname in zip(axes, plot_models):
        df_p = pred_files[mname]
        ax.plot(df_p["y_true"].values[:PLOT_N], label="y_true", linewidth=1.0)
        ax.plot(df_p["y_pred"].values[:PLOT_N], label="y_pred", linewidth=0.8, alpha=0.8)
        rmse_val = metrics.loc[metrics["model"] == mname, "RMSE"].values[0]
        ax.set_title(f"{mname}: y_true vs y_pred  (RMSE={rmse_val:.4f})  — first {PLOT_N} samples")
        ax.set_xlabel("Bước thời gian")
        ax.set_ylabel("OT")
        ax.legend()
    plt.tight_layout()
    plt.savefig("figures/predictions_best_models.png", dpi=120)
    plt.close()
    print("  figures/predictions_best_models.png đã lưu")

# ── 2. Biểu đồ cột tất cả model ────────────────────────────────
clean = metrics.dropna(subset=["MAE", "RMSE"])
fig, axes = plt.subplots(1, 2, figsize=(14, 6))
clean.set_index("model")[["MAE", "RMSE"]].plot.bar(ax=axes[0])
axes[0].set_title("MAE & RMSE theo Model")
axes[0].tick_params(axis="x", rotation=40)
clean.set_index("model")[["MAPE", "sMAPE"]].plot.bar(ax=axes[1])
axes[1].set_title("MAPE & sMAPE (%) theo Model")
axes[1].tick_params(axis="x", rotation=40)
plt.tight_layout()
plt.savefig("figures/metrics_all_models.png", dpi=120)
plt.close()
print("  figures/metrics_all_models.png đã lưu")

# ── 3. Residual theo thời gian + histogram cho best model ──────
best_name = metrics.iloc[0]["model"]
if best_name in pred_files:
    df_b = pred_files[best_name]
    residual = df_b["y_true"].values - df_b["y_pred"].values
    fig, axes = plt.subplots(1, 2, figsize=(14, 4))
    axes[0].plot(residual[:PLOT_N], linewidth=0.7, color="steelblue")
    axes[0].axhline(0, color="red", linestyle="--", linewidth=0.8)
    axes[0].set_title(f"{best_name} — Residual theo thời gian (first {PLOT_N})")
    axes[0].set_xlabel("Bước thời gian")
    axes[0].set_ylabel("Residual")
    axes[1].hist(residual, bins=60, color="steelblue", edgecolor="white")
    axes[1].set_title(f"{best_name} — Phân phối Residual")
    axes[1].set_xlabel("Residual")
    plt.tight_layout()
    plt.savefig(f"figures/residual_{best_name}.png", dpi=120)
    plt.close()
    print(f"  figures/residual_{best_name}.png đã lưu")

# ── 4. So sánh chỉ y_true giữa Naive baseline và LSTM/GRU (deep) ──
deep_models = [m for m in ["lstm", "gru", "transformer"] if m in pred_files]
baseline_models = [m for m in ["linear", "naive", "xgboost"] if m in pred_files]

if deep_models and baseline_models:
    compare_names = [baseline_models[0]] + deep_models[:2]  # 1 baseline + 2 deep
    available = [m for m in compare_names if m in pred_files]

    # Align length on shortest
    min_len = min(len(pred_files[m]) for m in available)
    fig, ax = plt.subplots(figsize=(15, 5))
    y_true = pred_files[available[0]]["y_true"].values[:PLOT_N]
    ax.plot(y_true, label="y_true (actual)", linewidth=1.2, color="black")
    colors = ["royalblue", "tomato", "green"]
    for col, mname in zip(colors, available):
        y_pred = pred_files[mname]["y_pred"].values[:PLOT_N]
        n = min(PLOT_N, len(y_pred))
        ax.plot(y_pred[:n], label=f"{mname} pred", linewidth=0.9, alpha=0.75, color=col)
    ax.set_title(f"So sánh dự đoán: Baseline vs Deep Learning (first {PLOT_N} samples)")
    ax.set_xlabel("Bước thời gian")
    ax.set_ylabel("OT")
    ax.legend()
    plt.tight_layout()
    plt.savefig("figures/predictions_comparison_overlay.png", dpi=120)
    plt.close()
    print("  figures/predictions_comparison_overlay.png đã lưu")

# ── 5. Kiểm tra đủ 8 sản phẩm nộp ─────────────────────────────
print("\n  Kiểm tra sản phẩm nộp:")
san_pham = [
    "results/pred_naive.csv",
    "results/pred_movingaverage.csv",
    "results/pred_linear.csv",
    "results/pred_sarimax.csv",
    "results/pred_xgboost.csv",
    "results/pred_lstm.csv",
    "results/pred_gru.csv",
    "results/pred_transformer.csv",
    "results/metrics.csv",
]
for sp in san_pham:
    exists = "OK" if os.path.exists(sp) else "THIEU"
    size   = os.path.getsize(sp) if os.path.exists(sp) else 0
    print(f"    [{exists}]  {sp}  ({size:,} bytes)")

print("\nDone! Xem thu muc figures/ de ket qua truc quan.")
