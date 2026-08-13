# NOTE: DB schema has been redesigned to use natural keys.
# If you have an existing database, drop it and recreate:
#   del thangcuong.db  (or whatever your DB file is named)
# Then restart the app — Base.metadata.create_all() will rebuild everything.

import json
import math
import os
import shutil
import uuid as _uuid
from datetime import datetime, date
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, Depends, Form, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import func, desc, or_
from passlib.context import CryptContext
from itsdangerous import URLSafeTimedSerializer, BadSignature

import models
from database import engine, get_db, Base

# Load .env nếu có
def _load_dotenv():
    env_path = Path(".env")
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() and v.strip() and k.strip() not in os.environ:
                    os.environ[k.strip()] = v.strip()
_load_dotenv()


class _LoginRequired(Exception):
    """Raised khi chưa đăng nhập — được xử lý bởi exception handler bên dưới."""
    pass

Base.metadata.create_all(bind=engine)

# Inline migration
from sqlalchemy import text as _text, inspect as _sa_inspect
def _migrate():
    insp = _sa_inspect(engine)
    with engine.connect() as _c:
        try:
            cols = {c["name"] for c in insp.get_columns("leave_request")}
            if "is_paid" not in cols:
                _c.execute(_text("ALTER TABLE leave_request ADD COLUMN is_paid INTEGER DEFAULT 1"))
                _c.commit()
        except Exception:
            pass
        # Thêm cột username (FK -> sys_user) vào customer nếu chưa có
        try:
            cols = {c["name"] for c in insp.get_columns("customer")}
            if "username" not in cols:
                _c.execute(_text("ALTER TABLE customer ADD COLUMN username VARCHAR(50)"))
                _c.commit()
                # Backfill: ghép customer với sys_user qua phone
                _c.execute(_text("""
                    UPDATE customer SET username = (
                        SELECT su.username FROM sys_user su
                        WHERE su.phone = customer.phone AND su.role = 'customer'
                        LIMIT 1
                    )
                    WHERE username IS NULL
                """))
                _c.commit()
        except Exception:
            pass
_migrate()

# Tạo bảng OTP nếu chưa có (Base.metadata.create_all sẽ tạo nếu model mới)
Base.metadata.create_all(bind=engine)

MONTHLY_LEAVE_LIMIT = 4  # Tối đa 4 ngày nghỉ phép có lương mỗi tháng

# Thư mục lưu CV upload (chỉ truy cập qua route có xác thực)
CV_UPLOAD_DIR = Path("cv_uploads")
CV_UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(title="Thắng Cường ERP")
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


@app.exception_handler(_LoginRequired)
async def login_required_handler(request: Request, exc: _LoginRequired):
    """Xóa cookie cũ + redirect về login, không cache để tránh vòng lặp."""
    resp = RedirectResponse("/admin/login", status_code=302)
    resp.delete_cookie(ADMIN_SESSION)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


def tr(name: str, ctx: dict):
    """Starlette 1.x compatibility: TemplateResponse(request, name, context)"""
    req = ctx["request"]
    return templates.TemplateResponse(req, name, {k: v for k, v in ctx.items() if k != "request"})

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
SECRET_KEY = "thangcuong-secret-2024"
serializer = URLSafeTimedSerializer(SECRET_KEY)

ITEMS_PER_PAGE = 12
USER_SESSION = "user_session"
ADMIN_SESSION = "admin_session"

# ─── Role-based access control ────────────────────────────────────────────────

ROLE_PERMISSIONS: dict[str, set] = {
    "admin":  {"*"},
    "GD":     {"hr", "attendance", "payroll", "finance", "orders", "products",
               "sales_stats", "approve_expense", "warehouse_view", "reports",
               "hr_approve"},
    "TPBH":   {"orders", "products", "sales_stats", "discounts", "warehouse_view", "checkin"},
    "BH":     {"orders", "products", "warehouse_view", "checkin"},
    "TPKD":   {"products", "products_edit", "discount_approve", "sales_stats", "reports", "checkin", "chatbot"},
    "KD":     {"products", "products_edit", "discounts", "sales_stats", "checkin", "chatbot"},
    "TPKT":   {"finance", "finance_manage", "attendance", "salary_calc", "payroll", "reports", "checkin"},
    "KT":     {"finance", "finance_manage", "attendance", "salary_calc", "payroll", "checkin"},
    "TK":     {"inventory", "warehouse", "checkin"},
    "TPTC":   {"hr", "hr_tptc", "attendance", "payroll", "checkin"},
    "NS":     {"hr", "hr_recruit", "attendance", "checkin"},
    "staff":  {"orders", "products", "checkin"},
}

ROLE_PREFIXES: dict[str, str] = {
    "GD": "GD", "BH": "BH", "KD": "KD", "KT": "KT", "TK": "TK",
    "TPBH": "TPBH", "TPKD": "TPKD", "TPKT": "TPKT",
    "TPTC": "TPTC", "NS": "NS",
}

ROLE_DISPLAY: dict[str, str] = {
    "admin": "Quản trị viên", "GD": "Giám đốc",
    "BH": "NV Bán hàng",   "TPBH": "TP Bán hàng",
    "KD": "NV Kinh doanh", "TPKD": "TP Kinh doanh",
    "KT": "Kế toán",       "TPKT": "TP Kế toán",
    "TK": "Thủ kho",
    "NS": "NV Nhân sự",    "TPTC": "TP Tổ chức",
    "staff": "Nhân viên",  "customer": "Khách hàng",
}

ROLE_DEFAULT_URL: dict[str, str] = {
    "admin": "/admin/",  "GD":   "/erp/",
    "TPBH":  "/admin/",  "BH":   "/admin/orders",
    "TPKD":  "/admin/discounts/review", "KD": "/admin/discounts",
    "TPKT":  "/erp/finance",  "KT": "/erp/finance",
    "TK": "/erp/warehouse",
    "TPTC":  "/erp/recruitment/pending-approval", "NS": "/erp/recruitment",
    "staff": "/admin/",
}

STAFF_ROLES: set[str] = set(ROLE_PERMISSIONS.keys()) - {"customer"}

ERP_ACCESS_PERMS = {"hr", "attendance", "payroll", "salary_calc", "finance", "finance_manage", "warehouse", "hr_recruit", "hr_tptc", "hr_approve", "checkin", "chatbot"}


# ─── DB-driven permission cache ───────────────────────────────────────────────

_perm_cache: dict[str, set] = {}


def _reload_perm_cache(db: Session) -> None:
    """Đọc sys_role_permission từ DB, cập nhật _perm_cache."""
    global _perm_cache
    rows = db.query(models.SysRolePermission).all()
    cache: dict[str, set] = {}
    for row in rows:
        cache.setdefault(row.role_code, set()).add(row.permission_code)
    # admin luôn có wildcard
    if db.query(models.SysRole).filter_by(role_code="admin").first():
        cache["admin"] = {"*"}
    _perm_cache = cache


def _seed_rbac(db: Session) -> None:
    """Seed sys_role, sys_permission, sys_role_permission từ ROLE_DISPLAY/ROLE_PERMISSIONS nếu bảng trống."""
    # Seed sys_role
    if db.query(func.count(models.SysRole.role_code)).scalar() == 0:
        for code, name in ROLE_DISPLAY.items():
            if code in ("customer",):
                continue  # không tạo role customer trong RBAC
            db.add(models.SysRole(code=code, name=name, is_active=True))
        db.flush()

    # Collect all unique permission codes
    all_perms: set[str] = set()
    for perms in ROLE_PERMISSIONS.values():
        for p in perms:
            if p != "*":
                all_perms.add(p)

    # Seed sys_permission
    _PERM_NAMES: dict[str, tuple[str, str]] = {
        "orders":           ("Đơn hàng",                  "sales"),
        "products":         ("Xem sản phẩm",               "sales"),
        "products_edit":    ("Sửa sản phẩm",               "sales"),
        "discounts":        ("Đề xuất giảm giá",           "sales"),
        "discount_approve": ("Duyệt giảm giá",             "sales"),
        "sales_stats":      ("Thống kê bán hàng",          "sales"),
        "warehouse_view":   ("Xem kho hàng",               "warehouse"),
        "inventory":        ("Điều chỉnh tồn kho",         "warehouse"),
        "warehouse":        ("Quản lý kho & Nhập hàng",    "warehouse"),
        "finance":          ("Xem tài chính",              "finance"),
        "finance_manage":   ("Quản lý thu/chi",            "finance"),
        "approve_expense":  ("Duyệt chi phí",              "finance"),
        "reports":          ("Báo cáo tổng hợp",           "finance"),
        "salary_calc":      ("Tính & duyệt lương",         "payroll"),
        "payroll":          ("Xem bảng lương",             "payroll"),
        "hr":               ("Quản lý nhân sự",            "hr"),
        "hr_recruit":       ("Tuyển dụng",                 "hr"),
        "hr_tptc":          ("TPTC duyệt ứng viên",        "hr"),
        "hr_approve":       ("GD duyệt & nghỉ việc",       "hr"),
        "attendance":       ("Quản lý chấm công",          "attendance"),
        "checkin":          ("Chấm công hôm nay",          "attendance"),
        "chatbot":          ("Thiết kế Chatbot",           "sales"),
    }
    if db.query(func.count(models.SysPermission.permission_code)).scalar() == 0:
        for pcode in sorted(all_perms):
            name, module = _PERM_NAMES.get(pcode, (pcode, "general"))
            db.add(models.SysPermission(code=pcode, name=name, module=module))
        db.flush()

    # Seed sys_role_permission
    if db.query(func.count(models.SysRolePermission.role_code)).scalar() == 0:
        for role_code, perms in ROLE_PERMISSIONS.items():
            if role_code == "customer":
                continue
            if "*" in perms:
                # admin — ghi nhận bằng special marker trong cache, không lưu từng perm
                continue
            for pcode in perms:
                db.add(models.SysRolePermission(role_code=role_code, permission_code=pcode))
        db.flush()

    db.commit()


def _can(role: str, perm: str) -> bool:
    perms = _perm_cache.get(role, set())
    return "*" in perms or perm in perms


def _has_erp_access(role: str) -> bool:
    return role == "admin" or bool(_perm_cache.get(role, set()) & ERP_ACCESS_PERMS)


def generate_staff_username(role: str, db: Session) -> str:
    prefix = ROLE_PREFIXES.get(role, role.upper())
    count = db.query(func.count(models.SysUser.username)).filter(
        models.SysUser.username.like(f"{prefix}%"),
        models.SysUser.role != "customer",
    ).scalar() or 0
    return f"{prefix}{count + 1:04d}"


def _fmt_vnd(amount) -> str:
    """Tự động chọn đơn vị: B / M / K / đ — theo quy ước 3000M = 3B"""
    v = abs(float(amount or 0))
    sign = "-" if float(amount or 0) < 0 else ""
    if v >= 1_000_000_000:
        n = v / 1_000_000_000
        return f"{sign}{n:.2f}".rstrip("0").rstrip(".") + "B"
    if v >= 1_000_000:
        n = v / 1_000_000
        return f"{sign}{n:.1f}".rstrip("0").rstrip(".") + "M"
    if v >= 1_000:
        return f"{sign}{v/1_000:.0f}K"
    return f"{sign}{v:,.0f}đ"

templates.env.globals.update(can=_can, ROLE_DISPLAY=ROLE_DISPLAY)
templates.env.filters["vnd"] = _fmt_vnd

def _get_site_info() -> dict:
    """Đọc thông tin công ty từ sys_site (cache đơn giản)."""
    from database import SessionLocal as _SL
    _db = _SL()
    try:
        site = _db.query(models.SysSite).filter_by(id=1).first()
        if site:
            return {"name": site.name, "phone": site.phone,
                    "email": site.email, "address": site.address,
                    "tax_code": site.tax_code}
    except Exception:
        pass
    finally:
        _db.close()
    return {"name": "Thắng Cường", "phone": "0210.3861.090",
            "email": "thangcuongpt@gmail.com",
            "address": "Lô B, D, F, KCN Bạch Hạc, TP Việt Trì, Phú Thọ",
            "tax_code": ""}

templates.env.globals["SITE"] = _get_site_info()


@app.on_event("startup")
def _startup_rbac():
    """Seed RBAC + cấu hình lương + reload cache + sync sys_user_role."""
    from database import SessionLocal as _SL
    _db = _SL()
    try:
        _seed_rbac(_db)
        _reload_perm_cache(_db)
        _seed_payroll_config(_db)
        _seed_position_salary(_db)
        # Sync sys_user_role from sys_user.role nếu bảng trống
        if _db.query(func.count(models.SysUserRole.username)).scalar() == 0:
            users = _db.query(models.SysUser).filter(
                models.SysUser.role.in_(list(ROLE_PREFIXES.keys()))
            ).all()
            for u in users:
                if _db.query(models.SysRole).filter_by(role_code=u.role).first():
                    try:
                        _db.add(models.SysUserRole(username=u.username, role_code=u.role))
                        _db.flush()
                    except Exception:
                        _db.rollback()
            try:
                _db.commit()
            except Exception:
                _db.rollback()
    finally:
        _db.close()


def _seed_payroll_config(db: Session) -> None:
    """Seed payroll_config với giá trị mặc định nếu chưa có."""
    defaults = [
        ("standard_days",       "26",           "Số ngày công chuẩn/tháng (luật VN)"),
        ("personal_deduction",  "11000000",     "Giảm trừ bản thân (đ/tháng)"),
        ("dependent_deduction", "4400000",      "Giảm trừ mỗi người phụ thuộc (đ/tháng)"),
        ("overtime_rate",       "1.5",          "Hệ số lương tăng ca (1.5 = 150%)"),
    ]
    for key, val, desc in defaults:
        if not db.query(models.PayrollConfig).filter_by(key=key).first():
            db.add(models.PayrollConfig(key=key, value=val, description=desc))
    db.commit()


# Mức lương mặc định theo vị trí: (official_salary, probation_salary)
_POSITION_DEFAULT_SALARY = {
    "GD":    (30_000_000, 25_500_000),   # Giám đốc
    "TP-TC": (18_000_000, 15_300_000),   # Trưởng phòng Tổ chức
    "NV-TC": ( 9_000_000,  7_650_000),   # Nhân viên Tổ chức/NS
    "TP-BH": (16_000_000, 13_600_000),   # Trưởng phòng Bán hàng
    "NV-BH": ( 8_000_000,  6_800_000),   # Nhân viên Bán hàng
    "TP-KD": (16_000_000, 13_600_000),   # Trưởng phòng Kinh doanh
    "NV-KD": ( 9_000_000,  7_650_000),   # Nhân viên Kinh doanh
    "TP-KT": (15_000_000, 12_750_000),   # Trưởng phòng Kế toán
    "NV-KT": ( 9_000_000,  7_650_000),   # Nhân viên Kế toán
    "TP-NS": (18_000_000, 15_300_000),   # Trưởng phòng Nhân sự (alias TP-TC)
    "TK":    ( 8_500_000,  7_225_000),   # Thủ kho
    "TP-KHO":( 12_000_000, 10_200_000),  # Trưởng phòng Kho
}


def _seed_position_salary(db: Session) -> None:
    """Seed position_salary_config với mức lương mặc định nếu chưa có dữ liệu."""
    for pos_code, (official, probation) in _POSITION_DEFAULT_SALARY.items():
        for contract_type, salary in (("official", official), ("probation", probation)):
            exists = db.query(models.PositionSalaryConfig).filter_by(
                position_code=pos_code, contract_type=contract_type
            ).first()
            if not exists:
                db.add(models.PositionSalaryConfig(
                    position_code=pos_code,
                    contract_type=contract_type,
                    monthly_salary=salary,
                    effective_from=date.today(),
                ))
    db.commit()


# ─── Email helper ─────────────────────────────────────────────────────────────
import os, smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText as _MIMEText


def send_email(to_email: str, subject: str, html_body: str) -> bool:
    host = os.getenv("EMAIL_HOST", "")
    user = os.getenv("EMAIL_USER", "")
    pwd  = os.getenv("EMAIL_PASS", "")
    port = int(os.getenv("EMAIL_PORT", "587"))
    if not host or not user:
        print(f"[EMAIL - chưa cấu hình SMTP] To: {to_email} | Subject: {subject}")
        return False
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"Thắng Cường Tuyển dụng <{user}>"
        msg["To"] = to_email
        msg.attach(_MIMEText(html_body, "html", "utf-8"))
        with smtplib.SMTP(host, port) as srv:
            srv.starttls()
            srv.login(user, pwd)
            srv.send_message(msg)
        return True
    except Exception as e:
        print(f"[EMAIL ERROR] {e}")
        return False


_CONTRACT_DURATIONS = {
    "Thử việc 2 tháng":                       60,
    "Hợp đồng xác định thời hạn 1 năm":      365,
    "Hợp đồng xác định thời hạn 2 năm":      730,
    "Hợp đồng xác định thời hạn 3 năm":     1095,
    "Hợp đồng không xác định thời hạn":      None,
}


def _auto_create_employee(
    app_obj: models.JobApplication,
    approved_by: str,
    db: Session,
    contract_type: str = "Thử việc 2 tháng",
) -> models.Employee:
    """Tự động tạo Employee + SysUser khi TPTC phê duyệt ứng viên."""
    year = datetime.now().year
    count = db.query(func.count(models.Employee.employee_code)).scalar() or 0
    emp_code = f"TC-{year}-{count + 1:04d}"
    emp = models.Employee(
        code=emp_code,
        full_name=app_obj.full_name,
        phone=app_obj.phone,
        email=app_obj.email,
        department_code=app_obj.job_posting.department_code if app_obj.job_posting else None,
        position_code=app_obj.job_posting.position_code if app_obj.job_posting else None,
        hire_date=date.today(),
        status="active",
    )
    db.add(emp)
    db.flush()
    # Tạo tài khoản hệ thống theo sys_role của job posting
    sys_role = (app_obj.job_posting.sys_role or "BH") if app_obj.job_posting else "BH"
    if sys_role in ROLE_PREFIXES:
        username = generate_staff_username(sys_role, db)
        default_pw = "thangcuong@123"
        sys_user = models.SysUser(
            username=username,
            password_hash=pwd_context.hash(default_pw),
            password_plain=default_pw,
            full_name=app_obj.full_name,
            phone=app_obj.phone,
            email=app_obj.email,
            role=sys_role,
        )
        db.add(sys_user)
        db.flush()
        emp.username = sys_user.username
    # Tra cứu mức lương từ position_salary_config (single source of truth)
    pos_code = app_obj.job_posting.position_code if app_obj.job_posting else None
    sal_type = "probation" if contract_type == "Thử việc 2 tháng" else "official"
    sal_cfg = db.query(models.PositionSalaryConfig).filter_by(
        position_code=pos_code, contract_type=sal_type
    ).first() if pos_code else None
    salary = int(sal_cfg.monthly_salary) if sal_cfg and sal_cfg.monthly_salary else 0
    # Tạo hợp đồng lao động với loại do TPTC chọn
    days = _CONTRACT_DURATIONS.get(contract_type, 60)
    contract_count = db.query(func.count(models.LaborContract.contract_code)).scalar() or 0
    contract_code = f"HD-TC-{datetime.now().year}-{contract_count + 1:04d}"
    db.add(models.LaborContract(
        contract_code=contract_code,
        employee_code=emp.employee_code,
        contract_type=contract_type,
        start_date=date.today(),
        end_date=(date.today() + timedelta(days=days)) if days else None,
        basic_salary=salary,
        allowance=0,
        status="active",
    ))
    app_obj.created_employee_code = emp.employee_code
    return emp


# ─── Auth helpers ─────────────────────────────────────────────────────────────

def get_session_user(request: Request, db: Session) -> Optional[models.SysUser]:
    """Khách hàng — cookie user_session, role=customer"""
    token = request.cookies.get(USER_SESSION)
    if not token:
        return None
    try:
        username = serializer.loads(token, max_age=86400 * 30)
        user = db.query(models.SysUser).filter_by(username=username, is_active=True).first()
        return user if user and user.role == "customer" else None
    except BadSignature:
        return None


def get_admin_user(request: Request, db: Session) -> Optional[models.SysUser]:
    """Nhân viên/admin — cookie admin_session, role=admin|staff"""
    token = request.cookies.get(ADMIN_SESSION)
    if not token:
        return None
    try:
        username = serializer.loads(token, max_age=86400)
        user = db.query(models.SysUser).filter_by(username=username, is_active=True).first()
        return user if user and user.role in STAFF_ROLES else None
    except BadSignature:
        return None


def require_admin(request: Request, db: Session = Depends(get_db)):
    user = get_admin_user(request, db)
    if not user:
        raise _LoginRequired()
    return user


def _audit(db: Session, username: str, action: str, table_name: str,
           record_key: str = "", old_val: str = "", new_val: str = ""):
    """Ghi log thao tác vào sys_audit_log."""
    try:
        db.add(models.SysAuditLog(
            username=username, action=action,
            table_name=table_name, record_key=str(record_key)[:200],
            old_value=str(old_val)[:2000] if old_val else None,
            new_value=str(new_val)[:2000] if new_val else None,
        ))
    except Exception:
        pass  # Không để audit lỗi làm dừng nghiệp vụ


def get_cart(request: Request) -> list:
    raw = request.cookies.get("cart", "[]")
    try:
        return json.loads(raw)
    except Exception:
        return []


def set_cart(response, cart: list):
    response.set_cookie("cart", json.dumps(cart), max_age=86400 * 7, httponly=False)


# ─── Auth routes — Khách hàng ─────────────────────────────────────────────────

@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = ""):
    return tr("login.html", {"request": request, "error": None, "next": next})


