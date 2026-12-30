-- LỚP LƯU TRỮ: quyền xem dữ liệu, ép buộc trong database bằng Row-Level Security.
-- Ứng dụng kết nối bằng role hr_app (không sở hữu bảng, không BYPASSRLS). Kể cả khi
-- lớp nghiệp vụ hoặc MCP có lỗi, câu truy vấn cũng chỉ thấy dòng nằm trong phạm vi.

-- Người dùng của transaction hiện tại
CREATE FUNCTION hr.me() RETURNS uuid LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT nullif(current_setting('hr.user_id', true), '')::uuid $$;

CREATE FUNCTION hr.my_employee_id() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT employee_id FROM hr.users WHERE id = hr.me() $$;

-- Quyền hiệu lực của một user hôm nay (tài khoản mở, chưa nghỉ việc, vai trò còn hạn)
CREATE FUNCTION hr.grants_of(p_user uuid)
RETURNS TABLE (permission text, scope text, anchor uuid, role_code text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT g.permission, g.scope, coalesce(ur.org_unit_id, e.org_unit_id), ur.role_code
  FROM hr.users u
  LEFT JOIN hr.employees e ON e.id = u.employee_id
  JOIN hr.user_roles ur ON ur.user_id = u.id
   AND ur.valid_from <= current_date AND (ur.valid_to IS NULL OR ur.valid_to >= current_date)
  JOIN hr.role_grants g ON g.role_code = ur.role_code
  WHERE u.id = p_user AND u.status = 'active'
    AND (e.termination_date IS NULL OR e.termination_date >= current_date)
$$;

-- Mở phiên: gắn danh tính đã xác thực vào transaction. Trả 0 dòng nếu không được truy cập.
CREATE FUNCTION hr.begin_session(p_external_id text)
RETURNS TABLE (user_id uuid, username text, display_name text, employee_id uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE u hr.users;
BEGIN
  PERFORM set_config('hr.user_id', '', true);
  SELECT x.* INTO u FROM hr.users x LEFT JOIN hr.employees e ON e.id = x.employee_id
  WHERE x.external_id = p_external_id AND x.status = 'active'
    AND (e.termination_date IS NULL OR e.termination_date >= current_date);
  IF NOT FOUND THEN RETURN; END IF;
  PERFORM set_config('hr.user_id', u.id::text, true);
  RETURN QUERY SELECT u.id, u.username, u.display_name, u.employee_id;
END $$;

CREATE FUNCTION hr.my_grants() RETURNS TABLE (permission text, scope text, anchor uuid, role_code text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT * FROM hr.grants_of(hr.me()) $$;

-- Quyền toàn cục (không gắn nhân viên)
CREATE FUNCTION hr.has_perm(p_perm text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.grants_of(hr.me()) WHERE permission = p_perm) $$;

CREATE FUNCTION hr.units_in_scope(p_user uuid, p_perm text) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  WITH RECURSIVE g AS (SELECT DISTINCT scope, anchor FROM hr.grants_of(p_user) WHERE permission = p_perm),
  t AS (
    SELECT id FROM hr.org_units
     WHERE id IN (SELECT anchor FROM g WHERE scope = 'UNIT')
        OR EXISTS (SELECT 1 FROM g WHERE scope = 'COMPANY')
    UNION SELECT c.id FROM hr.org_units c JOIN t ON c.parent_id = t.id)
  SELECT id FROM t
$$;

-- Định nghĩa gốc của "user có quyền P trên những nhân viên nào"
CREATE FUNCTION hr.employees_in_scope(p_user uuid, p_perm text) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  WITH RECURSIVE g AS (SELECT DISTINCT scope FROM hr.grants_of(p_user) WHERE permission = p_perm),
  my AS (SELECT employee_id AS id FROM hr.users WHERE id = p_user AND employee_id IS NOT NULL),
  reports AS (
    SELECT e.id FROM hr.employees e JOIN my ON e.manager_id = my.id
     WHERE EXISTS (SELECT 1 FROM g WHERE scope = 'REPORTS')
    UNION SELECT e.id FROM hr.employees e JOIN reports r ON e.manager_id = r.id)
  SELECT id FROM my WHERE EXISTS (SELECT 1 FROM g WHERE scope = 'SELF')
  UNION SELECT id FROM reports
  UNION SELECT e.id FROM hr.employees e WHERE e.org_unit_id IN (SELECT hr.units_in_scope(p_user, p_perm))
$$;

-- Cùng câu hỏi cho MỘT nhân viên: đi ngược từ nhân viên lên thay vì dựng cả tập (nhanh khi công ty lớn).
-- Phải luôn tương đương employees_in_scope; test_scope_functions_agree kiểm tra điều này.
CREATE FUNCTION hr.employee_in_scope(p_user uuid, p_perm text, p_employee uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE my uuid; scopes text[]; anchors uuid[];
BEGIN
  IF p_employee IS NULL THEN RETURN false; END IF;
  SELECT array_agg(scope), array_agg(anchor) FILTER (WHERE scope = 'UNIT') INTO scopes, anchors
    FROM hr.grants_of(p_user) WHERE permission = p_perm;
  IF scopes IS NULL THEN RETURN false; END IF;
  IF 'COMPANY' = ANY(scopes) THEN RETURN true; END IF;
  SELECT employee_id INTO my FROM hr.users WHERE id = p_user;
  IF 'SELF' = ANY(scopes) AND my = p_employee THEN RETURN true; END IF;
  IF anchors IS NOT NULL AND EXISTS (
    WITH RECURSIVE up AS (
      SELECT u.id, u.parent_id FROM hr.org_units u JOIN hr.employees e ON e.org_unit_id = u.id WHERE e.id = p_employee
      UNION SELECT u.id, u.parent_id FROM hr.org_units u JOIN up ON u.id = up.parent_id)
    SELECT 1 FROM up WHERE id = ANY(anchors)) THEN RETURN true; END IF;
  RETURN 'REPORTS' = ANY(scopes) AND EXISTS (
    WITH RECURSIVE up AS (
      SELECT manager_id FROM hr.employees WHERE id = p_employee
      UNION SELECT e.manager_id FROM hr.employees e JOIN up ON e.id = up.manager_id)
    SELECT 1 FROM up WHERE manager_id = my);
END $$;

CREATE FUNCTION hr.visible_employees(p_perm text) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.employees_in_scope(hr.me(), p_perm) $$;

CREATE FUNCTION hr.visible_units(p_perm text) RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.units_in_scope(hr.me(), p_perm) $$;

CREATE FUNCTION hr.can(p_perm text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT CASE WHEN (SELECT employee_scoped FROM hr.permissions WHERE code = p_perm)
    THEN hr.employee_in_scope(hr.me(), p_perm, p_employee)
    ELSE hr.has_perm(p_perm) END
$$;
CREATE FUNCTION hr.can_propose(p_kind text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.can(propose_permission, p_employee) FROM hr.change_kinds WHERE kind = p_kind $$;
CREATE FUNCTION hr.can_decide(p_kind text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.can(approve_permission, p_employee) FROM hr.change_kinds WHERE kind = p_kind $$;

-- Nhãn tối thiểu cho người liên quan (quản lý trực tiếp, người duyệt)
CREATE FUNCTION hr.employee_label(p uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT code || ' - ' || full_name FROM hr.employees WHERE id = p $$;
CREATE FUNCTION hr.user_label(p uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT username || ' - ' || display_name FROM hr.users WHERE id = p $$;

-- Dành cho quản trị quyền: không cần (và không được) đọc hồ sơ nhân sự
CREATE FUNCTION hr.access_find_employee(p_code text) RETURNS TABLE (id uuid, label text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT e.id, hr.employee_label(e.id) FROM hr.employees e WHERE e.code = p_code
   AND (hr.has_perm('access.manage') OR hr.has_perm('access.approve') OR hr.has_perm('access.read'))
$$;
CREATE FUNCTION hr.access_grants_of(p_user uuid)
RETURNS TABLE (permission text, scope text, anchor uuid, role_code text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT * FROM hr.grants_of(p_user) WHERE hr.has_perm('access.read') $$;
CREATE FUNCTION hr.access_check(p_user uuid, p_perm text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.has_perm('access.read') AND hr.employee_in_scope(p_user, p_perm, p_employee) $$;

-- ===== Trigger: cột nhạy cảm chỉ đổi được khi có quyền DUYỆT tương ứng =====
CREATE FUNCTION hr.guard_employee_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF current_user = 'hr_app' THEN
    IF (NEW.org_unit_id, NEW.manager_id) IS DISTINCT FROM (OLD.org_unit_id, OLD.manager_id)
       AND NOT hr.can('employee.transfer.approve', OLD.id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền duyệt điều chuyển'; END IF;
    IF (NEW.termination_date, NEW.termination_reason) IS DISTINCT FROM (OLD.termination_date, OLD.termination_reason)
       AND NOT hr.can('employee.terminate.approve', OLD.id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền duyệt nghỉ việc'; END IF;
    IF (NEW.full_name, NEW.work_email, NEW.job_title) IS DISTINCT FROM (OLD.full_name, OLD.work_email, OLD.job_title)
       AND NOT (hr.can('employee.write', OLD.id) OR hr.can('employee.transfer.approve', OLD.id)) THEN
      RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền sửa hồ sơ'; END IF;
    IF (NEW.id, NEW.code, NEW.hire_date) IS DISTINCT FROM (OLD.id, OLD.code, OLD.hire_date) THEN
      RAISE insufficient_privilege USING MESSAGE = 'trường không được phép sửa'; END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.employees FOR EACH ROW EXECUTE FUNCTION hr.guard_employee_update();

-- Đổi đơn vị cha làm thay đổi phạm vi UNIT của nhiều người
CREATE FUNCTION hr.guard_org_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF current_user = 'hr_app' AND (NEW.id, NEW.code, NEW.parent_id) IS DISTINCT FROM (OLD.id, OLD.code, OLD.parent_id)
     AND NOT hr.has_perm('org.approve') THEN
    RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền duyệt thay đổi cơ cấu'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.org_units FOR EACH ROW EXECUTE FUNCTION hr.guard_org_update();

-- Nội dung yêu cầu là bất biến sau khi tạo: người duyệt duyệt đúng thứ đã đề nghị
CREATE FUNCTION hr.guard_change_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF (NEW.kind, NEW.target_employee_id, NEW.target_user_id, NEW.summary, NEW.payload, NEW.reason, NEW.requested_by, NEW.requested_at)
     IS DISTINCT FROM (OLD.kind, OLD.target_employee_id, OLD.target_user_id, OLD.summary, OLD.payload, OLD.reason, OLD.requested_by, OLD.requested_at)
  THEN RAISE insufficient_privilege USING MESSAGE = 'nội dung yêu cầu là bất biến'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.change_requests FOR EACH ROW EXECUTE FUNCTION hr.guard_change_update();

CREATE FUNCTION hr.guard_leave_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF (NEW.employee_id, NEW.leave_type, NEW.start_date, NEW.end_date, NEW.working_days, NEW.reason)
     IS DISTINCT FROM (OLD.employee_id, OLD.leave_type, OLD.start_date, OLD.end_date, OLD.working_days, OLD.reason)
  THEN RAISE insufficient_privilege USING MESSAGE = 'nội dung đơn nghỉ là bất biến'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.leave_requests FOR EACH ROW EXECUTE FUNCTION hr.guard_leave_update();

-- ===== RLS =====
DO $$ DECLARE t text; BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = 'hr' AND tablename <> 'schema_migrations'
  LOOP EXECUTE format('ALTER TABLE hr.%I ENABLE ROW LEVEL SECURITY', t); END LOOP;
END $$;

-- Danh mục: ai đã đăng nhập cũng đọc được
CREATE POLICY r ON hr.permissions  FOR SELECT USING (hr.me() IS NOT NULL);
CREATE POLICY r ON hr.change_kinds FOR SELECT USING (hr.me() IS NOT NULL);
CREATE POLICY r ON hr.leave_types  FOR SELECT USING (hr.me() IS NOT NULL);
CREATE POLICY r ON hr.holidays     FOR SELECT USING (hr.me() IS NOT NULL);
-- Ngày lễ ảnh hưởng toàn công ty nên cần leave.manage ở phạm vi COMPANY
CREATE POLICY i ON hr.holidays     FOR INSERT WITH CHECK ('COMPANY' IN (SELECT scope FROM hr.my_grants() WHERE permission = 'leave.manage'));
CREATE POLICY u ON hr.holidays     FOR UPDATE USING ('COMPANY' IN (SELECT scope FROM hr.my_grants() WHERE permission = 'leave.manage'));

CREATE POLICY r ON hr.org_units FOR SELECT USING ((SELECT hr.has_perm('org.read')));
CREATE POLICY i ON hr.org_units FOR INSERT WITH CHECK (hr.has_perm('org.write'));
CREATE POLICY u ON hr.org_units FOR UPDATE USING (hr.has_perm('org.write') OR hr.has_perm('org.approve'));

CREATE POLICY r ON hr.employees FOR SELECT USING (id IN (SELECT hr.visible_employees('employee.read')));
CREATE POLICY i ON hr.employees FOR INSERT WITH CHECK (
  org_unit_id IN (SELECT hr.visible_units('employee.create')) AND termination_date IS NULL);
CREATE POLICY u ON hr.employees FOR UPDATE USING (
  hr.can('employee.write', id) OR hr.can('employee.transfer.approve', id) OR hr.can('employee.terminate.approve', id))
  WITH CHECK (true);  -- phạm vi xét trên dòng CŨ; cột nào được đổi do trigger guard quyết định

CREATE POLICY r ON hr.employee_personal FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('employee.personal.read')));
CREATE POLICY i ON hr.employee_personal FOR INSERT WITH CHECK (
  hr.can('employee.personal.write', employee_id) OR hr.can('employee.create', employee_id));
CREATE POLICY u ON hr.employee_personal FOR UPDATE USING (hr.can('employee.personal.write', employee_id));

CREATE POLICY r ON hr.employee_identity FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('employee.identity.read')));
CREATE POLICY i ON hr.employee_identity FOR INSERT WITH CHECK (hr.can('employee.identity.approve', employee_id));
CREATE POLICY u ON hr.employee_identity FOR UPDATE USING (hr.can('employee.identity.approve', employee_id));

CREATE POLICY r ON hr.compensation FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('compensation.read')));
CREATE POLICY i ON hr.compensation FOR INSERT WITH CHECK (
  hr.can('compensation.approve', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());

CREATE POLICY r ON hr.contracts FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('contract.read')));
CREATE POLICY i ON hr.contracts FOR INSERT WITH CHECK (
  hr.can('contract.write', employee_id) AND created_by = hr.me() AND employee_id IS DISTINCT FROM hr.my_employee_id());

CREATE POLICY r ON hr.leave_entitlements FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('leave.read')));
CREATE POLICY i ON hr.leave_entitlements FOR INSERT WITH CHECK (hr.can('leave.manage', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());
CREATE POLICY u ON hr.leave_entitlements FOR UPDATE USING (hr.can('leave.manage', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());

CREATE POLICY r ON hr.leave_requests FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('leave.read')));
CREATE POLICY i ON hr.leave_requests FOR INSERT WITH CHECK (hr.can('leave.request', employee_id) AND status = 'pending');
CREATE POLICY u ON hr.leave_requests FOR UPDATE
  USING (employee_id = hr.my_employee_id() OR hr.can('leave.approve', employee_id))
  WITH CHECK (
    (employee_id = hr.my_employee_id() AND status = 'cancelled') OR
    (employee_id IS DISTINCT FROM hr.my_employee_id() AND decided_by = hr.me()
     AND status IN ('approved','rejected') AND hr.can('leave.approve', employee_id)));

CREATE POLICY r ON hr.change_requests FOR SELECT USING (requested_by = hr.me() OR hr.can_decide(kind, target_employee_id));
CREATE POLICY i ON hr.change_requests FOR INSERT WITH CHECK (
  requested_by = hr.me() AND status = 'pending' AND hr.can_propose(kind, target_employee_id));
CREATE POLICY u ON hr.change_requests FOR UPDATE USING (status = 'pending')
  WITH CHECK (
    (requested_by = hr.me() AND status = 'cancelled') OR
    (status IN ('approved','rejected') AND decided_by = hr.me() AND requested_by <> hr.me()
     AND target_user_id IS DISTINCT FROM hr.me()
     AND (target_employee_id IS NULL OR target_employee_id IS DISTINCT FROM hr.my_employee_id())
     AND hr.can_decide(kind, target_employee_id)));

-- Phân quyền: mọi thay đổi cấp quyền cần access.approve; access.manage chỉ khoá/mở tài khoản người khác
CREATE POLICY r ON hr.users FOR SELECT USING (id = hr.me() OR hr.has_perm('access.read'));
CREATE POLICY i ON hr.users FOR INSERT WITH CHECK (hr.has_perm('access.approve'));
CREATE POLICY u ON hr.users FOR UPDATE USING (hr.has_perm('access.manage') AND id <> hr.me());
CREATE POLICY r ON hr.roles FOR SELECT USING (hr.has_perm('access.read'));
CREATE POLICY i ON hr.roles FOR INSERT WITH CHECK (hr.has_perm('access.approve'));
CREATE POLICY u ON hr.roles FOR UPDATE USING (hr.has_perm('access.approve'));
CREATE POLICY r ON hr.role_grants FOR SELECT USING (hr.has_perm('access.read'));
CREATE POLICY i ON hr.role_grants FOR INSERT WITH CHECK (hr.has_perm('access.approve'));
CREATE POLICY d ON hr.role_grants FOR DELETE USING (hr.has_perm('access.approve'));
CREATE POLICY r ON hr.user_roles FOR SELECT USING (user_id = hr.me() OR hr.has_perm('access.read'));
CREATE POLICY i ON hr.user_roles FOR INSERT WITH CHECK (hr.has_perm('access.approve') AND user_id <> hr.me());
CREATE POLICY d ON hr.user_roles FOR DELETE USING (hr.has_perm('access.approve') AND user_id <> hr.me());

-- Nhật ký: ghi đúng tên mình, chỉ kiểm toán đọc, không ai sửa/xoá qua ứng dụng
CREATE POLICY r ON hr.audit_log FOR SELECT USING ((SELECT hr.has_perm('audit.read')));
CREATE POLICY i ON hr.audit_log FOR INSERT WITH CHECK (user_id IS NOT DISTINCT FROM hr.me());

-- ===== Quyền trên đối tượng cho hr_app =====
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA hr FROM PUBLIC;
GRANT USAGE ON SCHEMA hr TO hr_app;
GRANT EXECUTE ON FUNCTION hr.me(), hr.my_employee_id(), hr.begin_session(text), hr.my_grants(), hr.has_perm(text),
  hr.visible_employees(text), hr.visible_units(text), hr.can(text,uuid), hr.can_propose(text,uuid),
  hr.can_decide(text,uuid), hr.employee_label(uuid), hr.user_label(uuid), hr.access_find_employee(text),
  hr.access_grants_of(uuid), hr.access_check(uuid,text,uuid) TO hr_app;
GRANT USAGE ON SEQUENCE hr.employee_code_seq TO hr_app;
GRANT SELECT ON hr.org_units, hr.employees, hr.employee_personal, hr.employee_identity, hr.contracts, hr.leave_types,
  hr.holidays, hr.leave_entitlements, hr.leave_requests, hr.users, hr.permissions, hr.roles, hr.role_grants,
  hr.user_roles, hr.change_kinds, hr.change_requests, hr.compensation, hr.audit_log TO hr_app;
GRANT INSERT ON hr.org_units, hr.employees, hr.employee_personal, hr.employee_identity, hr.contracts, hr.holidays,
  hr.leave_entitlements, hr.leave_requests, hr.users, hr.roles, hr.role_grants, hr.user_roles, hr.change_requests,
  hr.compensation, hr.audit_log TO hr_app;
GRANT UPDATE ON hr.org_units, hr.employees, hr.employee_personal, hr.employee_identity, hr.holidays,
  hr.leave_entitlements, hr.leave_requests, hr.roles, hr.change_requests TO hr_app;
GRANT UPDATE (status) ON hr.users TO hr_app;
GRANT DELETE ON hr.role_grants, hr.user_roles TO hr_app;
