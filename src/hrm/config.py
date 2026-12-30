import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def secure_url(url: str) -> bool:
    """https, hoặc http ngay trên máy này (chạy thử): mật khẩu và token không ra khỏi máy."""
    u = urlsplit(url)
    return u.scheme == "https" or (u.scheme == "http" and u.hostname in {"localhost", "127.0.0.1", "::1"})


class Settings(BaseSettings):
    """Cấu hình đọc từ biến môi trường HR_* hoặc tệp .env."""

    model_config = SettingsConfigDict(env_prefix="HR_", env_file=".env", extra="ignore")

    # Kết nối runtime (role hr_app, chịu RLS)
    db_url: str = "postgresql://hr_app:hr_app@localhost:5432/hrm"
    # Kết nối quản trị: chỉ CLI migrate/bootstrap dùng, không đặt trên máy chủ MCP
    db_admin_url: str | None = None

    public_url: str = "http://localhost:8000/mcp"  # URL người dùng nhập vào Claude
    host: str = "127.0.0.1"
    port: int = 8000

    # Nhà cung cấp danh tính (OAuth/OIDC) phát hành access token
    issuer: str = "http://localhost:8000/dev-issuer"
    jwks_url: str | None = None
    jwks_file: Path | None = None
    audience: str | None = None  # mặc định = public_url
    identity_claim: str = "sub"  # Entra ID: dùng "oid". Không dùng email (có thể bị đổi)
    timezone: str = "Asia/Ho_Chi_Minh"  # múi giờ công ty: quyết định "hôm nay" và giờ ca

    # Nguồn chấm công cho ETL. Để trống = tắt; "database" = đọc database chấm công; "simulated" = dữ liệu GIẢ LẬP
    attendance_source: str | None = None
    attendance_db_url: str | None = None  # mssql:// | mysql:// | postgresql://, tài khoản CHỈ ĐỌC
    attendance_query: str | None = None  # trả về ref, badge, at; dùng %(start)s và %(end)s
    # verify: mã hoá và kiểm chứng chỉ; encrypt: chỉ mã hoá, không biết chắc đang nói với đúng máy; off: không bắt buộc mã hoá
    attendance_tls: Literal["verify", "encrypt", "off"] = "verify"
    attendance_ca_file: Path | None = None  # chứng chỉ CA nội bộ (PEM); trống = các CA công cộng của hệ điều hành
    attendance_timezone: str | None = None  # múi giờ của giờ chấm trong nguồn; mặc định = timezone
    etl_identity: str = "svc-etl"  # external_id của tài khoản máy chạy ETL theo lịch

    # Dự phòng cho Entra ID: máy chủ đứng giữa bước đăng nhập để bỏ tham số `resource` mà Entra từ chối (AADSTS9010010)
    entra_bridge: bool = False

    # Trang đăng nhập bằng tên và mật khẩu (`hrm login`), cho bản triển khai nội bộ: dịch vụ riêng, địa chỉ của nó là HR_ISSUER
    auth_port: int = 8002
    auth_db_url: str | None = None  # role hr_auth: chỉ gọi được các hàm hr.auth_*
    auth_key_file: Path | None = None  # khoá RSA riêng (PEM) ký token; không đặt trên máy chủ MCP
    auth_session_hours: int = Field(8, ge=1, le=24)  # hết hạn thì phải nhập lại mật khẩu
    auth_local: bool = False  # nhận tài khoản riêng của HRM, cấp mật khẩu bằng `hrm set-password`
    auth_ldap_url: str | None = None  # ldaps://dc1.congty.local; có đặt = nhận tài khoản Windows
    auth_ldap_user: str | None = None  # tài khoản tra cứu, chỉ đọc, dạng ten@congty.local
    auth_ldap_password: str | None = None
    auth_ldap_base: str | None = None  # DC=congty,DC=local
    auth_ca_file: Path | None = None  # CA nội bộ (PEM) đã cấp chứng chỉ cho domain controller

    # Màn hình vận hành (`hrm ops`): dịch vụ web riêng, không đi qua MCP
    ops_url: str = "http://localhost:8001"
    ops_db_url: str | None = None  # role hr_ops: chỉ gọi được các hàm hr.ops_*
    ops_client_id: str | None = None  # ứng dụng đăng nhập RIÊNG, khác ứng dụng của Claude
    ops_client_secret: str | None = None
    ops_session_key: str | None = None  # ký cookie phiên; ít nhất 32 ký tự ngẫu nhiên
    ops_port: int = 8001
    ops_agent_key: str | None = None  # sinh mã cho agent trên từng máy chủ (`hrm agent-token`); trống = không nhận số đo
    ops_gcp_project: str | None = None  # đọc CPU, RAM, ổ đĩa của Cloud Run và Cloud SQL trong dự án này

    scopes: list[str] = []  # scope yêu cầu Claude xin khi đăng nhập; token phải có đủ các scope này (trừ openid, profile...)

    # Số ngày giữ dữ liệu cá nhân trong các yêu cầu đã xử lý; `hrm purge` xoá phần quá hạn. Trống = chưa quyết định, không xoá gì
    retention_days: int | None = Field(None, ge=30)

    # Giới hạn tần suất, tính trên mỗi tiến trình
    user_per_minute: int = Field(120, ge=1)  # số lần gọi tool của một người
    user_per_hour: int = Field(1000, ge=1)
    ip_per_minute: int = Field(1200, ge=1)  # điểm MCP, theo địa chỉ IP; người dùng claude.ai đi chung dải IP nên để rộng
    login_per_minute: int = Field(120, ge=1)  # các đường không cần đăng nhập, theo địa chỉ IP
    # Số proxy tin cậy phía trước, để biết IP thật từ X-Forwarded-For. Cloud Run luôn có một; Caddy đặt trong compose.yml
    proxy_hops: int = Field(default_factory=lambda: 1 if "K_SERVICE" in os.environ else 0, ge=0)

    def refuse_public_dev_key(self, name: str, url: str) -> None:
        """Ai giữ khoá phát triển đều ký được token của bất kỳ ai, nên chỉ cho dùng trên máy cá nhân."""
        if self.jwks_file and urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
            raise RuntimeError(f"HR_JWKS_FILE là khoá phát triển, chỉ dùng khi {name} là localhost.")

    @property
    def token_audience(self) -> str:
        return self.audience or self.public_url
