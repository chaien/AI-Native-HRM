-- CHẶNG 7: NGHỈ VIỆC.
-- Nhân viên nộp đơn -> quản lý trực tiếp xác nhận -> giám đốc nhân sự review -> tổng giám đốc duyệt -> bàn giao tài sản, công việc, công nợ.
-- Công ty cho nghỉ (hết hợp đồng, không đạt thử việc, thoả thuận): nhân sự đề nghị -> review -> duyệt.

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('resignation.submit',true,'Nộp đơn xin nghỉ việc của chính mình'),
 ('resignation.confirm',true,'Xác nhận đơn nghỉ việc (chỉ với nhân viên do mình quản lý TRỰC TIẾP)'),
 ('employee.terminate.review',true,'Review nghỉ việc trước khi trình tổng giám đốc'),
 ('offboarding.read',true,'Xem đơn nghỉ việc và tiến độ bàn giao'),
 ('offboarding.asset',true,'Xác nhận bàn giao tài sản'),
 ('offboarding.work',true,'Xác nhận bàn giao công việc'),
 ('offboarding.debt',true,'Xác nhận công nợ');
INSERT INTO hr.change_kinds(kind, name, propose_permission, approve_permission, review_permission, direct_manager_only) VALUES
 ('resignation','Đơn xin nghỉ việc','resignation.confirm','employee.terminate.approve','employee.terminate.review',true);
UPDATE hr.change_kinds SET review_permission = 'employee.terminate.review', name = 'Công ty cho nghỉ việc' WHERE kind = 'termination';
DELETE FROM hr.role_grants WHERE role_code = 'HR_DIRECTOR' AND permission = 'employee.terminate.approve';
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['resignation.submit','offboarding.read']),
 ('MANAGER','REPORTS',ARRAY['resignation.confirm','offboarding.read','offboarding.work']),
 ('HR_STAFF','UNIT',ARRAY['offboarding.read','offboarding.asset']),
 ('CNB','COMPANY',ARRAY['offboarding.read','offboarding.debt']),
 ('HR_DIRECTOR','COMPANY',ARRAY['offboarding.read','offboarding.asset','employee.terminate.review','employee.terminate.propose']),
 ('CEO','COMPANY',ARRAY['offboarding.read','employee.terminate.approve'])
) v(r,s,ps) CROSS JOIN unnest(ps) p JOIN hr.roles ON roles.code = v.r ON CONFLICT DO NOTHING;

CREATE TABLE hr.resignations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  last_day date NOT NULL,
  reason text NOT NULL,
  earliest_day date NOT NULL,              -- ngày sớm nhất nếu báo trước đủ theo luật
  status text NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted','confirmed','approved','rejected','withdrawn')),
  change_request_id bigint UNIQUE REFERENCES hr.change_requests(id),
  decision_note text,
  submitted_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX resignation_one_open ON hr.resignations(employee_id) WHERE status IN ('submitted','confirmed');
CREATE TABLE hr.offboardings (
  employee_id uuid PRIMARY KEY REFERENCES hr.employees(id),
  change_request_id bigint NOT NULL REFERENCES hr.change_requests(id),
  last_day date NOT NULL,
  successor_id uuid REFERENCES hr.employees(id),       -- tiếp nhận đội; trống = quản lý cấp trên
  team_moved_at timestamptz, team_error text
);
CREATE INDEX offboarding_team_due ON hr.offboardings(last_day) WHERE team_moved_at IS NULL;
CREATE TABLE hr.offboarding_items (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.offboardings(employee_id),
  category text NOT NULL CHECK (category IN ('asset','work','debt')),
  title text NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','issue')),
  amount numeric(18,2) CHECK (amount >= 0),            -- công nợ còn phải thu; chỉ ghi nhận, không tự trừ lương
  note text,
  updated_by uuid, updated_at timestamptz
);
CREATE INDEX ON hr.offboarding_items(employee_id);

