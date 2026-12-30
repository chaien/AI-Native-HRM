-- NHẬP HÀNG LOẠT khi đưa công ty đang hoạt động lên hệ thống.
--   Hồ sơ (kèm định danh, hợp đồng): nhân sự trình -> giám đốc nhân sự duyệt.
--   Lương: chuyên viên lương trình -> giám đốc nhân sự review -> tổng giám đốc duyệt, như thay đổi lương từng người.
-- Hai danh sách tách nhau vì nhân sự không được xem lương. Cả danh sách vào cùng lúc, hoặc không dòng nào vào.

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('employee.import.propose',false,'Trình danh sách hồ sơ nhập hàng loạt (chỉ vào đơn vị có quyền employee.create)'),
 ('employee.import.approve',false,'Duyệt danh sách hồ sơ nhập hàng loạt'),
 ('compensation.import.propose',false,'Trình danh sách lương nhập hàng loạt'),
 ('compensation.import.review',false,'Review danh sách lương nhập hàng loạt'),
 ('compensation.import.approve',false,'Duyệt danh sách lương nhập hàng loạt');
INSERT INTO hr.change_kinds(kind, name, propose_permission, approve_permission, review_permission) VALUES
 ('employee_import','Nhập hồ sơ hàng loạt','employee.import.propose','employee.import.approve',NULL),
 ('salary_import','Nhập lương hàng loạt','compensation.import.propose','compensation.import.approve','compensation.import.review'),
 ('user_link','Gắn tài khoản với hồ sơ nhân viên','access.manage','access.approve',NULL);
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT v.r, v.p, 'COMPANY' FROM (VALUES
 ('HR_STAFF','employee.import.propose'), ('HR_DIRECTOR','employee.import.approve'),
 ('CNB','compensation.import.propose'), ('HR_DIRECTOR','compensation.import.review'), ('CEO','compensation.import.approve')) v(r,p)
JOIN hr.roles ON roles.code = v.r ON CONFLICT DO NOTHING;

-- Bản nháp: mỗi người một bản cho mỗi loại, chỉ người đó đọc được. Xoá khi danh sách được duyệt.
CREATE TABLE hr.import_drafts (
  user_id uuid NOT NULL REFERENCES hr.users(id),
  kind text NOT NULL CHECK (kind IN ('employee_import','salary_import')),
  rows jsonb NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, kind)
);
ALTER TABLE hr.import_drafts ENABLE ROW LEVEL SECURITY;
CREATE POLICY a ON hr.import_drafts USING (user_id = hr.me() AND hr.can_propose(kind, NULL)) WITH CHECK (user_id = hr.me() AND hr.can_propose(kind, NULL));
GRANT SELECT, INSERT, UPDATE, DELETE ON hr.import_drafts TO hr_app;

-- Mã tự cấp bỏ qua các mã đã có do công ty tự đặt
CREATE FUNCTION hr.next_employee_code() RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c text;
BEGIN
  LOOP
    c := 'NV' || lpad(nextval('hr.employee_code_seq')::text, 5, '0');
    EXIT WHEN NOT EXISTS (SELECT 1 FROM hr.employees WHERE code = c);
  END LOOP;
  RETURN c;
END $$;

