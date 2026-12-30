-- CHẶNG 3: CHẤM CÔNG VÀ LÀM THÊM GIỜ.
-- Giờ tính theo múi giờ của phiên kết nối (HR_TIMEZONE, mặc định Asia/Ho_Chi_Minh).

CREATE TABLE hr.shifts (
  code text PRIMARY KEY,
  name text NOT NULL,
  start_time time NOT NULL,
  end_time time NOT NULL,             -- <= start_time nghĩa là kết thúc hôm sau
  break_start time,
  break_end time,
  work_days int[] NOT NULL CHECK (work_days <@ ARRAY[1,2,3,4,5,6,7] AND cardinality(work_days) > 0),  -- 1 = thứ hai
  is_default boolean NOT NULL DEFAULT false,
  CHECK (start_time <> end_time),
  CHECK ((break_start IS NULL) = (break_end IS NULL))
);
CREATE UNIQUE INDEX shift_one_default ON hr.shifts(is_default) WHERE is_default;
INSERT INTO hr.shifts VALUES ('HC','Ca hành chính','08:00','17:00','12:00','13:00','{1,2,3,4,5}',true);

-- Chỉ ghi người KHÔNG theo ca mặc định
CREATE TABLE hr.shift_assignments (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  shift_code text NOT NULL REFERENCES hr.shifts(code),
  valid_from date NOT NULL,
  valid_to date,
  assigned_by uuid NOT NULL,
  CONSTRAINT shift_no_overlap EXCLUDE USING gist (employee_id WITH =, daterange(valid_from, valid_to, '[]') WITH &&)
);

