-- ĐĂNG NHẬP BẰNG TÊN VÀ MẬT KHẨU cho bản triển khai nội bộ (dịch vụ riêng: src/hrm/login).
-- Nối database bằng role hr_auth: KHÔNG có quyền trên bảng nào, chỉ gọi được các hàm hr.auth_* dưới đây.
-- Mật khẩu Windows không bao giờ được lưu; mật khẩu HRM chỉ lưu bản băm. hr_app không đọc được bảng nào ở đây.

-- Tài khoản HRM là tài khoản trong hr.users có external_id = 'local:<tên đăng nhập>'
CREATE TABLE hr.local_credentials (
  user_id uuid PRIMARY KEY REFERENCES hr.users(id) ON DELETE CASCADE,
  password_hash text NOT NULL CHECK (password_hash LIKE 'scrypt$%'),
  temporary boolean NOT NULL,              -- mật khẩu do quản trị cấp: phải đổi ở lần đăng nhập đầu
  expires_at timestamptz,                  -- chỉ mật khẩu tạm có hạn
  changed_at timestamptz NOT NULL DEFAULT now(),
  CHECK (temporary = (expires_at IS NOT NULL))
);
CREATE TABLE hr.login_throttle (
  method text NOT NULL CHECK (method IN ('ad','local')),
  login text NOT NULL CHECK (length(login) <= 64),
  tries int NOT NULL,
  until timestamptz NOT NULL,
  PRIMARY KEY (method, login)
);
-- Mã đăng nhập một lần, rồi phiên làm việc. Chỉ lưu bản băm nên đọc trộm bảng này không dùng được phiên của ai.
CREATE TABLE hr.auth_sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  subject text NOT NULL,
  method text NOT NULL CHECK (method IN ('ad','local')),
  secret_hash text NOT NULL UNIQUE,
  previous_hash text UNIQUE,
  challenge text,                          -- còn giá trị = đang là mã một lần (PKCE)
  redirect_uri text,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX ON hr.auth_sessions(subject);
ALTER TABLE hr.local_credentials ENABLE ROW LEVEL SECURITY;    -- không có policy: chỉ vào được qua các hàm dưới
ALTER TABLE hr.login_throttle ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.auth_sessions ENABLE ROW LEVEL SECURITY;