-- Người lập danh sách cần biết mã nào đã có, kể cả ngoài phạm vi mình xem được; không trả về là ai
CREATE FUNCTION hr.import_codes(p_codes text[]) RETURNS TABLE (code text, working boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT e.code, hr.is_working(e.id) FROM hr.employees e WHERE e.code = ANY(p_codes) AND hr.has_perm('employee.import.propose') $$;
CREATE FUNCTION hr.import_taken(p_emails text[], p_national_ids text[], p_contracts text[]) RETURNS TABLE (field text, value text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT x.* FROM (
    SELECT 'work_email', work_email FROM hr.employees WHERE work_email = ANY(p_emails)
    UNION ALL SELECT 'national_id', national_id FROM hr.employee_identity WHERE national_id = ANY(p_national_ids)
    UNION ALL SELECT 'contract_no', contract_no FROM hr.contracts WHERE contract_no = ANY(p_contracts)) x
  WHERE hr.has_perm('employee.import.propose')
$$;
-- Người review hoặc duyệt lương thì lương của chính họ phải trình riêng
CREATE FUNCTION hr.import_pay_deciders(p_codes text[]) RETURNS SETOF text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT DISTINCT e.code FROM hr.employees e JOIN hr.users u ON u.employee_id = e.id JOIN hr.user_roles ur ON ur.user_id = u.id
    JOIN hr.role_grants g ON g.role_code = ur.role_code AND g.permission IN ('compensation.import.review','compensation.import.approve')
  WHERE e.code = ANY(p_codes) AND hr.has_perm('compensation.import.propose')
$$;

-- Thêm: không review, không duyệt danh sách lương có chính mình
CREATE OR REPLACE FUNCTION hr.guard_change_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF (NEW.kind, NEW.target_employee_id, NEW.target_user_id, NEW.summary, NEW.payload, NEW.reason, NEW.requested_by, NEW.requested_at)
     IS DISTINCT FROM (OLD.kind, OLD.target_employee_id, OLD.target_user_id, OLD.summary, OLD.payload, OLD.reason, OLD.requested_by, OLD.requested_at)
  THEN RAISE insufficient_privilege USING MESSAGE = 'nội dung yêu cầu là bất biến'; END IF;
  IF current_user = 'hr_app' THEN
    IF (NEW.reviewed_by, NEW.reviewed_at, NEW.review_note) IS DISTINCT FROM (OLD.reviewed_by, OLD.reviewed_at, OLD.review_note) THEN
      IF OLD.reviewed_by IS NOT NULL OR NEW.status <> 'pending' OR NEW.reviewed_by IS DISTINCT FROM hr.me()
         OR NEW.target_employee_id = hr.my_employee_id() OR hr.can_review(NEW.kind, NEW.target_employee_id) IS NOT TRUE THEN
        RAISE insufficient_privilege USING MESSAGE = 'không được review'; END IF;
    ELSIF NEW.status = 'approved' AND OLD.reviewed_by IS NULL AND hr.needs_review(NEW.kind, NEW.target_employee_id) THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Chưa đúng bước: yêu cầu chưa được giám đốc nhân sự review.';
    END IF;
    IF NEW.kind = 'salary_import' AND NEW.status IN ('pending','approved') AND EXISTS (
      SELECT 1 FROM jsonb_array_elements(NEW.payload->'rows') x WHERE x->>'code' = split_part(hr.employee_label(hr.my_employee_id()), ' - ', 1)) THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Danh sách có lương của chính bạn. Hãy từ chối để người lập tách dòng đó ra trình riêng.';
    END IF;
  END IF;
  RETURN NEW;
END $$;

-- Ghi hồ sơ từ chính nội dung đã duyệt
CREATE FUNCTION hr.import_apply_employees(p_request bigint) RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['employee_import']); ids uuid[]; bad text; n int;
BEGIN
  CREATE TEMP TABLE import_rows ON COMMIT DROP AS SELECT gen_random_uuid() AS id, x.* FROM jsonb_to_recordset(r.payload->'rows') AS x(
    code text, full_name text, job_title text, unit_code text, hire_date date, manager_code text, work_email text, date_of_birth date, gender text,
    phone text, personal_email text, address text, national_id text, tax_code text, social_insurance_no text, bank_name text, bank_account text,
    contract_no text, contract_type text, contract_start date, contract_end date);
  SELECT string_agg(code, ', ') INTO bad FROM pg_temp.import_rows i WHERE NOT EXISTS (SELECT 1 FROM hr.org_units u
    WHERE u.code = i.unit_code AND u.id IN (SELECT hr.units_in_scope(r.requested_by, 'employee.create')));
  IF bad IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Đơn vị không có, hoặc người lập không còn quyền tạo nhân viên ở đó: ' || left(bad, 300); END IF;
  SELECT string_agg(i.code, ', ') INTO bad FROM pg_temp.import_rows i JOIN hr.employees e USING (code);
  IF bad IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Mã nhân viên đã có trong hệ thống: ' || left(bad, 300); END IF;

  INSERT INTO hr.employees(id, code, full_name, work_email, job_title, org_unit_id, hire_date)
    SELECT i.id, i.code, i.full_name, i.work_email, i.job_title, u.id, i.hire_date FROM pg_temp.import_rows i JOIN hr.org_units u ON u.code = i.unit_code;
  GET DIAGNOSTICS n = ROW_COUNT;
  UPDATE hr.employees e SET manager_id = m.id FROM pg_temp.import_rows i JOIN hr.employees m ON m.code = i.manager_code AND hr.is_working(m.id) WHERE e.id = i.id;
  SELECT string_agg(i.code, ', ') INTO bad FROM pg_temp.import_rows i JOIN hr.employees e USING (id) WHERE i.manager_code IS NOT NULL AND e.manager_id IS NULL;
  IF bad IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Quản lý không có hoặc đã nghỉ việc, ở dòng của: ' || left(bad, 300); END IF;
  SELECT array_agg(id) INTO ids FROM pg_temp.import_rows;
  IF hr.manager_loop(ids) THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Tuyến quản lý trong danh sách bị vòng lặp.'; END IF;

  INSERT INTO hr.employee_personal(employee_id, date_of_birth, gender, phone, personal_email, address)
    SELECT id, date_of_birth, gender, phone, personal_email, address FROM pg_temp.import_rows
    WHERE num_nonnulls(date_of_birth, gender, phone, personal_email, address) > 0;
  INSERT INTO hr.employee_identity(employee_id, national_id, tax_code, social_insurance_no, bank_name, bank_account)
    SELECT id, national_id, tax_code, social_insurance_no, bank_name, bank_account FROM pg_temp.import_rows
    WHERE num_nonnulls(national_id, tax_code, social_insurance_no, bank_name, bank_account) > 0;
  INSERT INTO hr.contracts(contract_no, employee_id, contract_type, start_date, end_date, created_by)
    SELECT contract_no, id, contract_type, contract_start, contract_end, r.requested_by FROM pg_temp.import_rows WHERE contract_no IS NOT NULL;
  DELETE FROM hr.import_drafts WHERE user_id = r.requested_by AND kind = r.kind;
  DROP TABLE pg_temp.import_rows;
  RETURN n;
END $$;

CREATE FUNCTION hr.import_apply_salaries(p_request bigint) RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['salary_import']); bad text; n int;
BEGIN
  IF r.reviewed_by IS NULL THEN RAISE insufficient_privilege USING MESSAGE = 'chưa được review'; END IF;
  -- Phạm vi dữ liệu của cả ba người phải phủ mọi nhân viên trong danh sách, và người đó vẫn đang làm việc
  SELECT string_agg(x->>'code', ', ') INTO bad FROM jsonb_array_elements(r.payload->'rows') x WHERE NOT EXISTS (
    SELECT 1 FROM hr.employees e WHERE e.code = x->>'code' AND hr.is_working(e.id) AND (x->>'effective_from')::date >= e.hire_date
      AND hr.employee_in_scope(r.requested_by, 'compensation.propose', e.id) AND hr.employee_in_scope(r.reviewed_by, 'compensation.review', e.id)
      AND hr.employee_in_scope(r.decided_by, 'compensation.approve', e.id));
  IF bad IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Không áp dụng được cho (đã nghỉ, hoặc ngoài phạm vi quyền): ' || left(bad, 300); END IF;
  SELECT string_agg(e.code, ', ') INTO bad FROM jsonb_array_elements(r.payload->'rows') x JOIN hr.employees e ON e.code = x->>'code'
    JOIN hr.compensation c ON c.employee_id = e.id AND c.effective_from = (x->>'effective_from')::date;
  IF bad IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Đã có mức lương cùng ngày hiệu lực: ' || left(bad, 300); END IF;
  INSERT INTO hr.compensation(employee_id, base_salary, allowance, position_allowance, grade, step, currency, effective_from, change_request_id)
    SELECT e.id, (x->>'base_salary')::numeric, (x->>'allowance')::numeric, (x->>'position_allowance')::numeric, x->>'grade', (x->>'step')::int, 'VND',
      (x->>'effective_from')::date, r.id FROM jsonb_array_elements(r.payload->'rows') x JOIN hr.employees e ON e.code = x->>'code';
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM hr.import_drafts WHERE user_id = r.requested_by AND kind = r.kind;
  RETURN n;