-- ===== ETL =====
CREATE TABLE hr.etl_runs (
  id uuid PRIMARY KEY,
  source text NOT NULL,
  from_date date NOT NULL,
  to_date date NOT NULL,
  extracted int NOT NULL,
  loaded int NOT NULL,
  duplicates int NOT NULL,
  unmatched int NOT NULL,
  unmatched_badges text[] NOT NULL,   -- mẫu tối đa 20 mã
  started_by uuid NOT NULL,
  finished_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX ON hr.etl_runs(from_date, to_date);

-- Dữ liệu gốc từ máy chấm công: chỉ thêm, không sửa, không xoá
CREATE TABLE hr.attendance_punches (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source text NOT NULL,
  source_ref text NOT NULL,           -- khoá của hệ thống nguồn: chạy lại không bị trùng
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  punched_at timestamptz NOT NULL,
  run_id uuid NOT NULL REFERENCES hr.etl_runs(id) DEFERRABLE INITIALLY DEFERRED,
  UNIQUE (source, source_ref)
);
CREATE INDEX ON hr.attendance_punches(employee_id, punched_at);

CREATE TABLE hr.attendance_corrections (
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  work_date date NOT NULL,
  check_in timestamptz,
  check_out timestamptz,
  change_request_id bigint NOT NULL REFERENCES hr.change_requests(id),
  PRIMARY KEY (employee_id, work_date),
  CHECK (check_in IS NOT NULL OR check_out IS NOT NULL),
  CHECK (check_out > check_in)
);
CREATE INDEX ON hr.leave_requests(employee_id);

-- ===== Làm thêm giờ: quản lý trực tiếp TRÌNH -> giám đốc nhân sự REVIEW -> tổng giám đốc DUYỆT =====
CREATE TABLE hr.overtime_requests (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  work_date date NOT NULL,
  start_at timestamptz NOT NULL,
  end_at timestamptz NOT NULL,
  reason text NOT NULL,
  status text NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted','reviewed','approved','rejected','cancelled')),
  submitted_by uuid NOT NULL,
  submitted_at timestamptz NOT NULL DEFAULT now(),
  reviewed_by uuid, reviewed_at timestamptz, review_note text,
  approved_by uuid, approved_at timestamptz, approval_note text,   -- người ra quyết định cuối (duyệt hoặc từ chối)
  CHECK (end_at > start_at AND end_at <= start_at + interval '12 hours'),
  CHECK (status <> 'approved' OR (reviewed_by IS NOT NULL AND approved_by IS NOT NULL)),
  CONSTRAINT ot_reviewer_is_not_approver CHECK (approved_by <> reviewed_by)
);
CREATE INDEX ON hr.overtime_requests(status);
CREATE TABLE hr.overtime_employees (
  request_id bigint NOT NULL REFERENCES hr.overtime_requests(id),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  during tstzrange NOT NULL,          -- trigger điền từ yêu cầu
  active boolean NOT NULL DEFAULT true,
  PRIMARY KEY (request_id, employee_id),
  CONSTRAINT overtime_no_overlap EXCLUDE USING gist (employee_id WITH =, during WITH &&) WHERE (active)
);

-- ===== Quyền =====
INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('attendance.read',true,'Xem công'),
 ('attendance.manage',true,'Phân ca cho nhân viên'),
 ('attendance.shift',false,'Tạo ca làm việc đặc biệt'),
 ('attendance.import',false,'Chạy và theo dõi đồng bộ dữ liệu chấm công'),
 ('attendance.correct.propose',true,'Đề nghị bổ sung giờ vào/ra'),
 ('attendance.correct.approve',true,'Duyệt bổ sung giờ vào/ra'),
 ('overtime.read',true,'Xem yêu cầu làm thêm giờ'),
 ('overtime.submit',true,'Trình làm thêm giờ (chỉ cho nhân viên do mình quản lý TRỰC TIẾP)'),
 ('overtime.review',true,'Review yêu cầu làm thêm giờ'),
 ('overtime.approve',true,'Duyệt yêu cầu làm thêm giờ');
INSERT INTO hr.change_kinds VALUES
 ('attendance_correction','Bổ sung giờ vào/ra','attendance.correct.propose','attendance.correct.approve');
INSERT INTO hr.roles VALUES ('ETL_SERVICE','Dịch vụ đồng bộ chấm công','Tài khoản máy chạy ETL theo lịch; chỉ nạp dữ liệu, không đọc được hồ sơ');
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['attendance.read','attendance.correct.propose','overtime.read']),
 ('MANAGER','REPORTS',ARRAY['attendance.read','attendance.correct.approve','overtime.read','overtime.submit']),
 ('HR_STAFF','UNIT',ARRAY['attendance.read','attendance.manage','overtime.read']),
 ('CNB','COMPANY',ARRAY['attendance.read','attendance.manage','attendance.shift','attendance.import','overtime.read']),
 ('HR_DIRECTOR','COMPANY',ARRAY['attendance.read','attendance.manage','attendance.shift','attendance.import','attendance.correct.approve',
   'overtime.read','overtime.review']),
 ('CEO','COMPANY',ARRAY['attendance.read','overtime.read','overtime.approve']),
 ('ETL_SERVICE','COMPANY',ARRAY['attendance.import'])) v(r,s,ps) CROSS JOIN unnest(ps) p JOIN hr.roles ON roles.code = v.r;