ALTER TABLE hr.resignations ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.offboardings ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.offboarding_items ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.resignations FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('offboarding.read')));
CREATE POLICY r ON hr.offboardings FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('offboarding.read')));
CREATE POLICY r ON hr.offboarding_items FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('offboarding.read')));
GRANT SELECT ON hr.resignations, hr.offboardings, hr.offboarding_items TO hr_app;   -- chỉ các hàm bên dưới được ghi

-- Ngày làm việc cuối sớm nhất theo Điều 35 Bộ luật Lao động 2019: 45 ngày / 30 ngày / 3 ngày làm việc; thử việc không cần báo trước
CREATE FUNCTION hr.notice_earliest(p_employee uuid, p_from date) RETURNS date
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.contracts; d date := p_from;
BEGIN
  SELECT * INTO c FROM hr.contracts WHERE employee_id = p_employee AND start_date <= p_from ORDER BY start_date DESC LIMIT 1;
  IF c.contract_type = 'probation' THEN RETURN p_from; END IF;
  IF c.contract_type = 'fixed_term' THEN
    IF c.end_date + 1 >= c.start_date + interval '12 months' THEN RETURN p_from + 30; END IF;
    WHILE d < p_from + 30 AND hr.count_working_days(p_employee, p_from + 1, d) < 3 LOOP d := d + 1; END LOOP;
    RETURN d;
  END IF;
  RETURN p_from + 45;                      -- không xác định thời hạn, hoặc chưa có hợp đồng trên hệ thống
END $$;

CREATE FUNCTION hr.resignation_submit(p_last_day date, p_reason text) RETURNS hr.resignations
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.resignations; e hr.employees;
BEGIN
  IF NOT hr.has_perm('resignation.submit') THEN RAISE insufficient_privilege; END IF;
  SELECT * INTO e FROM hr.employees WHERE id = hr.my_employee_id() FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Tài khoản của bạn không gắn với hồ sơ nhân viên.'; END IF;
  IF p_last_day < current_date THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Ngày làm việc cuối không được trước hôm nay.'; END IF;
  IF e.termination_date IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Việc nghỉ của bạn đã được duyệt.'; END IF;
  IF EXISTS (SELECT 1 FROM hr.resignations WHERE employee_id = e.id AND status IN ('submitted','confirmed')) THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Bạn đã có đơn nghỉ việc đang xử lý; rút đơn đó trước nếu muốn nộp lại.'; END IF;
  INSERT INTO hr.resignations(employee_id, last_day, reason, earliest_day)
    VALUES (e.id, p_last_day, p_reason, hr.notice_earliest(e.id, current_date)) RETURNING * INTO r;
  RETURN r;
END $$;

-- Nhân viên rút đơn khi tổng giám đốc chưa duyệt; bước xác nhận của quản lý (nếu có) bị huỷ theo
CREATE FUNCTION hr.resignation_withdraw() RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.resignations;
BEGIN
  SELECT * INTO r FROM hr.resignations WHERE employee_id = hr.my_employee_id() AND status IN ('submitted','confirmed');
  -- Khoá yêu cầu trước để không đụng với người đang duyệt
  PERFORM 1 FROM hr.change_requests WHERE id = r.change_request_id FOR UPDATE;
  SELECT * INTO r FROM hr.resignations WHERE id = r.id AND status IN ('submitted','confirmed') FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Bạn không có đơn nghỉ việc nào rút được.'; END IF;
  UPDATE hr.resignations SET status = 'withdrawn' WHERE id = r.id;
  UPDATE hr.change_requests SET status = 'cancelled' WHERE id = r.change_request_id AND status = 'pending';
  RETURN r.id;
END $$;

