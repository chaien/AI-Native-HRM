"""Kiểm mật khẩu Windows với Active Directory qua LDAPS. Mật khẩu chỉ đi qua bộ nhớ, không lưu và không ghi nhật ký."""

import re
import ssl
import struct
from datetime import UTC, datetime
from pathlib import Path

import ldap3
from ldap3.core.exceptions import LDAPException, LDAPInvalidCredentialsResult


class DirectoryDown(Exception):
    """Không hỏi được AD."""


class PasswordExpired(Exception):
    """Mật khẩu đúng nhưng AD bắt đổi trước khi dùng."""


def sid_text(b: bytes) -> str:
    if len(b) < 8 or b[0] != 1 or len(b) != 8 + 4 * b[1]:
        raise ValueError("SID sai định dạng")
    return "-".join(["S-1", str(int.from_bytes(b[2:8], "big")), *map(str, struct.unpack(f"<{b[1]}I", b[8:]))])


class Directory:
    def __init__(self, url: str, user: str, password: str, base: str, ca_file: Path | None):
        if not url.startswith("ldaps://"):
            raise RuntimeError("HR_AUTH_LDAP_URL phải là ldaps://.")
        if ca_file and not ca_file.is_file():
            raise RuntimeError(f"Không đọc được {ca_file}.")
        self.user, self.password, self.base = user, password, base
        host = url.removeprefix("ldaps://").partition(":")[0].rstrip("/")
        tls = ldap3.Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=str(ca_file) if ca_file else None, valid_names=[host])
        self.server = ldap3.Server(url, tls=tls, connect_timeout=5, get_info=ldap3.NONE)

    def _connect(self, user: str, password: str) -> ldap3.Connection:
        return ldap3.Connection(self.server, user, password, receive_timeout=5, read_only=True, raise_exceptions=True)

    def _find(self, condition: str) -> tuple[str, str] | None:
        """(DN, SID) của người dùng thoả điều kiện, còn mở và chưa hết hạn. `condition` chỉ được chứa giá trị đã kiểm định dạng."""
        now = int((datetime.now(UTC) - datetime(1601, 1, 1, tzinfo=UTC)).total_seconds() * 10_000_000)
        query = (f"(&(objectCategory=person)(objectClass=user){condition}(!(userAccountControl:1.2.840.113556.1.4.803:=2))"
                 f"(|(!(accountExpires=*))(accountExpires=0)(accountExpires>={now})))")
        try:
            with self._connect(self.user, self.password) as c:
                c.search(self.base, query, attributes=["objectSid"])
                found = [r for r in c.response if r["type"] == "searchResEntry"]
        except (LDAPException, OSError) as e:
            raise DirectoryDown(type(e).__name__) from e
        return (found[0]["dn"], sid_text(found[0]["raw_attributes"]["objectSid"][0])) if len(found) == 1 else None

    def verify(self, login: str, password: str) -> str | None:
        """SID nếu đúng mật khẩu. `login` là sAMAccountName đã qua kiểm định dạng ở nơi gọi."""
        if not password or not re.fullmatch(r"[a-z0-9._-]+", login):  # mật khẩu rỗng: LDAP coi là truy cập ẩn danh và báo thành công
            return None
        if not (found := self._find(f"(sAMAccountName={login})")):
            return None
        try:
            with self._connect(found[0], password):
                return found[1]
        except LDAPInvalidCredentialsResult as e:
            if re.search(r"data (532|773)\b", e.message or ""):  # AD chỉ trả hai mã này khi mật khẩu đúng
                raise PasswordExpired from None
            return None
        except (LDAPException, OSError) as e:
            raise DirectoryDown(type(e).__name__) from e

    def active(self, sid: str) -> bool:
        return bool(re.fullmatch(r"S-1(-\d+)+", sid)) and self._find(f"(objectSid={sid})") is not None
