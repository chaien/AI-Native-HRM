-- 1. Đăng xuất màn hình vận hành có hiệu lực ở máy chủ: cookie đã đăng xuất, kể cả bản bị chép đi, không dùng lại được.
CREATE TABLE hr.ops_revoked_sessions (
  id text PRIMARY KEY CHECK (length(id) BETWEEN 16 AND 64),
  expires_at timestamptz NOT NULL         -- hết hạn thì cookie tự vô hiệu, không cần nhớ nữa
);
ALTER TABLE hr.ops_revoked_sessions ENABLE ROW LEVEL SECURITY;   -- không có policy: chỉ vào được qua hai hàm dưới

CREATE FUNCTION hr.ops_end_session(p_id text, p_expires timestamptz) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
  DELETE FROM hr.ops_revoked_sessions WHERE expires_at < now();
  INSERT INTO hr.ops_revoked_sessions(id, expires_at) VALUES (p_id, p_expires) ON CONFLICT DO NOTHING;
$$;
CREATE FUNCTION hr.ops_session_ended(p_id text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.ops_revoked_sessions WHERE id = p_id) $$;
REVOKE ALL ON FUNCTION hr.ops_end_session(text,timestamptz), hr.ops_session_ended(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.ops_end_session(text,timestamptz), hr.ops_session_ended(text) TO hr_ops;

-- 2. Thời hạn lưu dữ liệu cá nhân trong các yêu cầu ĐÃ XỬ LÝ (CCCD, tài khoản ngân hàng, lương, người phụ thuộc).
-- Dữ liệu đã duyệt nằm ở hồ sơ; yêu cầu chỉ là bản sao. Xoá phần giá trị, giữ lại ai đề nghị, ai duyệt, khi nào, việc gì.
-- Nội dung yêu cầu vẫn bất biến, trừ đúng một thay đổi: hàm dưới đây (chạy bằng hr_owner) thay giá trị bằng dấu đã xoá.
CREATE FUNCTION hr.guard_change_redaction() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF OLD.status = 'pending' OR (SELECT array_agg(k) FROM jsonb_object_keys(NEW.payload) k) IS DISTINCT FROM ARRAY['redacted_on']
     OR to_jsonb(NEW) - 'payload' IS DISTINCT FROM to_jsonb(OLD) - 'payload' THEN
    RAISE insufficient_privilege USING MESSAGE = 'nội dung yêu cầu là bất biến'; END IF;
  RETURN NEW;
END $$;
DROP TRIGGER guard ON hr.change_requests;
CREATE TRIGGER guard BEFORE UPDATE ON hr.change_requests FOR EACH ROW
  WHEN (NOT (current_user = 'hr_owner' AND NEW.payload ? 'redacted_on')) EXECUTE FUNCTION hr.guard_change_update();
CREATE TRIGGER guard_redaction BEFORE UPDATE ON hr.change_requests FOR EACH ROW
  WHEN (current_user = 'hr_owner' AND NEW.payload ? 'redacted_on') EXECUTE FUNCTION hr.guard_change_redaction();

-- Không cấp cho hr_app: chỉ lệnh quản trị `hrm purge` gọi được. p_apply = false thì chỉ đếm.
CREATE FUNCTION hr.purge_personal_data(p_days int, p_apply boolean) RETURNS TABLE (item text, n bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE cut timestamptz := now() - make_interval(days => p_days);
BEGIN
  IF p_days IS NULL OR p_days < 30 THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Thời hạn lưu tối thiểu là 30 ngày.'; END IF;
  RETURN QUERY SELECT r.kind, count(*) FROM hr.change_requests r
    WHERE r.kind IN ('identity_update','compensation_change','dependent_add','employee_import','salary_import')
      AND r.status <> 'pending' AND coalesce(r.decided_at, r.requested_at) < cut AND NOT r.payload ? 'redacted_on' GROUP BY 1 ORDER BY 1;
  RETURN QUERY SELECT 'import_drafts', count(*) FROM hr.import_drafts d WHERE d.updated_at < cut
    AND NOT EXISTS (SELECT 1 FROM hr.change_requests r WHERE r.requested_by = d.user_id AND r.kind = d.kind AND r.status = 'pending') HAVING count(*) > 0;
  IF p_apply THEN
    UPDATE hr.change_requests r SET payload = jsonb_build_object('redacted_on', current_date)
      WHERE r.kind IN ('identity_update','compensation_change','dependent_add','employee_import','salary_import')
        AND r.status <> 'pending' AND coalesce(r.decided_at, r.requested_at) < cut AND NOT r.payload ? 'redacted_on';
    DELETE FROM hr.import_drafts d WHERE d.updated_at < cut
      AND NOT EXISTS (SELECT 1 FROM hr.change_requests r WHERE r.requested_by = d.user_id AND r.kind = d.kind AND r.status = 'pending');
  END IF;
END $$;
REVOKE ALL ON FUNCTION hr.purge_personal_data(int,boolean), hr.guard_change_redaction() FROM PUBLIC;
