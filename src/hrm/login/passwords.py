"""Băm và kiểm mật khẩu của tài khoản HRM."""

import base64
import hashlib
import hmac
import secrets

N, R, P = 2**16, 8, 2  # khoảng 64 MB mỗi lần: đắt cho kẻ dò, chấp nhận được cho một lần đăng nhập
MIN, MAX = 12, 128


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return "$".join(["scrypt", str(N), str(R), str(P), *(base64.b64encode(x).decode() for x in (salt, _scrypt(password, salt, N, R, P)))])


DUMMY = hash_password(secrets.token_hex(16))


def verify_password(password: str, stored: str | None) -> bool:
    """Tên không có thì vẫn băm như thường, để thời gian trả lời không cho biết tên nào có thật."""
    _, n, r, p, salt, want = (stored or DUMMY).split("$")
    got = _scrypt(password[:MAX], base64.b64decode(salt), int(n), int(r), int(p))
    return hmac.compare_digest(got, base64.b64decode(want)) and stored is not None


def weakness(password: str, login: str) -> str | None:
    """Vì sao mật khẩu mới không dùng được; None nếu được."""
    if not MIN <= len(password) <= MAX:
        return f"Mật khẩu mới phải dài từ {MIN} đến {MAX} ký tự."
    if len(set(password)) < 6:
        return "Mật khẩu mới lặp lại quá ít ký tự."
    if len(login) >= 3 and login in password.lower():
        return "Mật khẩu mới không được chứa tên đăng nhập."
    return None
