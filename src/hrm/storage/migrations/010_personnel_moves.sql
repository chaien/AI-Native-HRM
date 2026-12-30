-- CHẶNG 6: BIẾN ĐỘNG NHÂN SỰ.
-- Tăng lương/bậc, điều chuyển, bổ nhiệm và thang bậc lương: đề nghị -> giám đốc nhân sự review -> tổng giám đốc duyệt.
-- Điều chuyển, bổ nhiệm chỉ do quản lý TRỰC TIẾP trình; bổ nhiệm có 6 tháng thử thách.

-- ===== 1. Bước review cho yêu cầu thay đổi =====
INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('employee.transfer.review',true,'Review điều chuyển, bổ nhiệm trước khi trình tổng giám đốc'),
 ('employee.move.read',true,'Xem quyết định điều chuyển, bổ nhiệm'),
 ('compensation.review',true,'Review thay đổi lương trước khi trình tổng giám đốc'),
 ('payscale.read',false,'Xem thang bậc lương'),
 ('payscale.propose',false,'Đề nghị tạo, sửa thang bậc lương'),
 ('payscale.review',false,'Review thang bậc lương'),
 ('payscale.approve',false,'Phê duyệt thang bậc lương');
UPDATE hr.permissions SET description = 'Trình điều chuyển, bổ nhiệm, kết quả thử thách (chỉ với nhân viên do mình quản lý TRỰC TIẾP)' WHERE code = 'employee.transfer.propose';
UPDATE hr.permissions SET description = 'Phê duyệt điều chuyển, bổ nhiệm' WHERE code = 'employee.transfer.approve';

ALTER TABLE hr.change_kinds ADD COLUMN review_permission text REFERENCES hr.permissions(code),
  ADD COLUMN direct_manager_only boolean NOT NULL DEFAULT false;
UPDATE hr.change_kinds SET review_permission = 'compensation.review' WHERE kind = 'compensation_change';
UPDATE hr.change_kinds SET review_permission = 'employee.transfer.review', direct_manager_only = true WHERE kind = 'transfer';
INSERT INTO hr.change_kinds(kind, name, propose_permission, approve_permission, review_permission, direct_manager_only) VALUES
 ('appointment','Bổ nhiệm','employee.transfer.propose','employee.transfer.approve','employee.transfer.review',true),
 ('appointment_result','Kết quả thử thách bổ nhiệm','employee.transfer.propose','employee.transfer.approve','employee.transfer.review',true),
 ('pay_grade','Thang bậc lương','payscale.propose','payscale.approve','payscale.review',false);

DELETE FROM hr.role_grants WHERE (role_code, permission) IN
 (('HR_DIRECTOR','compensation.approve'), ('HR_DIRECTOR','employee.transfer.approve'), ('HR_STAFF','employee.transfer.propose'));
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['employee.move.read']),
 ('MANAGER','REPORTS',ARRAY['employee.move.read']),
 ('HR_STAFF','UNIT',ARRAY['employee.move.read']),
 ('CNB','COMPANY',ARRAY['employee.move.read','payscale.read','payscale.propose']),
 ('HR_DIRECTOR','COMPANY',ARRAY['employee.move.read','employee.transfer.review','compensation.review','payscale.read','payscale.review']),
 ('CEO','COMPANY',ARRAY['employee.move.read','employee.transfer.approve','compensation.read','compensation.approve','payscale.read','payscale.approve'])
) v(r,s,ps) CROSS JOIN unnest(ps) p JOIN hr.roles ON roles.code = v.r ON CONFLICT DO NOTHING;

ALTER TABLE hr.change_requests ADD COLUMN reviewed_by uuid REFERENCES hr.users(id), ADD COLUMN reviewed_at timestamptz, ADD COLUMN review_note text;
-- Tổng giám đốc trình với tư cách quản lý trực tiếp thì vẫn duyệt được, miễn là người khác đã review: luôn có ít nhất hai người
ALTER TABLE hr.change_requests DROP CONSTRAINT four_eyes;
ALTER TABLE hr.change_requests ADD CONSTRAINT four_eyes CHECK (status NOT IN ('approved','rejected') OR (decided_by IS NOT NULL
  AND (decided_by <> requested_by OR (status = 'approved' AND reviewed_by IS NOT NULL AND reviewed_by <> requested_by))));
