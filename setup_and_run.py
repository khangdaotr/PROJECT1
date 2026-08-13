"""
Thắng Cường ERP — Tự động cấu hình & khởi động
Quét IP máy → ghi vào server_config.json → chạy server
"""
import os, sys, json, socket, subprocess, time, io
from pathlib import Path

if sys.stdout.encoding != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "server_config.json"
PORT = 8000


def get_local_ip():
    """Lấy IP LAN thực của máy (không phải 127.0.0.1)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def get_all_ips():
    """Lấy tất cả IP của máy."""
    ips = []
    hostname = socket.gethostname()
    try:
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and ip != "127.0.0.1":
                ips.append(ip)
    except Exception:
        pass
    return ips


def install_requirements():
    """Cài thư viện lần đầu."""
    marker = BASE_DIR / ".installed"
    if marker.exists():
        return
    req_file = BASE_DIR / "requirements.txt"
    if req_file.exists():
        print("  Đang cài đặt thư viện lần đầu...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-r", str(req_file), "-q"])
        marker.write_text("ok")
        print("  Thư viện đã cài xong.\n")


def write_config(ip, port):
    """Ghi cấu hình server ra file JSON."""
    config = {
        "host": "0.0.0.0",
        "port": port,
        "local_ip": ip,
        "all_ips": get_all_ips(),
        "hostname": socket.gethostname(),
        "local_url": f"http://127.0.0.1:{port}",
        "lan_url": f"http://{ip}:{port}",
        "admin_url": f"http://{ip}:{port}/admin/login",
        "shop_url": f"http://{ip}:{port}/",
        "erp_url": f"http://{ip}:{port}/erp/",
    }
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
    return config


def main():
    os.chdir(BASE_DIR)

    print("=" * 55)
    print("  THẮNG CƯỜNG ERP — Tự động cấu hình & khởi động")
    print("=" * 55)
    print()

    # 1. Cài thư viện
    install_requirements()

    # 2. Quét IP
    ip = get_local_ip()
    all_ips = get_all_ips()
    config = write_config(ip, PORT)

    print(f"  Máy tính:     {config['hostname']}")
    print(f"  IP chính:     {ip}")
    if all_ips:
        print(f"  Tất cả IP:   {', '.join(all_ips)}")
    print()
    print(f"  Đã ghi cấu hình vào: server_config.json")
    print()
    print("-" * 55)
    print("  TRUY CẬP HỆ THỐNG:")
    print("-" * 55)
    print(f"  Máy này:      http://127.0.0.1:{PORT}")
    print(f"  Mạng LAN:     http://{ip}:{PORT}")
    print()
    print(f"  Cửa hàng:     http://{ip}:{PORT}/")
    print(f"  Admin/NV:     http://{ip}:{PORT}/admin/login")
    print(f"  ERP nội bộ:   http://{ip}:{PORT}/erp/")
    print()
    print("-" * 55)
    print("  TÀI KHOẢN MẶC ĐỊNH:")
    print("-" * 55)
    print("  Admin:        admin / thangcuong@123")
    print("  Giám đốc:    GD0001 / thangcuong@123")
    print("  TP Tổ chức:   TPTC0001 / thangcuong@123")
    print("  NV Nhân sự:   NS0001 / thangcuong@123")
    print("  TP Bán hàng:  TPBH0001 / thangcuong@123")
    print("  NV Bán hàng:  BH0001 / thangcuong@123")
    print("  Thủ kho:      TK0001 / thangcuong@123")
    print()
    print("=" * 55)
    print("  Nhấn Ctrl+C để dừng server")
    print("=" * 55)
    print()

    # 3. Chạy server
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=PORT, reload=False)


if __name__ == "__main__":
    main()