@app.post("/login")
async def login_post(
    request: Request,
    phone: str = Form(...),
    password: str = Form(...),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    user = (
        db.query(models.SysUser)
        .filter_by(phone=phone, role="customer", is_active=True)
        .first()
    )
    if not user or not pwd_context.verify(password, user.password_hash):
        return tr("login.html", {"request": request, "error": "Số điện thoại hoặc mật khẩu không đúng", "next": next})
    token = serializer.dumps(user.username)
    dest = next if next else "/products"
    response = RedirectResponse(dest, status_code=302)
    response.set_cookie(USER_SESSION, token, max_age=86400 * 30, httponly=True)
    return response


@app.get("/logout")
async def logout():
    response = RedirectResponse("/", status_code=302)
    response.delete_cookie(USER_SESSION)
    return response


# ─── OTP / Quên mật khẩu ──────────────────────────────────────────────────────

import random, string as _string
from datetime import timedelta

OTP_EXPIRE_MINUTES = 10
OTP_MAX_ATTEMPTS   = 5
OTP_RATE_LIMIT_SEC = 60   # Không gửi lại trong vòng 60 giây


def _generate_otp(length: int = 6) -> str:
    return "".join(random.choices(_string.digits, k=length))


def _send_otp_email(to_email: str, otp: str, purpose: str = "reset") -> bool:
    """Gửi OTP qua Gmail. Trả về True nếu thành công."""
    subject = "Mã OTP đặt lại mật khẩu – Thắng Cường"
    if purpose == "verify":
        subject = "Mã OTP xác minh – Thắng Cường"

    html = f"""
    <div style="font-family:'Segoe UI',Arial,sans-serif;max-width:480px;margin:0 auto;">
      <div style="background:linear-gradient(135deg,#1C120C,#C0352A);padding:28px 32px;border-radius:12px 12px 0 0;text-align:center;">
        <h2 style="color:#fff;margin:0;font-size:1.4rem;letter-spacing:.3px;">THẮNG CƯỜNG</h2>
        <p style="color:rgba(255,255,255,.75);margin:6px 0 0;font-size:.85rem;">Hệ thống ERP & Cửa hàng trực tuyến</p>
      </div>
      <div style="background:#fff;padding:32px;border-radius:0 0 12px 12px;border:1px solid #E6DDD2;">
        <p style="color:#5A4E47;font-size:.95rem;margin:0 0 20px;">
          Bạn vừa yêu cầu <strong>{'đặt lại mật khẩu' if purpose == 'reset' else 'xác minh tài khoản'}</strong>.
          Mã OTP của bạn là:
        </p>
        <div style="background:#FEF2F1;border:2px dashed #C0352A;border-radius:10px;padding:20px;text-align:center;margin:0 0 20px;">
          <span style="font-family:'Consolas',monospace;font-size:2.4rem;font-weight:800;
                       color:#C0352A;letter-spacing:8px;display:block;">{otp}</span>
          <p style="color:#9E9088;font-size:.78rem;margin:8px 0 0;">
            Mã hết hạn sau <strong>{OTP_EXPIRE_MINUTES} phút</strong>
          </p>
        </div>
        <p style="color:#9E9088;font-size:.78rem;margin:0;border-top:1px solid #EDE8E2;padding-top:16px;">
          Nếu bạn không thực hiện yêu cầu này, hãy bỏ qua email này.
          <strong>Không chia sẻ mã OTP với bất kỳ ai.</strong>
        </p>
      </div>
    </div>
    """
    return send_email(to_email, subject, html)


def _cleanup_old_otps(db: Session, phone: str):
    """Xóa OTP cũ chưa dùng của SĐT này."""
    db.query(models.OtpRecord).filter(
        models.OtpRecord.phone == phone,
        models.OtpRecord.used == False,
    ).update({"used": True})


# GET: Trang nhập SĐT
@app.get("/forgot-password", response_class=HTMLResponse)
async def forgot_password_page(request: Request):
    return tr("forgot_password.html", {"request": request, "step": "phone", "error": None, "email_hint": None})


# POST: Gửi OTP
@app.post("/forgot-password/send-otp")
async def forgot_password_send_otp(
    request: Request,
    phone: str = Form(...),
    db: Session = Depends(get_db),
):
    phone = phone.strip().replace(" ", "").replace("-", "")

    # Tìm user theo SĐT
    user = db.query(models.SysUser).filter_by(phone=phone, role="customer", is_active=True).first()
    if not user:
        return tr("forgot_password.html", {
            "request": request, "step": "phone", "phone": phone,
            "error": "Không tìm thấy tài khoản với số điện thoại này.",
            "email_hint": None,
        })

    if not user.email:
        return tr("forgot_password.html", {
            "request": request, "step": "phone", "phone": phone,
            "error": "Tài khoản này chưa có email để nhận OTP. Vui lòng liên hệ hỗ trợ.",
            "email_hint": None,
        })

    # Rate limit: không gửi lại trong 60 giây
    recent = db.query(models.OtpRecord).filter(
        models.OtpRecord.phone == phone,
        models.OtpRecord.used == False,
        models.OtpRecord.created_at >= datetime.now() - timedelta(seconds=OTP_RATE_LIMIT_SEC),
    ).first()
    if recent:
        remaining = int(OTP_RATE_LIMIT_SEC - (datetime.now() - recent.created_at).total_seconds())
        return tr("forgot_password.html", {
            "request": request, "step": "phone", "phone": phone,
            "error": f"Vừa gửi OTP. Vui lòng chờ {remaining} giây trước khi gửi lại.",
            "email_hint": None,
        })

    # Tạo OTP mới
    _cleanup_old_otps(db, phone)
    otp = _generate_otp()
    expires = datetime.now() + timedelta(minutes=OTP_EXPIRE_MINUTES)
    db.add(models.OtpRecord(
        phone=phone, code=otp,
        purpose="reset_password",
        expires_at=expires,
    ))
    db.commit()

    # Gửi email
    sent = _send_otp_email(user.email, otp, "reset")

    # Ẩn bớt email để bảo mật (vd: ho***g@gmail.com)
    em = user.email
    parts = em.split("@")
    masked = parts[0][:2] + "***" + parts[0][-1] + "@" + parts[1] if len(parts[0]) > 3 else parts[0][:1] + "***@" + parts[1]

    if not sent:
        # Dev mode: cho xem OTP nếu email chưa cấu hình
        return tr("forgot_password.html", {
            "request": request, "step": "otp", "phone": phone,
            "email_hint": masked,
            "dev_otp": otp,  # Chỉ hiện khi SMTP chưa cấu hình
            "error": None,
        })

    return tr("forgot_password.html", {
        "request": request, "step": "otp", "phone": phone,
        "email_hint": masked, "error": None, "dev_otp": None,
    })


# POST: Xác minh OTP + đổi mật khẩu
@app.post("/forgot-password/verify")
async def forgot_password_verify(
    request: Request,
    phone: str = Form(...),
    otp_code: str = Form(...),
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    phone = phone.strip()
    otp_code = otp_code.strip()

    if len(new_password) < 6:
        return tr("forgot_password.html", {
            "request": request, "step": "otp", "phone": phone,
            "error": "Mật khẩu mới phải có ít nhất 6 ký tự.", "email_hint": "***",
        })

    # Tìm OTP hợp lệ
    otp_rec = db.query(models.OtpRecord).filter(
        models.OtpRecord.phone == phone,
        models.OtpRecord.used == False,
        models.OtpRecord.expires_at > datetime.now(),
    ).order_by(models.OtpRecord.created_at.desc()).first()

    if not otp_rec:
        return tr("forgot_password.html", {
            "request": request, "step": "otp", "phone": phone,
            "error": "Mã OTP đã hết hạn. Vui lòng yêu cầu mã mới.", "email_hint": "***",
        })

    # Kiểm tra số lần nhập sai
    if otp_rec.attempts >= OTP_MAX_ATTEMPTS:
        otp_rec.used = True
        db.commit()
        return tr("forgot_password.html", {
            "request": request, "step": "phone",
            "error": f"Đã nhập sai {OTP_MAX_ATTEMPTS} lần. Vui lòng yêu cầu mã OTP mới.",
            "email_hint": None,
        })

    if otp_rec.code != otp_code:
        otp_rec.attempts += 1
        db.commit()
        remaining_attempts = OTP_MAX_ATTEMPTS - otp_rec.attempts
        return tr("forgot_password.html", {
            "request": request, "step": "otp", "phone": phone,
            "error": f"Mã OTP không đúng. Còn {remaining_attempts} lần thử.",
            "email_hint": "***",
        })

    # OTP đúng — cập nhật mật khẩu
    otp_rec.used = True
    user = db.query(models.SysUser).filter_by(phone=phone, role="customer").first()
    if user:
        user.password_hash  = pwd_context.hash(new_password)
        user.password_plain = None  # xóa plain text vì bảo mật
    db.commit()

    return tr("forgot_password.html", {
        "request": request, "step": "success", "phone": phone,
        "error": None, "email_hint": None,
    })


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request):
    return tr("register.html", {"request": request, "error": None})


@app.post("/register")
async def register_post(
    request: Request,
    phone: str = Form(...),
    password: str = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),          # BẮT BUỘC — dùng nhận OTP quên mật khẩu
    db: Session = Depends(get_db),
):
    phone = phone.strip()
    email = email.strip().lower()

    if not email:
        return tr("register.html", {"request": request, "error": "Email là bắt buộc để nhận mã OTP khi quên mật khẩu."})
    if db.query(models.SysUser).filter_by(phone=phone, role="customer").first():
        return tr("register.html", {"request": request, "error": "Số điện thoại đã được đăng ký."})
    if db.query(models.SysUser).filter_by(username=phone).first():
        return tr("register.html", {"request": request, "error": "Tài khoản với số điện thoại này đã tồn tại."})
    # Kiểm tra email trùng
    if db.query(models.SysUser).filter_by(email=email, role="customer").first():
        return tr("register.html", {"request": request, "error": "Email này đã được dùng cho tài khoản khác."})
    user = models.SysUser(
        username=phone,
        password_hash=pwd_context.hash(password),
        full_name=full_name,
        phone=phone,
        email=email,
        role="customer",
    )
    db.add(user)
    db.flush()
    # Tạo Customer record (CRM) song song với SysUser — liên kết qua username
    if not db.query(models.Customer).filter_by(username=user.username).first():
        count     = db.query(func.count(models.Customer.customer_code)).scalar() or 0
        cust_code = f"KH-{count + 1:04d}"
        db.add(models.Customer(
            code=cust_code,
            username=user.username,
            full_name=full_name,
            phone=phone,
            email=email,
            customer_type="retail",
            is_active=True,
        ))
        _audit(db, phone, "REGISTER", "customer", cust_code)
    db.commit()
    token = serializer.dumps(user.username)
    response = RedirectResponse("/", status_code=302)
    response.set_cookie(USER_SESSION, token, max_age=86400 * 30, httponly=True)
    return response


# ─── Auth routes — Admin/Nhân viên ───────────────────────────────────────────

@app.get("/admin/login", response_class=HTMLResponse)
async def admin_login_page(request: Request, db: Session = Depends(get_db)):
    user = get_admin_user(request, db)
    if user:
        dest = ROLE_DEFAULT_URL.get(user.role, "/admin/")
        resp = RedirectResponse(dest, status_code=302)
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return resp
    # Xóa cookie rác nếu có session không hợp lệ
    resp = templates.TemplateResponse(request, "admin/login.html", {"error": None})
    resp.delete_cookie(ADMIN_SESSION)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp


@app.post("/admin/login")
async def admin_login_post(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = db.query(models.SysUser).filter_by(username=username, is_active=True).first()
    if not user or user.role not in STAFF_ROLES or not pwd_context.verify(password, user.password_hash):
        return tr("admin/login.html", {"request": request, "error": "Tên đăng nhập hoặc mật khẩu không đúng"})
    token = serializer.dumps(user.username)
    redirect_url = ROLE_DEFAULT_URL.get(user.role, "/admin/")
    response = RedirectResponse(redirect_url, status_code=302)
    response.set_cookie(ADMIN_SESSION, token, max_age=86400, httponly=True, samesite="lax")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response


@app.post("/admin/change-password")
async def admin_change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not pwd_context.verify(current_password, user.password_hash):
        referer = request.headers.get("referer", "/admin/")
        return RedirectResponse(f"{referer}?pw_error=wrong", status_code=302)
    user.password_hash = pwd_context.hash(new_password)
    user.password_plain = new_password
    _audit(db, user.username, "CHANGE_PASSWORD", "sys_user", user.username)
    db.commit()
    referer = request.headers.get("referer", "/admin/")
    base = referer.split("?")[0]
    return RedirectResponse(f"{base}?pw_ok=1", status_code=302)


@app.get("/admin/logout")
async def admin_logout(request: Request):
    response = RedirectResponse("/admin/login", status_code=302)
    response.delete_cookie(ADMIN_SESSION)
    response.delete_cookie(USER_SESSION)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return response


@app.get("/admin/reset")
async def admin_reset():
    """Xóa sạch HTTP cache + cookie của trình duyệt, chấm dứt mọi vòng lặp redirect."""
    resp = RedirectResponse("/admin/login", status_code=302)
    resp.delete_cookie(ADMIN_SESSION)
    resp.delete_cookie(USER_SESSION)
    resp.delete_cookie("cart")
    # Clear-Site-Data: xóa TOÀN BỘ cache HTTP, cookie, storage cho origin này
    resp.headers["Clear-Site-Data"] = '"cache", "cookies", "storage"'
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    return resp


# ─── Shop routes ──────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def company_home(request: Request, db: Session = Depends(get_db)):
    featured = db.query(models.Product).filter_by(is_active=True).limit(8).all()
    categories = db.query(models.SysCategory).filter_by(is_active=True).all()
    return tr("landing.html", {"request": request, "featured": featured, "categories": categories})


@app.get("/products", response_class=HTMLResponse)
async def product_list(
    request: Request,
    q: str = "",
    category_code: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = get_session_user(request, db)
    cart = get_cart(request)
    query = db.query(models.Product).filter_by(is_active=True)
    if q:
        query = query.filter(
            or_(models.Product.name.ilike(f"%{q}%"), models.Product.product_code.ilike(f"%{q}%"))
        )
    if category_code:
        query = query.filter_by(category_code=category_code)
    total = query.count()
    pages = max(1, math.ceil(total / ITEMS_PER_PAGE))
    products = query.offset((page - 1) * ITEMS_PER_PAGE).limit(ITEMS_PER_PAGE).all()
    categories = db.query(models.SysCategory).filter_by(is_active=True).all()
    return tr(
        "shop/products.html",
        {
            "request": request, "user": user, "products": products,
            "categories": categories, "q": q, "category_code": category_code,
            "page": page, "pages": pages, "total": total, "cart_count": len(cart),
        },
    )


@app.get("/products/{product_code}", response_class=HTMLResponse)
async def product_detail(
    request: Request, product_code: str, db: Session = Depends(get_db)
):
    user = get_session_user(request, db)
    cart = get_cart(request)
    product = db.query(models.Product).filter_by(product_code=product_code, is_active=True).first()
    if not product:
        raise HTTPException(404, "Sản phẩm không tồn tại")
    inventory = (
        db.query(models.Inventory)
        .filter_by(product_code=product_code)
        .all()
    )
    total_stock = sum(i.quantity for i in inventory)
    lots = db.query(models.ProductLot).filter_by(product_code=product_code, is_active=True).all()
    tones = db.query(models.ProductTone).filter_by(product_code=product_code, is_active=True).all()
    related = (
        db.query(models.Product)
        .filter(
            models.Product.category_code == product.category_code,
            models.Product.product_code != product_code,
            models.Product.is_active == True,
        )
        .limit(4)
        .all()
    )
    return tr(
        "shop/product_detail.html",
        {
            "request": request, "user": user, "product": product,
            "total_stock": total_stock, "lots": lots, "tones": tones,
            "related": related, "cart_count": len(cart),
        },
    )


@app.post("/cart/add")
async def cart_add(
    request: Request,
    product_code: str = Form(...),
    quantity: int = Form(1),
    lot_code: str = Form(""),
    tone_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse(f"/login?next=/products/{product_code}", status_code=302)
    product = db.query(models.Product).filter_by(product_code=product_code, is_active=True).first()
    if not product:
        raise HTTPException(404)
    cart = get_cart(request)
    key = f"{product_code}-{lot_code}-{tone_code}"
    for item in cart:
        if item["key"] == key:
            item["qty"] += quantity
            break
    else:
        cart.append({
            "key": key,
            "product_code": product_code,
            "lot_code": lot_code,
            "tone_code": tone_code,
            "qty": quantity,
            "name": product.name,
            "price": product.sale_price,
            "original_price": float(product.price),
            "discount_pct": product.effective_discount_pct,
            "image": product.image_url or "",
        })
    response = RedirectResponse(f"/products/{product_code}", status_code=302)
    set_cart(response, cart)
    return response


@app.post("/buy-now")
async def buy_now(
    request: Request,
    product_code: str = Form(...),
    quantity: int = Form(1),
    lot_code: str = Form(""),
    tone_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse(f"/login?next=/products/{product_code}", status_code=302)
    product = db.query(models.Product).filter_by(product_code=product_code, is_active=True).first()
    if not product:
        raise HTTPException(404)
    cart = [{
        "key": f"{product_code}-{lot_code}-{tone_code}",
        "product_code": product_code,
        "lot_code": lot_code,
        "tone_code": tone_code,
        "qty": quantity,
        "name": product.name,
        "price": product.sale_price,
        "original_price": float(product.price),
        "discount_pct": product.effective_discount_pct,
        "image": product.image_url or "",
    }]
    response = RedirectResponse("/checkout", status_code=302)
    set_cart(response, cart)
    return response


@app.get("/cart", response_class=HTMLResponse)
async def cart_view(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login?next=/cart", status_code=302)
    cart = get_cart(request)
    total = sum(i["qty"] * i["price"] for i in cart)
    return tr(
        "shop/cart.html",
        {"request": request, "user": user, "cart": cart, "total": total, "cart_count": len(cart)},
    )


@app.post("/cart/update")
async def cart_update(request: Request):
    form = await request.form()
    cart = get_cart(request)
    for item in cart:
        qty_key = f"qty_{item['key']}"
        if qty_key in form:
            new_qty = int(form[qty_key])
            item["qty"] = max(0, new_qty)
    cart = [i for i in cart if i["qty"] > 0]
    response = RedirectResponse("/cart", status_code=302)
    set_cart(response, cart)
    return response


@app.post("/cart/remove")
async def cart_remove(request: Request, key: str = Form(...)):
    cart = get_cart(request)
    cart = [i for i in cart if i["key"] != key]
    response = RedirectResponse("/cart", status_code=302)
    set_cart(response, cart)
    return response


@app.get("/api/products/by-size")
async def api_products_by_size(size: str = "", db: Session = Depends(get_db)):
    query = db.query(models.Product).filter_by(is_active=True)
    if size:
        query = query.filter(models.Product.size == size)
    products = query.order_by(models.Product.name).all()
    return [{"code": p.product_code, "name": p.name, "price": float(p.price), "size": p.size or ""} for p in products]


@app.get("/api/discount/validate")
async def api_discount_validate(code: str, total: float, db: Session = Depends(get_db)):
    today = date.today()
    disc = db.query(models.OrderDiscount).filter(
        models.OrderDiscount.discount_code == code.strip().upper(),
        models.OrderDiscount.is_active == True,
    ).first()
    if not disc:
        return {"valid": False, "message": "Mã giảm giá không tồn tại hoặc đã bị vô hiệu hóa."}
    if disc.from_date and today < disc.from_date:
        return {"valid": False, "message": "Mã giảm giá chưa có hiệu lực."}
    if disc.to_date and today > disc.to_date:
        return {"valid": False, "message": "Mã giảm giá đã hết hạn."}
    if disc.max_uses is not None and disc.used_count >= disc.max_uses:
        return {"valid": False, "message": "Mã giảm giá đã hết lượt sử dụng."}
    if float(disc.min_order_value or 0) > total:
        return {
            "valid": False,
            "message": f"Đơn hàng tối thiểu {'{:,.0f}'.format(float(disc.min_order_value))}đ để dùng mã này.",
        }
    if disc.discount_type == "percent":
        amount = round(total * float(disc.value) / 100)
    else:
        amount = min(float(disc.value), total)
    return {
        "valid": True,
        "message": f"{disc.name} — giảm {'{}%'.format(int(disc.value)) if disc.discount_type == 'percent' else '{:,.0f}đ'.format(float(disc.value))}",
        "discount_amount": amount,
        "final_total": total - amount,
        "discount_code": disc.discount_code,
    }


@app.get("/checkout", response_class=HTMLResponse)
async def checkout_page(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login?next=/checkout", status_code=302)
    cart = get_cart(request)
    if not cart:
        return RedirectResponse("/cart", status_code=302)
    total = sum(i["qty"] * i["price"] for i in cart)
    return tr(
        "shop/checkout.html",
        {"request": request, "user": user, "cart": cart, "total": total, "cart_count": len(cart)},
    )


@app.post("/checkout")
async def checkout_post(
    request: Request,
    customer_name: str = Form(...),
    customer_phone: str = Form(...),
    customer_address: str = Form(...),
    payment_method: str = Form("cod"),
    note: str = Form(""),
    discount_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login?next=/checkout", status_code=302)
    cart = get_cart(request)
    if not cart:
        return RedirectResponse("/cart", status_code=302)

    subtotal = sum(i["qty"] * i["price"] for i in cart)

    # Apply discount code if provided
    discount_amount = 0.0
    applied_discount = None
    if discount_code.strip():
        today = date.today()
        disc = db.query(models.OrderDiscount).filter(
            models.OrderDiscount.discount_code == discount_code.strip().upper(),
            models.OrderDiscount.is_active == True,
        ).first()
        if disc and (not disc.from_date or today >= disc.from_date) \
                and (not disc.to_date or today <= disc.to_date) \
                and (disc.max_uses is None or disc.used_count < disc.max_uses) \
                and subtotal >= float(disc.min_order_value or 0):
            if disc.discount_type == "percent":
                discount_amount = round(subtotal * float(disc.value) / 100)
            else:
                discount_amount = min(float(disc.value), subtotal)
            applied_discount = disc

    total_amount = subtotal - discount_amount

    # Generate order code
    count = db.query(func.count(models.OrderHeader.order_code)).scalar()
    order_code = f"TC{datetime.now().strftime('%y%m%d')}{count + 1:04d}"

    order = models.OrderHeader(
        order_code=order_code,
        customer_username=user.username if user else None,
        customer_name=customer_name,
        customer_phone=customer_phone,
        customer_address=customer_address,
        payment_method=payment_method,
        subtotal=subtotal,
        discount_amount=discount_amount,
        total_amount=total_amount,
        note=note,
        status="pending",
        source="online",
    )
    db.add(order)
    db.flush()

    for idx, item in enumerate(cart, 1):
        detail = models.OrderDetail(
            order_code=order.order_code,
            line_no=idx,
            product_code=item["product_code"],
            lot_code=item.get("lot_code", "") or "",
            tone_code=item.get("tone_code", "") or "",
            quantity=item["qty"],
            unit_price=item["price"],
            discount_pct=0,
            line_total=item["qty"] * item["price"],
        )
        db.add(detail)

    if applied_discount:
        db.add(models.OrderDiscountDetail(
            order_code=order.order_code,
            discount_code=applied_discount.code,
            discount_amount=discount_amount,
        ))
        applied_discount.used_count += 1

    db.commit()

    response = RedirectResponse(f"/order-success/{order_code}", status_code=302)
    response.delete_cookie("cart")
    return response


@app.get("/order-success/{order_code}", response_class=HTMLResponse)
async def order_success(request: Request, order_code: str, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order:
        raise HTTPException(404)
    return tr(
        "shop/order_success.html",
        {"request": request, "user": user, "order": order, "cart_count": 0},
    )


@app.get("/my-orders", response_class=HTMLResponse)
async def my_orders(request: Request, db: Session = Depends(get_db)):
    user = get_session_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    orders = (
        db.query(models.OrderHeader)
        .filter_by(customer_username=user.username)
        .order_by(desc(models.OrderHeader.created_at))
        .all()
    )
    return tr(
        "shop/my_orders.html",
        {"request": request, "user": user, "orders": orders, "cart_count": 0},
    )


# ─── Admin routes ─────────────────────────────────────────────────────────────

@app.get("/admin/", response_class=HTMLResponse)
async def admin_dashboard(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    total_orders = db.query(func.count(models.OrderHeader.order_code)).scalar()
    pending_orders = db.query(func.count(models.OrderHeader.order_code)).filter_by(status="pending").scalar()
    total_products = db.query(func.count(models.Product.product_code)).filter_by(is_active=True).scalar()
    total_employees = db.query(func.count(models.Employee.employee_code)).filter_by(status="active").scalar()

    revenue_row = db.query(func.sum(models.OrderHeader.total_amount)).filter(
        models.OrderHeader.status.in_(["confirmed", "delivered"])
    ).scalar()
    total_revenue = float(revenue_row or 0)

    recent_orders = (
        db.query(models.OrderHeader)
        .order_by(desc(models.OrderHeader.created_at))
        .limit(10)
        .all()
    )

    low_stock = (
        db.query(models.Inventory, models.Product, models.Warehouse)
        .join(models.Product, models.Inventory.product_code == models.Product.product_code)
        .join(models.Warehouse, models.Inventory.warehouse_code == models.Warehouse.warehouse_code)
        .filter(models.Inventory.quantity < 50)
        .limit(10)
        .all()
    )

    pending_discounts = db.query(func.count(models.DiscountProposal.proposal_id)).filter_by(status="pending").scalar() or 0

    return tr(
        "admin/dashboard.html",
        {
            "request": request, "user": user,
            "total_orders": total_orders, "pending_orders": pending_orders,
            "total_products": total_products, "total_employees": total_employees,
            "total_revenue": total_revenue, "recent_orders": recent_orders,
            "low_stock": low_stock, "pending_discounts": pending_discounts,
        },
    )


@app.get("/admin/orders", response_class=HTMLResponse)
async def admin_orders(
    request: Request,
    status: str = "",
    q: str = "",
    sort: str = "newest",   # newest | oldest
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "orders"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    query = db.query(models.OrderHeader)
    if status:
        query = query.filter(models.OrderHeader.status == status)
    if q:
        query = query.filter(
            or_(
                models.OrderHeader.order_code.ilike(f"%{q}%"),
                models.OrderHeader.customer_name.ilike(f"%{q}%"),
                models.OrderHeader.customer_phone.ilike(f"%{q}%"),
            )
        )
    total = query.count()
    pages = max(1, math.ceil(total / 20))
    order_by = models.OrderHeader.created_at if sort == "oldest" else desc(models.OrderHeader.created_at)
    orders = query.order_by(order_by).offset((page - 1) * 20).limit(20).all()
    return tr(
        "admin/orders.html",
        {
            "request": request, "user": user, "orders": orders,
            "status_filter": status, "q": q, "sort": sort,
            "page": page, "pages": pages, "total": total,
        },
    )


@app.get("/admin/orders/{order_code}", response_class=HTMLResponse)
async def admin_order_detail(request: Request, order_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "orders"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order:
        raise HTTPException(404)
    payments = db.query(models.OrderPayment).filter_by(order_code=order_code)\
                  .order_by(models.OrderPayment.payment_date).all()
    total_paid = sum(float(p.amount) for p in payments)
    returns = db.query(models.OrderReturn).filter_by(order_code=order_code)\
               .order_by(desc(models.OrderReturn.return_date)).all()
    msg = request.query_params.get("msg")
    return tr(
        "admin/order_detail.html",
        {"request": request, "user": user, "order": order,
         "payments": payments, "total_paid": total_paid,
         "returns": returns, "msg": msg},
    )


def _deduct_stock_for_detail(db: Session, order, detail, username: str):
    """Trừ kho theo product_code — 1 dòng duy nhất per (warehouse, product)."""
    remaining = detail.quantity
    # Lấy tất cả dòng inventory của sản phẩm (thường chỉ 1 dòng/kho sau khi gộp)
    inv_rows = db.query(models.Inventory).filter(
        models.Inventory.product_code == detail.product_code,
        models.Inventory.quantity > 0,
    ).order_by(desc(models.Inventory.quantity)).all()

    seq = 0
    for inv in inv_rows:
        if remaining <= 0:
            break
        deduct = min(remaining, inv.quantity)
        inv.quantity -= deduct
        remaining -= deduct
        seq += 1
        # txn_code duy nhất theo đơn + sản phẩm + sequence (không dùng timestamp để tránh trùng)
        txn_code = f"XK-{order.order_code}-{detail.product_code[:8]}-{seq}"
        txn = models.StockTransaction(
            txn_code=txn_code,
            warehouse_code=inv.warehouse_code,
            product_code=detail.product_code,
            lot_code=inv.lot_code or None,
            tone_code=inv.tone_code or None,
            transaction_type="out",
            quantity=deduct,
            reference_type="order",
            reference_key=order.order_code,
            note=f"Xuất kho - Xác nhận đơn {order.order_code}",
            created_by=username,
        )
        db.add(txn)


@app.post("/admin/orders/{order_code}/confirm")
async def admin_order_confirm(
    request: Request, order_code: str, db: Session = Depends(get_db)
):
    user = require_admin(request, db)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order or order.status != "pending":
        raise HTTPException(400, "Không thể xác nhận đơn hàng này")

    for detail in order.details:
        _deduct_stock_for_detail(db, order, detail, user.username)

    order.status = "confirmed"
    order.confirmed_by = user.username
    order.confirmed_at = datetime.now()
    _audit(db, user.username, "CONFIRM_ORDER", "order_header", order_code)
    db.commit()
    return RedirectResponse(f"/admin/orders/{order_code}", status_code=302)


@app.post("/admin/orders/{order_code}/cancel")
async def admin_order_cancel(
    request: Request,
    order_code: str,
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order or order.status not in ("pending", "confirmed"):
        raise HTTPException(400)
    order.status = "cancelled"
    cancel = models.OrderCancel(
        order_code=order.order_code,
        reason=reason,
        cancelled_by=user.username,
    )
    db.add(cancel)
    db.commit()
    return RedirectResponse(f"/admin/orders/{order_code}", status_code=302)


@app.post("/admin/orders/{order_code}/deliver")
async def admin_order_deliver(request: Request, order_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order or order.status != "confirmed":
        raise HTTPException(400)

    order.status = "delivered"
    order.delivered_at = datetime.now()
    order.payment_status = "paid" if order.payment_method == "cod" else order.payment_status
    _audit(db, user.username, "DELIVER_ORDER", "order_header", order_code)
    # Tạo khoản phải thu (AccountReceivable) nếu chưa thanh toán và chưa có bản ghi
    existing_ar = db.query(models.AccountReceivable).filter_by(order_code=order_code).first()
    if not existing_ar and order.payment_status != "paid":
        # Tìm Customer record theo phone hoặc username
        customer = None
        if order.customer_username:
            su = db.query(models.SysUser).filter_by(username=order.customer_username).first()
            if su and su.phone:
                customer = db.query(models.Customer).filter_by(phone=su.phone).first()
        customer_code = customer.customer_code if customer else None
        db.add(models.AccountReceivable(
            order_code=order_code,
            customer_code=customer_code,
            invoice_date=date.today(),
            due_date=date.today(),
            amount=order.total_amount,
            paid_amount=0,
            status="unpaid",
        ))
    db.commit()
    return RedirectResponse(f"/admin/orders/{order_code}", status_code=302)




@app.get("/api/tone-stock/{product_code}")
async def api_tone_stock(product_code: str, db: Session = Depends(get_db)):
    """Trả về tổng tồn kho sản phẩm (không phân biệt tone vì kho gộp 1 dòng)."""
    total = db.query(func.coalesce(func.sum(models.Inventory.quantity), 0))\
               .filter_by(product_code=product_code).scalar() or 0
    return {"total": int(total)}


@app.get("/api/products/search")
async def api_products_search(q: str = "", db: Session = Depends(get_db)):
    if not q:
        return []
    products = (
        db.query(models.Product)
        .filter(
            models.Product.is_active == True,
            or_(
                models.Product.name.ilike(f"%{q}%"),
                models.Product.product_code.ilike(f"%{q}%"),
            ),
        )
        .limit(12)
        .all()
    )
    return [{"code": p.product_code, "name": p.name, "unit": p.unit} for p in products]


@app.get("/admin/products", response_class=HTMLResponse)
async def admin_products(
    request: Request,
    q: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    query = db.query(models.Product)
    if q:
        query = query.filter(
            or_(models.Product.name.ilike(f"%{q}%"), models.Product.product_code.ilike(f"%{q}%"))
        )
    total = query.count()
    pages = max(1, math.ceil(total / 20))
    products = query.order_by(models.Product.product_code).offset((page - 1) * 20).limit(20).all()
    categories = db.query(models.SysCategory).filter_by(is_active=True).all()
    return tr(
        "admin/products.html",
        {
            "request": request, "user": user, "products": products,
            "q": q, "page": page, "pages": pages, "total": total, "categories": categories,
        },
    )


@app.post("/admin/products/add")
async def admin_product_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    category_code: str = Form(""),
    unit: str = Form("m2"),
    size: str = Form(""),
    surface: str = Form(""),
    material: str = Form(""),
    price: float = Form(...),
    cost_price: float = Form(0),
    image_url: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*") and not _can(user.role, "products_edit"):
        raise HTTPException(403, "Không có quyền thêm sản phẩm")
    product = models.Product(
        code=code, name=name,
        category_code=category_code if category_code else None,
        unit=unit, size=size, surface=surface, material=material,
        price=price, cost_price=cost_price,
        image_url=image_url, description=description,
    )
    db.add(product)
    db.commit()
    return RedirectResponse("/admin/products", status_code=302)


@app.post("/admin/products/{product_code}/edit")
async def admin_product_edit(
    request: Request,
    product_code: str,
    name: str = Form(...),
    price: float = Form(...),
    cost_price: float = Form(0),
    size: str = Form(""),
    surface: str = Form(""),
    material: str = Form(""),
    image_url: str = Form(""),
    description: str = Form(""),
    is_active: bool = Form(True),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    # Chỉ Phòng Kinh doanh (KD, TPKD) và admin được sửa sản phẩm
    if not _can(user.role, "*") and not _can(user.role, "products_edit"):
        raise HTTPException(403, "Không có quyền chỉnh sửa sản phẩm")
    product = db.query(models.Product).filter_by(product_code=product_code).first()
    if not product:
        raise HTTPException(404)
    product.name = name
    product.price = price
    product.cost_price = cost_price
    # discount_pct KHÔNG được sửa qua form này — dùng hệ thống Đề xuất giảm giá
    product.size = size
    product.surface = surface
    product.material = material
    product.image_url = image_url
    product.description = description
    product.is_active = is_active
    db.commit()
    return RedirectResponse("/admin/products", status_code=302)


@app.get("/admin/inventory", response_class=HTMLResponse)
async def admin_inventory(
    request: Request,
    warehouse_code: str = "",
    q: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "inventory") and not _can(user.role, "warehouse_view"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    query = (
        db.query(models.Inventory, models.Product, models.Warehouse)
        .join(models.Product, models.Inventory.product_code == models.Product.product_code)
        .join(models.Warehouse, models.Inventory.warehouse_code == models.Warehouse.warehouse_code)
    )
    if warehouse_code:
        query = query.filter(models.Inventory.warehouse_code == warehouse_code)
    if q:
        query = query.filter(
            or_(models.Product.name.ilike(f"%{q}%"), models.Product.product_code.ilike(f"%{q}%"))
        )
    total = query.count()
    pages = max(1, math.ceil(total / 20))
    rows = query.offset((page - 1) * 20).limit(20).all()
    warehouses = db.query(models.Warehouse).filter_by(is_active=True).all()
    return tr(
        "admin/inventory.html",
        {
            "request": request, "user": user, "rows": rows,
            "warehouses": warehouses, "warehouse_code": warehouse_code,
            "q": q, "page": page, "pages": pages, "total": total,
        },
    )


@app.post("/admin/inventory/adjust")
async def admin_inventory_adjust(
    request: Request,
    product_code: str = Form(...),
    warehouse_code: str = Form(...),
    lot_code: str = Form(""),
    tone_code: str = Form(""),
    quantity: int = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "inventory"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)

    lot_val = lot_code or ""
    tone_val = tone_code or ""

    inv = db.query(models.Inventory).filter_by(
        product_code=product_code,
        warehouse_code=warehouse_code,
        lot_code=lot_val,
        tone_code=tone_val,
    ).first()

    if inv:
        inv.quantity = quantity
    else:
        inv = models.Inventory(
            product_code=product_code,
            warehouse_code=warehouse_code,
            lot_code=lot_val,
            tone_code=tone_val,
            quantity=quantity,
        )
        db.add(inv)

    count_txn = db.query(func.count(models.StockTransaction.txn_code)).scalar() or 0
    txn_code = f"NK-{datetime.now().strftime('%Y%m%d')}-{count_txn + 1:04d}"
    txn = models.StockTransaction(
        txn_code=txn_code,
        warehouse_code=warehouse_code,
        product_code=product_code,
        lot_code=lot_code or None,
        tone_code=tone_code or None,
        transaction_type="adjust",
        quantity=quantity,
        note=note,
        created_by=user.username,
    )
    db.add(txn)
    db.commit()
    return RedirectResponse("/admin/inventory", status_code=302)


# ─── Discount Proposals ───────────────────────────────────────────────────────

@app.get("/admin/discounts", response_class=HTMLResponse)
async def admin_discounts(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "discounts"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    # Distinct sizes from products for the filter dropdown
    sizes = [r[0] for r in db.query(models.Product.size).filter(
        models.Product.is_active == True, models.Product.size != None, models.Product.size != ""
    ).distinct().order_by(models.Product.size).all()]
    # My proposals (KD sees own; TPKD/admin see all)
    pq = db.query(models.DiscountProposal).order_by(desc(models.DiscountProposal.created_at))
    if not _can(user.role, "discount_approve") and not _can(user.role, "*"):
        pq = pq.filter(models.DiscountProposal.created_by == user.username)
    proposals = pq.limit(30).all()
    pending_count = db.query(func.count(models.DiscountProposal.proposal_id)).filter_by(status="pending").scalar() or 0
    msg = request.query_params.get("msg")
    return tr("admin/discounts.html", {
        "request": request, "user": user,
        "sizes": sizes, "proposals": proposals,
        "pending_count": pending_count, "today": date.today(), "msg": msg,
    })


@app.post("/admin/discounts/propose")
async def admin_discount_propose(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "discounts"):
        raise HTTPException(403)
    # Đọc toàn bộ form một lần duy nhất để getlist hoạt động đúng
    body_bytes = await request.body()
    import urllib.parse as _up
    parsed = _up.parse_qs(body_bytes.decode("utf-8"), keep_blank_values=False)
    discount_pct  = float(parsed.get("discount_pct",  ["0"])[0])
    from_date     = parsed.get("from_date",  [""])[0]
    to_date       = parsed.get("to_date",    [""])[0]
    reason        = parsed.get("reason",     [""])[0].strip()
    product_codes = [v.strip() for v in parsed.get("product_ids", []) if v.strip()]
    if not product_codes:
        return RedirectResponse("/admin/discounts?msg=no_products", 302)
    proposal = models.DiscountProposal(
        discount_pct=max(0.0, min(100.0, discount_pct)),
        from_date=date.fromisoformat(from_date),
        to_date=date.fromisoformat(to_date),
        reason=reason.strip(),
        status="pending",
        created_by=user.username,
    )
    db.add(proposal)
    db.flush()
    for pcode in product_codes:
        p = db.query(models.Product).filter_by(product_code=pcode).first()
        if p:
            db.add(models.DiscountProposalItem(proposal_id=proposal.proposal_id, product_code=pcode))
    db.commit()
    return RedirectResponse("/admin/discounts?msg=proposed", 302)


@app.get("/admin/discounts/review", response_class=HTMLResponse)
async def admin_discounts_review(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "discount_approve") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    status_filter = request.query_params.get("status", "pending")
    pq = db.query(models.DiscountProposal).order_by(desc(models.DiscountProposal.created_at))
    if status_filter in ("pending", "approved", "rejected"):
        pq = pq.filter(models.DiscountProposal.status == status_filter)
    proposals = pq.limit(50).all()
    pending_count = db.query(func.count(models.DiscountProposal.proposal_id)).filter_by(status="pending").scalar() or 0
    msg = request.query_params.get("msg")
    return tr("admin/discount_review.html", {
        "request": request, "user": user,
        "proposals": proposals, "pending_count": pending_count,
        "status_filter": status_filter, "msg": msg,
    })


@app.post("/admin/discounts/{proposal_id}/approve")
async def admin_discount_approve(request: Request, proposal_id: int, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "discount_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    proposal = db.query(models.DiscountProposal).filter_by(id=proposal_id).first()
    if not proposal or proposal.status != "pending":
        return RedirectResponse("/admin/discounts/review?msg=not_found", 302)
    proposal.status = "approved"
    proposal.reviewed_by = user.username
    proposal.reviewed_at = datetime.now()
    _audit(db, user.username, "APPROVE_DISCOUNT", "discount_proposal", str(proposal_id),
           new_val=f"{proposal.discount_pct}% for {len(proposal.items)} products")
    # Apply discount to all products in proposal
    for item in proposal.items:
        p = item.product
        if p:
            p.discount_pct = proposal.discount_pct
            p.discount_from = proposal.from_date
            p.discount_to = proposal.to_date
    db.commit()
    return RedirectResponse("/admin/discounts/review?msg=approved", 302)


@app.post("/admin/discounts/{proposal_id}/reject")
async def admin_discount_reject(
    request: Request, proposal_id: int, db: Session = Depends(get_db),
    reject_reason: str = Form(""),
):
    user = require_admin(request, db)
    if not _can(user.role, "discount_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    proposal = db.query(models.DiscountProposal).filter_by(id=proposal_id).first()
    if not proposal or proposal.status != "pending":
        return RedirectResponse("/admin/discounts/review?msg=not_found", 302)
    proposal.status = "rejected"
    proposal.reviewed_by = user.username
    proposal.reviewed_at = datetime.now()
    proposal.reject_reason = reject_reason.strip()
    db.commit()
    return RedirectResponse("/admin/discounts/review?msg=rejected", 302)


# ─── Sales stats ──────────────────────────────────────────────────────────────

@app.get("/admin/sales-stats", response_class=HTMLResponse)
async def admin_sales_stats(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "sales_stats"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)

    now = datetime.now()
    year = int(request.query_params.get("year", now.year))

    # Monthly breakdown for the selected year
    from sqlalchemy import extract
    monthly_raw = (
        db.query(
            extract("month", models.OrderHeader.order_date).label("month"),
            func.count(models.OrderHeader.order_code).label("orders"),
            func.coalesce(func.sum(models.OrderHeader.total_amount), 0).label("revenue"),
        )
        .filter(
            extract("year", models.OrderHeader.order_date) == year,
            models.OrderHeader.status.in_(["confirmed", "delivered"]),
        )
        .group_by(extract("month", models.OrderHeader.order_date))
        .order_by(extract("month", models.OrderHeader.order_date))
        .all()
    )
    monthly = [{"month": int(r.month), "year": year, "revenue": float(r.revenue), "orders": int(r.orders)} for r in monthly_raw]

    # Status counts (all time)
    status_counts = {}
    for s in ["pending", "confirmed", "delivered", "cancelled"]:
        status_counts[s] = db.query(func.count(models.OrderHeader.order_code)).filter_by(status=s).scalar() or 0

    # Total revenue (confirmed + delivered, all time)
    total_revenue = float(
        db.query(func.coalesce(func.sum(models.OrderHeader.total_amount), 0))
        .filter(models.OrderHeader.status.in_(["confirmed", "delivered"]))
        .scalar()
    )
    total_orders = db.query(func.count(models.OrderHeader.order_code)).scalar() or 0

    # Top 10 products by qty sold
    top_products_raw = (
        db.query(
            models.Product.name,
            models.Product.product_code,
            func.sum(models.OrderDetail.quantity).label("qty"),
            func.sum(models.OrderDetail.line_total).label("revenue"),
        )
        .join(models.OrderDetail, models.OrderDetail.product_code == models.Product.product_code)
        .join(models.OrderHeader, models.OrderHeader.order_code == models.OrderDetail.order_code)
        .filter(models.OrderHeader.status.in_(["confirmed", "delivered"]))
        .group_by(models.Product.product_code)
        .order_by(desc("qty"))
        .limit(10)
        .all()
    )
    top_products = [{"name": r.name, "code": r.code, "qty": int(r.qty), "revenue": float(r.revenue)} for r in top_products_raw]

    return tr("admin/sales_stats.html", {
        "request": request, "user": user,
        "monthly": monthly, "top_products": top_products,
        "status_counts": status_counts, "total_revenue": total_revenue,
        "total_orders": total_orders, "year": year,
    })


# ─── ERP routes (factory management) ─────────────────────────────────────────

@app.get("/erp/", response_class=HTMLResponse)
async def erp_dashboard(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _has_erp_access(user.role):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    total_employees = db.query(func.count(models.Employee.employee_code)).filter_by(status="active").scalar()
    pending_leaves = db.query(func.count(models.LeaveRequest.request_code)).filter_by(status="pending").scalar()
    open_vacancies = db.query(func.count()).select_from(models.PositionVacancy).filter_by(status="open").scalar()
    payroll_total = db.query(func.sum(models.SalarySlip.net_salary)).join(models.PayrollBatch).filter(
        models.PayrollBatch.period_month == datetime.now().month,
        models.PayrollBatch.period_year == datetime.now().year,
    ).scalar() or 0
    dept_stats = (
        db.query(models.SysDepartment.name, func.count(models.Employee.employee_code))
        .join(models.Employee, models.Employee.department_code == models.SysDepartment.department_code)
        .filter(models.Employee.status == "active")
        .group_by(models.SysDepartment.name)
        .all()
    )
    return tr(
        "erp/dashboard.html",
        {
            "request": request, "user": user,
            "total_employees": total_employees,
            "pending_leaves": pending_leaves,
            "open_vacancies": open_vacancies,
            "payroll_total": float(payroll_total),
            "dept_stats": dept_stats,
        },
    )


@app.get("/erp/employees", response_class=HTMLResponse)
async def erp_employees(
    request: Request,
    q: str = "",
    dept_code: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)

    def _build(status_val: str):
        qr = db.query(models.Employee).filter_by(status=status_val)
        if q:
            qr = qr.filter(or_(
                models.Employee.full_name.ilike(f"%{q}%"),
                models.Employee.employee_code.ilike(f"%{q}%"),
            ))
        if dept_code:
            qr = qr.filter_by(department_code=dept_code)
        return qr.order_by(models.Employee.full_name).all()

    employees_active     = _build("active")
    employees_terminated = _build("terminated")
    departments = db.query(models.SysDepartment).filter_by(is_active=True).all()
    positions   = db.query(models.Position).filter_by(is_active=True).all()
    return tr("erp/employees.html", {
        "request": request, "user": user,
        "employees_active": employees_active,
        "employees_terminated": employees_terminated,
        "departments": departments, "positions": positions,
        "q": q, "dept_code": dept_code,
        "ROLE_PREFIXES": ROLE_PREFIXES, "ROLE_DISPLAY": ROLE_DISPLAY,
    })


@app.post("/erp/employees/add")
async def erp_employee_add(
    request: Request,
    full_name: str = Form(...),
    sys_role: str = Form(...),
    date_of_birth: str = Form(""),
    gender: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
    address: str = Form(""),
    department_code: str = Form(""),
    position_code: str = Form(""),
    hire_date: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    if sys_role not in ROLE_PREFIXES:
        raise HTTPException(400, "Role không hợp lệ")
    # Sinh mã nhân viên tự động
    year = datetime.now().year
    count = db.query(func.count(models.Employee.employee_code)).scalar() or 0
    emp_code = f"TC-{year}-{count + 1:04d}"
    emp = models.Employee(
        code=emp_code, full_name=full_name,
        date_of_birth=date.fromisoformat(date_of_birth) if date_of_birth else None,
        gender=gender, phone=phone, email=email, address=address,
        department_code=department_code or None,
        position_code=position_code or None,
        hire_date=date.fromisoformat(hire_date) if hire_date else date.today(),
        status="active",
    )
    db.add(emp)
    db.flush()
    # Tạo tài khoản hệ thống
    username = generate_staff_username(sys_role, db)
    default_pw = "thangcuong@123"
    sys_user = models.SysUser(
        username=username,
        password_hash=pwd_context.hash(default_pw),
        password_plain=default_pw,
        full_name=full_name, phone=phone, email=email,
        role=sys_role,
    )
    db.add(sys_user)
    db.flush()
    emp.username = sys_user.username
    # Tự động tạo hợp đồng lao động cơ bản
    contract_count = db.query(func.count(models.LaborContract.contract_code)).scalar() or 0
    contract_code = f"HD-TC-{datetime.now().year}-{contract_count + 1:04d}"
    db.add(models.LaborContract(
        contract_code=contract_code,
        employee_code=emp.employee_code,
        contract_type="Thử việc 2 tháng",
        start_date=emp.hire_date or date.today(),
        end_date=(emp.hire_date or date.today()) + timedelta(days=60),
        basic_salary=0,
        allowance=0,
        status="active",
    ))
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp.employee_code}", status_code=302)


@app.get("/erp/employees/{emp_code}", response_class=HTMLResponse)
async def erp_employee_detail(request: Request, emp_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp:
        raise HTTPException(404)
    contracts   = db.query(models.LaborContract).filter_by(employee_code=emp_code).all()
    slips       = db.query(models.SalarySlip).filter_by(employee_code=emp_code)\
                   .order_by(desc(models.SalarySlip.created_at)).limit(12).all()
    sys_user    = db.query(models.SysUser).filter_by(username=emp.username).first() if emp.username else None
    contract_codes = [c.contract_code for c in contracts]
    appendices  = db.query(models.ContractAppendix)\
                   .filter(models.ContractAppendix.contract_code.in_(contract_codes))\
                   .order_by(desc(models.ContractAppendix.effective_date)).all() if contract_codes else []
    renewals    = db.query(models.ContractRenewal)\
                   .filter(models.ContractRenewal.contract_code.in_(contract_codes))\
                   .order_by(desc(models.ContractRenewal.renewed_at)).all() if contract_codes else []
    departments = db.query(models.SysDepartment).filter_by(is_active=True).all()
    positions   = db.query(models.Position).filter_by(is_active=True).all()
    transfers   = db.query(models.EmployeeTransfer).filter_by(employee_code=emp_code)\
                   .order_by(desc(models.EmployeeTransfer.effective_date)).all()
    termination = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    settlement  = db.query(models.FinalSettlement).filter_by(employee_code=emp_code).first() if termination else None
    msg = request.query_params.get("msg")
    return tr(
        "erp/employee_detail.html",
        {"request": request, "user": user, "emp": emp,
         "contracts": contracts, "slips": slips, "sys_user": sys_user,
         "appendices": appendices, "renewals": renewals,
         "departments": departments, "positions": positions,
         "transfers": transfers, "termination": termination, "settlement": settlement,
         "msg": msg},
    )


@app.post("/erp/employees/{emp_code}/contract-appendix")
async def erp_contract_appendix_add(
    request: Request, emp_code: str,
    contract_code: str = Form(...),
    effective_date: str = Form(...),
    new_salary: float = Form(0),
    content: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    contracts = db.query(models.LaborContract).filter_by(employee_code=emp_code).all()
    count = sum(1 for c in contracts
                for _ in db.query(models.ContractAppendix).filter_by(contract_code=c.contract_code).all())
    appendix_code = f"PL-{contract_code}-{count+1:02d}"
    db.add(models.ContractAppendix(
        appendix_code=appendix_code,
        contract_code=contract_code,
        effective_date=date.fromisoformat(effective_date),
        content=content.strip() or None,
        new_salary=new_salary if new_salary > 0 else None,
    ))
    if new_salary > 0:
        contract = db.query(models.LaborContract).filter_by(contract_code=contract_code).first()
        if contract:
            contract.basic_salary = new_salary
    _audit(db, user.username, "ADD_CONTRACT_APPENDIX", "contract_appendix", appendix_code)
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}?msg=appendix_added", 302)


@app.post("/erp/employees/{emp_code}/contract-renewal")
async def erp_contract_renewal_add(
    request: Request, emp_code: str,
    contract_code: str = Form(...),
    new_end_date: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    new_end = date.fromisoformat(new_end_date)
    existing = db.query(models.ContractRenewal).filter_by(
        contract_code=contract_code, new_end_date=new_end).first()
    if not existing:
        db.add(models.ContractRenewal(
            contract_code=contract_code,
            new_end_date=new_end,
            renewed_by=user.username,
            note=note.strip() or None,
        ))
        contract = db.query(models.LaborContract).filter_by(contract_code=contract_code).first()
        if contract:
            contract.end_date = new_end
        _audit(db, user.username, "RENEW_CONTRACT", "contract_renewal",
               f"{contract_code}/{new_end_date}")
        db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}?msg=renewal_added", 302)


@app.post("/erp/employees/{emp_code}/terminate")
async def erp_employee_terminate(
    request: Request, emp_code: str,
    reason: str = Form(""),
    termination_date: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp:
        raise HTTPException(404)
    emp.status = "terminated"
    # Vô hiệu hóa tài khoản hệ thống liên kết
    if emp.username:
        sys_user = db.query(models.SysUser).filter_by(username=emp.username).first()
        if sys_user:
            sys_user.is_active = False
    # Tạo TerminationRecord nếu chưa có
    existing_tr = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    if not existing_tr:
        year = datetime.now().year
        count = db.query(func.count(models.TerminationRecord.termination_code)).scalar() or 0
        record_code = f"TN-{year}-{count + 1:04d}"
        t_date = date.fromisoformat(termination_date) if termination_date else date.today()
        db.add(models.TerminationRecord(
            record_code=record_code,
            employee_code=emp_code,
            termination_date=t_date,
            reason=reason.strip() or None,
        ))
        _audit(db, user.username, "TERMINATE_EMPLOYEE", "termination_record", record_code,
               new_val=f"emp={emp_code}, date={t_date}")
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}?terminated=1", status_code=302)


@app.get("/erp/employees/{emp_code}/settlement", response_class=HTMLResponse)
async def erp_employee_settlement(request: Request, emp_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp or emp.status != "terminated":
        raise HTTPException(404)
    termination = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    settlement = db.query(models.FinalSettlement).filter_by(employee_code=emp_code).first() if termination else None
    handover_items = termination.handover_items if termination else []
    msg = request.query_params.get("msg")
    return tr("erp/settlement.html", {
        "request": request, "user": user,
        "emp": emp, "termination": termination, "settlement": settlement,
        "handover_items": handover_items, "msg": msg,
    })


@app.post("/erp/employees/{emp_code}/settlement/save")
async def erp_employee_settlement_save(
    request: Request, emp_code: str,
    unpaid_salary: float = Form(0),
    severance_pay: float = Form(0),
    deductions: float = Form(0),
    settlement_date: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp:
        raise HTTPException(404)
    termination = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    if not termination:
        raise HTTPException(400, "Chưa có quyết định nghỉ việc")
    existing = db.query(models.FinalSettlement).filter_by(termination_code=termination.record_code).first()
    s_date = date.fromisoformat(settlement_date) if settlement_date else date.today()
    total = unpaid_salary + severance_pay - deductions
    if existing:
        existing.unpaid_salary = unpaid_salary
        existing.severance_pay = severance_pay
        existing.deductions = deductions
        existing.total_amount = total
        existing.settlement_date = s_date
        existing.note = note.strip() or None
        _audit(db, user.username, "UPDATE_SETTLEMENT", "final_settlement", existing.settlement_code)
    else:
        year = datetime.now().year
        count = db.query(func.count(models.FinalSettlement.settlement_code)).scalar() or 0
        sett_code = f"QT-{year}-{count + 1:04d}"
        db.add(models.FinalSettlement(
            settlement_code=sett_code,
            termination_code=termination.record_code,
            employee_code=emp_code,
            settlement_date=s_date,
            unpaid_salary=unpaid_salary,
            severance_pay=severance_pay,
            deductions=deductions,
            total_amount=total,
            note=note.strip() or None,
        ))
        _audit(db, user.username, "CREATE_SETTLEMENT", "final_settlement", sett_code)
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}/settlement?msg=saved", 302)


@app.post("/erp/employees/{emp_code}/reinstate")
async def erp_employee_reinstate(
    request: Request, emp_code: str,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp:
        raise HTTPException(404)
    emp.status = "active"
    if emp.username:
        sys_user = db.query(models.SysUser).filter_by(username=emp.username).first()
        if sys_user:
            sys_user.is_active = True
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}?reinstated=1", status_code=302)


@app.post("/erp/employees/{emp_code}/transfer")
async def erp_employee_transfer(
    request: Request, emp_code: str,
    to_department_code: str = Form(...),
    to_position_code: str = Form(...),
    effective_date: str = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp:
        raise HTTPException(404)
    eff_date = date.fromisoformat(effective_date)
    # Kiểm tra đã có transfer ngày này chưa
    existing = db.query(models.EmployeeTransfer).filter_by(
        employee_code=emp_code, effective_date=eff_date).first()
    if not existing:
        db.add(models.EmployeeTransfer(
            employee_code=emp_code,
            effective_date=eff_date,
            from_department_code=emp.department_code,
            to_department_code=to_department_code,
            from_position_code=emp.position_code,
            to_position_code=to_position_code,
            approved_by=user.username,
            note=note.strip() or None,
        ))
        _audit(db, user.username, "TRANSFER_EMPLOYEE", "employee_transfer",
               f"{emp_code}/{effective_date}",
               old_val=f"dept={emp.department_code},pos={emp.position_code}",
               new_val=f"dept={to_department_code},pos={to_position_code}")
        emp.department_code = to_department_code
        emp.position_code = to_position_code
        db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}?msg=transfer_saved", 302)


@app.get("/erp/attendance", response_class=HTMLResponse)
async def erp_attendance(
    request: Request,
    month: int = datetime.now().month,
    year: int = datetime.now().year,
    dept_code: str = "",
    db: Session = Depends(get_db),
):
    import calendar as _cal
    from datetime import date as _date

    user = require_admin(request, db)
    if not _can(user.role, "attendance"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)

    departments = db.query(models.SysDepartment).filter_by(is_active=True).all()

    # Danh sách tất cả ngày trong tháng
    num_days  = _cal.monthrange(year, month)[1]
    all_days  = [_date(year, month, d) for d in range(1, num_days + 1)]
    first_day = all_days[0]
    last_day  = all_days[-1]

    # Danh sách nhân viên (lọc theo phòng ban nếu có)
    emp_query = db.query(models.Employee).filter_by(status="active")
    if dept_code:
        emp_query = emp_query.filter_by(department_code=dept_code)
    employees = emp_query.order_by(
        models.Employee.department_code, models.Employee.full_name
    ).all()

    emp_codes = [e.employee_code for e in employees]

    # Lấy toàn bộ bản ghi chấm công trong tháng (1 query)
    records = db.query(models.AttendanceRecord).filter(
        models.AttendanceRecord.work_date >= first_day,
        models.AttendanceRecord.work_date <= last_day,
        models.AttendanceRecord.employee_code.in_(emp_codes) if emp_codes else True,
    ).all()

    # record_map[employee_code][date] = AttendanceRecord
    record_map: dict = {}
    for r in records:
        record_map.setdefault(r.employee_code, {})[r.work_date] = r

    # Đơn nghỉ phép chờ duyệt
    leave_q = db.query(models.LeaveRequest).filter_by(status="pending")
    if dept_code and emp_codes:
        leave_q = leave_q.filter(models.LeaveRequest.employee_code.in_(emp_codes))
    leave_requests = leave_q.order_by(desc(models.LeaveRequest.created_at)).limit(30).all()

    # Đơn tăng ca chờ duyệt
    ot_q = db.query(models.OvertimeRequest).filter_by(status="pending")
    if dept_code and emp_codes:
        ot_q = ot_q.filter(models.OvertimeRequest.employee_code.in_(emp_codes))
    overtime_requests = ot_q.order_by(desc(models.OvertimeRequest.created_at)).limit(30).all()

    return tr(
        "erp/attendance.html",
        {
            "request": request, "user": user,
            "departments": departments, "month": month, "year": year, "dept_code": dept_code,
            "all_days": all_days, "employees": employees, "record_map": record_map,
            "leave_requests": leave_requests, "overtime_requests": overtime_requests,
        },
    )


@app.post("/erp/attendance/approve-leave/{request_code}")
async def approve_leave(request: Request, request_code: str, action: str = Form("approve"), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    req = db.query(models.LeaveRequest).filter_by(request_code=request_code).first()
    if req:
        old_status = req.status
        req.status = "approved" if action == "approve" else "rejected"
        req.approved_by = user.username
        # Cập nhật leave_balance khi phê duyệt đơn nghỉ phép (chỉ lần đầu approve)
        if action == "approve" and old_status != "approved":
            year = req.start_date.year if req.start_date else datetime.now().year
            balance = db.query(models.LeaveBalance).filter_by(
                employee_code=req.employee_code, year=year
            ).first()
            if not balance:
                # Tự động tạo leave_balance nếu chưa có
                balance = models.LeaveBalance(
                    employee_code=req.employee_code,
                    year=year,
                    total_days=12,
                    used_days=0,
                    remaining_days=12,
                )
                db.add(balance)
                db.flush()
            days = float(req.days or 0)
            balance.used_days = float(balance.used_days or 0) + days
            balance.remaining_days = max(0, float(balance.total_days or 12) - float(balance.used_days))
    db.commit()
    return RedirectResponse("/erp/attendance", status_code=302)


@app.get("/erp/overtime-request", response_class=HTMLResponse)
async def erp_overtime_request_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "checkin"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    my_requests = []
    if emp:
        my_requests = (db.query(models.OvertimeRequest)
                         .filter_by(employee_code=emp.employee_code)
                         .order_by(desc(models.OvertimeRequest.created_at))
                         .limit(20).all())
    msg = request.query_params.get("msg")
    return tr("erp/overtime_request.html", {
        "request": request, "user": user, "emp": emp,
        "my_requests": my_requests, "msg": msg,
    })


@app.post("/erp/overtime-request")
async def erp_overtime_request_submit(
    request: Request,
    overtime_date: str = Form(...),
    hours: float = Form(...),
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if not emp:
        raise HTTPException(403, "Không tìm thấy hồ sơ nhân viên.")
    ot_date = date.fromisoformat(overtime_date)
    # Validate: tối đa 4 giờ/ngày theo Bộ luật Lao động
    if hours <= 0 or hours > 4:
        return RedirectResponse("/erp/overtime-request?msg=over_limit_day", 302)
    # Validate: tối đa 40 giờ/tháng
    month_total = db.query(func.coalesce(func.sum(models.OvertimeRequest.hours), 0)).filter(
        models.OvertimeRequest.employee_code == emp.employee_code,
        models.OvertimeRequest.status.in_(["pending", "approved"]),
        func.strftime("%Y-%m", models.OvertimeRequest.overtime_date) == ot_date.strftime("%Y-%m"),
    ).scalar()
    if float(month_total) + hours > 40:
        return RedirectResponse(f"/erp/overtime-request?msg=over_limit_month&remaining={40 - float(month_total)}", 302)
    # Validate: không trùng ngày
    dup = db.query(models.OvertimeRequest).filter_by(
        employee_code=emp.employee_code, overtime_date=ot_date,
    ).filter(models.OvertimeRequest.status.in_(["pending", "approved"])).first()
    if dup:
        return RedirectResponse("/erp/overtime-request?msg=duplicate", 302)
    count = db.query(func.count(models.OvertimeRequest.request_code)).scalar() or 0
    req_code = f"OT-{datetime.now().year}-{count + 1:04d}"
    db.add(models.OvertimeRequest(
        request_code=req_code,
        employee_code=emp.employee_code,
        overtime_date=ot_date,
        start_time="17:00",
        end_time="",
        hours=hours,
        reason=reason.strip(),
        status="pending",
    ))
    _audit(db, user.username, "CREATE", "overtime_request", req_code)
    db.commit()
    return RedirectResponse("/erp/overtime-request?msg=submitted", 302)


@app.post("/erp/attendance/approve-overtime/{request_code}")
async def approve_overtime(request: Request, request_code: str, action: str = Form("approve"), db: Session = Depends(get_db)):
    user = require_admin(request, db)
    req = db.query(models.OvertimeRequest).filter_by(request_code=request_code).first()
    if req:
        req.status = "approved" if action == "approve" else "rejected"
        req.approved_by = user.username
    db.commit()
    return RedirectResponse("/erp/attendance", status_code=302)


# ─── Xin nghỉ phép (nhân viên tự gửi) ────────────────────────────────────────

@app.get("/erp/leave-request", response_class=HTMLResponse)
async def erp_leave_request_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if user.role in ("admin", "GD"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if not emp:
        return RedirectResponse("/erp/", 302)

    year    = datetime.now().year
    balance = db.query(models.LeaveBalance).filter_by(employee_code=emp.employee_code, year=year).first()
    my_requests = (
        db.query(models.LeaveRequest)
        .filter_by(employee_code=emp.employee_code)
        .order_by(desc(models.LeaveRequest.created_at))
        .limit(30).all()
    )
    # Tính số ngày phép có lương đã dùng tháng này
    import calendar as _cal
    now_date    = date.today()
    month_start = date(now_date.year, now_date.month, 1)
    month_end   = date(now_date.year, now_date.month,
                       _cal.monthrange(now_date.year, now_date.month)[1])
    paid_this_month = float(db.query(
        func.coalesce(func.sum(models.LeaveRequest.days), 0)
    ).filter(
        models.LeaveRequest.employee_code == emp.employee_code,
        models.LeaveRequest.status.in_(["approved", "pending"]),
        models.LeaveRequest.is_paid == True,
        models.LeaveRequest.start_date >= month_start,
        models.LeaveRequest.start_date <= month_end,
    ).scalar() or 0)

    msg = request.query_params.get("msg")
    return tr("erp/leave_request.html", {
        "request": request, "user": user, "emp": emp,
        "balance": balance, "my_requests": my_requests,
        "today": date.today(), "msg": msg,
        "monthly_limit": MONTHLY_LEAVE_LIMIT,
        "paid_this_month": paid_this_month,
        "remaining_month": max(0.0, MONTHLY_LEAVE_LIMIT - paid_this_month),
    })


@app.post("/erp/leave-request/submit")
async def erp_leave_request_submit(
    request: Request,
    leave_type: str = Form(...),
    start_date: str = Form(...),
    end_date: str = Form(...),
    days: float = Form(...),
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    import calendar as _cal
    user = require_admin(request, db)
    if user.role in ("admin", "GD"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if not emp:
        raise HTTPException(403, "Không tìm thấy hồ sơ nhân viên")

    sd = date.fromisoformat(start_date)

    # Kiểm tra số ngày phép có lương đã dùng trong tháng của start_date
    month_start = date(sd.year, sd.month, 1)
    month_end   = date(sd.year, sd.month, _cal.monthrange(sd.year, sd.month)[1])

    paid_used = float(db.query(
        func.coalesce(func.sum(models.LeaveRequest.days), 0)
    ).filter(
        models.LeaveRequest.employee_code == emp.employee_code,
        models.LeaveRequest.status.in_(["approved", "pending"]),
        models.LeaveRequest.is_paid == True,
        models.LeaveRequest.start_date >= month_start,
        models.LeaveRequest.start_date <= month_end,
    ).scalar() or 0)

    # Tự động đánh dấu không hưởng lương nếu vượt giới hạn tháng
    is_paid = (paid_used + days) <= MONTHLY_LEAVE_LIMIT

    count = db.query(func.count(models.LeaveRequest.request_code)).scalar() or 0
    request_code = f"NP-{datetime.now().year}-{count + 1:04d}"

    db.add(models.LeaveRequest(
        request_code=request_code,
        employee_code=emp.employee_code,
        leave_type=leave_type,
        start_date=sd,
        end_date=date.fromisoformat(end_date),
        days=days,
        reason=reason.strip(),
        status="pending",
        is_paid=is_paid,
    ))
    db.commit()
    msg = "submitted" if is_paid else "submitted_unpaid"
    return RedirectResponse(f"/erp/leave-request?msg={msg}", 302)


@app.post("/erp/leave-request/cancel/{request_code}")
async def erp_leave_request_cancel(
    request: Request, request_code: str, db: Session = Depends(get_db)
):
    user = require_admin(request, db)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    req = db.query(models.LeaveRequest).filter_by(
        request_code=request_code, employee_code=emp.employee_code if emp else ""
    ).first()
    if req and req.status == "pending":
        db.delete(req)
        db.commit()
    return RedirectResponse("/erp/leave-request?msg=cancelled", 302)


# ─── Chatbot DFA designer (KD) ────────────────────────────────────────────────

@app.get("/erp/chatbot", response_class=HTMLResponse)
async def erp_chatbot_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    nodes = db.query(models.ChatbotNode).order_by(
        models.ChatbotNode.is_root.desc(), models.ChatbotNode.node_id
    ).all()
    all_nodes = nodes  # for option dropdowns
    selected_id = request.query_params.get("node")
    selected = None
    if selected_id:
        selected = db.query(models.ChatbotNode).filter_by(id=int(selected_id)).first()
    msg = request.query_params.get("msg")
    return tr("erp/chatbot.html", {
        "request": request, "user": user,
        "nodes": nodes, "all_nodes": all_nodes,
        "selected": selected, "msg": msg,
    })


@app.post("/erp/chatbot/node/add")
async def chatbot_node_add(
    request: Request,
    title: str = Form(...),
    content: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    is_first = db.query(func.count(models.ChatbotNode.node_id)).scalar() == 0
    node = models.ChatbotNode(title=title.strip(), content=content.strip() or None, is_root=is_first)
    db.add(node)
    db.commit()
    db.refresh(node)
    return RedirectResponse(f"/erp/chatbot?node={node.node_id}&msg=added", 302)


@app.post("/erp/chatbot/node/{node_id}/edit")
async def chatbot_node_edit(
    request: Request,
    node_id: int,
    title: str = Form(...),
    content: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    node = db.query(models.ChatbotNode).filter_by(id=node_id).first()
    if not node:
        raise HTTPException(404)
    node.title = title.strip()
    node.content = content.strip() or None
    db.commit()
    return RedirectResponse(f"/erp/chatbot?node={node_id}&msg=saved", 302)


@app.post("/erp/chatbot/node/{node_id}/set-root")
async def chatbot_node_set_root(request: Request, node_id: int, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    db.query(models.ChatbotNode).update({"is_root": False})
    node = db.query(models.ChatbotNode).filter_by(id=node_id).first()
    if node:
        node.is_root = True
    db.commit()
    return RedirectResponse(f"/erp/chatbot?node={node_id}&msg=root_set", 302)


@app.post("/erp/chatbot/node/{node_id}/delete")
async def chatbot_node_delete(request: Request, node_id: int, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    # Xóa các options trỏ vào node này
    db.query(models.ChatbotOption).filter_by(next_node_id=node_id).update({"next_node_id": None})
    node = db.query(models.ChatbotNode).filter_by(id=node_id).first()
    if node:
        db.delete(node)
    db.commit()
    return RedirectResponse("/erp/chatbot?msg=deleted", 302)


@app.post("/erp/chatbot/option/add")
async def chatbot_option_add(
    request: Request,
    node_id: int = Form(...),
    label: str = Form(...),
    next_node_id: int = Form(0),
    action_url: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    # Count existing options for sort_order
    count = db.query(func.count()).select_from(models.ChatbotOption).filter_by(node_id=node_id).scalar() or 0
    opt = models.ChatbotOption(
        node_id=node_id,
        label=label.strip(),
        next_node_id=next_node_id or None,
        action_url=action_url.strip() or None,
        sort_order=count,
    )
    db.add(opt)
    db.commit()
    return RedirectResponse(f"/erp/chatbot?node={node_id}&msg=option_added", 302)


@app.post("/erp/chatbot/option/delete")
async def chatbot_option_delete(
    request: Request,
    node_id: int = Form(...),
    label: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "chatbot") and not _can(user.role, "*"):
        raise HTTPException(403)
    opt = db.query(models.ChatbotOption).filter_by(node_id=node_id, label=label).first()
    if opt:
        db.delete(opt)
    db.commit()
    redirect = f"/erp/chatbot?node={node_id}&msg=option_deleted"
    return RedirectResponse(redirect, 302)


# ─── Chatbot API (widget) ─────────────────────────────────────────────────────

@app.get("/api/chatbot/start")
async def api_chatbot_start(db: Session = Depends(get_db)):
    root = db.query(models.ChatbotNode).filter_by(is_root=True).first()
    if not root:
        return {"id": None, "title": "Chatbot chưa được thiết lập.", "content": None, "options": []}
    return {
        "id": root.id,
        "title": root.title,
        "content": root.content,
        "options": [{"node_id": o.node_id, "label": o.label, "next_node_id": o.next_node_id, "action_url": o.action_url} for o in root.options],
    }


@app.get("/api/chatbot/node/{node_id}")
async def api_chatbot_node(node_id: int, db: Session = Depends(get_db)):
    node = db.query(models.ChatbotNode).filter_by(id=node_id).first()
    if not node:
        raise HTTPException(404)
    return {
        "id": node.node_id,
        "title": node.title,
        "content": node.content,
        "options": [{"node_id": o.node_id, "label": o.label, "next_node_id": o.next_node_id, "action_url": o.action_url} for o in node.options],
    }


@app.get("/erp/checkin", response_class=HTMLResponse)
async def erp_checkin_page(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "checkin") or user.role == "admin":
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    today = date.today()
    now = datetime.now()
    window_start = now.replace(hour=17, minute=0, second=0, microsecond=0)
    window_end   = now.replace(hour=17, minute=15, second=0, microsecond=0)
    window_active = window_start <= now <= window_end
    today_record = None
    if emp:
        today_record = db.query(models.AttendanceRecord).filter(
            models.AttendanceRecord.employee_code == emp.employee_code,
            models.AttendanceRecord.work_date == today,
        ).first()
    ok  = request.query_params.get("ok")
    err = request.query_params.get("err")
    return tr("erp/checkin.html", {
        "request": request, "user": user,
        "employee": emp,
        "today": today,
        "today_record": today_record,
        "window_active": window_active,
        "ok": ok, "err": err,
    })


@app.post("/erp/checkin")
async def erp_checkin_submit(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "checkin") or user.role == "admin":
        raise HTTPException(403)
    now = datetime.now()
    window_start = now.replace(hour=17, minute=0, second=0, microsecond=0)
    window_end   = now.replace(hour=17, minute=15, second=0, microsecond=0)
    if not (window_start <= now <= window_end):
        return RedirectResponse("/erp/checkin?err=time", 302)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if not emp:
        return RedirectResponse("/erp/checkin?err=noemp", 302)
    today = date.today()
    existing = db.query(models.AttendanceRecord).filter(
        models.AttendanceRecord.employee_code == emp.employee_code,
        models.AttendanceRecord.work_date == today,
    ).first()
    if existing:
        return RedirectResponse("/erp/checkin?err=dup", 302)

    # Auto-create attendance sheet for this department/month if not exists
    year, month = today.year, today.month
    dept_code = emp.department_code or "NOCDO"
    sheet_code = f"CC-{dept_code}-{year}{month:02d}"
    sheet = db.query(models.AttendanceSheet).filter_by(sheet_code=sheet_code).first()
    if not sheet:
        sheet = models.AttendanceSheet(
            sheet_code=sheet_code,
            department_code=dept_code,
            period_month=month,
            period_year=year,
            status="draft",
            created_by=user.username,
        )
        db.add(sheet)
        db.flush()

    record = models.AttendanceRecord(
        sheet_code=sheet_code,
        employee_code=emp.employee_code,
        work_date=today,
        check_in=now.strftime("%H:%M"),
        status="present",
    )
    db.add(record)
    db.commit()
    return RedirectResponse("/erp/checkin?ok=1", 302)


@app.get("/erp/payroll", response_class=HTMLResponse)
async def erp_payroll(
    request: Request,
    month: int = datetime.now().month,
    year: int = datetime.now().year,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "payroll") and not _can(user.role, "salary_calc"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    batch = db.query(models.PayrollBatch).filter_by(period_month=month, period_year=year).first()
    slips = []
    if batch:
        slips = db.query(models.SalarySlip).filter_by(batch_code=batch.batch_code).all()
    employees = db.query(models.Employee).filter_by(status="active").all()
    return tr(
        "erp/payroll.html",
        {
            "request": request, "user": user, "batch": batch, "slips": slips,
            "employees": employees, "month": month, "year": year,
        },
    )


@app.post("/erp/payroll/generate")
async def admin_payroll_generate(
    request: Request,
    month: int = Form(...),
    year: int = Form(...),
    db: Session = Depends(get_db),
):
    import calendar as _cal
    from datetime import date as _date

    user = require_admin(request, db)
    existing = db.query(models.PayrollBatch).filter_by(period_month=month, period_year=year).first()
    if existing:
        return RedirectResponse(f"/erp/payroll?month={month}&year={year}", status_code=302)

    first_day = _date(year, month, 1)
    last_day  = _date(year, month, _cal.monthrange(year, month)[1])

    # ── Bắt buộc phải có dữ liệu chấm công trước khi tính lương ──────────────
    total_att = db.query(func.count(models.AttendanceRecord.employee_code)).filter(
        models.AttendanceRecord.work_date >= first_day,
        models.AttendanceRecord.work_date <= last_day,
    ).scalar() or 0

    if total_att == 0:
        return RedirectResponse(
            f"/erp/payroll?month={month}&year={year}&err=no_attendance",
            status_code=302,
        )

    # ── Đọc cấu hình lương từ DB (payroll_config, insurance_config, tax_bracket) ──
    def _cfg(key, default):
        r = db.query(models.PayrollConfig).filter_by(key=key).first()
        return float(r.value) if r else default

    STANDARD_DAYS       = int(_cfg("standard_days", 26))
    PERSONAL_DEDUCTION  = _cfg("personal_deduction", 11_000_000)
    DEPENDENT_DEDUCTION = _cfg("dependent_deduction", 4_400_000)
    OT_RATE             = _cfg("overtime_rate", 1.5)

    # Tỷ lệ bảo hiểm xã hội từ insurance_config
    ins_cfg = db.query(models.InsuranceConfig).filter_by(year=year).first() \
              or db.query(models.InsuranceConfig).order_by(desc(models.InsuranceConfig.year)).first()
    BHXH_RATE = (ins_cfg.bhxh_employee / 100) if ins_cfg else 0.08
    BHYT_RATE = (ins_cfg.bhyt_employee / 100) if ins_cfg else 0.015
    BHTN_RATE = (ins_cfg.bhtn_employee / 100) if ins_cfg else 0.01

    # Bậc thuế từ tax_bracket
    tax_brackets_db = db.query(models.TaxBracket).filter_by(year=year)\
                        .order_by(models.TaxBracket.bracket_order).all()
    if not tax_brackets_db:
        tax_brackets_db = db.query(models.TaxBracket)\
                            .order_by(desc(models.TaxBracket.year), models.TaxBracket.bracket_order).all()
    TAX_BRACKETS = [
        (float(b.from_amount), float(b.to_amount) if b.to_amount else None, b.rate / 100)
        for b in tax_brackets_db
    ] if tax_brackets_db else [
        (0, 10_000_000, 0.05), (10_000_000, 30_000_000, 0.10),
        (30_000_000, 60_000_000, 0.15), (60_000_000, 120_000_000, 0.20),
        (120_000_000, None, 0.25)
    ]

    batch_code = f"LUONG-{year}{month:02d}"
    batch = models.PayrollBatch(
        batch_code=batch_code,
        period_month=month, period_year=year,
        created_by=user.username,
    )
    db.add(batch); db.flush()

    employees = db.query(models.Employee).filter_by(status="active").all()
    for emp in employees:
        contract = db.query(models.LaborContract).filter_by(
            employee_code=emp.employee_code, status="active"
        ).first()
        basic     = float(contract.basic_salary) if contract else 0
        allowance = float(contract.allowance)    if contract else 0

        # ── Ngày công thực tế (present + late) ───────────────────────────────
        present_days = db.query(func.count(models.AttendanceRecord.employee_code)).filter(
            models.AttendanceRecord.employee_code == emp.employee_code,
            models.AttendanceRecord.work_date >= first_day,
            models.AttendanceRecord.work_date <= last_day,
            models.AttendanceRecord.status.in_(["present"]),
        ).scalar() or 0

        # ── Ngày nghỉ phép có lương đã duyệt (tối đa 4 ngày/tháng) ──────────
        paid_leave = float(db.query(
            func.coalesce(func.sum(models.LeaveRequest.days), 0)
        ).filter(
            models.LeaveRequest.employee_code == emp.employee_code,
            models.LeaveRequest.status == "approved",
            models.LeaveRequest.is_paid == True,          # chỉ tính phép có lương
            models.LeaveRequest.start_date >= first_day,
            models.LeaveRequest.start_date <= last_day,
        ).scalar() or 0)

        effective_days = min(present_days + paid_leave, STANDARD_DAYS)

        # ── Lương cơ bản theo ngày công thực tế ──────────────────────────────
        basic_earned     = round(basic * effective_days / STANDARD_DAYS)
        # Phụ cấp: trả đủ nếu đi làm ≥ 15 ngày, không thì prorate
        allowance_earned = allowance if effective_days >= 15 \
                           else round(allowance * effective_days / STANDARD_DAYS)

        # ── Tăng ca đã duyệt ─────────────────────────────────────────────────
        ot_hours = float(db.query(
            func.coalesce(func.sum(models.OvertimeRequest.hours), 0)
        ).filter(
            models.OvertimeRequest.employee_code == emp.employee_code,
            models.OvertimeRequest.status == "approved",
            models.OvertimeRequest.overtime_date >= first_day,
            models.OvertimeRequest.overtime_date <= last_day,
        ).scalar() or 0)
        hourly_rate  = (basic / STANDARD_DAYS) / 8
        overtime_pay = round(ot_hours * hourly_rate * OT_RATE)

        gross = basic_earned + allowance_earned + overtime_pay

        # ── BHXH/BHYT/BHTN từ insurance_config ──────────────────────────────
        bhxh = round(basic * BHXH_RATE)
        bhyt = round(basic * BHYT_RATE)
        bhtn = round(basic * BHTN_RATE)
        ins_total = bhxh + bhyt + bhtn

        # ── Thuế TNCN từ tax_bracket ──────────────────────────────────────
        dependents = db.query(func.count()).select_from(models.DependentDeclaration)\
                      .filter_by(employee_code=emp.employee_code, is_active=True).scalar() or 0
        personal_deduction  = PERSONAL_DEDUCTION
        dependent_deduction = dependents * DEPENDENT_DEDUCTION
        taxable = max(0, gross - ins_total - personal_deduction - dependent_deduction)

        income_tax = 0.0; remaining = taxable
        for low, high, rate in TAX_BRACKETS:
            if remaining <= 0: break
            chunk = min(remaining, (high - low) if high else remaining)
            income_tax += chunk * rate; remaining -= chunk

        net = gross - ins_total - income_tax
        slip_code = f"PCL-{year}{month:02d}-{emp.employee_code}"

        db.add(models.SalarySlip(
            slip_code=slip_code, batch_code=batch_code, employee_code=emp.employee_code,
            basic_salary=basic_earned,
            allowance=allowance_earned,
            overtime_pay=overtime_pay,
            gross_salary=gross,
            bhxh_deduct=bhxh, bhyt_deduct=bhyt, bhtn_deduct=bhtn,
            taxable_income=taxable,
            personal_deduction=personal_deduction,
            dependent_deduction=dependent_deduction,
            income_tax=income_tax,
            net_salary=net,
        ))
        db.flush()
        # DeductionDetail: tạo tự động cho các khoản khấu trừ bắt buộc
        for dtype, amt in [("BHXH (8%)", bhxh), ("BHYT (1.5%)", bhyt),
                           ("BHTN (1%)", bhtn), ("Thuế TNCN", income_tax)]:
            if amt > 0:
                db.add(models.DeductionDetail(
                    slip_code=slip_code, deduction_type=dtype, amount=amt,
                    note=f"Tự động tính tháng {month}/{year}",
                ))
        # Chi tiết ngày công để hiển thị trên phiếu lương
        db.add(models.SalarySlipDetail(
            slip_code=slip_code,
            item_name=f"Ngày công: {int(present_days)} ngày làm + {paid_leave:.0f} ngày phép / {STANDARD_DAYS} ngày chuẩn",
            item_type="addition",
            amount=basic_earned,
        ))
        if overtime_pay > 0:
            db.add(models.SalarySlipDetail(
                slip_code=slip_code,
                item_name=f"Tăng ca: {ot_hours:.1f} giờ × 1.5",
                item_type="addition",
                amount=overtime_pay,
            ))

    db.flush()
    # Ghi nhận chi phí lương vào revenue_expense
    total_gross = sum(
        float(db.query(func.coalesce(func.sum(models.SalarySlip.gross_salary), 0))
              .filter_by(batch_code=batch_code).scalar() or 0)
        for _ in [1]  # single iteration to get sum
    )
    total_gross = float(
        db.query(func.coalesce(func.sum(models.SalarySlip.gross_salary), 0))
        .filter(models.SalarySlip.batch_code == batch_code).scalar() or 0
    )
    if total_gross > 0:
        count_re = db.query(func.count(models.RevenueExpense.voucher_code)).scalar() or 0
        db.add(models.RevenueExpense(
            voucher_code=f"PC-LUONG-{year}{month:02d}-{count_re+1:04d}",
            transaction_date=_date(year, month, 1),
            type="expense",
            category="Chi phí lương",
            amount=total_gross,
            description=f"Chi phí lương tháng {month}/{year} — {len(employees)} nhân viên",
            reference_key=batch_code,
            reference_type="payroll_batch",
            created_by=user.username,
        ))
    db.commit()
    return RedirectResponse(f"/erp/payroll?month={month}&year={year}", status_code=302)


@app.get("/erp/finance", response_class=HTMLResponse)
async def erp_finance(
    request: Request,
    month: int = datetime.now().month,
    year: int = datetime.now().year,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)

    revenue_from_orders = db.query(func.sum(models.OrderHeader.total_amount)).filter(
        models.OrderHeader.status.in_(["confirmed", "delivered"]),
        func.strftime("%m", models.OrderHeader.created_at) == f"{month:02d}",
        func.strftime("%Y", models.OrderHeader.created_at) == str(year),
    ).scalar() or 0

    payroll_cost = db.query(func.sum(models.SalarySlip.gross_salary)).join(
        models.PayrollBatch
    ).filter(
        models.PayrollBatch.period_month == month,
        models.PayrollBatch.period_year == year,
    ).scalar() or 0

    receivables = db.query(models.AccountReceivable).filter_by(status="unpaid").all()
    payables = db.query(models.AccountPayable).filter_by(status="unpaid").all()
    recent_transactions = (
        db.query(models.RevenueExpense)
        .order_by(desc(models.RevenueExpense.created_at))
        .limit(20)
        .all()
    )
    purchase_orders = (
        db.query(models.PurchaseOrder)
        .order_by(desc(models.PurchaseOrder.created_at))
        .limit(10)
        .all()
    )
    return tr(
        "erp/finance.html",
        {
            "request": request, "user": user,
            "revenue_from_orders": float(revenue_from_orders),
            "payroll_cost": float(payroll_cost),
            "receivables": receivables, "payables": payables,
            "recent_transactions": recent_transactions,
            "purchase_orders": purchase_orders,
            "month": month, "year": year,
        },
    )


# ─── Kế toán: Ghi nhận thu/chi ───────────────────────────────────────────────

@app.get("/erp/transactions", response_class=HTMLResponse)
async def erp_transactions(
    request: Request,
    month: int = datetime.now().month,
    year: int = datetime.now().year,
    type_filter: str = "",
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)

    q = db.query(models.RevenueExpense)
    if month and year:
        q = q.filter(
            func.strftime("%m", models.RevenueExpense.transaction_date) == f"{month:02d}",
            func.strftime("%Y", models.RevenueExpense.transaction_date) == str(year),
        )
    if type_filter in ("revenue", "expense"):
        q = q.filter(models.RevenueExpense.type == type_filter)
    transactions = q.order_by(desc(models.RevenueExpense.transaction_date)).all()

    total_revenue = float(sum(float(t.amount) for t in transactions if t.type == "revenue"))
    total_expense = float(sum(float(t.amount) for t in transactions if t.type == "expense"))
    expense_items = db.query(models.ExpenseItem).filter_by(is_active=True)\
                     .order_by(models.ExpenseItem.category, models.ExpenseItem.name).all()
    msg = request.query_params.get("msg")
    return tr("erp/transactions.html", {
        "request": request, "user": user,
        "transactions": transactions,
        "total_revenue": total_revenue, "total_expense": total_expense,
        "month": month, "year": year, "type_filter": type_filter, "msg": msg,
        "today": date.today(), "expense_items": expense_items,
    })


@app.post("/erp/transactions/add")
async def erp_transaction_add(
    request: Request,
    transaction_date: str = Form(...),
    type: str = Form(...),
    category: str = Form(...),
    amount: float = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage"):
        raise HTTPException(403)
    count = db.query(func.count(models.RevenueExpense.voucher_code)).scalar() or 0
    prefix = "PT" if type == "revenue" else "PC"
    voucher_code = f"{prefix}-{datetime.now().strftime('%Y%m%d')}-{count+1:04d}"
    db.add(models.RevenueExpense(
        voucher_code=voucher_code,
        transaction_date=date.fromisoformat(transaction_date),
        type=type,
        category=category.strip(),
        amount=amount,
        description=description.strip(),
        created_by=user.username,
    ))
    db.commit()
    return RedirectResponse(f"/erp/transactions?month={transaction_date[5:7]}&year={transaction_date[:4]}&msg=added", 302)


@app.post("/erp/transactions/{voucher_code}/delete")
async def erp_transaction_delete(request: Request, voucher_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage"):
        raise HTTPException(403)
    t = db.query(models.RevenueExpense).filter_by(voucher_code=voucher_code).first()
    if t:
        db.delete(t)
        db.commit()
    return RedirectResponse("/erp/transactions?msg=deleted", 302)


# ─── Kế toán: Công nợ ─────────────────────────────────────────────────────────

@app.get("/erp/debt", response_class=HTMLResponse)
async def erp_debt(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "finance"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)

    receivables = db.query(models.AccountReceivable).order_by(
        models.AccountReceivable.status, desc(models.AccountReceivable.invoice_date)
    ).all()
    payables = db.query(models.AccountPayable).order_by(
        models.AccountPayable.status, desc(models.AccountPayable.invoice_date)
    ).all()

    total_receivable = sum(float(r.amount - r.paid_amount) for r in receivables if r.status != "paid")
    total_payable    = sum(float(p.amount - p.paid_amount) for p in payables   if p.status != "paid")
    msg = request.query_params.get("msg")
    return tr("erp/debt.html", {
        "request": request, "user": user,
        "receivables": receivables, "payables": payables,
        "total_receivable": total_receivable, "total_payable": total_payable, "msg": msg,
    })


@app.post("/erp/debt/receivable/{order_code}/pay")
async def erp_debt_receivable_pay(
    request: Request, order_code: str,
    paid_amount: float = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage"):
        raise HTTPException(403)
    r = db.query(models.AccountReceivable).filter_by(order_code=order_code).first()
    if r:
        r.paid_amount = min(float(r.paid_amount) + paid_amount, float(r.amount))
        if float(r.paid_amount) >= float(r.amount):
            r.status = "paid"
        # Ghi nhận vào sổ thu chi
        count = db.query(func.count(models.RevenueExpense.voucher_code)).scalar() or 0
        db.add(models.RevenueExpense(
            voucher_code=f"PT-{datetime.now().strftime('%Y%m%d')}-{count+1:04d}",
            transaction_date=date.today(),
            type="revenue",
            category="Thu công nợ",
            amount=paid_amount,
            description=f"Thu công nợ đơn hàng {order_code}",
            reference_key=order_code, reference_type="order",
            created_by=user.username,
        ))
        db.commit()
    return RedirectResponse("/erp/debt?msg=paid_receivable", 302)


@app.post("/erp/debt/payable/{po_code}/pay")
async def erp_debt_payable_pay(
    request: Request, po_code: str,
    paid_amount: float = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage"):
        raise HTTPException(403)
    p = db.query(models.AccountPayable).filter_by(po_code=po_code).first()
    if p:
        p.paid_amount = min(float(p.paid_amount) + paid_amount, float(p.amount))
        if float(p.paid_amount) >= float(p.amount):
            p.status = "paid"
        count = db.query(func.count(models.RevenueExpense.voucher_code)).scalar() or 0
        db.add(models.RevenueExpense(
            voucher_code=f"PC-{datetime.now().strftime('%Y%m%d')}-{count+1:04d}",
            transaction_date=date.today(),
            type="expense",
            category="Trả công nợ nhà cung cấp",
            amount=paid_amount,
            description=f"Thanh toán đơn mua {po_code}",
            reference_key=po_code, reference_type="purchase_order",
            created_by=user.username,
        ))
        db.commit()
    return RedirectResponse("/erp/debt?msg=paid_payable", 302)


# ─── Kế toán: Ứng lương ───────────────────────────────────────────────────────

@app.get("/erp/salary-advance", response_class=HTMLResponse)
async def erp_salary_advance(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "payroll"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)

    pending  = db.query(models.SalaryAdvance).filter_by(status="pending")\
                 .order_by(desc(models.SalaryAdvance.request_date)).all()
    approved = db.query(models.SalaryAdvance).filter_by(status="approved")\
                 .order_by(desc(models.SalaryAdvance.paid_date)).limit(30).all()
    rejected = db.query(models.SalaryAdvance).filter_by(status="rejected")\
                 .order_by(desc(models.SalaryAdvance.request_date)).limit(20).all()
    msg = request.query_params.get("msg")
    return tr("erp/salary_advance.html", {
        "request": request, "user": user,
        "pending": pending, "approved": approved, "rejected": rejected, "msg": msg,
    })


@app.post("/erp/salary-advance/submit")
async def erp_salary_advance_submit(
    request: Request,
    amount: float = Form(...),
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if not emp:
        raise HTTPException(403)
    count = db.query(func.count(models.SalaryAdvance.advance_code)).scalar() or 0
    db.add(models.SalaryAdvance(
        advance_code=f"TUL-{datetime.now().year}-{count+1:04d}",
        employee_code=emp.employee_code,
        request_date=date.today(),
        amount=amount,
        reason=reason.strip(),
        status="pending",
    ))
    db.commit()
    return RedirectResponse("/erp/salary-advance?msg=submitted", 302)


@app.post("/erp/salary-advance/{advance_code}/approve")
async def erp_salary_advance_approve(request: Request, advance_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "payroll"):
        raise HTTPException(403)
    adv = db.query(models.SalaryAdvance).filter_by(advance_code=advance_code).first()
    if adv and adv.status == "pending":
        adv.status = "approved"
        adv.approved_by = user.username
        adv.paid_date = date.today()
        # Ghi chi phí
        count = db.query(func.count(models.RevenueExpense.voucher_code)).scalar() or 0
        db.add(models.RevenueExpense(
            voucher_code=f"PC-{datetime.now().strftime('%Y%m%d')}-{count+1:04d}",
            transaction_date=date.today(),
            type="expense", category="Ứng lương",
            amount=float(adv.amount),
            description=f"Ứng lương {adv.employee_code} - {advance_code}",
            created_by=user.username,
        ))
    db.commit()
    return RedirectResponse("/erp/salary-advance?msg=approved", 302)


@app.post("/erp/salary-advance/{advance_code}/reject")
async def erp_salary_advance_reject(request: Request, advance_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "payroll"):
        raise HTTPException(403)
    adv = db.query(models.SalaryAdvance).filter_by(advance_code=advance_code).first()
    if adv and adv.status == "pending":
        adv.status = "rejected"
        adv.approved_by = user.username
    db.commit()
    return RedirectResponse("/erp/salary-advance?msg=rejected", 302)


# ─── Kế toán: Duyệt bảng lương ───────────────────────────────────────────────

# ─── Cấu hình lương (payroll_config + insurance_config + tax_bracket) ────────

@app.get("/erp/payroll/config", response_class=HTMLResponse)
async def erp_payroll_config(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    configs     = {c.key: c for c in db.query(models.PayrollConfig).all()}
    ins_configs = db.query(models.InsuranceConfig).order_by(desc(models.InsuranceConfig.year)).all()
    tax_brackets= db.query(models.TaxBracket).order_by(
        models.TaxBracket.year.desc(), models.TaxBracket.bracket_order).all()
    years_available = sorted({b.year for b in tax_brackets}, reverse=True)
    commission_configs = db.query(models.CommissionConfig).order_by(
        models.CommissionConfig.position_code, models.CommissionConfig.from_revenue).all()
    positions   = db.query(models.Position).filter_by(is_active=True).all()
    msg = request.query_params.get("msg")
    return tr("erp/payroll_config.html", {
        "request": request, "user": user,
        "configs": configs, "ins_configs": ins_configs,
        "tax_brackets": tax_brackets,
        "years_available": years_available,
        "today_year": datetime.now().year, "msg": msg,
        "commission_configs": commission_configs, "positions": positions,
    })


@app.post("/erp/payroll/config/save")
async def erp_payroll_config_save(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    form = await request.body()
    import urllib.parse as _up
    data = _up.parse_qs(form.decode("utf-8"), keep_blank_values=False)

    for key in ["standard_days", "personal_deduction", "dependent_deduction", "overtime_rate"]:
        val = data.get(key, [""])[0].strip()
        if val:
            cfg = db.query(models.PayrollConfig).filter_by(key=key).first()
            if cfg:
                cfg.value = val
            else:
                db.add(models.PayrollConfig(key=key, value=val))

    # insurance_config
    ins_year = data.get("ins_year", [""])[0].strip()
    if ins_year:
        ins = db.query(models.InsuranceConfig).filter_by(year=int(ins_year)).first()
        if not ins:
            ins = models.InsuranceConfig(year=int(ins_year)); db.add(ins)
        for field in ["bhxh_employee", "bhyt_employee", "bhtn_employee",
                      "bhxh_employer", "bhyt_employer", "bhtn_employer"]:
            v = data.get(field, [""])[0].strip()
            if v:
                setattr(ins, field, float(v))

    db.commit()
    return RedirectResponse("/erp/payroll/config?msg=saved", 302)


@app.post("/erp/payroll/config/tax/save")
async def erp_payroll_config_tax_save(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    form = await request.body()
    import urllib.parse as _up
    data = _up.parse_qs(form.decode("utf-8"), keep_blank_values=False)
    tax_year = int(data.get("tax_year", ["0"])[0] or 0)
    if not tax_year:
        return RedirectResponse("/erp/payroll/config?msg=missing_year", 302)

    # Xóa bậc cũ của năm này rồi tạo lại
    db.query(models.TaxBracket).filter_by(year=tax_year).delete()
    orders = data.get("bracket_order[]", [])
    froms  = data.get("from_amount[]", [])
    tos    = data.get("to_amount[]", [])
    rates  = data.get("rate[]", [])
    for i in range(len(orders)):
        try:
            db.add(models.TaxBracket(
                year=tax_year,
                bracket_order=int(orders[i]),
                from_amount=float(froms[i]),
                to_amount=float(tos[i]) if tos[i].strip() else None,
                rate=float(rates[i]),
            ))
        except Exception:
            pass
    db.commit()
    return RedirectResponse("/erp/payroll/config?msg=tax_saved", 302)


@app.post("/erp/payroll/{batch_code}/approve")
async def erp_payroll_approve(request: Request, batch_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    batch = db.query(models.PayrollBatch).filter_by(batch_code=batch_code).first()
    if batch and batch.status == "draft":
        batch.status = "approved"
        batch.approved_by = user.username
        _audit(db, user.username, "APPROVE_PAYROLL", "payroll_batch", batch_code)
    db.commit()
    p, y = (batch.period_month, batch.period_year) if batch else (datetime.now().month, datetime.now().year)
    return RedirectResponse(f"/erp/payroll?month={p}&year={y}&msg=approved", 302)


# ─── Kế toán: Phiếu lương chi tiết ───────────────────────────────────────────

@app.get("/erp/payroll/slip/{slip_code}", response_class=HTMLResponse)
async def erp_salary_slip(request: Request, slip_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "payroll") and not _can(user.role, "salary_calc"):
        raise HTTPException(403)
    slip = db.query(models.SalarySlip).filter_by(slip_code=slip_code).first()
    if not slip:
        raise HTTPException(404)
    deduction_details = db.query(models.DeductionDetail).filter_by(slip_code=slip_code).all()
    msg = request.query_params.get("msg")
    return tr("erp/salary_slip.html", {
        "request": request, "user": user, "slip": slip,
        "deduction_details": deduction_details, "msg": msg,
    })


@app.get("/erp/warehouse", response_class=HTMLResponse)
async def erp_warehouse(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "warehouse"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    warehouses    = db.query(models.Warehouse).filter_by(is_active=True).all()
    suppliers     = db.query(models.Supplier).filter_by(is_active=True).all()
    products      = db.query(models.Product).filter_by(is_active=True).order_by(models.Product.name).all()
    purchase_orders = (
        db.query(models.PurchaseOrder)
        .order_by(desc(models.PurchaseOrder.created_at))
        .limit(50).all()
    )
    # Tồn kho: {product_code: tổng_số_lượng}
    inv_rows = db.query(models.Inventory).all()
    stock_map: dict = {}
    for inv in inv_rows:
        stock_map[inv.product_code] = stock_map.get(inv.product_code, 0) + inv.quantity

    msg = request.query_params.get("msg")
    return tr(
        "erp/warehouse.html",
        {"request": request, "user": user,
         "warehouses": warehouses, "suppliers": suppliers,
         "products": products, "purchase_orders": purchase_orders,
         "stock_map": stock_map, "today": date.today(), "msg": msg},
    )


@app.post("/erp/warehouse/supplier/add")
async def erp_warehouse_supplier_add(
    request: Request,
    name: str = Form(...),
    contact_person: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
    address: str = Form(""),
    tax_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "warehouse"):
        raise HTTPException(403)
    count = db.query(func.count(models.Supplier.supplier_code)).scalar() or 0
    code  = f"NCC-{count+1:03d}"
    db.add(models.Supplier(
        code=code, name=name.strip(),
        contact_person=contact_person.strip() or None,
        phone=phone.strip() or None,
        email=email.strip() or None,
        address=address.strip() or None,
        tax_code=tax_code.strip() or None,
        is_active=True,
    ))
    db.commit()
    return RedirectResponse("/erp/warehouse?msg=supplier_added", 302)


@app.post("/erp/warehouse/po/create")
async def erp_warehouse_po_create(request: Request, db: Session = Depends(get_db)):
    """Thủ kho tạo đơn đặt hàng nhập."""
    user = require_admin(request, db)
    if not _can(user.role, "warehouse"):
        raise HTTPException(403)
    form = await request.form()
    supplier_code  = str(form.get("supplier_code", ""))
    warehouse_code = str(form.get("warehouse_code", ""))
    order_date     = str(form.get("order_date", ""))
    expected_date  = str(form.get("expected_date", "") or "")
    note           = str(form.get("note", "")).strip()

    product_codes  = form.getlist("product_code[]")
    quantities     = form.getlist("quantity[]")
    unit_prices    = form.getlist("unit_price[]")

    if not supplier_code or not product_codes:
        return RedirectResponse("/erp/warehouse?msg=missing_data", 302)

    count = db.query(func.count(models.PurchaseOrder.po_code)).scalar() or 0
    po_code = f"PO-{datetime.now().strftime('%Y%m%d')}-{count+1:04d}"

    total = sum(
        int(quantities[i] or 0) * float(unit_prices[i] or 0)
        for i in range(len(product_codes))
        if quantities[i] and unit_prices[i]
    )

    po = models.PurchaseOrder(
        po_code=po_code,
        supplier_code=supplier_code,
        warehouse_code=warehouse_code or (
            db.query(models.Warehouse).first().code if db.query(models.Warehouse).first() else "KHO-A"
        ),
        order_date=date.fromisoformat(order_date) if order_date else date.today(),
        expected_date=date.fromisoformat(expected_date) if expected_date else None,
        status="pending",
        total_amount=total,
        note=note,
        created_by=user.username,
    )
    db.add(po); db.flush()

    for i, pcode in enumerate(product_codes):
        if not pcode: continue
        qty   = int(quantities[i] or 0)
        price = float(unit_prices[i] or 0)
        if qty <= 0: continue
        db.add(models.PurchaseOrderDetail(
            po_code=po_code,
            line_no=i + 1,
            product_code=pcode,
            quantity=qty,
            unit_price=price,
            line_total=qty * price,
            received_qty=0,
        ))
    db.commit()
    return RedirectResponse(f"/erp/warehouse?msg=po_created", 302)


@app.post("/erp/warehouse/po/{po_code}/receive")
async def erp_warehouse_po_receive(request: Request, po_code: str, db: Session = Depends(get_db)):
    """Nhận hàng — cập nhật tồn kho."""
    user = require_admin(request, db)
    if not _can(user.role, "warehouse"):
        raise HTTPException(403)
    po = db.query(models.PurchaseOrder).filter_by(po_code=po_code).first()
    if not po or po.status != "pending":
        raise HTTPException(400)

    for detail in po.details:
        # Tìm hoặc tạo dòng inventory
        inv = db.query(models.Inventory).filter_by(
            warehouse_code=po.warehouse_code,
            product_code=detail.product_code,
            lot_code="", tone_code="",
        ).first()
        if inv:
            inv.quantity += detail.quantity
        else:
            db.add(models.Inventory(
                warehouse_code=po.warehouse_code,
                product_code=detail.product_code,
                lot_code="", tone_code="",
                quantity=detail.quantity,
            ))
        detail.received_qty = detail.quantity
        # Ghi giao dịch nhập kho
        txn_code = f"NK-{po_code}-{detail.line_no}"
        if not db.query(models.StockTransaction).filter_by(txn_code=txn_code).first():
            db.add(models.StockTransaction(
                txn_code=txn_code,
                warehouse_code=po.warehouse_code,
                product_code=detail.product_code,
                transaction_type="in",
                quantity=detail.quantity,
                reference_type="purchase_order",
                reference_key=po_code,
                note=f"Nhập hàng theo {po_code}",
                created_by=user.username,
            ))

    po.status = "received"
    # Tạo khoản phải trả (AccountPayable) nếu chưa có
    existing_ap = db.query(models.AccountPayable).filter_by(po_code=po_code).first()
    if not existing_ap:
        db.add(models.AccountPayable(
            po_code=po_code,
            supplier_code=po.supplier_code,
            invoice_date=date.today(),
            due_date=date.today(),
            amount=po.total_amount,
            paid_amount=0,
            status="unpaid",
        ))
    db.commit()
    return RedirectResponse("/erp/warehouse?msg=received", 302)


@app.post("/erp/warehouse/po/{po_code}/cancel")
async def erp_warehouse_po_cancel(request: Request, po_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "warehouse"):
        raise HTTPException(403)
    po = db.query(models.PurchaseOrder).filter_by(po_code=po_code).first()
    if po and po.status == "pending":
        po.status = "cancelled"
        db.commit()
    return RedirectResponse("/erp/warehouse?msg=cancelled", 302)


# ─── User management (admin only) ────────────────────────────────────────────

@app.get("/api/next-username")
async def api_next_username(role: str = "", db: Session = Depends(get_db)):
    if not role or role not in ROLE_PREFIXES:
        return {"username": ""}
    return {"username": generate_staff_username(role, db)}


@app.get("/admin/customers", response_class=HTMLResponse)
async def admin_customers(
    request: Request,
    q: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    """Trang quản lý khách hàng — liên kết SysUser + Customer + đơn hàng."""
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)

    # Lấy tất cả SysUser customer
    uq = db.query(models.SysUser).filter_by(role="customer")
    if q:
        uq = uq.filter(
            or_(models.SysUser.username.ilike(f"%{q}%"),
                models.SysUser.full_name.ilike(f"%{q}%"),
                models.SysUser.phone.ilike(f"%{q}%"))
        )
    total = uq.count()
    pages = max(1, (total + 19) // 20)
    sys_users = uq.order_by(desc(models.SysUser.created_at)).offset((page-1)*20).limit(20).all()

    # Ghép Customer record và đếm đơn hàng
    customer_data = []
    for u in sys_users:
        c = db.query(models.Customer).filter_by(username=u.username).first()
        if not c and u.phone:
            c = db.query(models.Customer).filter_by(phone=u.phone).first()
        # Nếu chưa có Customer, tạo và liên kết username
        if not c:
            count = db.query(func.count(models.Customer.customer_code)).scalar() or 0
            c = models.Customer(
                code=f"KH-{count+1:04d}",
                username=u.username,
                full_name=u.full_name or u.username,
                phone=u.phone or "",
                email=u.email or "",
                customer_type="retail",
                is_active=u.is_active,
            )
            db.add(c); db.flush()
        elif not c.username:
            c.username = u.username
            db.query(models.OrderHeader)\
              .filter_by(customer_username=u.username)\
              .filter(models.OrderHeader.customer_code.is_(None))\
              .update({"customer_code": c.customer_code})
        n_orders = db.query(func.count(models.OrderHeader.order_code))\
                    .filter(or_(
                        models.OrderHeader.customer_username == u.username,
                        models.OrderHeader.customer_code == c.customer_code if c else False
                    )).scalar() or 0
        total_spent = float(db.query(func.coalesce(func.sum(models.OrderHeader.total_amount), 0))\
                      .filter(models.OrderHeader.customer_username == u.username,
                              models.OrderHeader.status.in_(["confirmed","delivered"])).scalar() or 0)
        customer_data.append({
            "sys_user": u, "customer": c,
            "n_orders": n_orders, "total_spent": total_spent,
        })
    db.commit()

    return tr("admin/customers.html", {
        "request": request, "user": user,
        "customer_data": customer_data,
        "q": q, "page": page, "pages": pages, "total": total,
        "msg": request.query_params.get("msg"),
    })


@app.post("/admin/customers/{username}/update")
async def admin_customer_update(
    request: Request, username: str,
    full_name: str = Form(""),
    email: str = Form(""),
    address: str = Form(""),
    customer_type: str = Form("retail"),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    su = db.query(models.SysUser).filter_by(username=username).first()
    if not su: raise HTTPException(404)
    if full_name: su.full_name = full_name.strip()
    if email:     su.email     = email.strip()
    c = db.query(models.Customer).filter_by(phone=su.phone).first()
    if c:
        if full_name: c.full_name     = full_name.strip()
        if email:     c.email         = email.strip()
        if address:   c.address       = address.strip()
        c.customer_type = customer_type
    _audit(db, user.username, "UPDATE_CUSTOMER", "sys_user", username)
    db.commit()
    return RedirectResponse(f"/admin/customers?msg=updated", 302)


@app.get("/admin/users", response_class=HTMLResponse)
async def admin_users(
    request: Request,
    created: str = "",
    updated: str = "",
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    staff_list = (
        db.query(models.SysUser)
        .filter(models.SysUser.role != "customer")
        .order_by(models.SysUser.created_at.desc())
        .all()
    )
    customer_list = (
        db.query(models.SysUser)
        .filter(models.SysUser.role == "customer")
        .order_by(models.SysUser.created_at.desc())
        .all()
    )
    # Đếm đơn hàng mỗi khách
    from sqlalchemy import func as _f
    order_counts = {
        row[0]: row[1]
        for row in db.query(
            models.OrderHeader.customer_username,
            _f.count(models.OrderHeader.order_code)
        ).filter(models.OrderHeader.customer_username.isnot(None))
         .group_by(models.OrderHeader.customer_username).all()
    }
    # Blacklisted customers: lấy tất cả phone của khách đã bị blacklist
    bl_customers = db.query(models.CustomerBlacklist).all()
    bl_customer_codes = {b.customer_code for b in bl_customers}
    bl_phones = set()
    if bl_customer_codes:
        bl_phones = {
            c.phone for c in db.query(models.Customer)
            .filter(models.Customer.customer_code.in_(bl_customer_codes)).all()
            if c.phone
        }
    # Bộ username của khách bị blacklist (khớp phone)
    blacklisted_usernames = {
        c.username for c in customer_list if c.phone and c.phone in bl_phones
    }
    # Cũng blacklist theo username trực tiếp (username trùng với customer code)
    blacklisted_usernames |= {
        c.username for c in customer_list if c.username in bl_customer_codes
    }
    msg = request.query_params.get("msg")
    return tr("admin/users.html", {
        "request": request, "user": user,
        "staff_list": staff_list, "created": created, "updated": updated,
        "current_user": user,
        "customer_list": customer_list,
        "order_counts": order_counts,
        "blacklisted_usernames": blacklisted_usernames,
        "msg": msg,
    })


@app.post("/admin/users/add")
async def admin_user_add(
    request: Request,
    role: str = Form(...),
    full_name: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    if role not in ROLE_PREFIXES:
        raise HTTPException(400, "Chức vụ không hợp lệ")
    username = generate_staff_username(role, db)
    new_user = models.SysUser(
        username=username,
        password_hash=pwd_context.hash(password),
        password_plain=password,
        full_name=full_name,
        role=role,
    )
    db.add(new_user)
    db.flush()
    _sync_user_role(db, username, role)
    db.commit()
    return RedirectResponse(f"/admin/users?created={username}", status_code=302)


@app.post("/admin/users/{username}/set-password")
async def admin_user_set_password(
    request: Request, username: str,
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    target = db.query(models.SysUser).filter_by(username=username).first()
    if not target:
        raise HTTPException(404)
    target.password_hash = pwd_context.hash(new_password)
    target.password_plain = new_password
    db.commit()
    return RedirectResponse(f"/admin/users?updated={target.username}", status_code=302)


@app.post("/admin/users/{username}/toggle")
async def admin_user_toggle(
    request: Request, username: str, db: Session = Depends(get_db)
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    target = db.query(models.SysUser).filter_by(username=username).first()
    if not target or target.username == user.username:
        raise HTTPException(400)
    target.is_active = not target.is_active
    # Đồng bộ Employee.status nếu có nhân viên liên kết
    emp = db.query(models.Employee).filter_by(username=username).first()
    if emp:
        emp.status = "active" if target.is_active else "terminated"
    db.commit()
    return RedirectResponse("/admin/users", status_code=302)


@app.post("/admin/users/{target_username}/update-info")
async def admin_user_update_info(
    request: Request, target_username: str,
    full_name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    target = db.query(models.SysUser).filter_by(username=target_username).first()
    if not target:
        raise HTTPException(404)
    if full_name.strip():
        target.full_name = full_name.strip()
    target.email = email.strip() or target.email
    target.phone = phone.strip() or target.phone
    # Đồng bộ Employee nếu có
    emp = db.query(models.Employee).filter_by(username=target_username).first()
    if emp:
        if full_name.strip():
            emp.full_name = full_name.strip()
        emp.email = email.strip() or emp.email
        emp.phone = phone.strip() or emp.phone
    db.commit()
    return RedirectResponse(f"/admin/users?updated={target_username}", status_code=302)


# ─── Admin: Quản lý phân quyền (RBAC matrix) ─────────────────────────────────

@app.get("/admin/permissions", response_class=HTMLResponse)
async def admin_permissions(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    roles = db.query(models.SysRole).filter_by(is_active=True).order_by(models.SysRole.role_code).all()
    permissions = db.query(models.SysPermission).order_by(models.SysPermission.module, models.SysPermission.permission_code).all()
    # Build current assignment set: {(role_code, perm_code)}
    assignments: set = {
        (row.role_code, row.permission_code)
        for row in db.query(models.SysRolePermission).all()
    }
    msg = request.query_params.get("msg")
    return tr("admin/permissions.html", {
        "request": request, "user": user,
        "roles": roles, "permissions": permissions,
        "assignments": assignments, "msg": msg,
    })


@app.post("/admin/permissions/update")
async def admin_permissions_update(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    form = await request.form()
    # Collect checked (role_code, perm_code) pairs from form checkboxes named "perm_{role}_{perm}"
    new_pairs: set = set()
    for key in form.keys():
        if key.startswith("perm_"):
            _, role_code, perm_code = key.split("_", 2)
            new_pairs.add((role_code, perm_code))

    # Delete all existing role-permission rows (except admin — admin uses wildcard in cache)
    db.query(models.SysRolePermission).delete()
    db.flush()

    # Insert new checked pairs
    for role_code, perm_code in new_pairs:
        db.add(models.SysRolePermission(role_code=role_code, permission_code=perm_code))

    db.commit()
    _reload_perm_cache(db)
    _audit(db, user.username, "UPDATE_PERMISSIONS", "sys_role_permission", "all")
    db.commit()
    return RedirectResponse("/admin/permissions?msg=saved", status_code=302)


# ─── Admin: Audit Log ─────────────────────────────────────────────────────────

@app.get("/admin/audit-log", response_class=HTMLResponse)
async def admin_audit_log(
    request: Request,
    username: str = "",
    action: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    q = db.query(models.SysAuditLog)
    if username:
        q = q.filter(models.SysAuditLog.username.ilike(f"%{username}%"))
    if action:
        q = q.filter(models.SysAuditLog.action.ilike(f"%{action}%"))
    total = q.count()
    logs  = q.order_by(desc(models.SysAuditLog.created_at)).offset((page-1)*50).limit(50).all()
    return tr("admin/audit_log.html", {
        "request": request, "user": user,
        "logs": logs, "total": total, "page": page,
        "pages": max(1, (total + 49) // 50),
        "username": username, "action": action,
    })


# ─── Admin: Thông tin công ty (sys_site) ──────────────────────────────────────

@app.get("/admin/company-info", response_class=HTMLResponse)
async def admin_company_info(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    site = db.query(models.SysSite).filter_by(id=1).first()
    return tr("admin/company_info.html", {
        "request": request, "user": user, "site": site,
        "msg": request.query_params.get("msg"),
    })


@app.post("/admin/company-info/save")
async def admin_company_info_save(
    request: Request,
    name: str = Form(...),
    address: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
    tax_code: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    site = db.query(models.SysSite).filter_by(id=1).first()
    if site:
        old = f"{site.name}|{site.phone}|{site.email}"
        site.name = name.strip(); site.address = address.strip()
        site.phone = phone.strip(); site.email = email.strip()
        site.tax_code = tax_code.strip()
        _audit(db, user.username, "UPDATE_COMPANY_INFO", "sys_site", "1", old)
    else:
        db.add(models.SysSite(id=1, name=name.strip(), address=address.strip(),
                               phone=phone.strip(), email=email.strip(), tax_code=tax_code.strip()))
    db.commit()
    # Reload SITE global
    templates.env.globals["SITE"] = _get_site_info()
    return RedirectResponse("/admin/company-info?msg=saved", 302)


# ─── Tuyển dụng online (public) ───────────────────────────────────────────────

@app.get("/tuyen-dung", response_class=HTMLResponse)
async def careers_page(request: Request, db: Session = Depends(get_db)):
    postings = (
        db.query(models.JobPosting)
        .filter_by(status="open", is_public=True)
        .order_by(models.JobPosting.created_at.desc())
        .all()
    )
    return tr("tuyen-dung.html", {"request": request, "postings": postings})


@app.post("/tuyen-dung/apply")
async def careers_apply(
    request: Request,
    posting_code: str = Form(...),
    full_name: str = Form(...),
    phone: str = Form(...),
    email: str = Form(...),
    address: str = Form(""),
    cover_letter: str = Form(""),
    cv_file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    posting = db.query(models.JobPosting).filter_by(posting_code=posting_code, status="open").first()
    if not posting:
        raise HTTPException(400, "Vị trí không còn tuyển dụng")

    # Validate PDF
    if cv_file.content_type not in ("application/pdf", "application/octet-stream") \
            and not (cv_file.filename or "").lower().endswith(".pdf"):
        return tr("tuyen-dung.html", {
            "request": request,
            "postings": db.query(models.JobPosting).filter_by(status="open", is_public=True).all(),
            "error": "Chỉ chấp nhận file CV định dạng PDF.",
        })

    # Giới hạn 5 MB
    contents = await cv_file.read()
    if len(contents) > 5 * 1024 * 1024:
        return tr("tuyen-dung.html", {
            "request": request,
            "postings": db.query(models.JobPosting).filter_by(status="open", is_public=True).all(),
            "error": "File CV không được vượt quá 5 MB.",
        })

    # Lưu file với tên duy nhất
    safe_name = f"{_uuid.uuid4().hex}.pdf"
    save_path = CV_UPLOAD_DIR / safe_name
    with open(save_path, "wb") as f:
        f.write(contents)

    app_obj = models.JobApplication(
        posting_code=posting_code,
        full_name=full_name, phone=phone, email=email,
        address=address, cover_letter=cover_letter,
        cv_filename=safe_name,
        status="new",
    )
    db.add(app_obj)
    db.commit()
    return tr("tuyen-dung.html", {
        "request": request,
        "postings": db.query(models.JobPosting).filter_by(status="open", is_public=True).all(),
        "success": f"Cảm ơn {full_name}! Hồ sơ của bạn đã được gửi thành công. Chúng tôi sẽ liên hệ qua email {email}.",
    })


@app.get("/admin/cv/{filename}")
async def download_cv(filename: str, request: Request, db: Session = Depends(get_db)):
    """Tải CV – chỉ nhân viên đã đăng nhập mới truy cập được."""
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    path = CV_UPLOAD_DIR / filename
    if not path.exists() or not path.is_file():
        raise HTTPException(404, "File CV không tồn tại")
    return FileResponse(path, media_type="application/pdf",
                        filename=f"CV_{filename}")


# ─── ERP Tuyển dụng (HR workflow) ─────────────────────────────────────────────

APP_STATUS_LABELS = {
    "new": ("Mới", "secondary"),
    "reviewing": ("Đang xét", "info"),
    "invited": ("Mời PV", "warning"),
    "interviewed": ("Đã PV", "primary"),
    "tptc_approved": ("TPTC duyệt", "success"),
    "gd_approved": ("GD duyệt", "success"),
    "hired": ("Đã tuyển", "dark"),
    "rejected": ("Từ chối", "danger"),
}


@app.get("/erp/recruitment", response_class=HTMLResponse)
async def erp_recruitment(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    postings = db.query(models.JobPosting).order_by(desc(models.JobPosting.created_at)).all()
    # stats
    stats = {s: db.query(func.count(models.JobApplication.id)).filter_by(status=s).scalar() or 0
             for s in ["new", "reviewing", "invited", "interviewed", "tptc_approved", "gd_approved", "hired", "rejected"]}
    positions = db.query(models.Position).filter_by(is_active=True).all()
    departments = db.query(models.SysDepartment).filter_by(is_active=True).all()
    recent_apps = db.query(models.JobApplication).order_by(desc(models.JobApplication.applied_at)).limit(5).all()
    msg = request.query_params.get("msg")
    return tr("erp/recruitment.html", {
        "request": request, "user": user,
        "postings": postings, "stats": stats,
        "positions": positions, "departments": departments,
        "recent_apps": recent_apps,
        "APP_STATUS_LABELS": APP_STATUS_LABELS,
        "ROLE_PREFIXES": ROLE_PREFIXES, "ROLE_DISPLAY": ROLE_DISPLAY,
        "msg": msg,
    })


@app.post("/erp/recruitment/postings/add")
async def erp_posting_add(
    request: Request,
    title: str = Form(...),
    position_code: str = Form(""),
    department_code: str = Form(""),
    sys_role: str = Form(""),
    description: str = Form(""),
    requirements: str = Form(""),
    benefits: str = Form(""),
    salary_range: str = Form(""),
    location: str = Form("Hà Nội"),
    headcount: int = Form(1),
    deadline: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    # Generate posting code
    year = datetime.now().year
    count = db.query(func.count(models.JobPosting.posting_code)).scalar() or 0
    posting_code = f"TD-{year}-{count + 1:04d}"
    # Tự động lấy sys_role từ vị trí nếu không được gửi từ form
    if not sys_role and position_code:
        _POS_ROLE = {
            "GD": "GD", "TP-BH": "TPBH", "NV-BH": "BH",
            "TP-KD": "TPKD", "NV-KD": "KD",
            "TP-KT": "TPKT", "NV-KT": "KT",
            "TP-KHO": "TPTK", "TK": "TK",
            "TP-NS": "TPTC", "NV-NS": "NS",
        }
        sys_role = _POS_ROLE.get(position_code, "")

    posting = models.JobPosting(
        posting_code=posting_code,
        title=title,
        position_code=position_code or None,
        department_code=department_code or None,
        sys_role=sys_role or None,
        description=description, requirements=requirements,
        benefits=benefits, salary_range=salary_range,
        location=location, headcount=headcount,
        deadline=date.fromisoformat(deadline) if deadline else None,
        created_by=user.username,
    )
    db.add(posting)
    db.flush()
    # Ghi nhận vị trí tuyển dụng vào position_vacancy nếu có position_code
    if position_code:
        open_date = date.today()
        existing_vac = db.query(models.PositionVacancy).filter_by(
            position_code=position_code, open_date=open_date
        ).first()
        if not existing_vac:
            db.add(models.PositionVacancy(
                position_code=position_code,
                open_date=open_date,
                quantity=headcount,
                close_date=date.fromisoformat(deadline) if deadline else None,
                status="open",
                description=title,
            ))
    db.commit()
    return RedirectResponse("/erp/recruitment", status_code=302)


@app.get("/erp/recruitment/postings/{posting_code}", response_class=HTMLResponse)
async def erp_posting_detail(request: Request, posting_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    posting = db.query(models.JobPosting).filter_by(posting_code=posting_code).first()
    if not posting:
        raise HTTPException(404)
    applications = (
        db.query(models.JobApplication)
        .filter_by(posting_code=posting_code)
        .order_by(desc(models.JobApplication.applied_at))
        .all()
    )
    stats = {s: sum(1 for a in applications if a.status == s)
             for s in ["new", "reviewing", "invited", "interviewed", "tptc_approved", "hired", "rejected"]}
    return tr("erp/posting_detail.html", {
        "request": request, "user": user,
        "posting": posting, "applications": applications, "stats": stats,
        "APP_STATUS_LABELS": APP_STATUS_LABELS,
    })


@app.post("/erp/recruitment/postings/{posting_code}/toggle")
async def erp_posting_toggle(request: Request, posting_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    p = db.query(models.JobPosting).filter_by(posting_code=posting_code).first()
    if p:
        p.status = "closed" if p.status == "open" else "open"
        db.commit()
    return RedirectResponse("/erp/recruitment", status_code=302)


@app.post("/erp/recruitment/postings/{posting_code}/delete")
async def erp_posting_delete(request: Request, posting_code: str, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    posting = db.query(models.JobPosting).filter_by(posting_code=posting_code).first()
    if not posting:
        return RedirectResponse("/erp/recruitment?msg=not_found", 302)
    db.query(models.JobApplication).filter_by(posting_code=posting_code).delete()
    db.query(models.PositionVacancy).filter_by(
        position_code=posting.position_code, description=posting.title
    ).delete()
    db.delete(posting)
    _audit(db, user.username, "DELETE", "job_posting", posting_code)
    db.commit()
    return RedirectResponse("/erp/recruitment?msg=deleted", 302)


@app.get("/erp/positions/salary", response_class=HTMLResponse)
async def erp_position_salary(request: Request, db: Session = Depends(get_db)):
    """Quản lý mức lương theo vị trí — TPTC / admin."""
    user = require_admin(request, db)
    if not _can(user.role, "hr_tptc") and not _can(user.role, "hr") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    positions = (db.query(models.Position)
                   .filter_by(is_active=True)
                   .order_by(models.Position.position_code)
                   .all())
    # Xây salary_map: {position_code: {"official": cfg, "probation": cfg}}
    salary_map: dict = {}
    all_cfgs = db.query(models.PositionSalaryConfig).all()
    for cfg in all_cfgs:
        salary_map.setdefault(cfg.position_code, {})[cfg.contract_type] = cfg
    msg = request.query_params.get("msg")
    return tr("erp/position_salary.html", {
        "request": request, "user": user,
        "positions": positions,
        "salary_map": salary_map,
        "msg": msg,
    })


@app.post("/erp/positions/salary/save")
async def erp_position_salary_save(
    request: Request,
    position_code: str = Form(...),
    official_salary: int = Form(...),
    probation_salary: int = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_tptc") and not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    if not db.query(models.Position).filter_by(position_code=position_code).first():
        raise HTTPException(404)
    # Upsert cả 2 loại hợp đồng vào position_salary_config
    for ctype, amount in (("official", official_salary), ("probation", probation_salary)):
        cfg = db.query(models.PositionSalaryConfig).filter_by(
            position_code=position_code, contract_type=ctype
        ).first()
        if cfg:
            old_val = str(cfg.monthly_salary)
            cfg.monthly_salary = amount
            cfg.effective_from = date.today()
        else:
            old_val = "0"
            db.add(models.PositionSalaryConfig(
                position_code=position_code,
                contract_type=ctype,
                monthly_salary=amount,
                effective_from=date.today(),
            ))
        _audit(db, user.username, "UPDATE_SALARY_CONFIG", "position_salary_config",
               f"{position_code}/{ctype}", old_val, str(amount))
    db.commit()
    return RedirectResponse("/erp/positions/salary?msg=saved", 302)


@app.get("/erp/recruitment/pending-approval", response_class=HTMLResponse)
async def erp_pending_approval(request: Request, db: Session = Depends(get_db)):
    """Trang dành riêng cho TPTC: xem hồ sơ đã phỏng vấn, chờ duyệt."""
    user = require_admin(request, db)
    if not _can(user.role, "hr_tptc") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    applications = db.query(models.JobApplication)\
                    .filter_by(status="interviewed")\
                    .order_by(desc(models.JobApplication.applied_at)).all()
    return tr("erp/pending_approval.html", {
        "request": request, "user": user,
        "applications": applications,
        "APP_STATUS_LABELS": APP_STATUS_LABELS,
    })


@app.get("/erp/recruitment/applications", response_class=HTMLResponse)
async def erp_applications(
    request: Request,
    status: str = "",
    posting_code: str = "",
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    query = db.query(models.JobApplication)
    if status:
        query = query.filter_by(status=status)
    if posting_code:
        query = query.filter_by(posting_code=posting_code)
    # GD chỉ thấy tptc_approved và gd_approved
    if _can(user.role, "hr_approve") and not _can(user.role, "*") and not _can(user.role, "hr_tptc"):
        query = query.filter(models.JobApplication.status.in_(["tptc_approved", "gd_approved", "hired"]))
    applications = query.order_by(desc(models.JobApplication.applied_at)).all()
    postings = db.query(models.JobPosting).all()
    return tr("erp/applications.html", {
        "request": request, "user": user,
        "applications": applications, "postings": postings,
        "status_filter": status, "posting_code": posting_code,
        "APP_STATUS_LABELS": APP_STATUS_LABELS,
    })


@app.get("/erp/recruitment/applications/{app_id}", response_class=HTMLResponse)
async def erp_application_detail(request: Request, app_id: int, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "hr_tptc") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    app_obj = db.query(models.JobApplication).filter_by(id=app_id).first()
    if not app_obj:
        raise HTTPException(404)
    # TPTC chỉ được xem ứng viên đã qua phỏng vấn (status=interviewed)
    if _can(user.role, "hr_tptc") and not _can(user.role, "hr_recruit") and app_obj.status != "interviewed":
        return RedirectResponse("/erp/recruitment/pending-approval", 302)
    # Lấy kết quả phỏng vấn nếu có
    interview_results = []
    candidate = None
    if app_obj.email:
        candidate = db.query(models.Candidate).filter_by(email=app_obj.email).first()
    if not candidate and app_obj.phone:
        candidate = db.query(models.Candidate).filter_by(phone=app_obj.phone).first()
    if candidate:
        interview_results = db.query(models.RecruitmentResult).filter_by(
            candidate_id=candidate.candidate_id
        ).order_by(desc(models.RecruitmentResult.interview_date)).all()
    msg = request.query_params.get("msg")
    return tr("erp/application_detail.html", {
        "request": request, "user": user, "app": app_obj,
        "APP_STATUS_LABELS": APP_STATUS_LABELS,
        "interview_results": interview_results,
        "today": date.today(), "msg": msg,
    })


def _recruit_email(name: str, title: str, badge: str, badge_color: str,
                   body_html: str, note: str = "", footer: str = "Phòng Nhân sự") -> str:
    """Template email tuyển dụng chuyên nghiệp — dùng cho mọi giai đoạn."""
    note_block = (f'<div style="margin:16px 0;padding:12px 16px;background:#FFFBEB;'
                  f'border-left:4px solid #C8920A;border-radius:6px;'
                  f'font-size:.85rem;color:#5A4E47;"><i>📌 {note}</i></div>') if note.strip() else ""
    return f"""
<!DOCTYPE html>
<html lang="vi">
<body style="margin:0;padding:20px;background:#F8F5F2;font-family:'Segoe UI',Arial,sans-serif;">
<div style="max-width:540px;margin:0 auto;">

  <!-- Header -->
  <div style="background:linear-gradient(135deg,#1C120C 0%,#C0352A 100%);
              border-radius:14px 14px 0 0;padding:32px 36px 28px;text-align:center;">
    <div style="display:inline-block;background:rgba(255,255,255,.15);
                border-radius:10px;padding:8px 18px;margin-bottom:14px;">
      <span style="font-size:1.05rem;font-weight:800;color:#fff;letter-spacing:.5px;">THẮNG CƯỜNG</span>
    </div>
    <div style="font-size:.78rem;color:rgba(255,255,255,.6);letter-spacing:.3px;">
      Công ty Cổ phần Thắng Cường · Việt Trì, Phú Thọ
    </div>
  </div>

  <!-- Badge giai đoạn -->
  <div style="background:{badge_color};padding:10px;text-align:center;">
    <span style="font-size:.78rem;font-weight:700;color:#fff;letter-spacing:1px;
                 text-transform:uppercase;">{badge}</span>
  </div>

  <!-- Body -->
  <div style="background:#fff;padding:32px 36px;border-radius:0 0 14px 14px;
              border:1px solid #EDE8E2;border-top:none;">
    <p style="font-size:.95rem;color:#1C1410;margin:0 0 6px;">
      Kính gửi <strong>{name}</strong>,
    </p>
    <h2 style="font-size:1.2rem;font-weight:800;color:#C0352A;margin:0 0 20px;
               padding-bottom:16px;border-bottom:2px solid #FEF2F1;">
      {title}
    </h2>

    {body_html}
    {note_block}

    <div style="margin-top:28px;padding-top:20px;border-top:1px solid #EDE8E2;
                font-size:.82rem;color:#9E9088;text-align:center;">
      <p style="margin:0 0 4px;">Trân trọng,</p>
      <strong style="color:#5A4E47;">{footer}</strong><br>
      <span style="color:#C9BEB4;">Công ty Cổ phần Thắng Cường</span>
    </div>

    <div style="margin-top:16px;padding:12px;background:#FAFAF8;border-radius:8px;
                text-align:center;font-size:.75rem;color:#C9BEB4;">
      📞 0210.3861.090 &nbsp;·&nbsp; ✉️ thangcuongpt@gmail.com<br>
      Lô B, D, F, KCN Bạch Hạc, TP Việt Trì, Phú Thọ
    </div>
  </div>

</div>
</body>
</html>"""


@app.post("/erp/recruitment/applications/{app_id}/action")
async def erp_application_action(
    request: Request,
    app_id: int,
    action: str = Form(...),
    note: str = Form(""),
    interview_date: str = Form(""),
    interview_time: str = Form("08:00"),
    interview_location: str = Form("Lô B, D, F, KCN Bạch Hạc, TP Việt Trì, Phú Thọ"),
    contract_type: str = Form("Thử việc 2 tháng"),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "hr_tptc") and not _can(user.role, "*"):
        raise HTTPException(403)
    # TPTC chỉ được thực hiện action tptc_approve hoặc reject
    if _can(user.role, "hr_tptc") and not _can(user.role, "hr_recruit") and action not in ("tptc_approve", "reject"):
        raise HTTPException(403, "TPTC chỉ được phê duyệt hoặc từ chối ứng viên đã phỏng vấn.")
    app_obj = db.query(models.JobApplication).filter_by(id=app_id).first()
    if not app_obj:
        raise HTTPException(404)

    pos_title = app_obj.job_posting.title if app_obj.job_posting else "vị trí tuyển dụng"

    # ── Xem xét hồ sơ ──────────────────────────────────────────────────────────
    if action == "review" and _can(user.role, "hr_recruit"):
        app_obj.status = "reviewing"
        app_obj.reviewed_by = user.username
        app_obj.hr_note = note

    # ── EMAIL 1: VÒNG 1 THÀNH CÔNG → Mời phỏng vấn với ngày giờ cụ thể ───────
    elif action == "invite" and _can(user.role, "hr_recruit"):
        app_obj.status = "invited"
        # Lưu ngày giờ PV vào hr_note để hiển thị trong timeline
        pv_info = f"📅 Phỏng vấn: {interview_date} lúc {interview_time} tại {interview_location}"
        app_obj.hr_note = pv_info + (f" | Ghi chú: {note}" if note.strip() else "")

        # Format ngày đẹp: 08:00 Thứ Ba, 15/06/2026
        try:
            pv_dt = datetime.strptime(f"{interview_date} {interview_time}", "%Y-%m-%d %H:%M")
            weekdays = ["Thứ Hai","Thứ Ba","Thứ Tư","Thứ Năm","Thứ Sáu","Thứ Bảy","Chủ Nhật"]
            pv_date_str = f"{weekdays[pv_dt.weekday()]}, ngày {pv_dt.strftime('%d/%m/%Y')}"
            pv_time_str = pv_dt.strftime("%H:%M")
        except Exception:
            pv_date_str = interview_date
            pv_time_str = interview_time

        body = f"""
        <div style="background:#F0FDF4;border:1px solid #A7F3D0;border-radius:10px;
                    padding:16px 20px;margin-bottom:20px;text-align:center;">
          <p style="margin:0;font-size:.95rem;color:#1F7A4D;font-weight:700;">
            🎉 Chúc mừng! Hồ sơ của bạn đã được duyệt qua Vòng 1.
          </p>
        </div>

        <p style="color:#5A4E47;font-size:.9rem;line-height:1.7;margin:0 0 20px;">
          Sau khi xem xét kỹ lưỡng hồ sơ ứng tuyển vị trí
          <strong style="color:#1C1410;">{pos_title}</strong>,
          Phòng Nhân sự trân trọng mời bạn tham dự buổi phỏng vấn chính thức.
        </p>

        <div style="background:#FEF2F1;border:2px solid rgba(192,53,42,.25);border-radius:12px;
                    padding:20px 24px;margin-bottom:20px;">
          <p style="margin:0 0 12px;font-size:.78rem;font-weight:700;color:#C0352A;
                    text-transform:uppercase;letter-spacing:.8px;">📅 Lịch phỏng vấn</p>
          <table style="width:100%;border-collapse:collapse;font-size:.88rem;">
            <tr>
              <td style="padding:6px 0;color:#9E9088;width:35%;">Thời gian</td>
              <td style="padding:6px 0;font-weight:700;color:#1C1410;">
                {pv_time_str} — {pv_date_str}
              </td>
            </tr>
            <tr>
              <td style="padding:6px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Địa điểm</td>
              <td style="padding:6px 0;font-weight:600;color:#1C1410;border-top:1px solid #EDE8E2;">
                {interview_location}
              </td>
            </tr>
            <tr>
              <td style="padding:6px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Liên hệ</td>
              <td style="padding:6px 0;border-top:1px solid #EDE8E2;">
                <strong>0210.3861.090</strong> — thangcuongpt@gmail.com
              </td>
            </tr>
          </table>
        </div>

        <div style="background:#FFFBEB;border-radius:8px;padding:14px 18px;margin-bottom:16px;">
          <p style="margin:0 0 8px;font-size:.8rem;font-weight:700;color:#C8920A;">📋 Cần chuẩn bị</p>
          <ul style="margin:0;padding-left:20px;font-size:.85rem;color:#5A4E47;line-height:1.9;">
            <li>CV bản cứng (in sẵn)</li>
            <li>Chứng minh nhân dân / Căn cước công dân</li>
            <li>Bằng cấp, chứng chỉ liên quan (nếu có)</li>
          </ul>
        </div>

        <p style="color:#5A4E47;font-size:.88rem;line-height:1.7;margin:0;">
          Vui lòng <strong>xác nhận tham dự</strong> bằng cách trả lời email này
          hoặc gọi hotline <strong>0210.3861.090</strong>.
          Chúng tôi rất mong được gặp bạn! 🙏
        </p>"""

        sent = send_email(
            app_obj.email,
            f"✅ [THẮNG CƯỜNG] Mời phỏng vấn {pv_time_str} {pv_date_str} – {pos_title}",
            _recruit_email(app_obj.full_name,
                           f"Thư mời phỏng vấn – {pos_title}",
                           "✓ Đã qua Vòng 1 · Mời Phỏng vấn", "#1F7A4D",
                           body, "", "Phòng Nhân sự – Thắng Cường")
        )
        app_obj.email_sent = sent

    # ── Đã phỏng vấn: Gửi email xác nhận + chờ kết quả ──────────────────────
    elif action == "interviewed" and _can(user.role, "hr_recruit"):
        app_obj.status = "interviewed"
        app_obj.hr_note = note
        body = f"""
        <p style="color:#5A4E47;font-size:.9rem;line-height:1.7;margin:0 0 16px;">
          Cảm ơn bạn đã dành thời gian tham dự buổi phỏng vấn cho vị trí
          <strong style="color:#1C1410;">{pos_title}</strong> tại Thắng Cường.
        </p>
        <div style="background:#EFF6FF;border:1px solid #BFDBFE;border-radius:10px;
                    padding:16px 20px;margin-bottom:16px;">
          <p style="margin:0 0 8px;font-size:.82rem;font-weight:700;color:#1660A8;
                    text-transform:uppercase;letter-spacing:.5px;">⏳ Trạng thái hồ sơ</p>
          <p style="margin:0;font-size:.88rem;color:#5A4E47;line-height:1.7;">
            Hồ sơ của bạn đang được <strong>Hội đồng tuyển dụng xem xét</strong>.
            Chúng tôi sẽ thông báo kết quả trong thời gian sớm nhất.
          </p>
        </div>
        <p style="color:#9E9088;font-size:.82rem;margin:0;">
          Nếu có thắc mắc, vui lòng liên hệ:
          📞 <strong style="color:#1C1410;">0210.3861.090</strong> |
          ✉️ <strong style="color:#1C1410;">thangcuongpt@gmail.com</strong>
        </p>"""
        sent = send_email(
            app_obj.email,
            "[THẮNG CƯỜNG] Xác nhận tham gia phỏng vấn – Đang chờ kết quả",
            _recruit_email(app_obj.full_name,
                           "Xác nhận tham gia phỏng vấn",
                           "⏳ Đang chờ kết quả", "#1660A8",
                           body, note, "Phòng Nhân sự – Thắng Cường")
        )
        app_obj.email_sent = sent

    # ── Từ chối (không gửi email) ────────────────────────────────────────────
    elif action == "reject" and _can(user.role, "hr_recruit"):
        app_obj.status = "rejected"
        app_obj.reject_reason = note

    # ── EMAIL 2: TPTC PHÊ DUYỆT → Tạo nhân viên + Thông báo được nhận ────────
    elif action == "tptc_approve" and (_can(user.role, "hr_tptc") or _can(user.role, "*")):
        app_obj.tptc_approved_by = user.username
        app_obj.tptc_note = note
        emp = _auto_create_employee(app_obj, user.username, db,
                                    contract_type=contract_type)
        app_obj.status = "hired"
        db.flush()
        sys_user = db.query(models.SysUser).filter_by(username=emp.username).first()
        login_id = sys_user.username if sys_user else emp.username or ""

        # Ngày đi làm = ngày đầu tiên của tháng sau
        today_dt = date.today()
        if today_dt.month == 12:
            start_date = date(today_dt.year + 1, 1, 1)
        else:
            start_date = date(today_dt.year, today_dt.month + 1, 1)
        weekdays_vi = ["Thứ Hai","Thứ Ba","Thứ Tư","Thứ Năm","Thứ Sáu","Thứ Bảy","Chủ Nhật"]
        start_str = f"{weekdays_vi[start_date.weekday()]}, ngày {start_date.strftime('%d/%m/%Y')}"

        body = f"""
        <div style="background:linear-gradient(135deg,#FFFBEB,#FEF2F1);
                    border:2px solid #C8920A;border-radius:12px;
                    padding:24px;margin-bottom:24px;text-align:center;">
          <div style="font-size:2rem;margin-bottom:8px;">🎊</div>
          <p style="font-size:1.05rem;font-weight:800;color:#1C1410;margin:0;">
            Chúc mừng! Bạn đã được tuyển dụng chính thức.
          </p>
        </div>

        <p style="color:#5A4E47;font-size:.9rem;line-height:1.7;margin:0 0 20px;">
          Phòng Tổ chức – Nhân sự Công ty Cổ phần Thắng Cường trân trọng thông báo
          bạn đã chính thức được tuyển dụng vào vị trí
          <strong style="color:#1C1410;">{pos_title}</strong>.
        </p>

        <div style="background:#FEF2F1;border:2px solid rgba(192,53,42,.3);border-radius:12px;
                    padding:20px 24px;margin-bottom:20px;">
          <p style="margin:0 0 12px;font-size:.78rem;font-weight:700;color:#C0352A;
                    text-transform:uppercase;letter-spacing:.8px;">📅 Thông tin nhận việc</p>
          <table style="width:100%;border-collapse:collapse;font-size:.88rem;">
            <tr>
              <td style="padding:8px 0;color:#9E9088;width:40%;">Ngày đi làm</td>
              <td style="padding:8px 0;font-weight:800;color:#C0352A;font-size:.95rem;">
                {start_str}
              </td>
            </tr>
            <tr>
              <td style="padding:8px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Vị trí</td>
              <td style="padding:8px 0;font-weight:600;color:#1C1410;border-top:1px solid #EDE8E2;">{pos_title}</td>
            </tr>
            <tr>
              <td style="padding:8px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Mã nhân viên</td>
              <td style="padding:8px 0;font-weight:700;color:#C0352A;border-top:1px solid #EDE8E2;
                         font-family:monospace;font-size:.95rem;">{emp.employee_code}</td>
            </tr>
            <tr>
              <td style="padding:8px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Địa điểm</td>
              <td style="padding:8px 0;color:#1C1410;border-top:1px solid #EDE8E2;">
                Lô B, D, F, KCN Bạch Hạc, TP Việt Trì, Phú Thọ
              </td>
            </tr>
            <tr>
              <td style="padding:8px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Giờ làm việc</td>
              <td style="padding:8px 0;color:#1C1410;border-top:1px solid #EDE8E2;">
                07:30 – 17:00 (Thứ Hai – Thứ Sáu)
              </td>
            </tr>
          </table>
        </div>

        <div style="background:#F8F5F2;border:1px solid #EDE8E2;border-radius:10px;
                    padding:16px 20px;margin-bottom:20px;">
          <p style="margin:0 0 10px;font-size:.8rem;font-weight:700;color:#5A4E47;
                    text-transform:uppercase;letter-spacing:.5px;">🔑 Tài khoản hệ thống nội bộ</p>
          <table style="width:100%;border-collapse:collapse;font-size:.88rem;">
            <tr>
              <td style="padding:5px 0;color:#9E9088;width:40%;">ID đăng nhập</td>
              <td style="padding:5px 0;font-weight:700;font-family:monospace;color:#1C1410;">{login_id}</td>
            </tr>
            <tr>
              <td style="padding:5px 0;color:#9E9088;border-top:1px solid #EDE8E2;">Mật khẩu tạm</td>
              <td style="padding:5px 0;font-weight:700;font-family:monospace;color:#1660A8;border-top:1px solid #EDE8E2;">thangcuong@123</td>
            </tr>
          </table>
          <p style="margin:8px 0 0;font-size:.75rem;color:#C0352A;">
            ⚠️ Đổi mật khẩu ngay sau lần đăng nhập đầu tiên tại hệ thống nội bộ.
          </p>
        </div>

        <div style="background:#FFFBEB;border-radius:8px;padding:14px 18px;margin-bottom:16px;">
          <p style="margin:0 0 8px;font-size:.8rem;font-weight:700;color:#C8920A;">📋 Cần chuẩn bị ngày đầu đi làm</p>
          <ul style="margin:0;padding-left:20px;font-size:.85rem;color:#5A4E47;line-height:1.9;">
            <li>Hợp đồng lao động (Phòng Nhân sự chuẩn bị sẵn)</li>
            <li>Ảnh thẻ 3×4 (2 ảnh)</li>
            <li>Bản sao CCCD / CMND và bằng cấp có liên quan</li>
            <li>Sổ hộ khẩu / KT3</li>
          </ul>
        </div>

        <p style="color:#5A4E47;font-size:.88rem;line-height:1.7;margin:0;">
          Chúng tôi rất vui mừng được đón bạn vào đại gia đình Thắng Cường! 🏭<br>
          Nếu có thắc mắc, liên hệ: <strong>0210.3861.090</strong> — thangcuongpt@gmail.com
        </p>"""

        sent = send_email(
            app_obj.email,
            f"🎉 [THẮNG CƯỜNG] Thông báo nhận việc – Ngày đi làm: {start_date.strftime('%d/%m/%Y')}",
            _recruit_email(app_obj.full_name,
                           "Thông báo chính thức nhận việc",
                           "✓ Được tuyển dụng chính thức", "#C8920A",
                           body, note, "Phòng Tổ chức – Thắng Cường")
        )
        app_obj.email_sent = sent

    # ── GĐ từ chối (không gửi email) ────────────────────────────────────────
    elif action == "gd_reject" and (_can(user.role, "hr_approve") or _can(user.role, "*")):
        app_obj.status = "rejected"
        app_obj.reject_reason = note

    db.commit()
    return RedirectResponse(f"/erp/recruitment/applications/{app_id}", status_code=302)


# ─── Danh sách đen ứng viên (candidate_blacklist) ────────────────────────────

@app.post("/erp/recruitment/applications/{app_id}/blacklist")
async def erp_candidate_blacklist(
    request: Request, app_id: int,
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    app_obj = db.query(models.JobApplication).filter_by(id=app_id).first()
    if not app_obj:
        raise HTTPException(404)
    # Tìm Candidate khớp email/phone nếu có, hoặc tạo mới
    candidate = None
    if app_obj.email:
        candidate = db.query(models.Candidate).filter_by(email=app_obj.email).first()
    if not candidate and app_obj.phone:
        candidate = db.query(models.Candidate).filter_by(phone=app_obj.phone).first()
    if not candidate:
        candidate = models.Candidate(
            full_name=app_obj.full_name,
            phone=app_obj.phone,
            email=app_obj.email,
        )
        db.add(candidate)
        db.flush()
    db.add(models.CandidateBlacklist(
        candidate_id=candidate.candidate_id,
        reason=reason.strip() or None,
        added_by=user.username,
    ))
    _audit(db, user.username, "BLACKLIST_CANDIDATE", "candidate_blacklist",
           str(candidate.candidate_id), new_val=f"app={app_id}, reason={reason[:100]}")
    db.commit()
    return RedirectResponse(f"/erp/recruitment/applications/{app_id}?msg=blacklisted", 302)


# ─── Danh sách đen khách hàng (customer_blacklist) ───────────────────────────

@app.post("/admin/customers/{username}/blacklist")
async def admin_customer_blacklist(
    request: Request, username: str,
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "orders") and not _can(user.role, "*"):
        raise HTTPException(403)
    sys_user = db.query(models.SysUser).filter_by(username=username, role="customer").first()
    if not sys_user:
        raise HTTPException(404)
    # Tìm hoặc tạo Customer record — ưu tiên khớp username (FK cứng)
    customer = db.query(models.Customer).filter_by(username=sys_user.username).first()
    if not customer and sys_user.phone:
        customer = db.query(models.Customer).filter_by(phone=sys_user.phone).first()
    if not customer:
        count = db.query(func.count(models.Customer.customer_code)).scalar() or 0
        cust_code = f"KH-{count + 1:04d}"
        customer = models.Customer(
            code=cust_code,
            username=sys_user.username,
            full_name=sys_user.full_name or username,
            phone=sys_user.phone,
            email=sys_user.email,
        )
        db.add(customer)
        db.flush()
    elif not customer.username:
        customer.username = sys_user.username
    db.add(models.CustomerBlacklist(
        customer_code=customer.customer_code,
        reason=reason.strip() or None,
        added_by=user.username,
    ))
    _audit(db, user.username, "BLACKLIST_CUSTOMER", "customer_blacklist",
           customer.customer_code, new_val=f"username={username}, reason={reason[:100]}")
    db.commit()
    return RedirectResponse("/admin/users?msg=blacklisted", 302)


# ─── Thanh toán đơn hàng (order_payment) ─────────────────────────────────────

@app.post("/admin/orders/{order_code}/payment")
async def admin_order_payment(
    request: Request, order_code: str,
    amount: float = Form(...),
    method: str = Form("transfer"),
    reference: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "orders") and not _can(user.role, "*"):
        raise HTTPException(403)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order:
        raise HTTPException(404)
    db.add(models.OrderPayment(
        order_code=order_code,
        amount=amount,
        method=method,
        reference=reference.strip() or None,
        note=note.strip() or None,
    ))
    # Tính tổng đã thanh toán và cập nhật trạng thái
    db.flush()
    total_paid = db.query(func.sum(models.OrderPayment.amount)).filter_by(order_code=order_code).scalar() or 0
    if float(total_paid) >= float(order.total_amount):
        order.payment_status = "paid"
    _audit(db, user.username, "ADD_ORDER_PAYMENT", "order_payment", order_code,
           new_val=f"amount={amount}, method={method}")
    db.commit()
    return RedirectResponse(f"/admin/orders/{order_code}?msg=payment_saved", 302)


# ─── Hoa hồng (commission_config) ────────────────────────────────────────────

@app.post("/erp/payroll/config/commission/save")
async def erp_commission_config_save(
    request: Request,
    position_code: str = Form(...),
    from_revenue: float = Form(...),
    to_revenue: str = Form(""),
    rate: float = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    to_rev = float(to_revenue) if to_revenue.strip() else None
    existing = db.query(models.CommissionConfig).filter_by(
        position_code=position_code, from_revenue=from_revenue).first()
    if existing:
        existing.to_revenue = to_rev
        existing.rate = rate
    else:
        db.add(models.CommissionConfig(
            position_code=position_code,
            from_revenue=from_revenue,
            to_revenue=to_rev,
            rate=rate,
        ))
    _audit(db, user.username, "UPSERT_COMMISSION", "commission_config",
           f"{position_code}/{from_revenue}", new_val=f"rate={rate}%")
    db.commit()
    return RedirectResponse("/erp/payroll/config?msg=commission_saved", 302)


@app.post("/erp/payroll/config/commission/delete")
async def erp_commission_config_delete(
    request: Request,
    position_code: str = Form(...),
    from_revenue: float = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    db.query(models.CommissionConfig).filter_by(
        position_code=position_code, from_revenue=from_revenue).delete()
    _audit(db, user.username, "DELETE_COMMISSION", "commission_config",
           f"{position_code}/{from_revenue}")
    db.commit()
    return RedirectResponse("/erp/payroll/config?msg=commission_deleted", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A-1: handover_item — bàn giao tài sản khi nghỉ việc
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/erp/employees/{emp_code}/settlement/handover")
async def erp_settlement_handover_add(
    request: Request, emp_code: str,
    item_name: str = Form(...),
    quantity: int = Form(1),
    condition: str = Form(""),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    emp = db.query(models.Employee).filter_by(employee_code=emp_code).first()
    if not emp or emp.status != "terminated":
        raise HTTPException(404)
    termination = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    if not termination:
        raise HTTPException(400, "Chưa có quyết định nghỉ việc")
    existing = db.query(models.HandoverItem).filter_by(
        termination_code=termination.record_code, item_name=item_name.strip()
    ).first()
    if existing:
        existing.quantity = quantity
        existing.condition = condition.strip() or None
        existing.note = note.strip() or None
    else:
        db.add(models.HandoverItem(
            termination_code=termination.record_code,
            item_name=item_name.strip(),
            quantity=quantity,
            condition=condition.strip() or None,
            note=note.strip() or None,
        ))
    _audit(db, user.username, "ADD_HANDOVER_ITEM", "handover_item",
           f"{termination.record_code}/{item_name}")
    db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}/settlement?msg=handover_saved", 302)


@app.post("/erp/employees/{emp_code}/settlement/handover/{item_name}/delete")
async def erp_settlement_handover_delete(
    request: Request, emp_code: str, item_name: str,
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_approve") and not _can(user.role, "*"):
        raise HTTPException(403)
    termination = db.query(models.TerminationRecord).filter_by(employee_code=emp_code).first()
    if termination:
        db.query(models.HandoverItem).filter_by(
            termination_code=termination.record_code, item_name=item_name
        ).delete()
        db.commit()
    return RedirectResponse(f"/erp/employees/{emp_code}/settlement", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A-2: deduction_detail — chi tiết khấu trừ lương
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/erp/payroll/slip/{slip_code}/deduction")
async def erp_salary_slip_deduction_add(
    request: Request, slip_code: str,
    deduction_type: str = Form(...),
    amount: float = Form(...),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "salary_calc") and not _can(user.role, "*"):
        raise HTTPException(403)
    slip = db.query(models.SalarySlip).filter_by(slip_code=slip_code).first()
    if not slip:
        raise HTTPException(404)
    existing = db.query(models.DeductionDetail).filter_by(
        slip_code=slip_code, deduction_type=deduction_type.strip()
    ).first()
    if existing:
        existing.amount = amount
        existing.note = note.strip() or None
    else:
        db.add(models.DeductionDetail(
            slip_code=slip_code,
            deduction_type=deduction_type.strip(),
            amount=amount,
            note=note.strip() or None,
        ))
    _audit(db, user.username, "ADD_DEDUCTION_DETAIL", "deduction_detail",
           f"{slip_code}/{deduction_type}")
    db.commit()
    return RedirectResponse(f"/erp/payroll/slip/{slip_code}?msg=deduction_saved", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A-3: expense_item — danh mục chi phí
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/erp/transactions/expense-items", response_class=HTMLResponse)
async def erp_expense_items(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/admin/"), 302)
    items = db.query(models.ExpenseItem).order_by(models.ExpenseItem.category, models.ExpenseItem.name).all()
    msg = request.query_params.get("msg")
    return tr("erp/expense_items.html", {
        "request": request, "user": user, "items": items, "msg": msg,
    })


@app.post("/erp/transactions/expense-items/add")
async def erp_expense_item_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    category: str = Form(""),
    budget_amount: float = Form(0),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage") and not _can(user.role, "*"):
        raise HTTPException(403)
    code = code.strip().upper()
    existing = db.query(models.ExpenseItem).filter_by(item_code=code).first()
    if existing:
        return RedirectResponse("/erp/transactions/expense-items?msg=duplicate", 302)
    db.add(models.ExpenseItem(
        item_code=code, name=name.strip(),
        category=category.strip() or None,
        budget_amount=budget_amount,
        is_active=True,
    ))
    _audit(db, user.username, "CREATE_EXPENSE_ITEM", "expense_item", code)
    db.commit()
    return RedirectResponse("/erp/transactions/expense-items?msg=added", 302)


@app.post("/erp/transactions/expense-items/{code}/toggle")
async def erp_expense_item_toggle(
    request: Request, code: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "finance_manage") and not _can(user.role, "*"):
        raise HTTPException(403)
    item = db.query(models.ExpenseItem).filter_by(item_code=code).first()
    if not item:
        raise HTTPException(404)
    item.is_active = not item.is_active
    db.commit()
    return RedirectResponse("/erp/transactions/expense-items", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A-4: sys_group_category — nhóm danh mục sản phẩm
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/admin/categories", response_class=HTMLResponse)
async def admin_categories(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    groups = db.query(models.SysGroupCategory).all()
    categories = db.query(models.SysCategory).order_by(
        models.SysCategory.group_code, models.SysCategory.sort_order
    ).all()
    msg = request.query_params.get("msg")
    return tr("admin/categories.html", {
        "request": request, "user": user,
        "groups": groups, "categories": categories, "msg": msg,
    })


@app.post("/admin/categories/group/add")
async def admin_categories_group_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    code = code.strip().upper()
    if not db.query(models.SysGroupCategory).filter_by(group_code=code).first():
        db.add(models.SysGroupCategory(group_code=code, name=name.strip()))
        _audit(db, user.username, "CREATE_GROUP_CATEGORY", "sys_group_category", code)
        db.commit()
    return RedirectResponse("/admin/categories?msg=group_added", 302)


@app.post("/admin/categories/category/add")
async def admin_categories_category_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    group_code: str = Form(...),
    sort_order: int = Form(0),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    code = code.strip().upper()
    if not db.query(models.SysCategory).filter_by(category_code=code).first():
        db.add(models.SysCategory(
            category_code=code, name=name.strip(),
            group_code=group_code.strip(),
            sort_order=sort_order,
            is_active=True,
        ))
        _audit(db, user.username, "CREATE_CATEGORY", "sys_category", code)
        db.commit()
    return RedirectResponse("/admin/categories?msg=category_added", 302)


@app.post("/admin/categories/category/{code}/toggle")
async def admin_categories_category_toggle(
    request: Request, code: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    cat = db.query(models.SysCategory).filter_by(category_code=code).first()
    if cat:
        cat.is_active = not cat.is_active
        db.commit()
    return RedirectResponse("/admin/categories", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group A-5: sys_user_role — junction user↔role sync
# (Synced in _startup_rbac, also when creating/updating users)
# ═══════════════════════════════════════════════════════════════════════════════

def _sync_user_role(db: Session, username: str, role_code: str) -> None:
    """Đảm bảo sys_user_role có bản ghi cho (username, role_code)."""
    if not role_code or role_code == "customer":
        return
    # Chỉ tạo nếu role tồn tại trong sys_role
    if not db.query(models.SysRole).filter_by(role_code=role_code).first():
        return
    if not db.query(models.SysUserRole).filter_by(username=username, role_code=role_code).first():
        try:
            db.add(models.SysUserRole(username=username, role_code=role_code))
            db.flush()
        except Exception:
            db.rollback()


# ═══════════════════════════════════════════════════════════════════════════════
# Group B: order_return — ghi nhận trả hàng
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/admin/orders/{order_code}/return-record")
async def admin_order_return_record(
    request: Request, order_code: str,
    reason: str = Form(...),
    refund_amount: float = Form(0),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "orders") and not _can(user.role, "*"):
        raise HTTPException(403)
    order = db.query(models.OrderHeader).filter_by(order_code=order_code).first()
    if not order:
        raise HTTPException(404)
    return_date = date.today()
    existing = db.query(models.OrderReturn).filter_by(
        order_code=order_code, return_date=return_date
    ).first()
    if existing:
        existing.reason = reason.strip()
        existing.refund_amount = refund_amount
        existing.processed_by = user.username
    else:
        db.add(models.OrderReturn(
            order_code=order_code,
            return_date=return_date,
            reason=reason.strip(),
            refund_amount=refund_amount,
            status="recorded",
            processed_by=user.username,
        ))
    _audit(db, user.username, "RECORD_ORDER_RETURN", "order_return",
           f"{order_code}/{return_date}", new_val=f"reason={reason[:100]}, refund={refund_amount}")
    db.commit()
    return RedirectResponse(f"/admin/orders/{order_code}?msg=return_saved", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group C: recruitment_result — kết quả phỏng vấn
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/erp/recruitment/applications/{app_id}/interview-result")
async def erp_interview_result_save(
    request: Request, app_id: int,
    result: str = Form("passed"),
    score: float = Form(0),
    note: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr_recruit") and not _can(user.role, "*"):
        raise HTTPException(403)
    app_obj = db.query(models.JobApplication).filter_by(id=app_id).first()
    if not app_obj:
        raise HTTPException(404)
    # Tìm hoặc tạo Candidate
    candidate = None
    if app_obj.email:
        candidate = db.query(models.Candidate).filter_by(email=app_obj.email).first()
    if not candidate and app_obj.phone:
        candidate = db.query(models.Candidate).filter_by(phone=app_obj.phone).first()
    if not candidate:
        candidate = models.Candidate(
            full_name=app_obj.full_name,
            phone=app_obj.phone,
            email=app_obj.email,
            applied_date=date.today(),
        )
        db.add(candidate)
        db.flush()
    interview_date = date.today()
    existing = db.query(models.RecruitmentResult).filter_by(
        candidate_id=candidate.candidate_id,
        interview_date=interview_date,
        interviewer_username=user.username,
    ).first()
    if existing:
        existing.result = result
        existing.score = score
        existing.note = note.strip() or None
    else:
        db.add(models.RecruitmentResult(
            candidate_id=candidate.candidate_id,
            interview_date=interview_date,
            interviewer_username=user.username,
            result=result,
            score=score,
            note=note.strip() or None,
        ))
    _audit(db, user.username, "SAVE_INTERVIEW_RESULT", "recruitment_result",
           f"{candidate.candidate_id}/{interview_date}", new_val=f"result={result}, score={score}")
    db.commit()
    return RedirectResponse(f"/erp/recruitment/applications/{app_id}?msg=result_saved", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group D: KPI Module (kpi_period, kpi_criteria, kpi_result, kpi_self_evaluation)
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/erp/kpi", response_class=HTMLResponse)
async def erp_kpi_index(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    periods = db.query(models.KpiPeriod).order_by(
        desc(models.KpiPeriod.period_year), desc(models.KpiPeriod.period_month)
    ).all()
    positions = db.query(models.Position).filter_by(is_active=True).all()
    criteria_list = db.query(models.KpiCriteria).all()
    msg = request.query_params.get("msg")
    tab = request.query_params.get("tab", "periods")
    return tr("erp/kpi.html", {
        "request": request, "user": user,
        "periods": periods, "positions": positions,
        "criteria_list": criteria_list,
        "msg": msg, "tab": tab,
        "today": date.today(),
    })


@app.post("/erp/kpi/period/add")
async def erp_kpi_period_add(
    request: Request,
    period_month: int = Form(...),
    period_year: int = Form(...),
    name: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    period_code = f"KPI-{period_year}-{period_month:02d}"
    if not db.query(models.KpiPeriod).filter_by(period_code=period_code).first():
        db.add(models.KpiPeriod(
            period_code=period_code,
            name=name.strip() or f"KPI tháng {period_month}/{period_year}",
            period_month=period_month,
            period_year=period_year,
            status="active",
        ))
        _audit(db, user.username, "CREATE_KPI_PERIOD", "kpi_period", period_code)
        db.commit()
    return RedirectResponse("/erp/kpi?tab=periods&msg=period_added", 302)


@app.post("/erp/kpi/criteria/save")
async def erp_kpi_criteria_save(
    request: Request,
    position_code: str = Form(...),
    criteria_name: str = Form(...),
    weight: float = Form(1.0),
    max_score: float = Form(100),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    existing = db.query(models.KpiCriteria).filter_by(
        position_code=position_code, criteria_name=criteria_name.strip()
    ).first()
    if existing:
        existing.weight = weight
        existing.max_score = max_score
        existing.description = description.strip() or None
    else:
        db.add(models.KpiCriteria(
            position_code=position_code,
            criteria_name=criteria_name.strip(),
            weight=weight,
            max_score=max_score,
            description=description.strip() or None,
        ))
    _audit(db, user.username, "SAVE_KPI_CRITERIA", "kpi_criteria",
           f"{position_code}/{criteria_name}")
    db.commit()
    return RedirectResponse("/erp/kpi?tab=criteria&msg=criteria_saved", 302)


@app.post("/erp/kpi/criteria/delete")
async def erp_kpi_criteria_delete(
    request: Request,
    position_code: str = Form(...),
    criteria_name: str = Form(...),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    db.query(models.KpiCriteria).filter_by(
        position_code=position_code, criteria_name=criteria_name
    ).delete()
    db.commit()
    return RedirectResponse("/erp/kpi?tab=criteria", 302)


@app.get("/erp/kpi/{period_code}", response_class=HTMLResponse)
async def erp_kpi_period_detail(
    request: Request, period_code: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    period = db.query(models.KpiPeriod).filter_by(period_code=period_code).first()
    if not period:
        raise HTTPException(404)
    employees = db.query(models.Employee).filter_by(status="active").all()
    results = db.query(models.KpiResult).filter_by(period_code=period_code).all()
    self_evals = db.query(models.KpiSelfEvaluation).filter_by(period_code=period_code).all()
    positions = db.query(models.Position).filter_by(is_active=True).all()
    criteria_list = db.query(models.KpiCriteria).all()
    # map: (employee_code, position_code, criteria_name) -> result
    result_map = {(r.employee_code, r.position_code, r.criteria_name): r for r in results}
    self_map = {(s.employee_code, s.position_code, s.criteria_name): s for s in self_evals}
    msg = request.query_params.get("msg")
    return tr("erp/kpi.html", {
        "request": request, "user": user,
        "period": period, "employees": employees,
        "results": results, "self_evals": self_evals,
        "result_map": result_map, "self_map": self_map,
        "positions": positions, "criteria_list": criteria_list,
        "periods": db.query(models.KpiPeriod).order_by(
            desc(models.KpiPeriod.period_year), desc(models.KpiPeriod.period_month)).all(),
        "tab": "results", "msg": msg, "today": date.today(),
    })


@app.post("/erp/kpi/{period_code}/evaluate")
async def erp_kpi_evaluate(
    request: Request, period_code: str,
    employee_code: str = Form(...),
    position_code: str = Form(...),
    criteria_name: str = Form(...),
    score: float = Form(0),
    comment: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    period = db.query(models.KpiPeriod).filter_by(period_code=period_code).first()
    if not period:
        raise HTTPException(404)
    existing = db.query(models.KpiResult).filter_by(
        period_code=period_code, employee_code=employee_code,
        position_code=position_code, criteria_name=criteria_name,
    ).first()
    if existing:
        existing.score = score
        existing.comment = comment.strip() or None
        existing.evaluated_by = user.username
    else:
        db.add(models.KpiResult(
            period_code=period_code, employee_code=employee_code,
            position_code=position_code, criteria_name=criteria_name,
            score=score, comment=comment.strip() or None,
            evaluated_by=user.username,
        ))
    _audit(db, user.username, "SAVE_KPI_RESULT", "kpi_result",
           f"{period_code}/{employee_code}/{criteria_name}")
    db.commit()
    return RedirectResponse(f"/erp/kpi/{period_code}?msg=evaluated", 302)


@app.post("/erp/kpi/{period_code}/self-evaluate")
async def erp_kpi_self_evaluate(
    request: Request, period_code: str,
    employee_code: str = Form(...),
    position_code: str = Form(...),
    criteria_name: str = Form(...),
    self_score: float = Form(0),
    comment: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    period = db.query(models.KpiPeriod).filter_by(period_code=period_code).first()
    if not period:
        raise HTTPException(404)
    # Nhân viên chỉ được tự đánh giá bản thân
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if emp and emp.employee_code != employee_code and not _can(user.role, "attendance") and not _can(user.role, "*"):
        raise HTTPException(403)
    existing = db.query(models.KpiSelfEvaluation).filter_by(
        period_code=period_code, employee_code=employee_code,
        position_code=position_code, criteria_name=criteria_name,
    ).first()
    if existing:
        existing.self_score = self_score
        existing.comment = comment.strip() or None
    else:
        db.add(models.KpiSelfEvaluation(
            period_code=period_code, employee_code=employee_code,
            position_code=position_code, criteria_name=criteria_name,
            self_score=self_score, comment=comment.strip() or None,
        ))
    db.commit()
    return RedirectResponse(f"/erp/kpi/{period_code}?msg=self_evaluated", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Group E: Project Module (project, project_allocation, project_milestone, timesheet)
# DISABLED - project management không phù hợp với doanh nghiệp gạch men/tiles
# Models được giữ nguyên để không làm mất DB schema.
# ═══════════════════════════════════════════════════════════════════════════════

# DISABLED - not needed
# @app.get("/erp/projects", response_class=HTMLResponse)
async def erp_projects_DISABLED(request: Request, db: Session = Depends(get_db)):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        return RedirectResponse(ROLE_DEFAULT_URL.get(user.role, "/erp/"), 302)
    projects = db.query(models.Project).order_by(desc(models.Project.created_at)).all()
    employees = db.query(models.Employee).filter_by(status="active").all()
    msg = request.query_params.get("msg")
    return tr("erp/projects.html", {
        "request": request, "user": user,
        "projects": projects, "employees": employees,
        "msg": msg, "today": date.today(),
    })


# DISABLED - not needed
# @app.post("/erp/projects/add")
async def erp_projects_add_DISABLED(
    request: Request,
    name: str = Form(...),
    client_name: str = Form(""),
    start_date: str = Form(""),
    end_date: str = Form(""),
    budget: float = Form(0),
    manager_code: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    year = datetime.now().year
    count = db.query(func.count(models.Project.project_code)).scalar() or 0
    project_code = f"PRJ-{year}-{count + 1:04d}"
    db.add(models.Project(
        code=project_code,
        name=name.strip(),
        client_name=client_name.strip() or None,
        start_date=date.fromisoformat(start_date) if start_date else None,
        end_date=date.fromisoformat(end_date) if end_date else None,
        budget=budget or None,
        manager_code=manager_code.strip() or None,
        description=description.strip() or None,
        status="active",
    ))
    _audit(db, user.username, "CREATE_PROJECT", "project", project_code)
    db.commit()
    return RedirectResponse(f"/erp/projects/{project_code}?msg=created", 302)


# DISABLED - not needed
# @app.get("/erp/projects/{project_code}", response_class=HTMLResponse)
async def erp_project_detail_DISABLED(
    request: Request, project_code: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    project = db.query(models.Project).filter_by(project_code=project_code).first()
    if not project:
        raise HTTPException(404)
    milestones = db.query(models.ProjectMilestone).filter_by(project_code=project_code).all()
    allocations = db.query(models.ProjectAllocation).filter_by(project_code=project_code).all()
    timesheets = db.query(models.Timesheet).filter_by(project_code=project_code)\
        .order_by(desc(models.Timesheet.work_date)).limit(50).all()
    employees = db.query(models.Employee).filter_by(status="active").all()
    msg = request.query_params.get("msg")
    return tr("erp/project_detail.html", {
        "request": request, "user": user,
        "project": project, "milestones": milestones,
        "allocations": allocations, "timesheets": timesheets,
        "employees": employees, "msg": msg, "today": date.today(),
    })


# DISABLED - not needed
# @app.post("/erp/projects/{project_code}/milestone/add")
async def erp_project_milestone_add_DISABLED(
    request: Request, project_code: str,
    name: str = Form(...),
    due_date: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    project = db.query(models.Project).filter_by(project_code=project_code).first()
    if not project:
        raise HTTPException(404)
    existing = db.query(models.ProjectMilestone).filter_by(
        project_code=project_code, name=name.strip()
    ).first()
    if not existing:
        db.add(models.ProjectMilestone(
            project_code=project_code,
            name=name.strip(),
            due_date=date.fromisoformat(due_date) if due_date else None,
            description=description.strip() or None,
            status="pending",
        ))
        _audit(db, user.username, "ADD_MILESTONE", "project_milestone",
               f"{project_code}/{name}")
        db.commit()
    return RedirectResponse(f"/erp/projects/{project_code}?msg=milestone_added", 302)


# DISABLED - not needed
# @app.post("/erp/projects/{project_code}/milestone/{name}/complete")
async def erp_project_milestone_complete_DISABLED(
    request: Request, project_code: str, name: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    ms = db.query(models.ProjectMilestone).filter_by(
        project_code=project_code, name=name
    ).first()
    if ms:
        ms.status = "completed"
        ms.completed_date = date.today()
        db.commit()
    return RedirectResponse(f"/erp/projects/{project_code}", 302)


# DISABLED - not needed
# @app.post("/erp/projects/{project_code}/allocate")
async def erp_project_allocate_DISABLED(
    request: Request, project_code: str,
    employee_code: str = Form(...),
    from_date: str = Form(""),
    role: str = Form(""),
    allocation_pct: float = Form(100),
    to_date: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    project = db.query(models.Project).filter_by(project_code=project_code).first()
    if not project:
        raise HTTPException(404)
    from_dt = date.fromisoformat(from_date) if from_date else date.today()
    existing = db.query(models.ProjectAllocation).filter_by(
        project_code=project_code, employee_code=employee_code, from_date=from_dt
    ).first()
    if not existing:
        db.add(models.ProjectAllocation(
            project_code=project_code,
            employee_code=employee_code,
            from_date=from_dt,
            role=role.strip() or None,
            allocation_pct=allocation_pct,
            to_date=date.fromisoformat(to_date) if to_date else None,
        ))
        _audit(db, user.username, "ALLOCATE_EMPLOYEE", "project_allocation",
               f"{project_code}/{employee_code}")
        db.commit()
    return RedirectResponse(f"/erp/projects/{project_code}?msg=allocated", 302)


# DISABLED - not needed
# @app.post("/erp/projects/{project_code}/timesheet")
async def erp_project_timesheet_DISABLED(
    request: Request, project_code: str,
    employee_code: str = Form(...),
    work_date: str = Form(""),
    hours: float = Form(8),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    project = db.query(models.Project).filter_by(project_code=project_code).first()
    if not project:
        raise HTTPException(404)
    # Nhân viên chỉ được ghi timesheet cho mình
    emp = db.query(models.Employee).filter_by(username=user.username).first()
    if emp and emp.employee_code != employee_code and not _can(user.role, "hr") and not _can(user.role, "*"):
        raise HTTPException(403)
    work_dt = date.fromisoformat(work_date) if work_date else date.today()
    existing = db.query(models.Timesheet).filter_by(
        project_code=project_code, employee_code=employee_code, work_date=work_dt
    ).first()
    if existing:
        existing.hours = hours
        existing.description = description.strip() or None
    else:
        db.add(models.Timesheet(
            project_code=project_code,
            employee_code=employee_code,
            work_date=work_dt,
            hours=hours,
            description=description.strip() or None,
            approved=False,
        ))
    db.commit()
    return RedirectResponse(f"/erp/projects/{project_code}?msg=timesheet_saved", 302)


# ═══════════════════════════════════════════════════════════════════════════════
# Quản lý mã giảm giá (order_discount)
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/admin/discount-codes", response_class=HTMLResponse)
async def admin_discount_codes(request: Request, db: Session = Depends(get_db)):
    """Xem và quản lý tất cả mã giảm giá (order_discount)."""
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        return RedirectResponse("/admin/", 302)
    codes = db.query(models.OrderDiscount).order_by(
        models.OrderDiscount.is_active.desc(),
        desc(models.OrderDiscount.discount_code)
    ).all()
    msg = request.query_params.get("msg")
    return tr("admin/discount_codes.html", {
        "request": request, "user": user,
        "codes": codes, "today": date.today(), "msg": msg,
    })


@app.post("/admin/discount-codes/add")
async def admin_discount_code_add(
    request: Request,
    code: str = Form(...),
    name: str = Form(...),
    discount_type: str = Form("percent"),
    value: float = Form(...),
    min_order_value: float = Form(0),
    from_date: str = Form(""),
    to_date: str = Form(""),
    max_uses: str = Form(""),
    db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    code = code.strip().upper()
    if db.query(models.OrderDiscount).filter_by(discount_code=code).first():
        return RedirectResponse("/admin/discount-codes?msg=duplicate", 302)
    db.add(models.OrderDiscount(
        discount_code=code,
        name=name.strip(),
        discount_type=discount_type,
        value=value,
        min_order_value=min_order_value,
        from_date=date.fromisoformat(from_date) if from_date else None,
        to_date=date.fromisoformat(to_date) if to_date else None,
        max_uses=int(max_uses) if max_uses.strip() else None,
        is_active=True,
        used_count=0,
    ))
    _audit(db, user.username, "CREATE_DISCOUNT_CODE", "order_discount", code)
    db.commit()
    return RedirectResponse("/admin/discount-codes?msg=added", 302)


@app.post("/admin/discount-codes/{code}/toggle")
async def admin_discount_code_toggle(
    request: Request, code: str, db: Session = Depends(get_db),
):
    user = require_admin(request, db)
    if not _can(user.role, "*"):
        raise HTTPException(403)
    disc = db.query(models.OrderDiscount).filter_by(discount_code=code).first()
    if not disc:
        raise HTTPException(404)
    disc.is_active = not disc.is_active
    _audit(db, user.username,
           "ACTIVATE_DISCOUNT_CODE" if disc.is_active else "DEACTIVATE_DISCOUNT_CODE",
           "order_discount", code)
    db.commit()
    return RedirectResponse("/admin/discount-codes?msg=toggled", 302)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