-- Quản lý xác nhận = tạo yêu cầu 'resignation'; nối hai bản ghi và giữ trạng thái đơn khớp với yêu cầu
CREATE FUNCTION hr.resignation_link() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  IF NEW.kind <> 'resignation' THEN RETURN NEW; END IF;
  IF TG_OP = 'INSERT' THEN
    UPDATE hr.resignations SET status = 'confirmed', change_request_id = NEW.id WHERE id = (NEW.payload->>'resignation_id')::bigint
      AND employee_id = NEW.target_employee_id AND status = 'submitted' AND last_day = (NEW.payload->>'last_day')::date;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Không có đơn nghỉ việc nào chờ xác nhận.'; END IF;
  ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
    -- Quản lý rút xác nhận thì đơn quay lại chờ xác nhận
    UPDATE hr.resignations SET status = CASE NEW.status WHEN 'cancelled' THEN 'submitted' ELSE NEW.status END,
      change_request_id = CASE NEW.status WHEN 'cancelled' THEN NULL ELSE NEW.id END, decision_note = NEW.decision_note
      WHERE change_request_id = NEW.id AND status = 'confirmed';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER resignation_link AFTER INSERT OR UPDATE ON hr.change_requests FOR EACH ROW EXECUTE FUNCTION hr.resignation_link();

-- Ghi ngày nghỉ và mở bàn giao từ chính nội dung đã duyệt
CREATE FUNCTION hr.exit_record(p_request bigint) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['resignation','termination']); d date := (r.payload->>'last_day')::date; v_reason text := r.reason;
BEGIN
  IF r.kind = 'resignation' THEN SELECT reason INTO v_reason FROM hr.resignations WHERE change_request_id = r.id; END IF;
  UPDATE hr.employees SET termination_date = d, termination_reason = v_reason WHERE id = r.target_employee_id;
  UPDATE hr.resignations SET status = 'withdrawn', decision_note = 'Thay bằng quyết định cho nghỉ việc' WHERE employee_id = r.target_employee_id AND status = 'submitted';
  INSERT INTO hr.offboardings(employee_id, change_request_id, last_day, successor_id)
    VALUES (r.target_employee_id, r.id, d, (SELECT id FROM hr.employees WHERE code = r.payload->>'successor'))
    ON CONFLICT (employee_id) DO UPDATE SET change_request_id = excluded.change_request_id, last_day = excluded.last_day,
      successor_id = coalesce(excluded.successor_id, offboardings.successor_id), team_moved_at = NULL, team_error = NULL;
  INSERT INTO hr.offboarding_items(employee_id, category, title)
    SELECT r.target_employee_id, c, t FROM (VALUES ('asset','Thu hồi tài sản công ty'), ('work','Bàn giao công việc, tài liệu'), ('debt','Đối chiếu công nợ, tạm ứng')) v(c,t)
    WHERE NOT EXISTS (SELECT 1 FROM hr.offboarding_items WHERE employee_id = r.target_employee_id);
  -- Quyết định điều chuyển còn chờ của người nghỉ không còn ý nghĩa nếu hiệu lực sau ngày nghỉ
  UPDATE hr.personnel_moves SET status = 'cancelled', closed_at = now(), close_note = 'Nhân viên nghỉ việc' WHERE employee_id = r.target_employee_id AND status = 'scheduled' AND effective_from > d;
END $$;