-- ===== Tính công =====
-- Khung ca của từng người từng ngày (nội bộ, không cấp cho ứng dụng)
CREATE FUNCTION hr.shift_windows(p_employees uuid[], p_from date, p_to date)
RETURNS TABLE (employee_id uuid, day date, shift_code text, s_start timestamptz, s_end timestamptz, b_start timestamptz, b_end timestamptz,
               scheduled boolean, holiday boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT e.id, d.day, s.code, (d.day + s.start_time)::timestamptz,
    (d.day + s.end_time + CASE WHEN s.end_time <= s.start_time THEN interval '1 day' ELSE interval '0' END)::timestamptz,
    (d.day + s.break_start + CASE WHEN s.break_start < s.start_time THEN interval '1 day' ELSE interval '0' END)::timestamptz,
    (d.day + s.break_end + CASE WHEN s.break_end <= s.start_time THEN interval '1 day' ELSE interval '0' END)::timestamptz,
    extract(isodow FROM d.day)::int = ANY(s.work_days), h.day IS NOT NULL
  FROM unnest(p_employees) e(id)
  CROSS JOIN (SELECT g::date AS day FROM generate_series(p_from::timestamp, p_to::timestamp, interval '1 day') g) d
  LEFT JOIN hr.shift_assignments a ON a.employee_id = e.id AND a.valid_from <= d.day AND (a.valid_to IS NULL OR a.valid_to >= d.day)
  JOIN hr.shifts s ON CASE WHEN a.shift_code IS NULL THEN s.is_default ELSE s.code = a.shift_code END
  LEFT JOIN hr.holidays h ON h.day = d.day
$$;

CREATE FUNCTION hr.minutes_overlap(a1 timestamptz, a2 timestamptz, b1 timestamptz, b2 timestamptz) RETURNS int
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $$ SELECT coalesce(greatest(0, floor(extract(epoch FROM least(a2, b2) - greatest(a1, b1)) / 60)), 0)::int
      WHERE a1 IS NOT NULL AND a2 IS NOT NULL AND b1 IS NOT NULL AND b2 IS NOT NULL
      UNION ALL SELECT 0 LIMIT 1 $$;

-- Bảng công, chỉ gồm nhân viên trong phạm vi attendance.read của người gọi.
-- Nghỉ phép chỉ hiện là "leave", không lộ loại nghỉ.
CREATE FUNCTION hr.attendance_days(p_employees uuid[], p_from date, p_to date)
RETURNS TABLE (employee_id uuid, day date, shift_code text, status text, check_in timestamptz, check_out timestamptz, corrected boolean,
               late_minutes int, early_minutes int, worked_minutes int, overtime_minutes int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  WITH emp AS MATERIALIZED (
    SELECT e.id, e.hire_date, e.termination_date FROM hr.employees e
    WHERE e.id IN (SELECT hr.visible_employees('attendance.read')) AND (p_employees IS NULL OR e.id = ANY(p_employees))),
  sw AS (
    -- Lấy dư một ngày hai đầu để biết ranh giới giữa hai ca liền nhau
    SELECT w.*, lag(w.s_end) OVER (PARTITION BY w.employee_id ORDER BY w.day) AS prev_end
    FROM hr.shift_windows(ARRAY(SELECT id FROM emp), p_from - 1, p_to + 1) w),
  bounds AS (
    -- Lần chấm thuộc về ca nào: từ 4 giờ trước ca, hoặc từ giữa hai ca nếu chúng sát nhau
    SELECT sw.*, greatest(s_start - interval '4 hours', prev_end + (s_start - prev_end) / 2) AS w_start FROM sw),
  days AS (
    SELECT * FROM (SELECT b.*, lead(w_start) OVER (PARTITION BY b.employee_id ORDER BY b.day) AS w_end FROM bounds b) x
    WHERE x.day BETWEEN p_from AND p_to),
  coverage AS MATERIALIZED (
    SELECT g::date AS day, max(r.finished_at) AS synced_at FROM hr.etl_runs r,
      generate_series(greatest(r.from_date, p_from)::timestamp, least(r.to_date, p_to)::timestamp, interval '1 day') g GROUP BY 1),
  t AS (
    SELECT d.*, c.employee_id IS NOT NULL AS corrected, cov.synced_at,
      coalesce(c.check_in, p.first_at) AS t_in,
      nullif(coalesce(c.check_out, p.last_at), coalesce(c.check_in, p.first_at)) AS t_out,
      EXISTS (SELECT 1 FROM hr.leave_requests l WHERE l.employee_id = d.employee_id AND l.status = 'approved'
              AND d.day BETWEEN l.start_date AND l.end_date) AS on_leave
    FROM days d JOIN emp ON emp.id = d.employee_id AND d.day >= emp.hire_date AND (emp.termination_date IS NULL OR d.day <= emp.termination_date)
    -- LATERAL: tra chỉ mục theo từng người-ngày, không phụ thuộc số năm dữ liệu đã tích luỹ
    CROSS JOIN LATERAL (SELECT min(x.punched_at) AS first_at, max(x.punched_at) AS last_at FROM hr.attendance_punches x
      WHERE x.employee_id = d.employee_id AND x.punched_at >= d.w_start AND x.punched_at < d.w_end) p
    LEFT JOIN hr.attendance_corrections c ON c.employee_id = d.employee_id AND c.work_date = d.day
    LEFT JOIN coverage cov ON cov.day = d.day),
  st AS (
    SELECT t.*, CASE
      WHEN NOT scheduled THEN 'day_off' WHEN holiday THEN 'holiday' WHEN on_leave THEN 'leave'
      WHEN now() < s_end THEN 'pending'
      WHEN t_in IS NOT NULL AND t_out > t_in THEN CASE WHEN t_in >= s_start + interval '1 minute' OR t_out < s_end THEN 'late_or_early' ELSE 'ok' END
      WHEN synced_at IS NULL OR synced_at < s_end THEN 'no_data'
      WHEN t_in IS NULL AND t_out IS NULL THEN 'absent' ELSE 'missing_punch' END AS status
    FROM t)
  SELECT st.employee_id, st.day, st.shift_code, st.status, t_in, t_out, st.corrected,
    CASE WHEN st.status = 'late_or_early' THEN hr.minutes_overlap(s_start, t_in, s_start, s_end) ELSE 0 END,
    CASE WHEN st.status = 'late_or_early' THEN hr.minutes_overlap(t_out, s_end, s_start, s_end) ELSE 0 END,
    CASE WHEN st.status IN ('ok','late_or_early')
      THEN hr.minutes_overlap(t_in, t_out, s_start, s_end) - hr.minutes_overlap(greatest(t_in, s_start), least(t_out, s_end), b_start, b_end) ELSE 0 END,
    -- Chỉ công nhận phần vừa được duyệt vừa thực sự có mặt
    coalesce((SELECT sum(hr.minutes_overlap(t_in, t_out, o.start_at, o.end_at)) FROM hr.overtime_employees oe
              JOIN hr.overtime_requests o ON o.id = oe.request_id AND o.status = 'approved' AND o.work_date = st.day
              WHERE oe.employee_id = st.employee_id), 0)::int
  FROM st
$$;

-- Số ngày làm việc theo ca (nghỉ phép dùng thay cho cách tính cố định thứ hai - thứ sáu)
CREATE FUNCTION hr.count_working_days(p_employee uuid, p_from date, p_to date) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT count(*)::int FROM hr.shift_windows(ARRAY[p_employee], p_from, p_to) WHERE scheduled AND NOT holiday $$;
CREATE FUNCTION hr.overlaps_shift(p_employee uuid, p_start timestamptz, p_end timestamptz) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.shift_windows(ARRAY[p_employee], p_start::date - 1, p_end::date) w
        WHERE scheduled AND NOT holiday AND w.s_start < p_end AND w.s_end > p_start) $$;

-- ===== ETL: ánh xạ mã chấm công, không mở quyền đọc hồ sơ =====
CREATE FUNCTION hr.etl_resolve(p_badges text[]) RETURNS TABLE (badge text, employee_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT code, id FROM hr.employees WHERE code = ANY(p_badges) AND hr.has_perm('attendance.import') $$;
CREATE FUNCTION hr.etl_roster(p_day date) RETURNS TABLE (badge text, s_start timestamptz, s_end timestamptz, working boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT e.code, w.s_start, w.s_end, w.scheduled AND NOT w.holiday
  FROM hr.shift_windows(ARRAY(SELECT id FROM hr.employees WHERE hire_date <= p_day AND (termination_date IS NULL OR termination_date >= p_day)
                              AND hr.has_perm('attendance.import')), p_day, p_day) w
  JOIN hr.employees e ON e.id = w.employee_id ORDER BY e.code
$$;

-- ===== Làm thêm: quyền theo bước =====
-- Phải đúng với MỌI nhân viên trong yêu cầu; không ai xử lý yêu cầu có tên mình
CREATE FUNCTION hr.can_overtime_employee(p_step text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT p_employee IS DISTINCT FROM hr.my_employee_id() AND hr.can('overtime.' || p_step, p_employee)
    AND (p_step <> 'submit' OR EXISTS (SELECT 1 FROM hr.employees WHERE id = p_employee AND manager_id = hr.my_employee_id()))
$$;
CREATE FUNCTION hr.can_overtime(p_step text, p_request bigint) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT coalesce(bool_and(hr.can_overtime_employee(p_step, employee_id)), false) FROM hr.overtime_employees WHERE request_id = p_request $$;

CREATE FUNCTION hr.fill_overtime_employee() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  SELECT tstzrange(start_at, end_at) INTO NEW.during FROM hr.overtime_requests
   WHERE id = NEW.request_id AND status = 'submitted' AND submitted_by = hr.me();
  IF NOT FOUND THEN RAISE insufficient_privilege USING MESSAGE = 'chỉ thêm người vào yêu cầu của mình, trước khi review'; END IF;
  NEW.active := true;
  RETURN NEW;
END $$;
CREATE TRIGGER fill BEFORE INSERT ON hr.overtime_employees FOR EACH ROW EXECUTE FUNCTION hr.fill_overtime_employee();

CREATE FUNCTION hr.guard_overtime() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE ok boolean; same_review boolean; same_approval boolean;
BEGIN
  IF current_user <> 'hr_app' THEN RETURN NEW; END IF;
  same_review := (NEW.reviewed_by, NEW.reviewed_at, NEW.review_note) IS NOT DISTINCT FROM (OLD.reviewed_by, OLD.reviewed_at, OLD.review_note);
  same_approval := (NEW.approved_by, NEW.approved_at, NEW.approval_note) IS NOT DISTINCT FROM (OLD.approved_by, OLD.approved_at, OLD.approval_note);
  ok := CASE
    WHEN OLD.status = 'submitted' AND NEW.status IN ('reviewed','rejected')
      THEN NEW.reviewed_by = hr.me() AND same_approval AND hr.can_overtime('review', OLD.id)
    WHEN OLD.status = 'reviewed' AND NEW.status IN ('approved','rejected')
      THEN NEW.approved_by = hr.me() AND same_review AND hr.can_overtime('approve', OLD.id)
    WHEN NEW.status = 'cancelled' AND (OLD.status IN ('submitted','reviewed') OR (OLD.status = 'approved' AND OLD.start_at > now()))
      THEN OLD.submitted_by = hr.me() AND same_review AND same_approval
    ELSE false END;
  IF ok IS NOT TRUE THEN RAISE insufficient_privilege USING MESSAGE = 'sai bước quy trình làm thêm giờ'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.overtime_requests FOR EACH ROW EXECUTE FUNCTION hr.guard_overtime();

CREATE FUNCTION hr.release_overtime() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  UPDATE hr.overtime_employees SET active = false WHERE request_id = NEW.id;
  RETURN NULL;
END $$;
CREATE TRIGGER release AFTER UPDATE ON hr.overtime_requests FOR EACH ROW WHEN (NEW.status IN ('rejected','cancelled'))
  EXECUTE FUNCTION hr.release_overtime();

-- ===== RLS =====
ALTER TABLE hr.shifts ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.shift_assignments ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.etl_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.attendance_punches ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.attendance_corrections ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.overtime_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.overtime_employees ENABLE ROW LEVEL SECURITY;

CREATE POLICY r ON hr.shifts FOR SELECT USING (hr.me() IS NOT NULL);
CREATE POLICY i ON hr.shifts FOR INSERT WITH CHECK (hr.has_perm('attendance.shift') AND NOT is_default);

CREATE POLICY r ON hr.shift_assignments FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('attendance.read')));
CREATE POLICY i ON hr.shift_assignments FOR INSERT WITH CHECK (hr.can('attendance.manage', employee_id)
  AND employee_id IS DISTINCT FROM hr.my_employee_id() AND assigned_by = hr.me());
CREATE POLICY u ON hr.shift_assignments FOR UPDATE USING (hr.can('attendance.manage', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());
CREATE POLICY d ON hr.shift_assignments FOR DELETE USING (hr.can('attendance.manage', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());

CREATE POLICY r ON hr.etl_runs FOR SELECT USING ((SELECT hr.has_perm('attendance.import')));
CREATE POLICY i ON hr.etl_runs FOR INSERT WITH CHECK ((SELECT hr.has_perm('attendance.import')) AND started_by = hr.me());
CREATE POLICY r ON hr.attendance_punches FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('attendance.read')));
CREATE POLICY i ON hr.attendance_punches FOR INSERT WITH CHECK ((SELECT hr.has_perm('attendance.import')));

CREATE POLICY r ON hr.attendance_corrections FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('attendance.read')));
CREATE POLICY i ON hr.attendance_corrections FOR INSERT WITH CHECK (
  hr.can('attendance.correct.approve', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());
CREATE POLICY u ON hr.attendance_corrections FOR UPDATE USING (
  hr.can('attendance.correct.approve', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());

-- Mỗi người chỉ thấy tên nhân viên trong phạm vi của mình, kể cả khi yêu cầu có nhiều người
CREATE POLICY r ON hr.overtime_employees FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('overtime.read')));
CREATE POLICY i ON hr.overtime_employees FOR INSERT WITH CHECK (hr.can_overtime_employee('submit', employee_id));
CREATE POLICY r ON hr.overtime_requests FOR SELECT USING (submitted_by = hr.me() OR id IN (SELECT request_id FROM hr.overtime_employees));
CREATE POLICY i ON hr.overtime_requests FOR INSERT WITH CHECK (
  submitted_by = hr.me() AND status = 'submitted' AND reviewed_by IS NULL AND approved_by IS NULL AND hr.has_perm('overtime.submit'));