ALTER TABLE hr.change_requests ADD CONSTRAINT change_reviewer_is_not_approver CHECK (status <> 'approved' OR decided_by <> reviewed_by);

CREATE OR REPLACE FUNCTION hr.can_propose(p_kind text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT hr.can(propose_permission, p_employee) AND (NOT direct_manager_only
    OR EXISTS (SELECT 1 FROM hr.employees WHERE id = p_employee AND manager_id = hr.my_employee_id()))
  FROM hr.change_kinds WHERE kind = p_kind
$$;
CREATE FUNCTION hr.can_review(p_kind text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT review_permission IS NOT NULL AND hr.can(review_permission, p_employee) FROM hr.change_kinds WHERE kind = p_kind $$;
-- Hồ sơ về chính người review (giám đốc nhân sự) mà không còn ai khác review được thì trình thẳng người duyệt
CREATE FUNCTION hr.needs_review(p_kind text, p_employee uuid) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE perm text; self uuid;
BEGIN
  SELECT review_permission INTO perm FROM hr.change_kinds WHERE kind = p_kind;
  IF perm IS NULL THEN RETURN false; END IF;
  -- Hầu hết nhân viên không có vai trò review: dừng sớm
  SELECT u.id INTO self FROM hr.users u JOIN hr.user_roles ur ON ur.user_id = u.id JOIN hr.role_grants g ON g.role_code = ur.role_code AND g.permission = perm
    WHERE u.employee_id = p_employee LIMIT 1;
  IF self IS NULL OR NOT hr.employee_in_scope(self, perm, p_employee) THEN RETURN true; END IF;
  RETURN EXISTS (SELECT 1 FROM (SELECT DISTINCT ur.user_id FROM hr.user_roles ur JOIN hr.role_grants g ON g.role_code = ur.role_code AND g.permission = perm) x
                 WHERE x.user_id <> self AND hr.employee_in_scope(x.user_id, perm, p_employee));
END $$;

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
  END IF;
  RETURN NEW;
END $$;

DROP POLICY r ON hr.change_requests; DROP POLICY i ON hr.change_requests; DROP POLICY u ON hr.change_requests;
-- Người được nói tới không đọc được đề nghị về mình, dù có quyền review hay duyệt
CREATE POLICY r ON hr.change_requests FOR SELECT USING (requested_by = hr.me()
  OR ((target_employee_id IS NULL OR target_employee_id IS DISTINCT FROM hr.my_employee_id()) AND (hr.can_decide(kind, target_employee_id) OR hr.can_review(kind, target_employee_id))));
CREATE POLICY i ON hr.change_requests FOR INSERT WITH CHECK (
  requested_by = hr.me() AND status = 'pending' AND reviewed_by IS NULL AND decided_by IS NULL AND hr.can_propose(kind, target_employee_id));
CREATE POLICY u ON hr.change_requests FOR UPDATE USING (status = 'pending') WITH CHECK (
  (requested_by = hr.me() AND status = 'cancelled')
  OR ((target_employee_id IS NULL OR target_employee_id IS DISTINCT FROM hr.my_employee_id()) AND target_user_id IS DISTINCT FROM hr.me() AND (
    (status = 'pending' AND reviewed_by = hr.me() AND hr.can_review(kind, target_employee_id))
    OR (status = 'approved' AND decided_by = hr.me() AND hr.can_decide(kind, target_employee_id))
    OR (status = 'rejected' AND decided_by = hr.me() AND (hr.can_decide(kind, target_employee_id)
        OR (reviewed_by IS NULL AND hr.can_review(kind, target_employee_id)))))));

-- ===== 2. Thang bậc lương (cấu hình được) và lương theo bậc =====
CREATE TABLE hr.pay_grades (
  grade text NOT NULL CHECK (grade ~ '^[A-Z0-9_-]{1,20}$'),
  effective_from date NOT NULL,
  name text NOT NULL,
  salaries numeric(18,2)[] NOT NULL CHECK (array_position(salaries, NULL) IS NULL AND 0 < ALL (salaries) AND cardinality(salaries) <= 30),  -- phần tử n = bậc n; rỗng = ngừng dùng
  change_request_id bigint NOT NULL REFERENCES hr.change_requests(id),
  PRIMARY KEY (grade, effective_from)
);
ALTER TABLE hr.compensation ADD COLUMN grade text, ADD COLUMN step int CHECK (step > 0),
  ADD COLUMN position_allowance numeric(18,2) NOT NULL DEFAULT 0,      -- đã nằm trong allowance
  ADD CONSTRAINT grade_with_step CHECK ((grade IS NULL) = (step IS NULL)),
  ADD CONSTRAINT position_allowance_within_allowance CHECK (position_allowance >= 0 AND position_allowance <= allowance);

-- Dòng lương và thang lương phải khớp đúng yêu cầu vừa được chính người này duyệt
CREATE FUNCTION hr.guard_approved_pay() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests; ok boolean;
BEGIN
  IF current_user <> 'hr_app' THEN RETURN NEW; END IF;
  SELECT * INTO r FROM hr.change_requests WHERE id = NEW.change_request_id AND status = 'approved' AND decided_by = hr.me();
  IF TG_TABLE_NAME = 'compensation' THEN
    ok := r.kind = 'compensation_change' AND r.target_employee_id = NEW.employee_id AND (r.payload->>'base_salary')::numeric = NEW.base_salary
      AND (r.payload->>'allowance')::numeric = NEW.allowance AND (r.payload->>'effective_from')::date = NEW.effective_from;
  ELSE
    ok := r.kind = 'pay_grade' AND r.payload->>'grade' = NEW.grade AND (r.payload->>'effective_from')::date = NEW.effective_from
      AND NEW.salaries = ARRAY(SELECT x::numeric FROM jsonb_array_elements_text(r.payload->'salaries') WITH ORDINALITY t(x, n) ORDER BY n);
  END IF;
  IF ok IS NOT TRUE THEN RAISE insufficient_privilege USING MESSAGE = 'không khớp yêu cầu đã duyệt'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE INSERT ON hr.compensation FOR EACH ROW EXECUTE FUNCTION hr.guard_approved_pay();
CREATE TRIGGER guard BEFORE INSERT ON hr.pay_grades FOR EACH ROW EXECUTE FUNCTION hr.guard_approved_pay();
ALTER TABLE hr.pay_grades ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.pay_grades FOR SELECT USING ((SELECT hr.has_perm('payscale.read')));
CREATE POLICY i ON hr.pay_grades FOR INSERT WITH CHECK (hr.has_perm('payscale.approve'));
GRANT SELECT, INSERT ON hr.pay_grades TO hr_app;

-- ===== 3. Quyết định điều chuyển, bổ nhiệm =====
-- scheduled -> done (điều chuyển) | trial (bổ nhiệm) -> confirmed | reverted; hoặc cancelled, error
CREATE TABLE hr.personnel_moves (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  change_request_id bigint NOT NULL UNIQUE REFERENCES hr.change_requests(id),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  kind text NOT NULL CHECK (kind IN ('transfer','appointment')),
  org_unit_id uuid REFERENCES hr.org_units(id),        -- NULL = giữ nguyên
  manager_id uuid REFERENCES hr.employees(id),
  job_title text,
  team uuid[] NOT NULL DEFAULT '{}',                    -- người sẽ báo cáo cho người được bổ nhiệm
  effective_from date NOT NULL,
  trial_end date,
  status text NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','done','trial','confirmed','reverted','cancelled','error')),
  previous jsonb,                                       -- vị trí trước đó, để khôi phục khi không đạt thử thách
  applied_at timestamptz,
  apply_error text,
  closed_at timestamptz,
  close_note text,                                      -- nhân viên xem được
  CHECK ((kind = 'appointment') = (trial_end IS NOT NULL))
);
CREATE INDEX ON hr.personnel_moves(employee_id);
CREATE INDEX personnel_moves_due ON hr.personnel_moves(effective_from) WHERE status = 'scheduled';
CREATE UNIQUE INDEX personnel_move_one_scheduled ON hr.personnel_moves(employee_id) WHERE status = 'scheduled';
CREATE UNIQUE INDEX personnel_move_one_trial ON hr.personnel_moves(employee_id) WHERE status = 'trial';
ALTER TABLE hr.personnel_moves ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.personnel_moves FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('employee.move.read')));
GRANT SELECT ON hr.personnel_moves TO hr_app;           -- chỉ các hàm bên dưới được ghi