-- Gọi TRƯỚC khi kiểm mật khẩu, để nhiều yêu cầu cùng lúc cũng không vượt được số lần. false = đang bị chặn.
CREATE FUNCTION hr.auth_try(p_method text, p_login text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE n int;
BEGIN
  DELETE FROM hr.login_throttle WHERE until < now() AND (method, login) <> (p_method, p_login);
  INSERT INTO hr.login_throttle AS t VALUES (p_method, p_login, 1, now() + interval '15 minutes')
  ON CONFLICT (method, login) DO UPDATE SET tries = CASE WHEN t.until < now() THEN 1 ELSE t.tries + 1 END,
    until = CASE WHEN t.until < now() THEN now() + interval '15 minutes' ELSE t.until END RETURNING tries INTO n;
  IF n = 5 THEN      -- một dòng cho mỗi đợt bị chặn, để nhật ký không bị làm ngập
    INSERT INTO hr.audit_log(client_id, tool, args, outcome, detail)
      VALUES ('login', 'auth:login', jsonb_build_object('method', p_method, 'login', p_login), 'denied', 'Sai quá nhiều lần, tạm chặn 15 phút');
  END IF;
  RETURN n <= 4;
END $$;

-- p_subject NULL = sai tên hoặc mật khẩu
CREATE FUNCTION hr.auth_result(p_method text, p_login text, p_subject text, p_event text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
  IF p_subject IS NOT NULL THEN DELETE FROM hr.login_throttle WHERE (method, login) = (p_method, p_login); END IF;
  INSERT INTO hr.audit_log(user_id, external_id, client_id, tool, args, outcome)
    VALUES ((SELECT id FROM hr.users WHERE external_id = p_subject), p_subject, 'login', 'auth:' || p_event,
      jsonb_build_object('method', p_method, 'login', p_login), CASE WHEN p_subject IS NULL THEN 'denied' ELSE 'ok' END);
END $$;

CREATE FUNCTION hr.auth_local(p_login text) RETURNS TABLE (password_hash text, temporary boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT c.password_hash, c.temporary FROM hr.local_credentials c JOIN hr.users u ON u.id = c.user_id
  WHERE u.external_id = 'local:' || p_login AND u.status = 'active' AND (c.expires_at IS NULL OR c.expires_at > now())
$$;

-- Đổi mật khẩu thì mọi phiên đang mở của người đó chấm dứt
CREATE FUNCTION hr.auth_set_password(p_login text, p_old_hash text, p_new_hash text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
  UPDATE hr.local_credentials c SET password_hash = p_new_hash, temporary = false, expires_at = NULL, changed_at = now()
    FROM hr.users u WHERE u.id = c.user_id AND u.external_id = 'local:' || p_login AND c.password_hash = p_old_hash;
  IF NOT FOUND THEN RETURN false; END IF;
  DELETE FROM hr.auth_sessions WHERE subject = 'local:' || p_login;
  RETURN true;
END $$;

CREATE FUNCTION hr.auth_open(p_subject text, p_method text, p_code_hash text, p_challenge text, p_redirect text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
  DELETE FROM hr.auth_sessions WHERE expires_at < now();
  INSERT INTO hr.auth_sessions(subject, method, secret_hash, challenge, redirect_uri, expires_at)
    VALUES (p_subject, p_method, p_code_hash, p_challenge, p_redirect, now() + interval '1 minute');
$$;

-- Đổi mã một lần lấy phiên. Mã bị huỷ dù đổi đúng hay sai.
CREATE FUNCTION hr.auth_exchange(p_code_hash text, p_challenge text, p_redirect text, p_new_hash text, p_hours int) RETURNS TABLE (subject text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE s hr.auth_sessions;
BEGIN
  DELETE FROM hr.auth_sessions x WHERE x.secret_hash = p_code_hash AND x.challenge IS NOT NULL RETURNING * INTO s;
  IF s.id IS NULL OR s.expires_at < now() OR s.challenge <> p_challenge OR s.redirect_uri <> p_redirect THEN RETURN; END IF;
  INSERT INTO hr.auth_sessions(subject, method, secret_hash, expires_at) VALUES (s.subject, s.method, p_new_hash, now() + make_interval(hours => p_hours));
  RETURN QUERY SELECT s.subject;
END $$;

-- Mỗi lần gia hạn đổi khoá phiên. Khoá cũ được dùng lại nghĩa là có bản sao bị lộ: huỷ cả phiên.
CREATE FUNCTION hr.auth_rotate(p_old_hash text, p_new_hash text) RETURNS TABLE (subject text, method text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
  RETURN QUERY UPDATE hr.auth_sessions x SET previous_hash = x.secret_hash, secret_hash = p_new_hash
    WHERE x.secret_hash = p_old_hash AND x.challenge IS NULL AND x.expires_at > now() RETURNING x.subject, x.method;
  IF NOT FOUND THEN DELETE FROM hr.auth_sessions x WHERE x.previous_hash = p_old_hash; END IF;
END $$;

CREATE FUNCTION hr.auth_end(p_hash text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$ DELETE FROM hr.auth_sessions WHERE p_hash IN (secret_hash, previous_hash) $$;

REVOKE ALL ON FUNCTION hr.auth_try(text,text), hr.auth_result(text,text,text,text), hr.auth_local(text), hr.auth_set_password(text,text,text),
  hr.auth_open(text,text,text,text,text), hr.auth_exchange(text,text,text,text,int), hr.auth_rotate(text,text), hr.auth_end(text) FROM PUBLIC;
GRANT USAGE ON SCHEMA hr TO hr_auth;
GRANT EXECUTE ON FUNCTION hr.auth_try(text,text), hr.auth_result(text,text,text,text), hr.auth_local(text), hr.auth_set_password(text,text,text),
  hr.auth_open(text,text,text,text,text), hr.auth_exchange(text,text,text,text,int), hr.auth_rotate(text,text), hr.auth_end(text) TO hr_auth;
