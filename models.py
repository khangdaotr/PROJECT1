"""
models.py — Thắng Cường ERP
Thiết kế khoá chính:
  • 66/74 bảng dùng khoá tự nhiên (code, username, composite) — không có id tự sinh
  • 8 bảng giữ id vì không có khoá tự nhiên ổn định:
      chatbot_node, discount_proposal, job_application, candidate,
      candidate_blacklist, customer_blacklist, sys_audit_log, order_payment
"""

from sqlalchemy import (
    Column, Integer, String, Float, Boolean, DateTime, Date, Text,
    ForeignKey, Numeric, UniqueConstraint, ForeignKeyConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base


# ═══════════════════════════════════════════════════════════════════════════════
# Module 1 — Hệ thống (System)
# ═══════════════════════════════════════════════════════════════════════════════

class SysSite(Base):
    """Thông tin công ty — singleton, id=1 cố định, không auto-generate."""
    __tablename__ = "sys_site"
    id          = Column(Integer, primary_key=True, default=1)
    name        = Column(String(200), nullable=False)
    address     = Column(String(500))
    phone       = Column(String(20))
    email       = Column(String(100))
    tax_code    = Column(String(20))
    logo_url    = Column(String(300))
    updated_at  = Column(DateTime, default=func.now(), onupdate=func.now())


class SysDepartment(Base):
    __tablename__ = "sys_department"
    department_code = Column(String(20), primary_key=True)       # VD: BH, KD, HR, TC
    name         = Column(String(200), nullable=False)
    parent_code  = Column(String(20), ForeignKey("sys_department.department_code"), nullable=True)
    manager_username = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    is_active    = Column(Boolean, default=True)
    created_at   = Column(DateTime, default=func.now())
    employees    = relationship("Employee", back_populates="department")


class SysRole(Base):
    __tablename__ = "sys_role"
    role_code   = Column(String(50), primary_key=True)           # VD: admin, TPKD, KD, HR
    name        = Column(String(100), nullable=False)
    description = Column(Text)
    is_active   = Column(Boolean, default=True)


class SysPermission(Base):
    __tablename__ = "sys_permission"
    permission_code = Column(String(100), primary_key=True)      # VD: orders, products, hr
    name   = Column(String(200))
    module = Column(String(50))


class SysGroupCategory(Base):
    __tablename__ = "sys_group_category"
    group_code = Column(String(50), primary_key=True)            # VD: GACH, DA, LOT
    name       = Column(String(200))
    categories = relationship("SysCategory", back_populates="group")


class SysCategory(Base):
    __tablename__ = "sys_category"
    category_code = Column(String(50), primary_key=True)         # VD: GACH-60x60 — unique toàn cục
    group_code = Column(String(50), ForeignKey("sys_group_category.group_code"))
    name       = Column(String(200))
    sort_order = Column(Integer, default=0)
    is_active  = Column(Boolean, default=True)
    group      = relationship("SysGroupCategory", back_populates="categories")


class SysUser(Base):
    __tablename__ = "sys_user"
    username      = Column(String(50), primary_key=True)
    password_hash = Column(String(200), nullable=False)
    password_plain= Column(String(200), nullable=True)
    full_name     = Column(String(200))
    email         = Column(String(100))
    phone         = Column(String(20))
    role          = Column(String(20), default="customer")       # admin|TPKD|KD|HR|...
    is_active     = Column(Boolean, default=True)
    created_at    = Column(DateTime, default=func.now())
    orders        = relationship(
        "OrderHeader", back_populates="customer_user",
        foreign_keys="OrderHeader.customer_username",
    )


class SysUserRole(Base):
    """Junction: người dùng ↔ vai trò. Composite PK thay cho id."""
    __tablename__ = "sys_user_role"
    username  = Column(String(50), ForeignKey("sys_user.username"), primary_key=True)
    role_code = Column(String(50), ForeignKey("sys_role.role_code"),     primary_key=True)


class SysRolePermission(Base):
    """Junction: vai trò ↔ quyền. Composite PK thay cho id."""
    __tablename__ = "sys_role_permission"
    role_code       = Column(String(50),  ForeignKey("sys_role.role_code"),       primary_key=True)
    permission_code = Column(String(100), ForeignKey("sys_permission.permission_code"), primary_key=True)


class OtpRecord(Base):
    """GIỮ id: OTP request — không có khoá tự nhiên ổn định (cùng SĐT gửi nhiều lần)."""
    __tablename__ = "otp_record"
    id         = Column(Integer, primary_key=True)
    phone      = Column(String(20), nullable=False, index=True)
    code       = Column(String(6),  nullable=False)
    purpose    = Column(String(30), default="reset_password")  # reset_password | verify
    expires_at = Column(DateTime,   nullable=False)
    used       = Column(Boolean, default=False)
    attempts   = Column(Integer, default=0)          # số lần nhập sai
    created_at = Column(DateTime, default=func.now())


class SysAuditLog(Base):
    """Log thao tác — GIỮ id: sự kiện không có khoá tự nhiên."""
    __tablename__ = "sys_audit_log"
    id         = Column(Integer, primary_key=True)
    username   = Column(String(50), ForeignKey("sys_user.username"))
    action     = Column(String(100))
    table_name = Column(String(100))
    record_key = Column(String(200))                             # lưu composite key dạng text
    old_value  = Column(Text)
    new_value  = Column(Text)
    created_at = Column(DateTime, default=func.now())


# ═══════════════════════════════════════════════════════════════════════════════
# Module 2 — Nhân sự (HR)
# ═══════════════════════════════════════════════════════════════════════════════

class Position(Base):
    __tablename__ = "position"
    position_code   = Column(String(20), primary_key=True)       # VD: NV-KD, TP-BH
    name            = Column(String(200), nullable=False)
    department_code = Column(String(20), ForeignKey("sys_department.department_code"))
    min_salary      = Column(Numeric(15, 2))                     # dải lương đăng tuyển (hiển thị JD)
    max_salary      = Column(Numeric(15, 2))
    is_active       = Column(Boolean, default=True)
    employees       = relationship("Employee", back_populates="position")
    salary_configs  = relationship("PositionSalaryConfig", back_populates="position",
                                   cascade="all, delete-orphan")
    department      = relationship("SysDepartment", foreign_keys=[department_code])


class PositionSalaryConfig(Base):
    """Mức lương quy định theo vị trí và loại hợp đồng.
    Composite PK (position_code, contract_type) — natural key, không cần id.
    Là nguồn dữ liệu duy nhất (single source of truth) cho basic_salary khi tạo hợp đồng.
    """
    __tablename__ = "position_salary_config"
    position_code  = Column(String(20), ForeignKey("position.position_code"), primary_key=True)
    contract_type  = Column(String(20),                             primary_key=True)
    # contract_type: "probation" (thử việc) | "official" (chính thức — mọi loại HĐ còn lại)
    monthly_salary = Column(Numeric(15, 2), nullable=False, default=0)
    effective_from = Column(Date, default=func.current_date())     # ngày áp dụng mức lương này

    position = relationship("Position", back_populates="salary_configs")


class Employee(Base):
    __tablename__ = "employee"
    employee_code   = Column(String(20), primary_key=True)       # TC-YYYY-NNNN, sinh khi tạo NV
    full_name       = Column(String(200), nullable=False)
    date_of_birth   = Column(Date)
    gender          = Column(String(10))
    id_card         = Column(String(20), unique=True)
    phone           = Column(String(20))
    email           = Column(String(100))
    address         = Column(String(500))
    department_code = Column(String(20), ForeignKey("sys_department.department_code"))
    position_code   = Column(String(20), ForeignKey("position.position_code"))
    hire_date       = Column(Date)
    status          = Column(String(20), default="active")       # active|resigned|terminated
    username        = Column(String(50), ForeignKey("sys_user.username"), nullable=True, unique=True)
    department          = relationship("SysDepartment", back_populates="employees")
    position            = relationship("Position", back_populates="employees")
    contracts           = relationship("LaborContract", back_populates="employee")
    salary_slips        = relationship("SalarySlip", back_populates="employee")
    attendance_records  = relationship("AttendanceRecord", back_populates="employee")
    transfers           = relationship(
        "EmployeeTransfer", back_populates="employee",
        foreign_keys="EmployeeTransfer.employee_code",
    )


class EmployeeTransfer(Base):
    """Lịch sử chuyển phòng/chức danh. Composite PK: (nhân viên, ngày hiệu lực)."""
    __tablename__ = "employee_transfer"
    employee_code       = Column(String(20), ForeignKey("employee.employee_code"),       primary_key=True)
    effective_date      = Column(Date,                                           primary_key=True)
    from_department_code= Column(String(20), ForeignKey("sys_department.department_code"))
    to_department_code  = Column(String(20), ForeignKey("sys_department.department_code"))
    from_position_code  = Column(String(20), ForeignKey("position.position_code"))
    to_position_code    = Column(String(20), ForeignKey("position.position_code"))
    approved_by         = Column(String(50), ForeignKey("sys_user.username"))
    note                = Column(Text)
    created_at          = Column(DateTime, default=func.now())
    employee            = relationship("Employee", back_populates="transfers",
                                       foreign_keys=[employee_code])


class LaborContract(Base):
    __tablename__ = "labor_contract"
    contract_code = Column(String(50), primary_key=True)         # VD: HD-TC-2024-001
    employee_code = Column(String(20), ForeignKey("employee.employee_code"), nullable=False)
    contract_type = Column(String(50))                           # probation|fixed_term|indefinite
    start_date    = Column(Date)
    end_date      = Column(Date)
    basic_salary  = Column(Numeric(15, 2))
    allowance     = Column(Numeric(15, 2), default=0)
    status        = Column(String(20), default="active")
    created_at    = Column(DateTime, default=func.now())
    employee   = relationship("Employee", back_populates="contracts")
    appendices = relationship("ContractAppendix", back_populates="contract")
    renewals   = relationship("ContractRenewal",  back_populates="contract")


class ContractAppendix(Base):
    __tablename__ = "contract_appendix"
    appendix_code = Column(String(50), primary_key=True)         # VD: PL-HD-TC-2024-001-01
    contract_code = Column(String(50), ForeignKey("labor_contract.contract_code"))
    effective_date= Column(Date)
    content       = Column(Text)
    new_salary    = Column(Numeric(15, 2))
    created_at    = Column(DateTime, default=func.now())
    contract      = relationship("LaborContract", back_populates="appendices")


class ContractRenewal(Base):
    """Composite PK: một hợp đồng gia hạn đến một ngày cụ thể — không thể trùng."""
    __tablename__ = "contract_renewal"
    contract_code = Column(String(50), ForeignKey("labor_contract.contract_code"), primary_key=True)
    new_end_date  = Column(Date,                                                   primary_key=True)
    renewed_by    = Column(String(50), ForeignKey("sys_user.username"))
    renewed_at    = Column(DateTime, default=func.now())
    note          = Column(Text)
    contract      = relationship("LaborContract", back_populates="renewals")


class TerminationRecord(Base):
    __tablename__ = "termination_record"
    termination_code = Column(String(50), primary_key=True)      # VD: TN-2024-001
    employee_code    = Column(String(20), ForeignKey("employee.employee_code"))
    termination_date = Column(Date)
    reason           = Column(Text)
    approved_by      = Column(String(50), ForeignKey("sys_user.username"))
    created_at       = Column(DateTime, default=func.now())
    handover_items   = relationship("HandoverItem",   back_populates="termination")
    settlement       = relationship("FinalSettlement", back_populates="termination", uselist=False)


class HandoverItem(Base):
    """Composite PK: tên tài sản bàn giao duy nhất trong 1 quyết định nghỉ việc."""
    __tablename__ = "handover_item"
    termination_code = Column(String(50), ForeignKey("termination_record.termination_code"), primary_key=True)
    item_name        = Column(String(200), primary_key=True)
    quantity         = Column(Integer, default=1)
    condition        = Column(String(100))
    note             = Column(Text)
    termination      = relationship("TerminationRecord", back_populates="handover_items")


class FinalSettlement(Base):
    __tablename__ = "final_settlement"
    settlement_code  = Column(String(50), primary_key=True)      # VD: QT-2024-001
    termination_code = Column(String(50), ForeignKey("termination_record.termination_code"), unique=True)
    employee_code    = Column(String(20), ForeignKey("employee.employee_code"))
    settlement_date  = Column(Date)
    unpaid_salary    = Column(Numeric(15, 2), default=0)
    severance_pay    = Column(Numeric(15, 2), default=0)
    deductions       = Column(Numeric(15, 2), default=0)
    total_amount     = Column(Numeric(15, 2), default=0)
    note             = Column(Text)
    created_at       = Column(DateTime, default=func.now())
    termination      = relationship("TerminationRecord", back_populates="settlement")


class DependentDeclaration(Base):
    """Composite PK: CCCD người phụ thuộc duy nhất per nhân viên."""
    __tablename__ = "dependent_declaration"
    employee_code  = Column(String(20), ForeignKey("employee.employee_code"), primary_key=True)
    id_card        = Column(String(20),                              primary_key=True)
    dependent_name = Column(String(200))
    relationship   = Column(String(50))                            # con|vo/chong|cha/me
    from_date      = Column(Date)
    to_date        = Column(Date, nullable=True)
    is_active      = Column(Boolean, default=True)


# ═══════════════════════════════════════════════════════════════════════════════
# Module 3 — Tuyển dụng (Recruitment)
# ═══════════════════════════════════════════════════════════════════════════════

class PositionVacancy(Base):
    """Composite PK: một vị trí chỉ mở 1 đợt tuyển tại 1 ngày."""
    __tablename__ = "position_vacancy"
    position_code = Column(String(20), ForeignKey("position.position_code"), primary_key=True)
    open_date     = Column(Date,                                     primary_key=True)
    quantity      = Column(Integer, default=1)
    close_date    = Column(Date)
    status        = Column(String(20), default="open")
    description   = Column(Text)


class JobPosting(Base):
    __tablename__ = "job_posting"
    posting_code    = Column(String(50), primary_key=True)         # VD: TD-2024-001
    position_code   = Column(String(20), ForeignKey("position.position_code"),      nullable=True)
    department_code = Column(String(20), ForeignKey("sys_department.department_code"), nullable=True)
    sys_role        = Column(String(20))
    title           = Column(String(200), nullable=False)
    description     = Column(Text)
    requirements    = Column(Text)
    benefits        = Column(Text)
    salary_range    = Column(String(100))
    location        = Column(String(200), default="Phú Thọ")
    headcount       = Column(Integer, default=1)
    deadline        = Column(Date, nullable=True)
    status          = Column(String(20), default="open")
    is_public       = Column(Boolean, default=True)
    created_at      = Column(DateTime, default=func.now())
    created_by      = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    applications    = relationship("JobApplication", back_populates="job_posting")


class JobApplication(Base):
    """GIỮ id: cùng người nộp nhiều lần, email/phone có thể null."""
    __tablename__ = "job_application"
    id              = Column(Integer, primary_key=True)
    posting_code    = Column(String(50), ForeignKey("job_posting.posting_code"))
    full_name       = Column(String(200), nullable=False)
    phone           = Column(String(20))
    email           = Column(String(100))
    address         = Column(String(500))
    cv_content      = Column(Text)
    cv_filename     = Column(String(500), nullable=True)
    cover_letter    = Column(Text)
    status          = Column(String(30), default="new")
    hr_note         = Column(Text)
    tptc_note       = Column(Text)
    gd_note         = Column(Text)
    reject_reason   = Column(Text)
    email_sent      = Column(Boolean, default=False)
    applied_at      = Column(DateTime, default=func.now())
    reviewed_by         = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    tptc_approved_by    = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    gd_approved_by      = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    created_employee_code = Column(String(20), ForeignKey("employee.employee_code"),  nullable=True)
    job_posting     = relationship("JobPosting", back_populates="applications")


class Candidate(Base):
    """GIỮ id: không có định danh duy nhất bắt buộc (email/phone có thể null)."""
    __tablename__ = "candidate"
    candidate_id = Column(Integer, primary_key=True)
    position_code= Column(String(20), ForeignKey("position.position_code"))
    full_name    = Column(String(200), nullable=False)
    email        = Column(String(100))
    phone        = Column(String(20))
    cv_url       = Column(String(300))
    applied_date = Column(Date)
    status       = Column(String(30), default="pending")
    note         = Column(Text)
    blacklists   = relationship("CandidateBlacklist", back_populates="candidate")
    results      = relationship("RecruitmentResult",  back_populates="candidate")


class CandidateBlacklist(Base):
    """GIỮ id: lưu lịch sử — cùng ứng viên có thể bị blacklist nhiều lần."""
    __tablename__ = "candidate_blacklist"
    id           = Column(Integer, primary_key=True)
    candidate_id = Column(Integer, ForeignKey("candidate.candidate_id"))
    reason       = Column(Text)
    added_by     = Column(String(50), ForeignKey("sys_user.username"))
    added_at     = Column(DateTime, default=func.now())
    candidate    = relationship("Candidate", back_populates="blacklists")


class RecruitmentResult(Base):
    """Composite PK: 1 ứng viên phỏng vấn với 1 người trong 1 ngày — không trùng."""
    __tablename__ = "recruitment_result"
    candidate_id         = Column(Integer, ForeignKey("candidate.candidate_id"), primary_key=True)
    interview_date       = Column(Date,                                primary_key=True)
    interviewer_username = Column(String(50), ForeignKey("sys_user.username"), primary_key=True)
    result               = Column(String(20))
    score                = Column(Float)
    note                 = Column(Text)
    created_at           = Column(DateTime, default=func.now())
    candidate            = relationship("Candidate", back_populates="results")


# ═══════════════════════════════════════════════════════════════════════════════
# Module 4 — Chấm công & KPI
# ═══════════════════════════════════════════════════════════════════════════════

class AttendanceSheet(Base):
    __tablename__ = "attendance_sheet"
    sheet_code      = Column(String(30), primary_key=True)         # VD: CC-BH-202406
    department_code = Column(String(20), ForeignKey("sys_department.department_code"))
    period_month    = Column(Integer)
    period_year     = Column(Integer)
    status          = Column(String(20), default="draft")
    created_by      = Column(String(50), ForeignKey("sys_user.username"))
    created_at      = Column(DateTime, default=func.now())
    records         = relationship("AttendanceRecord", back_populates="sheet")
    __table_args__  = (UniqueConstraint("department_code", "period_month", "period_year"),)


class AttendanceRecord(Base):
    """Composite PK: 1 NV chỉ có 1 bản ghi chấm công per ngày per bảng."""
    __tablename__ = "attendance_record"
    sheet_code    = Column(String(30), ForeignKey("attendance_sheet.sheet_code"), primary_key=True)
    employee_code = Column(String(20), ForeignKey("employee.employee_code"),               primary_key=True)
    work_date     = Column(Date,                                                  primary_key=True)
    check_in      = Column(String(10))
    check_out     = Column(String(10))
    work_hours    = Column(Float, default=0)
    status        = Column(String(20), default="present")
    note          = Column(Text)
    sheet         = relationship("AttendanceSheet", back_populates="records")
    employee      = relationship("Employee", back_populates="attendance_records")


class LeaveBalance(Base):
    """Composite PK: 1 NV chỉ có 1 số dư nghỉ phép per năm."""
    __tablename__ = "leave_balance"
    employee_code  = Column(String(20), ForeignKey("employee.employee_code"), primary_key=True)
    year           = Column(Integer,                                  primary_key=True)
    total_days     = Column(Float, default=12)
    used_days      = Column(Float, default=0)
    remaining_days = Column(Float, default=12)


class LeaveRequest(Base):
    __tablename__ = "leave_request"
    request_code  = Column(String(50), primary_key=True)           # VD: NP-2024-001
    employee_code = Column(String(20), ForeignKey("employee.employee_code"))
    leave_type    = Column(String(50))
    start_date    = Column(Date)
    end_date      = Column(Date)
    days          = Column(Float)
    reason        = Column(Text)
    status        = Column(String(20), default="pending")
    approved_by   = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    created_at    = Column(DateTime, default=func.now())
    # Quy định: tối đa 4 ngày/tháng được tính phép. Vượt quá → is_paid=False
    is_paid       = Column(Boolean, default=True)


class OvertimeRequest(Base):
    __tablename__ = "overtime_request"
    request_code  = Column(String(50), primary_key=True)           # VD: OT-2024-001
    employee_code = Column(String(20), ForeignKey("employee.employee_code"))
    overtime_date = Column(Date)
    start_time    = Column(String(10))
    end_time      = Column(String(10))
    hours         = Column(Float)
    reason        = Column(Text)
    status        = Column(String(20), default="pending")
    approved_by   = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    created_at    = Column(DateTime, default=func.now())


class KpiPeriod(Base):
    __tablename__ = "kpi_period"
    period_code  = Column(String(20), primary_key=True)            # VD: KPI-2024-06
    name         = Column(String(100))
    period_month = Column(Integer)
    period_year  = Column(Integer)
    status       = Column(String(20), default="active")
    __table_args__ = (UniqueConstraint("period_month", "period_year"),)


class KpiCriteria(Base):
    """Composite PK: tên tiêu chí duy nhất trong 1 vị trí."""
    __tablename__ = "kpi_criteria"
    position_code = Column(String(20), ForeignKey("position.position_code"), primary_key=True)
    criteria_name = Column(String(200),                             primary_key=True)
    weight        = Column(Float)
    max_score     = Column(Float, default=100)
    description   = Column(Text)


class KpiResult(Base):
    """Composite PK 4 chiều. FK composite đến kpi_criteria."""
    __tablename__ = "kpi_result"
    period_code   = Column(String(20), ForeignKey("kpi_period.period_code"), primary_key=True)
    employee_code = Column(String(20), ForeignKey("employee.employee_code"),          primary_key=True)
    position_code = Column(String(20),                                       primary_key=True)
    criteria_name = Column(String(200),                                      primary_key=True)
    score         = Column(Float)
    comment       = Column(Text)
    evaluated_by  = Column(String(50), ForeignKey("sys_user.username"))
    evaluated_at  = Column(DateTime, default=func.now())
    __table_args__ = (
        ForeignKeyConstraint(
            ["position_code", "criteria_name"],
            ["kpi_criteria.position_code", "kpi_criteria.criteria_name"],
        ),
    )


class KpiSelfEvaluation(Base):
    """Composite PK 4 chiều. FK composite đến kpi_criteria."""
    __tablename__ = "kpi_self_evaluation"
    period_code   = Column(String(20), ForeignKey("kpi_period.period_code"), primary_key=True)
    employee_code = Column(String(20), ForeignKey("employee.employee_code"),          primary_key=True)
    position_code = Column(String(20),                                       primary_key=True)
    criteria_name = Column(String(200),                                      primary_key=True)
    self_score    = Column(Float)
    comment       = Column(Text)
    submitted_at  = Column(DateTime, default=func.now())
    __table_args__ = (
        ForeignKeyConstraint(
            ["position_code", "criteria_name"],
            ["kpi_criteria.position_code", "kpi_criteria.criteria_name"],
        ),
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Module 5 — Lương & Phúc lợi (Payroll)
# ═══════════════════════════════════════════════════════════════════════════════

class PayrollConfig(Base):
    """PK = key (tên cấu hình). Không cần id."""
    __tablename__ = "payroll_config"
    key         = Column(String(100), primary_key=True)
    value       = Column(String(500))
    description = Column(Text)
    updated_at  = Column(DateTime, default=func.now(), onupdate=func.now())


class InsuranceConfig(Base):
    """PK = year. Mỗi năm chỉ có 1 bộ tỷ lệ BHXH."""
    __tablename__ = "insurance_config"
    year            = Column(Integer, primary_key=True)
    bhxh_employee   = Column(Float, default=8.0)
    bhyt_employee   = Column(Float, default=1.5)
    bhtn_employee   = Column(Float, default=1.0)
    bhxh_employer   = Column(Float, default=17.5)
    bhyt_employer   = Column(Float, default=3.0)
    bhtn_employer   = Column(Float, default=1.0)


class TaxBracket(Base):
    """Composite PK: bậc thuế X của năm Y — không trùng."""
    __tablename__ = "tax_bracket"
    year          = Column(Integer, primary_key=True)
    bracket_order = Column(Integer, primary_key=True)
    from_amount   = Column(Numeric(15, 2))
    to_amount     = Column(Numeric(15, 2), nullable=True)          # None = không giới hạn
    rate          = Column(Float)


class CommissionConfig(Base):
    """Composite PK: mức hoa hồng từ mốc doanh thu X của vị trí Y."""
    __tablename__ = "commission_config"
    position_code = Column(String(20), ForeignKey("position.position_code"), primary_key=True)
    from_revenue  = Column(Numeric(15, 2),                          primary_key=True)
    to_revenue    = Column(Numeric(15, 2), nullable=True)
    rate          = Column(Float)


class PayrollBatch(Base):
    __tablename__ = "payroll_batch"
    batch_code   = Column(String(20), primary_key=True)            # VD: LUONG-202406
    period_month = Column(Integer)
    period_year  = Column(Integer)
    status       = Column(String(20), default="draft")
    created_by   = Column(String(50), ForeignKey("sys_user.username"))
    approved_by  = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    created_at   = Column(DateTime, default=func.now())
    salary_slips = relationship("SalarySlip", back_populates="batch")
    __table_args__ = (UniqueConstraint("period_month", "period_year"),)


class SalarySlip(Base):
    __tablename__ = "salary_slip"
    slip_code          = Column(String(50), primary_key=True)      # VD: PCL-202406-TC2024001
    batch_code         = Column(String(20), ForeignKey("payroll_batch.batch_code"))
    employee_code      = Column(String(20), ForeignKey("employee.employee_code"))
    basic_salary       = Column(Numeric(15, 2), default=0)
    allowance          = Column(Numeric(15, 2), default=0)
    overtime_pay       = Column(Numeric(15, 2), default=0)
    commission         = Column(Numeric(15, 2), default=0)
    gross_salary       = Column(Numeric(15, 2), default=0)
    bhxh_deduct        = Column(Numeric(15, 2), default=0)
    bhyt_deduct        = Column(Numeric(15, 2), default=0)
    bhtn_deduct        = Column(Numeric(15, 2), default=0)
    taxable_income     = Column(Numeric(15, 2), default=0)
    personal_deduction = Column(Numeric(15, 2), default=0)
    dependent_deduction= Column(Numeric(15, 2), default=0)
    income_tax         = Column(Numeric(15, 2), default=0)
    net_salary         = Column(Numeric(15, 2), default=0)
    created_at         = Column(DateTime, default=func.now())
    batch    = relationship("PayrollBatch", back_populates="salary_slips")
    employee = relationship("Employee",    back_populates="salary_slips")
    details  = relationship("SalarySlipDetail", back_populates="slip")
    __table_args__ = (UniqueConstraint("batch_code", "employee_code"),)


class SalarySlipDetail(Base):
    """Composite PK: tên khoản lương duy nhất trên 1 phiếu."""
    __tablename__ = "salary_slip_detail"
    slip_code = Column(String(50), ForeignKey("salary_slip.slip_code"), primary_key=True)
    item_name = Column(String(200),                                     primary_key=True)
    item_type = Column(String(20))                                      # addition|deduction
    amount    = Column(Numeric(15, 2))
    slip      = relationship("SalarySlip", back_populates="details")


class DeductionDetail(Base):
    """Composite PK: loại khấu trừ duy nhất trên 1 phiếu."""
    __tablename__ = "deduction_detail"
    slip_code      = Column(String(50), ForeignKey("salary_slip.slip_code"), primary_key=True)
    deduction_type = Column(String(100),                                     primary_key=True)
    amount         = Column(Numeric(15, 2))
    note           = Column(Text)


class SalaryAdvance(Base):
    __tablename__ = "salary_advance"
    advance_code  = Column(String(50), primary_key=True)           # VD: TUL-2024-001
    employee_code = Column(String(20), ForeignKey("employee.employee_code"))
    request_date  = Column(Date)
    amount        = Column(Numeric(15, 2))
    reason        = Column(Text)
    status        = Column(String(20), default="pending")
    approved_by   = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    paid_date     = Column(Date, nullable=True)


# ═══════════════════════════════════════════════════════════════════════════════
# Module 6 — Dự án (Projects)
# ═══════════════════════════════════════════════════════════════════════════════

class Project(Base):
    __tablename__ = "project"
    project_code = Column(String(50), primary_key=True)
    name         = Column(String(300), nullable=False)
    client_name  = Column(String(200))
    start_date   = Column(Date)
    end_date     = Column(Date)
    budget       = Column(Numeric(15, 2))
    status       = Column(String(20), default="active")
    manager_code = Column(String(20), ForeignKey("employee.employee_code"))
    description  = Column(Text)
    created_at   = Column(DateTime, default=func.now())


class ProjectAllocation(Base):
    """Composite PK: 1 NV tham gia 1 dự án từ 1 ngày cụ thể."""
    __tablename__ = "project_allocation"
    project_code  = Column(String(50), ForeignKey("project.project_code"),  primary_key=True)
    employee_code = Column(String(20), ForeignKey("employee.employee_code"), primary_key=True)
    from_date     = Column(Date,                                    primary_key=True)
    role          = Column(String(100))
    allocation_pct= Column(Float, default=100)
    to_date       = Column(Date, nullable=True)


class ProjectMilestone(Base):
    """Composite PK: tên milestone duy nhất trong 1 dự án."""
    __tablename__ = "project_milestone"
    project_code   = Column(String(50), ForeignKey("project.project_code"), primary_key=True)
    name           = Column(String(300),                            primary_key=True)
    due_date       = Column(Date)
    completed_date = Column(Date, nullable=True)
    status         = Column(String(20), default="pending")
    description    = Column(Text)


class Timesheet(Base):
    """Composite PK: 1 NV ghi nhận công dự án 1 ngày duy nhất."""
    __tablename__ = "timesheet"
    project_code  = Column(String(50), ForeignKey("project.project_code"),  primary_key=True)
    employee_code = Column(String(20), ForeignKey("employee.employee_code"), primary_key=True)
    work_date     = Column(Date,                                    primary_key=True)
    hours         = Column(Float)
    description   = Column(Text)
    approved      = Column(Boolean, default=False)
    created_at    = Column(DateTime, default=func.now())


# ═══════════════════════════════════════════════════════════════════════════════
# Module 7 — Tài chính (Finance)
# ═══════════════════════════════════════════════════════════════════════════════

class RevenueExpense(Base):
    __tablename__ = "revenue_expense"
    voucher_code     = Column(String(50), primary_key=True)        # VD: PT-20240530-001
    transaction_date = Column(Date)
    type             = Column(String(20))                          # revenue|expense
    category         = Column(String(100))
    amount           = Column(Numeric(15, 2))
    description      = Column(Text)
    reference_key    = Column(String(200), nullable=True)          # khoá tham chiếu dạng text
    reference_type   = Column(String(50),  nullable=True)
    created_by       = Column(String(50), ForeignKey("sys_user.username"))
    created_at       = Column(DateTime, default=func.now())


class ExpenseItem(Base):
    __tablename__ = "expense_item"
    item_code     = Column(String(50), primary_key=True)
    name          = Column(String(200))
    category      = Column(String(100))
    budget_amount = Column(Numeric(15, 2), default=0)
    is_active     = Column(Boolean, default=True)


class AccountReceivable(Base):
    """PK = order_code: 1 đơn hàng chỉ có 1 khoản phải thu."""
    __tablename__ = "account_receivable"
    order_code    = Column(String(50), ForeignKey("order_header.order_code"), primary_key=True)
    customer_code = Column(String(20), ForeignKey("customer.customer_code"))
    invoice_date  = Column(Date)
    due_date      = Column(Date)
    amount        = Column(Numeric(15, 2))
    paid_amount   = Column(Numeric(15, 2), default=0)
    status        = Column(String(20), default="unpaid")
    created_at    = Column(DateTime, default=func.now())


class AccountPayable(Base):
    """PK = po_code: 1 đơn đặt hàng chỉ có 1 khoản phải trả."""
    __tablename__ = "account_payable"
    po_code       = Column(String(50), ForeignKey("purchase_order.po_code"), primary_key=True)
    supplier_code = Column(String(20), ForeignKey("supplier.supplier_code"))
    invoice_date  = Column(Date)
    due_date      = Column(Date)
    amount        = Column(Numeric(15, 2))
    paid_amount   = Column(Numeric(15, 2), default=0)
    status        = Column(String(20), default="unpaid")
    created_at    = Column(DateTime, default=func.now())


# ═══════════════════════════════════════════════════════════════════════════════
# Module 8 — Đơn hàng (Orders)
# ═══════════════════════════════════════════════════════════════════════════════

class Customer(Base):
    __tablename__ = "customer"
    customer_code = Column(String(20), primary_key=True)           # VD: KH-0001
    username      = Column(String(50), ForeignKey("sys_user.username"), unique=True, nullable=True)
    full_name     = Column(String(200), nullable=False)
    phone         = Column(String(20))
    email         = Column(String(100))
    address       = Column(String(500))
    customer_type = Column(String(20), default="retail")           # retail|wholesale
    is_active     = Column(Boolean, default=True)
    created_at    = Column(DateTime, default=func.now())
    sys_user      = relationship("SysUser", foreign_keys=[username], viewonly=True)
    orders        = relationship("OrderHeader", back_populates="customer")


class CustomerBlacklist(Base):
    """GIỮ id: khách hàng có thể bị blacklist → gỡ → blacklist lại."""
    __tablename__ = "customer_blacklist"
    id            = Column(Integer, primary_key=True)
    customer_code = Column(String(20), ForeignKey("customer.customer_code"))
    reason        = Column(Text)
    added_by      = Column(String(50), ForeignKey("sys_user.username"))
    added_at      = Column(DateTime, default=func.now())


class OrderDiscount(Base):
    __tablename__ = "order_discount"
    discount_code    = Column(String(50), primary_key=True)
    name             = Column(String(200))
    discount_type    = Column(String(20))                          # percent|fixed
    value            = Column(Numeric(15, 2))
    min_order_value  = Column(Numeric(15, 2), default=0)
    from_date        = Column(Date)
    to_date          = Column(Date)
    is_active        = Column(Boolean, default=True)
    max_uses         = Column(Integer, nullable=True)
    used_count       = Column(Integer, default=0)


class OrderHeader(Base):
    __tablename__ = "order_header"
    order_code        = Column(String(50), primary_key=True)       # VD: DH-20240530-001
    customer_code     = Column(String(20), ForeignKey("customer.customer_code"),      nullable=True)
    customer_username = Column(String(50), ForeignKey("sys_user.username"),  nullable=True)
    customer_name     = Column(String(200))
    customer_phone    = Column(String(20))
    customer_address  = Column(String(500))
    order_date        = Column(DateTime, default=func.now())
    status            = Column(String(30), default="pending")
    payment_method    = Column(String(30), default="cod")          # cod|online|transfer
    payment_status    = Column(String(20), default="unpaid")
    subtotal          = Column(Numeric(15, 2), default=0)
    discount_amount   = Column(Numeric(15, 2), default=0)
    total_amount      = Column(Numeric(15, 2), default=0)
    note              = Column(Text)
    confirmed_by      = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    confirmed_at      = Column(DateTime, nullable=True)
    delivered_at      = Column(DateTime, nullable=True)
    source            = Column(String(20), default="online")       # online|direct
    created_at        = Column(DateTime, default=func.now())
    customer      = relationship("Customer",  back_populates="orders")
    customer_user = relationship("SysUser",   back_populates="orders",
                                 foreign_keys=[customer_username])
    details       = relationship("OrderDetail",   back_populates="order")
    payments      = relationship("OrderPayment",  back_populates="order")


class OrderDetail(Base):
    """Composite PK: (order_code, line_no). line_no gán tuần tự bởi ứng dụng."""
    __tablename__ = "order_detail"
    order_code       = Column(String(50), ForeignKey("order_header.order_code"), primary_key=True)
    line_no          = Column(Integer,                                           primary_key=True)
    product_code     = Column(String(50), ForeignKey("product.product_code"))
    lot_code         = Column(String(50), nullable=True)           # text ref, không cần FK cứng
    tone_code        = Column(String(50), nullable=True)
    quantity         = Column(Integer, nullable=False)
    unit_price       = Column(Numeric(15, 2))
    discount_pct     = Column(Float, default=0)
    line_total       = Column(Numeric(15, 2))
    order            = relationship("OrderHeader", back_populates="details")
    product          = relationship("Product",     back_populates="order_details")


class OrderDiscountDetail(Base):
    """Composite PK: 1 đơn áp 1 mã giảm giá duy nhất 1 lần."""
    __tablename__ = "order_discount_detail"
    order_code     = Column(String(50), ForeignKey("order_header.order_code"), primary_key=True)
    discount_code  = Column(String(50), ForeignKey("order_discount.discount_code"),     primary_key=True)
    discount_amount= Column(Numeric(15, 2))


class OrderPayment(Base):
    """GIỮ id: 1 đơn thanh toán nhiều lần (đặt cọc + công nợ), không có NK ổn định."""
    __tablename__ = "order_payment"
    id           = Column(Integer, primary_key=True)
    order_code   = Column(String(50), ForeignKey("order_header.order_code"))
    payment_date = Column(DateTime, default=func.now())
    amount       = Column(Numeric(15, 2))
    method       = Column(String(30))
    reference    = Column(String(100))
    note         = Column(Text)
    order        = relationship("OrderHeader", back_populates="payments")


class OrderReturn(Base):
    """Composite PK: 1 đơn trả hàng 1 lần per ngày."""
    __tablename__ = "order_return"
    order_code   = Column(String(50), ForeignKey("order_header.order_code"), primary_key=True)
    return_date  = Column(Date,                                              primary_key=True)
    reason       = Column(Text)
    refund_amount= Column(Numeric(15, 2), default=0)
    status       = Column(String(20), default="pending")
    processed_by = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    created_at   = Column(DateTime, default=func.now())


class OrderCancel(Base):
    """PK = order_code: 1 đơn chỉ huỷ 1 lần."""
    __tablename__ = "order_cancel"
    order_code   = Column(String(50), ForeignKey("order_header.order_code"), primary_key=True)
    cancel_date  = Column(DateTime, default=func.now())
    reason       = Column(Text)
    cancelled_by = Column(String(50), ForeignKey("sys_user.username"))


# ═══════════════════════════════════════════════════════════════════════════════
# Module 9 — Kho hàng (Warehouse)
# ═══════════════════════════════════════════════════════════════════════════════

class Supplier(Base):
    __tablename__ = "supplier"
    supplier_code  = Column(String(20), primary_key=True)          # VD: NCC-001
    name           = Column(String(300), nullable=False)
    contact_person = Column(String(200))
    phone          = Column(String(20))
    email          = Column(String(100))
    address        = Column(String(500))
    tax_code       = Column(String(20))
    is_active      = Column(Boolean, default=True)
    created_at     = Column(DateTime, default=func.now())


class Warehouse(Base):
    __tablename__ = "warehouse"
    warehouse_code = Column(String(20), primary_key=True)          # VD: KHO-A
    name         = Column(String(200), nullable=False)
    address      = Column(String(500))
    manager_code = Column(String(20), ForeignKey("employee.employee_code"), nullable=True)
    is_active    = Column(Boolean, default=True)


class Product(Base):
    __tablename__ = "product"
    product_code  = Column(String(50), primary_key=True)           # VD: GACH-60x60-TRANG
    name          = Column(String(300), nullable=False)
    category_code = Column(String(50), ForeignKey("sys_category.category_code"), nullable=True)
    unit          = Column(String(20), default="m2")
    size          = Column(String(50))
    surface       = Column(String(100))
    material      = Column(String(100))
    price         = Column(Numeric(15, 2))
    cost_price    = Column(Numeric(15, 2))
    discount_pct  = Column(Float, default=0)
    discount_from = Column(Date, nullable=True)
    discount_to   = Column(Date, nullable=True)
    image_url     = Column(String(500))
    description   = Column(Text)
    is_active     = Column(Boolean, default=True)
    created_at    = Column(DateTime, default=func.now())
    lots         = relationship("ProductLot",  back_populates="product")
    tones        = relationship("ProductTone", back_populates="product")
    inventory    = relationship("Inventory",   back_populates="product")
    order_details= relationship("OrderDetail", back_populates="product")

    @property
    def effective_discount_pct(self):
        from datetime import date as _d
        if not self.discount_pct or self.discount_pct <= 0:
            return 0.0
        today = _d.today()
        if self.discount_from and today < self.discount_from:
            return 0.0
        if self.discount_to and today > self.discount_to:
            return 0.0
        return float(self.discount_pct)

    @property
    def sale_price(self):
        d = self.effective_discount_pct
        if d <= 0:
            return float(self.price)
        return round(float(self.price) * (1 - d / 100))


class ProductLot(Base):
    """Composite PK: lot_code duy nhất trong phạm vi 1 sản phẩm."""
    __tablename__ = "product_lot"
    product_code    = Column(String(50), ForeignKey("product.product_code"), primary_key=True)
    lot_code        = Column(String(50),                             primary_key=True)
    production_date = Column(Date)
    note            = Column(Text)
    is_active       = Column(Boolean, default=True)
    product         = relationship("Product", back_populates="lots")


class ProductTone(Base):
    """Composite PK: tone_code duy nhất trong phạm vi 1 sản phẩm."""
    __tablename__ = "product_tone"
    product_code = Column(String(50), ForeignKey("product.product_code"), primary_key=True)
    tone_code    = Column(String(50),                             primary_key=True)
    tone_name    = Column(String(100))
    is_active    = Column(Boolean, default=True)
    product      = relationship("Product", back_populates="tones")


class Inventory(Base):
    """
    Composite PK 4 chiều.
    lot_code / tone_code dùng chuỗi rỗng ("") khi không có lot/tone
    để tránh NULL trong composite PK.
    """
    __tablename__ = "inventory"
    warehouse_code = Column(String(20), ForeignKey("warehouse.warehouse_code"), primary_key=True)
    product_code   = Column(String(50), ForeignKey("product.product_code"),   primary_key=True)
    lot_code       = Column(String(50), default="",                   primary_key=True)
    tone_code      = Column(String(50), default="",                   primary_key=True)
    quantity       = Column(Integer, default=0)
    last_updated   = Column(DateTime, default=func.now(), onupdate=func.now())
    product        = relationship("Product",   back_populates="inventory")
    warehouse      = relationship("Warehouse")


class StockTransaction(Base):
    __tablename__ = "stock_transaction"
    txn_code         = Column(String(50), primary_key=True)          # VD: NK-20240530-001
    warehouse_code   = Column(String(20), ForeignKey("warehouse.warehouse_code"))
    product_code     = Column(String(50), ForeignKey("product.product_code"))
    lot_code         = Column(String(50), nullable=True)
    tone_code        = Column(String(50), nullable=True)
    transaction_type = Column(String(20))                            # in|out|adjust
    quantity         = Column(Integer)
    reference_key    = Column(String(200), nullable=True)
    reference_type   = Column(String(50),  nullable=True)
    note             = Column(Text)
    created_by       = Column(String(50), ForeignKey("sys_user.username"))
    created_at       = Column(DateTime, default=func.now())


class PurchaseOrder(Base):
    __tablename__ = "purchase_order"
    po_code       = Column(String(50), primary_key=True)            # VD: PO-2024-001
    supplier_code = Column(String(20), ForeignKey("supplier.supplier_code"))
    warehouse_code= Column(String(20), ForeignKey("warehouse.warehouse_code"))
    order_date    = Column(Date)
    expected_date = Column(Date)
    status        = Column(String(20), default="pending")
    total_amount  = Column(Numeric(15, 2), default=0)
    note          = Column(Text)
    created_by    = Column(String(50), ForeignKey("sys_user.username"))
    created_at    = Column(DateTime, default=func.now())
    details       = relationship("PurchaseOrderDetail", back_populates="purchase_order")


class PurchaseOrderDetail(Base):
    """Composite PK: (po_code, line_no). line_no gán tuần tự bởi ứng dụng."""
    __tablename__ = "purchase_order_detail"
    po_code      = Column(String(50), ForeignKey("purchase_order.po_code"), primary_key=True)
    line_no      = Column(Integer,                                           primary_key=True)
    product_code = Column(String(50), ForeignKey("product.product_code"))
    lot_code     = Column(String(50), nullable=True)
    tone_code    = Column(String(50), nullable=True)
    quantity     = Column(Integer)
    unit_price   = Column(Numeric(15, 2))
    line_total   = Column(Numeric(15, 2))
    received_qty = Column(Integer, default=0)
    purchase_order = relationship("PurchaseOrder", back_populates="details")


# ═══════════════════════════════════════════════════════════════════════════════
# Module 10 — Chatbot DFA
# ═══════════════════════════════════════════════════════════════════════════════

class ChatbotNode(Base):
    """GIỮ id: title có thể trùng, không có định danh tự nhiên."""
    __tablename__ = "chatbot_node"
    node_id = Column(Integer, primary_key=True)
    title      = Column(String(300), nullable=False)
    content    = Column(Text, nullable=True)
    is_root    = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    options    = relationship(
        "ChatbotOption",
        foreign_keys="ChatbotOption.node_id",
        back_populates="node",
        order_by="ChatbotOption.sort_order",
        cascade="all, delete-orphan",
    )


class ChatbotOption(Base):
    """Composite PK: label nút duy nhất trong 1 node."""
    __tablename__ = "chatbot_option"
    node_id      = Column(Integer, ForeignKey("chatbot_node.node_id"), primary_key=True)
    label        = Column(String(200),                            primary_key=True)
    next_node_id = Column(Integer, ForeignKey("chatbot_node.node_id"), nullable=True)
    action_url   = Column(String(500), nullable=True)
    sort_order   = Column(Integer, default=0)
    node         = relationship("ChatbotNode", foreign_keys=[node_id], back_populates="options")
    next_node    = relationship("ChatbotNode", foreign_keys=[next_node_id])


# ═══════════════════════════════════════════════════════════════════════════════
# Module 11 — Đề xuất giảm giá (Discount Proposals)
# ═══════════════════════════════════════════════════════════════════════════════

class DiscountProposal(Base):
    """GIỮ id: cùng người có thể đề xuất cùng % cùng ngày — không có NK."""
    __tablename__ = "discount_proposal"
    proposal_id = Column(Integer, primary_key=True)
    discount_pct  = Column(Float, nullable=False)
    from_date     = Column(Date, nullable=False)
    to_date       = Column(Date, nullable=False)
    reason        = Column(Text, nullable=True)
    status        = Column(String(20), default="pending")          # pending|approved|rejected
    created_by    = Column(String(50), ForeignKey("sys_user.username"))
    created_at    = Column(DateTime, default=func.now())
    reviewed_by   = Column(String(50), ForeignKey("sys_user.username"), nullable=True)
    reviewed_at   = Column(DateTime, nullable=True)
    reject_reason = Column(Text, nullable=True)
    items    = relationship("DiscountProposalItem", back_populates="proposal",
                            cascade="all, delete-orphan")
    creator  = relationship("SysUser", foreign_keys=[created_by])
    reviewer = relationship("SysUser", foreign_keys=[reviewed_by])


class DiscountProposalItem(Base):
    """Composite PK: 1 sản phẩm chỉ xuất hiện 1 lần trong 1 đề xuất."""
    __tablename__ = "discount_proposal_item"
    proposal_id  = Column(Integer,     ForeignKey("discount_proposal.proposal_id"), primary_key=True)
    product_code = Column(String(50),  ForeignKey("product.product_code"),         primary_key=True)
    proposal     = relationship("DiscountProposal", back_populates="items")
    product      = relationship("Product")