-- Ai được xác nhận mục này: đúng quyền theo loại, không phải chính người nghỉ; công việc thì phải là quản lý trực tiếp
CREATE FUNCTION hr.can_offboard(p_category text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT p_employee IS DISTINCT FROM hr.my_employee_id() AND hr.can('offboarding.' || p_category, p_employee)
    AND (p_category <> 'work' OR EXISTS (SELECT 1 FROM hr.employees WHERE id = p_employee AND manager_id = hr.my_employee_id()))
$$;
CREATE FUNCTION hr.offboarding_item_save(p_id bigint, p_employee uuid, p_category text, p_title text, p_status text, p_amount numeric, p_note text) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE i hr.offboarding_items; v_id bigint;
BEGIN
  IF p_id IS NULL THEN
    IF hr.can_offboard(p_category, p_employee) IS NOT TRUE THEN RAISE insufficient_privilege; END IF;
    INSERT INTO hr.offboarding_items(employee_id, category, title) VALUES (p_employee, p_category, p_title) RETURNING id INTO v_id;
    RETURN v_id;
  END IF;
  SELECT * INTO i FROM hr.offboarding_items WHERE id = p_id FOR UPDATE;
  IF i.id IS NULL OR hr.can_offboard(i.category, i.employee_id) IS NOT TRUE THEN RAISE insufficient_privilege; END IF;
  IF p_amount IS NOT NULL AND i.category <> 'debt' THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Số tiền chỉ dùng cho mục công nợ.'; END IF;
  IF p_status = 'done' AND coalesce(p_amount, 0) > 0 THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Còn công nợ thì ghi là issue, chưa thể xác nhận xong.'; END IF;
  UPDATE hr.offboarding_items SET status = p_status, amount = p_amount, note = p_note, updated_by = hr.me(), updated_at = now() WHERE id = p_id;
  RETURN p_id;
END $$;

-- Sau ngày làm việc cuối, đội của người nghỉ chuyển cho người tiếp nhận, để không ai bị thiếu quản lý
CREATE FUNCTION hr.apply_due_exits() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE o hr.offboardings; boss uuid; heir uuid;
BEGIN
  FOR o IN SELECT * FROM hr.offboardings WHERE team_moved_at IS NULL AND last_day < current_date ORDER BY last_day FOR UPDATE SKIP LOCKED LOOP
    BEGIN
      SELECT manager_id INTO boss FROM hr.employees WHERE id = o.employee_id;
      heir := CASE WHEN o.successor_id IS NOT NULL AND hr.is_working(o.successor_id) THEN o.successor_id ELSE boss END;
      IF heir IS NOT NULL THEN
        UPDATE hr.employees SET manager_id = CASE WHEN id = heir THEN boss ELSE heir END WHERE manager_id = o.employee_id AND hr.is_working(id);
        IF hr.manager_loop(ARRAY[heir]) THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Người tiếp nhận tạo vòng lặp quản lý.'; END IF;
      END IF;
      UPDATE hr.offboardings SET team_moved_at = now() WHERE employee_id = o.employee_id;
    EXCEPTION WHEN OTHERS THEN
      UPDATE hr.offboardings SET team_moved_at = now(), team_error = CASE SQLSTATE WHEN 'HR001' THEN SQLERRM ELSE 'Lỗi dữ liệu (' || SQLSTATE || ').' END WHERE employee_id = o.employee_id;
    END;
  END LOOP;
END $$;

CREATE OR REPLACE FUNCTION hr.begin_session(p_external_id text)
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
  PERFORM hr.apply_due_moves();
  PERFORM hr.apply_due_exits();
  PERFORM set_config('hr.user_id', u.id::text, true);
  RETURN QUERY SELECT u.id, u.username, u.display_name, u.employee_id;
END $$;

-- Ngày nghỉ việc cũng chỉ đổi qua quyết định đã duyệt
CREATE OR REPLACE FUNCTION hr.guard_employee_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF current_user = 'hr_app' THEN
    IF (NEW.org_unit_id, NEW.manager_id, NEW.job_title, NEW.termination_date, NEW.termination_reason)
       IS DISTINCT FROM (OLD.org_unit_id, OLD.manager_id, OLD.job_title, OLD.termination_date, OLD.termination_reason) THEN
      RAISE insufficient_privilege USING MESSAGE = 'vị trí và ngày nghỉ việc chỉ đổi qua quyết định đã duyệt'; END IF;
    IF (NEW.id, NEW.code, NEW.hire_date) IS DISTINCT FROM (OLD.id, OLD.code, OLD.hire_date) THEN
      RAISE insufficient_privilege USING MESSAGE = 'trường không được phép sửa'; END IF;
  END IF;
  RETURN NEW;
END $$;
DROP POLICY u ON hr.employees;
CREATE POLICY u ON hr.employees FOR UPDATE USING (hr.can('employee.write', id)) WITH CHECK (true);

REVOKE ALL ON FUNCTION hr.notice_earliest(uuid,date), hr.resignation_submit(date,text), hr.resignation_withdraw(), hr.resignation_link(), hr.exit_record(bigint),
  hr.can_offboard(text,uuid), hr.offboarding_item_save(bigint,uuid,text,text,text,numeric,text), hr.apply_due_exits() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.resignation_submit(date,text), hr.resignation_withdraw(), hr.exit_record(bigint),
  hr.can_offboard(text,uuid), hr.offboarding_item_save(bigint,uuid,text,text,text,numeric,text) TO hr_app;