-- Nơi nhận thường ngoài phạm vi của người trình: chỉ trả mã và tên của người đang làm việc
CREATE FUNCTION hr.move_find_employee(p_code text) RETURNS TABLE (id uuid, code text, label text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT e.id, e.code, hr.employee_label(e.id) FROM hr.employees e WHERE e.code = p_code AND hr.has_perm('employee.transfer.propose')
        AND (e.termination_date IS NULL OR e.termination_date >= current_date) $$;

CREATE FUNCTION hr.move_conflict(p_employee uuid, p_kind text, p_manager_only boolean) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT CASE
    WHEN EXISTS (SELECT 1 FROM hr.personnel_moves WHERE employee_id = p_employee AND status = 'scheduled')
      THEN 'Nhân viên đang có một quyết định khác chờ tới ngày hiệu lực.'
    WHEN NOT p_manager_only AND EXISTS (SELECT 1 FROM hr.personnel_moves WHERE employee_id = p_employee AND status = 'trial')
      THEN 'Nhân viên đang trong thời gian thử thách bổ nhiệm; chỉ đổi được quản lý trực tiếp cho tới khi có kết quả.'
    WHEN p_kind = 'appointment' AND EXISTS (SELECT 1 FROM hr.probations WHERE employee_id = p_employee AND status IN ('in_progress','submitted','reviewed'))
      THEN 'Nhân viên đang thử việc nên chưa bổ nhiệm được.' END
$$;
CREATE FUNCTION hr.manager_loop(p uuid[]) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  WITH RECURSIVE up AS (SELECT id AS start, manager_id AS id FROM hr.employees WHERE id = ANY(p)
    UNION SELECT up.start, e.manager_id FROM hr.employees e JOIN up ON e.id = up.id WHERE e.manager_id IS NOT NULL)
  SELECT EXISTS (SELECT 1 FROM up WHERE start = id)
$$;
CREATE FUNCTION hr.is_working(p uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.employees WHERE id = p AND (termination_date IS NULL OR termination_date >= current_date)) $$;

-- Áp dụng các quyết định đã tới ngày. Chạy khi bất kỳ ai mở phiên, nên không cần bộ lập lịch.
-- Mỗi quyết định một khối riêng: lỗi được ghi lại, không làm hỏng phiên của người đang đăng nhập.
CREATE FUNCTION hr.apply_due_moves() RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE m hr.personnel_moves; e hr.employees; prev jsonb;
BEGIN
  FOR m IN SELECT * FROM hr.personnel_moves WHERE status = 'scheduled' AND effective_from <= current_date ORDER BY effective_from, id FOR UPDATE SKIP LOCKED LOOP
    BEGIN
      SELECT * INTO e FROM hr.employees WHERE id = m.employee_id FOR UPDATE;
      IF NOT hr.is_working(e.id) THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Nhân viên đã nghỉ việc.'; END IF;
      IF m.manager_id IS NOT NULL AND NOT hr.is_working(m.manager_id) THEN
        RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Quản lý mới đã nghỉ việc.'; END IF;
      prev := jsonb_build_object('unit', e.org_unit_id, 'manager', e.manager_id, 'job_title', e.job_title, 'team',
        (SELECT coalesce(jsonb_object_agg(id, manager_id), '{}') FROM hr.employees WHERE id = ANY(m.team)));
      UPDATE hr.employees SET org_unit_id = coalesce(m.org_unit_id, org_unit_id), manager_id = coalesce(m.manager_id, manager_id),
        job_title = coalesce(m.job_title, job_title) WHERE id = e.id;
      UPDATE hr.employees SET manager_id = e.id WHERE id = ANY(m.team);
      IF hr.manager_loop(m.team || e.id) THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Tuyến quản lý bị vòng lặp.'; END IF;
      UPDATE hr.personnel_moves SET status = CASE m.kind WHEN 'appointment' THEN 'trial' ELSE 'done' END, previous = prev, applied_at = now() WHERE id = m.id;
    EXCEPTION WHEN OTHERS THEN
      UPDATE hr.personnel_moves SET status = 'error', apply_error = CASE SQLSTATE WHEN 'HR001' THEN SQLERRM ELSE 'Lỗi dữ liệu (' || SQLSTATE || ').' END WHERE id = m.id;
    END;
  END LOOP;
END $$;

CREATE FUNCTION hr.approved_by_me(p_request bigint, p_kinds text[]) RETURNS hr.change_requests
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests;
BEGIN
  SELECT * INTO r FROM hr.change_requests WHERE id = p_request AND status = 'approved' AND decided_by = hr.me() AND kind = ANY(p_kinds);
  IF NOT FOUND THEN RAISE insufficient_privilege USING MESSAGE = 'yêu cầu chưa được bạn duyệt'; END IF;
  RETURN r;
END $$;

-- Ghi quyết định từ chính nội dung đã duyệt; tới ngày thì áp dụng ngay
CREATE FUNCTION hr.move_record(p_request bigint) RETURNS TABLE (move_id bigint, move_status text, move_from date)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['transfer','appointment']); p jsonb := r.payload; d date; msg text; v_id bigint;
BEGIN
  d := coalesce((p->>'effective_from')::date, current_date);
  IF r.kind = 'appointment' THEN d := greatest(d, current_date); END IF;   -- duyệt trễ thì thử thách vẫn đủ 6 tháng
  msg := hr.move_conflict(r.target_employee_id, r.kind, NOT p ?| ARRAY['unit','job_title']);
  IF msg IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = msg; END IF;
  INSERT INTO hr.personnel_moves(change_request_id, employee_id, kind, org_unit_id, manager_id, job_title, team, effective_from, trial_end)
  VALUES (r.id, r.target_employee_id, r.kind, (SELECT id FROM hr.org_units WHERE code = p->>'unit'), (SELECT id FROM hr.employees WHERE code = p->>'manager'),
    p->>'job_title', ARRAY(SELECT e.id FROM hr.employees e WHERE p->'team' ? e.code), d,
    CASE r.kind WHEN 'appointment' THEN (d + interval '6 months')::date - 1 END) RETURNING id INTO v_id;
  PERFORM hr.apply_due_moves();
  SELECT apply_error INTO msg FROM hr.personnel_moves WHERE id = v_id;
  IF msg IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = msg; END IF;
  RETURN QUERY SELECT id, status, effective_from FROM hr.personnel_moves WHERE id = v_id;