CREATE POLICY u ON hr.overtime_requests FOR UPDATE USING (
  submitted_by = hr.me() OR hr.can_overtime('review', id) OR hr.can_overtime('approve', id));

REVOKE ALL ON FUNCTION hr.shift_windows(uuid[],date,date), hr.minutes_overlap(timestamptz,timestamptz,timestamptz,timestamptz),
  hr.attendance_days(uuid[],date,date), hr.count_working_days(uuid,date,date), hr.overlaps_shift(uuid,timestamptz,timestamptz),
  hr.etl_resolve(text[]), hr.etl_roster(date), hr.can_overtime_employee(text,uuid), hr.can_overtime(text,bigint),
  hr.fill_overtime_employee(), hr.guard_overtime(), hr.release_overtime() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.attendance_days(uuid[],date,date), hr.count_working_days(uuid,date,date),
  hr.overlaps_shift(uuid,timestamptz,timestamptz), hr.etl_resolve(text[]), hr.etl_roster(date),
  hr.can_overtime_employee(text,uuid), hr.can_overtime(text,bigint) TO hr_app;
GRANT SELECT, INSERT ON hr.shifts, hr.shift_assignments, hr.etl_runs, hr.attendance_punches, hr.attendance_corrections,
  hr.overtime_requests TO hr_app;
GRANT SELECT, INSERT (request_id, employee_id) ON hr.overtime_employees TO hr_app;
GRANT UPDATE (valid_to), DELETE ON hr.shift_assignments TO hr_app;
GRANT UPDATE (check_in, check_out, change_request_id) ON hr.attendance_corrections TO hr_app;
GRANT UPDATE (status, reviewed_by, reviewed_at, review_note, approved_by, approved_at, approval_note) ON hr.overtime_requests TO hr_app;