END $$;

-- Tài khoản tạo trước khi có hồ sơ (quản trị quyền, giám đốc nhân sự, tổng giám đốc lúc khởi đầu): gắn vào hồ sơ sau khi nhập.
-- Chỉ gắn được một lần, để không đổi được tài khoản sang hồ sơ của người khác.
CREATE FUNCTION hr.user_link_apply(p_request bigint) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['user_link']);
BEGIN
  IF EXISTS (SELECT 1 FROM hr.users WHERE employee_id = r.target_employee_id) THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Nhân viên này đã có tài khoản.'; END IF;
  UPDATE hr.users SET employee_id = r.target_employee_id WHERE id = r.target_user_id AND employee_id IS NULL;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Tài khoản đã gắn với một hồ sơ.'; END IF;
  INSERT INTO hr.user_roles(user_id, role_code) VALUES (r.target_user_id, 'EMPLOYEE') ON CONFLICT DO NOTHING;
END $$;

REVOKE ALL ON FUNCTION hr.next_employee_code(), hr.import_codes(text[]), hr.import_taken(text[],text[],text[]), hr.import_pay_deciders(text[]),
  hr.import_apply_employees(bigint), hr.import_apply_salaries(bigint), hr.user_link_apply(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.next_employee_code(), hr.import_codes(text[]), hr.import_taken(text[],text[],text[]), hr.import_pay_deciders(text[]),
  hr.import_apply_employees(bigint), hr.import_apply_salaries(bigint), hr.user_link_apply(bigint) TO hr_app;