END $$;

-- Kết thúc thử thách: đạt thì giữ vị trí; không đạt thì về vị trí cũ, đội cũ về quản lý cũ (đã nghỉ thì về quản lý cấp trên)
CREATE FUNCTION hr.move_finish_trial(p_request bigint) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r hr.change_requests := hr.approved_by_me(p_request, ARRAY['appointment_result']); m hr.personnel_moves; up uuid; pass boolean := r.payload->>'result' = 'confirm';
BEGIN
  SELECT * INTO m FROM hr.personnel_moves WHERE id = (r.payload->>'move_id')::bigint AND employee_id = r.target_employee_id AND status = 'trial' FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Thời gian thử thách này đã kết thúc.'; END IF;
  IF NOT pass THEN
    SELECT manager_id INTO up FROM hr.employees WHERE id = m.employee_id;
    UPDATE hr.employees e SET manager_id = CASE WHEN hr.is_working(t.old) THEN t.old ELSE up END
      FROM (SELECT key::uuid AS id, value::uuid AS old FROM jsonb_each_text(m.previous->'team')) t WHERE e.id = t.id AND e.manager_id = m.employee_id;
    -- Quản lý đã được đổi trong lúc thử thách thì giữ người mới
    UPDATE hr.employees SET org_unit_id = (m.previous->>'unit')::uuid, job_title = m.previous->>'job_title',
      manager_id = CASE WHEN manager_id IS NOT DISTINCT FROM coalesce(m.manager_id, (m.previous->>'manager')::uuid)
                         AND hr.is_working((m.previous->>'manager')::uuid) THEN (m.previous->>'manager')::uuid ELSE manager_id END
      WHERE id = m.employee_id;
    IF hr.manager_loop(ARRAY(SELECT jsonb_object_keys(m.previous->'team')::uuid) || m.employee_id) THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Khôi phục vị trí cũ làm tuyến quản lý bị vòng lặp; hãy đổi quản lý trước.'; END IF;
  END IF;
  UPDATE hr.personnel_moves SET status = CASE WHEN pass THEN 'confirmed' ELSE 'reverted' END, closed_at = now(), close_note = r.payload->>'feedback' WHERE id = m.id;
END $$;

-- Người duyệt rút lại quyết định chưa tới ngày hiệu lực
CREATE FUNCTION hr.move_cancel(p_id bigint, p_note text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  UPDATE hr.personnel_moves SET status = 'cancelled', closed_at = now(), close_note = p_note
    WHERE id = p_id AND status = 'scheduled' AND employee_id IS DISTINCT FROM hr.my_employee_id() AND hr.can('employee.transfer.approve', employee_id);
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Chỉ người duyệt huỷ được quyết định chưa tới ngày hiệu lực.'; END IF;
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
  PERFORM set_config('hr.user_id', u.id::text, true);
  RETURN QUERY SELECT u.id, u.username, u.display_name, u.employee_id;
END $$;

-- Đơn vị, quản lý, chức danh chỉ đổi qua quyết định đã duyệt: ứng dụng không còn ghi trực tiếp được
CREATE OR REPLACE FUNCTION hr.guard_employee_update() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF current_user = 'hr_app' THEN
    IF (NEW.org_unit_id, NEW.manager_id, NEW.job_title) IS DISTINCT FROM (OLD.org_unit_id, OLD.manager_id, OLD.job_title) THEN
      RAISE insufficient_privilege USING MESSAGE = 'đơn vị, quản lý, chức danh chỉ đổi qua quyết định điều chuyển hoặc bổ nhiệm'; END IF;
    IF (NEW.termination_date, NEW.termination_reason) IS DISTINCT FROM (OLD.termination_date, OLD.termination_reason)
       AND NOT hr.can('employee.terminate.approve', OLD.id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền duyệt nghỉ việc'; END IF;
    IF (NEW.full_name, NEW.work_email) IS DISTINCT FROM (OLD.full_name, OLD.work_email) AND NOT hr.can('employee.write', OLD.id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'thiếu quyền sửa hồ sơ'; END IF;
    IF (NEW.id, NEW.code, NEW.hire_date) IS DISTINCT FROM (OLD.id, OLD.code, OLD.hire_date) THEN
      RAISE insufficient_privilege USING MESSAGE = 'trường không được phép sửa'; END IF;
  END IF;
  RETURN NEW;
END $$;
DROP POLICY u ON hr.employees;
CREATE POLICY u ON hr.employees FOR UPDATE USING (hr.can('employee.write', id) OR hr.can('employee.terminate.approve', id)) WITH CHECK (true);

REVOKE ALL ON FUNCTION hr.can_review(text,uuid), hr.needs_review(text,uuid), hr.guard_approved_pay(), hr.move_find_employee(text),
  hr.move_conflict(uuid,text,boolean), hr.manager_loop(uuid[]), hr.is_working(uuid), hr.apply_due_moves(), hr.approved_by_me(bigint,text[]),
  hr.move_record(bigint), hr.move_finish_trial(bigint), hr.move_cancel(bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.can_review(text,uuid), hr.needs_review(text,uuid), hr.move_find_employee(text), hr.move_conflict(uuid,text,boolean),
  hr.move_record(bigint), hr.move_finish_trial(bigint), hr.move_cancel(bigint,text) TO hr_app;
