-- CHẶNG 4: TRẢ LƯƠNG.
-- Kỳ lương tháng M: từ 19 tháng trước đến 18 tháng M, trả chậm nhất ngày 25. Đủ công trả đủ tiền.
-- draft -> submitted (chuyên viên lương trình) -> reviewed (giám đốc nhân sự) -> approved (tổng giám đốc) -> paid.
-- Dòng lương chỉ do hr.payroll_calculate ghi; ứng dụng không có quyền sửa.

-- ===== Tham số theo luật, có ngày hiệu lực =====
CREATE TABLE hr.payroll_policies (
  effective_from date PRIMARY KEY CHECK (extract(day FROM effective_from) = 1),
  reference_salary numeric NOT NULL CHECK (reference_salary > 0),             -- mức tham chiếu (lương cơ sở)
  regional_minimum_wage numeric NOT NULL CHECK (regional_minimum_wage > 0),   -- theo vùng của công ty
  cap_multiple int NOT NULL DEFAULT 20,
  ee_social numeric NOT NULL DEFAULT 0.08, ee_health numeric NOT NULL DEFAULT 0.015, ee_unemployment numeric NOT NULL DEFAULT 0.01,
  er_social numeric NOT NULL DEFAULT 0.175, er_health numeric NOT NULL DEFAULT 0.03, er_unemployment numeric NOT NULL DEFAULT 0.01,
  personal_deduction numeric NOT NULL CHECK (personal_deduction >= 0),
  dependent_deduction numeric NOT NULL CHECK (dependent_deduction >= 0),
  tax_brackets jsonb NOT NULL,                                                -- [[trên mức, thuế suất], ...]
  flat_tax_rate numeric NOT NULL DEFAULT 0.10,                                -- hợp đồng dưới 3 tháng
  flat_tax_threshold numeric NOT NULL,
  legal_basis text NOT NULL,
  change_request_id bigint REFERENCES hr.change_requests(id)
);
INSERT INTO hr.payroll_policies(effective_from, reference_salary, regional_minimum_wage, personal_deduction, dependent_deduction, tax_brackets,
  flat_tax_threshold, legal_basis)
SELECT d::date, r, w, 15500000, 6200000, '[[0,0.05],[10000000,0.10],[30000000,0.20],[60000000,0.30],[100000000,0.35]]', t, b FROM (VALUES
 ('2026-01-01', 2340000, 5310000, 2000000, 'Luật 109/2025/QH15; NQ 110/2025/UBTVQH15; Luật BHXH 41/2024/QH15; NĐ 293/2025 (vùng I)'),
 ('2026-07-01', 2530000, 5310000, 5000000, 'như trên; NĐ 161/2026 (lương cơ sở); NĐ 253/2026 (ngưỡng khấu trừ 10%)'),
 ('2027-01-01', 2530000, 5700000, 5000000, 'như trên; NĐ 399/2026 (lương tối thiểu vùng I)')) v(d,r,w,t,b);

ALTER TABLE hr.leave_types ADD COLUMN paid_by_company boolean NOT NULL DEFAULT false;
ALTER TABLE hr.leave_types ADD COLUMN holiday_paid boolean NOT NULL DEFAULT true;    -- ngày lễ rơi vào kỳ nghỉ này có được trả lương
UPDATE hr.leave_types SET paid_by_company = true WHERE code IN ('annual','wedding');  -- ốm, thai sản do quỹ BHXH chi trả
UPDATE hr.leave_types SET holiday_paid = false WHERE code IN ('unpaid','maternity');

-- ===== Người phụ thuộc (giảm trừ thuế) =====
CREATE TABLE hr.tax_dependents (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  full_name text NOT NULL,
  relationship text NOT NULL,
  id_number text,
  from_month date NOT NULL CHECK (extract(day FROM from_month) = 1),
  to_month date CHECK (extract(day FROM to_month) = 1),
  change_request_id bigint NOT NULL REFERENCES hr.change_requests(id),
  CHECK (to_month >= from_month)
);
CREATE INDEX ON hr.tax_dependents(employee_id);

-- ===== Kỳ lương và bảng lương =====
CREATE TABLE hr.payroll_periods (
  month date PRIMARY KEY CHECK (extract(day FROM month) = 1),
  from_date date NOT NULL,
  to_date date NOT NULL,
  pay_by date NOT NULL,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','submitted','reviewed','approved','paid')),
  policy_from date NOT NULL REFERENCES hr.payroll_policies(effective_from),
  warnings text[] NOT NULL DEFAULT '{}',
  calculated_by uuid NOT NULL, calculated_at timestamptz NOT NULL,
  submitted_by uuid, submitted_at timestamptz,
  reviewed_by uuid, reviewed_at timestamptz, review_note text,
  approved_by uuid, approved_at timestamptz, approval_note text,
  returned_by uuid, returned_at timestamptz, return_note text,
  paid_on date, paid_marked_by uuid,
  CHECK (status = 'draft' OR submitted_by IS NOT NULL),
  CHECK (status NOT IN ('reviewed','approved','paid') OR reviewed_by IS NOT NULL),
  CHECK (status NOT IN ('approved','paid') OR approved_by IS NOT NULL),
  CHECK (status <> 'paid' OR paid_on IS NOT NULL),
  CONSTRAINT payroll_three_people CHECK (reviewed_by <> submitted_by AND approved_by <> submitted_by AND approved_by <> reviewed_by)
);
CREATE TABLE hr.payroll_lines (
  month date NOT NULL REFERENCES hr.payroll_periods(month),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  org_unit_id uuid NOT NULL,
  standard_days int NOT NULL, paid_days int NOT NULL, worked_days int NOT NULL, paid_leave_days int NOT NULL, holiday_days int NOT NULL,
  late_early_minutes int NOT NULL, overtime_minutes int NOT NULL,    -- chỉ để theo dõi, chưa tính tiền
  base_salary numeric NOT NULL, allowance numeric NOT NULL,          -- mức tháng tại cuối kỳ
  base_pay numeric NOT NULL, allowance_pay numeric NOT NULL, gross numeric NOT NULL,
  insured boolean NOT NULL, insurance_salary numeric NOT NULL,
  ee_social numeric NOT NULL, ee_health numeric NOT NULL, ee_unemployment numeric NOT NULL, er_insurance numeric NOT NULL,
  tax_method text NOT NULL CHECK (tax_method IN ('progressive','flat')),
  dependents int NOT NULL, deductions numeric NOT NULL, taxable numeric NOT NULL, tax numeric NOT NULL,
  net numeric NOT NULL,
  blockers text[] NOT NULL, warnings text[] NOT NULL,
  PRIMARY KEY (month, employee_id)
);
CREATE INDEX ON hr.payroll_lines(employee_id);

-- ===== Quyền =====
INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('payroll.read',true,'Xem bảng lương theo kỳ'),
 ('payroll.prepare',false,'Tính và trình bảng lương toàn công ty'),
 ('payroll.review',false,'Review bảng lương trước khi trình tổng giám đốc'),
 ('payroll.approve',false,'Phê duyệt bảng lương'),
 ('payroll.pay',false,'Lấy danh sách chuyển khoản và ghi nhận đã trả lương'),
 ('payslip.read',true,'Xem phiếu lương của chính mình sau khi được duyệt'),
 ('payroll.policy.propose',false,'Đề nghị đổi tham số bảo hiểm, thuế'),
 ('payroll.policy.approve',false,'Duyệt đổi tham số bảo hiểm, thuế'),
 ('dependent.read',true,'Xem người phụ thuộc'),
 ('dependent.propose',true,'Đề nghị đăng ký, kết thúc người phụ thuộc'),
 ('dependent.approve',true,'Duyệt người phụ thuộc');
INSERT INTO hr.change_kinds VALUES
 ('dependent_add','Đăng ký người phụ thuộc','dependent.propose','dependent.approve'),
 ('dependent_end','Kết thúc người phụ thuộc','dependent.propose','dependent.approve'),
 ('payroll_policy','Đổi tham số bảo hiểm, thuế','payroll.policy.propose','payroll.policy.approve');
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['payslip.read','dependent.read','dependent.propose']),
 ('HR_STAFF','UNIT',ARRAY['dependent.read','dependent.propose']),
 ('CNB','COMPANY',ARRAY['payroll.read','payroll.prepare','payroll.pay','payroll.policy.propose','dependent.read','dependent.approve']),
 ('HR_DIRECTOR','COMPANY',ARRAY['payroll.read','payroll.review','payroll.policy.approve','dependent.read','dependent.approve']),
 ('CEO','COMPANY',ARRAY['payroll.read','payroll.approve'])) v(r,s,ps) CROSS JOIN unnest(ps) p JOIN hr.roles ON roles.code = v.r;

-- Bảng lương là của toàn công ty: mỗi bước đòi quyền ở phạm vi COMPANY
CREATE FUNCTION hr.payroll_step(p_step text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.my_grants() g WHERE g.permission = 'payroll.' || p_step AND g.scope = 'COMPANY') $$;

-- ===== Khoá dữ liệu đầu vào khi bảng lương đã trình =====
CREATE FUNCTION hr.assert_payroll_open(p_from date, p_to date, p_final_only_open boolean DEFAULT false) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE r record;
BEGIN
  -- FOR SHARE: không chạy chen vào giữa lúc bảng lương đang được trình
  FOR r IN SELECT month, status FROM hr.payroll_periods
           WHERE from_date <= coalesce(p_to, 'infinity') AND to_date >= p_from ORDER BY month FOR SHARE LOOP
    IF r.status <> 'draft' AND NOT (p_final_only_open AND r.status IN ('approved','paid')) THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = format(
        'Kỳ lương %s đã khoá (trạng thái %s) nên không đổi được dữ liệu của kỳ này. %s', to_char(r.month, 'MM/YYYY'), r.status,
        CASE WHEN r.status IN ('approved','paid') THEN 'Hãy xử lý ở kỳ sau.' ELSE 'Cần trả lại bảng lương trước.' END);
    END IF;
  END LOOP;
END $$;
CREATE FUNCTION hr.lock_payroll_input() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  CASE TG_TABLE_NAME
  WHEN 'attendance_corrections' THEN PERFORM hr.assert_payroll_open(NEW.work_date, NEW.work_date);
  WHEN 'holidays' THEN
    IF TG_OP <> 'INSERT' THEN PERFORM hr.assert_payroll_open(OLD.day, OLD.day); END IF;
    IF TG_OP <> 'DELETE' THEN PERFORM hr.assert_payroll_open(NEW.day, NEW.day); END IF;
  WHEN 'leave_requests' THEN
    IF (NEW.status = 'approved') <> (OLD.status = 'approved') THEN PERFORM hr.assert_payroll_open(NEW.start_date, NEW.end_date); END IF;
  WHEN 'shift_assignments' THEN
    IF TG_OP = 'INSERT' THEN PERFORM hr.assert_payroll_open(NEW.valid_from, NEW.valid_to);
    ELSIF TG_OP = 'DELETE' THEN PERFORM hr.assert_payroll_open(OLD.valid_from, OLD.valid_to);
    ELSIF NEW.valid_to IS DISTINCT FROM OLD.valid_to THEN
      PERFORM hr.assert_payroll_open(least(NEW.valid_to, OLD.valid_to) + 1, nullif(greatest(coalesce(NEW.valid_to,'infinity'), coalesce(OLD.valid_to,'infinity')), 'infinity'));
    END IF;
  WHEN 'compensation' THEN PERFORM hr.assert_payroll_open(NEW.effective_from, NULL);
  WHEN 'payroll_policies' THEN
    -- Tham số áp dụng theo tháng của kỳ, không theo ngày công
    PERFORM hr.assert_payroll_open(NEW.effective_from + 17, NULL);
  WHEN 'employees' THEN
    -- Kỳ đã duyệt thì vẫn cho ghi nhận nghỉ việc; phần chênh lệch xử lý khi quyết toán
    IF NEW.termination_date IS DISTINCT FROM OLD.termination_date THEN
      PERFORM hr.assert_payroll_open(least(NEW.termination_date, OLD.termination_date) + 1, NULL, true); END IF;
  END CASE;
  RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END $$;
CREATE TRIGGER payroll_lock BEFORE INSERT OR UPDATE ON hr.attendance_corrections FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE INSERT OR UPDATE OF day OR DELETE ON hr.holidays FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE UPDATE ON hr.leave_requests FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE INSERT OR UPDATE OR DELETE ON hr.shift_assignments FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE INSERT ON hr.compensation FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE INSERT ON hr.payroll_policies FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();
CREATE TRIGGER payroll_lock BEFORE UPDATE OF termination_date ON hr.employees FOR EACH ROW EXECUTE FUNCTION hr.lock_payroll_input();

-- ===== Tính lương =====
CREATE FUNCTION hr.progressive_tax(p_income numeric, p_brackets jsonb) RETURNS numeric
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog
AS $$
  SELECT coalesce(sum(greatest(0, least(p_income, upper) - lower) * rate), 0) FROM (
    SELECT (b->>0)::numeric AS lower, (b->>1)::numeric AS rate, lead((b->>0)::numeric) OVER (ORDER BY (b->>0)::numeric) AS upper
    FROM jsonb_array_elements(p_brackets) b) x
$$;

CREATE FUNCTION hr.payroll_calculate(p_month date) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
#variable_conflict use_column
DECLARE
  v_month date := date_trunc('month', p_month)::date;
  v_from date := (v_month - interval '1 month')::date + 18;
  v_to date := v_month + 17;
  v_month_end date := (v_month + interval '1 month')::date - 1;
  v_pay date := v_month + 24;
  v_status text;
  pol hr.payroll_policies;
  ids uuid[];
BEGIN
  IF NOT hr.payroll_step('prepare') OR NOT EXISTS (
      SELECT 1 FROM hr.my_grants() g WHERE g.permission = 'attendance.read' AND g.scope = 'COMPANY') THEN
    RAISE insufficient_privilege USING MESSAGE = 'cần quyền payroll.prepare và attendance.read toàn công ty'; END IF;
  IF v_from > current_date THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Kỳ lương này chưa bắt đầu.'; END IF;
  SELECT * INTO pol FROM hr.payroll_policies WHERE effective_from <= v_month ORDER BY effective_from DESC LIMIT 1;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Chưa có tham số bảo hiểm, thuế cho tháng này.'; END IF;
  -- Ngày 25 rơi vào cuối tuần hoặc ngày lễ thì phải trả sớm hơn
  WHILE extract(isodow FROM v_pay) > 5 OR EXISTS (SELECT 1 FROM hr.holidays WHERE day = v_pay) LOOP v_pay := v_pay - 1; END LOOP;

  INSERT INTO hr.payroll_periods(month, from_date, to_date, pay_by, policy_from, calculated_by, calculated_at)
  VALUES (v_month, v_from, v_to, v_pay, pol.effective_from, hr.me(), clock_timestamp()) ON CONFLICT (month) DO NOTHING;
  SELECT status INTO v_status FROM hr.payroll_periods WHERE month = v_month FOR UPDATE;
  IF v_status <> 'draft' THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = format('Bảng lương đang ở trạng thái %s, không tính lại được.', v_status); END IF;
  UPDATE hr.payroll_periods SET pay_by = v_pay, policy_from = pol.effective_from, calculated_by = hr.me(), calculated_at = clock_timestamp(),
    warnings = ARRAY(SELECT 'Kỳ này có dữ liệu chấm công GIẢ LẬP; không dùng để trả lương thật.'
                     WHERE EXISTS (SELECT 1 FROM hr.etl_runs WHERE source = 'simulated' AND from_date <= v_to AND to_date >= v_from))
  WHERE month = v_month;
  DELETE FROM hr.payroll_lines WHERE month = v_month;
  ids := ARRAY(SELECT id FROM hr.employees WHERE hire_date <= v_to AND (termination_date IS NULL OR termination_date >= v_from));

  INSERT INTO hr.payroll_lines
  WITH emp AS MATERIALIZED (
    SELECT e.*, least(v_to, coalesce(e.termination_date, v_to)) AS last_day FROM hr.employees e WHERE e.id = ANY(ids)),
  lv AS MATERIALIZED (
    SELECT l.employee_id, g::date AS day, lt.paid_by_company, lt.holiday_paid
    FROM hr.leave_requests l JOIN hr.leave_types lt ON lt.code = l.leave_type,
      generate_series(greatest(l.start_date, v_from)::timestamp, least(l.end_date, v_month_end)::timestamp, interval '1 day') g
    WHERE l.status = 'approved' AND l.start_date <= v_month_end AND l.end_date >= v_from AND l.employee_id = ANY(ids)),
  att AS MATERIALIZED (
    SELECT a.*, coalesce(CASE a.status WHEN 'ok' THEN true WHEN 'late_or_early' THEN true WHEN 'leave' THEN lv.paid_by_company
                                       WHEN 'holiday' THEN coalesce(lv.holiday_paid, true) END, false) AS paid
    FROM hr.attendance_days(ids, v_from, v_to) a LEFT JOIN lv ON lv.employee_id = a.employee_id AND lv.day = a.day),
  windows AS MATERIALIZED (   -- cả kỳ lương lẫn tháng dương lịch (để xét 14 ngày của BHXH)
    SELECT w.employee_id, w.day, extract(epoch FROM w.s_end - w.s_start) / 60 - coalesce(extract(epoch FROM w.b_end - w.b_start) / 60, 0) AS shift_minutes
    FROM hr.shift_windows(ids, v_from, v_month_end) w WHERE w.scheduled),
  std AS (SELECT employee_id, count(*)::int AS days FROM windows WHERE day <= v_to GROUP BY 1),
  comp AS MATERIALIZED (      -- mỗi mức lương hiệu lực đến ngày trước mức kế tiếp
    SELECT c.employee_id, c.base_salary, c.allowance, c.effective_from,
      lead(c.effective_from) OVER (PARTITION BY c.employee_id ORDER BY c.effective_from) AS until
    FROM hr.compensation c WHERE c.employee_id = ANY(ids)),
  pay AS (
    SELECT a.employee_id,
      count(*) FILTER (WHERE a.paid)::int AS paid_days,
      count(*) FILTER (WHERE a.status IN ('ok','late_or_early'))::int AS worked_days,
      count(*) FILTER (WHERE a.paid AND a.status = 'leave')::int AS leave_days,
      count(*) FILTER (WHERE a.paid AND a.status = 'holiday')::int AS holiday_days,
      sum(a.late_minutes + a.early_minutes)::int AS late_early, sum(a.overtime_minutes)::int AS overtime,
      coalesce(sum(c.base_salary) FILTER (WHERE a.paid), 0) AS base_sum, coalesce(sum(c.allowance) FILTER (WHERE a.paid), 0) AS allow_sum,
      count(*) FILTER (WHERE a.paid AND c.employee_id IS NULL) AS no_salary,
      count(*) FILTER (WHERE a.status = 'no_data') AS no_data, count(*) FILTER (WHERE a.status = 'pending') AS pending,
      count(*) FILTER (WHERE a.status = 'missing_punch') AS missing_punch, count(*) FILTER (WHERE a.status = 'absent') AS absent,
      count(*) FILTER (WHERE a.status = 'late_or_early' AND a.worked_minutes < w.shift_minutes / 2) AS short_days
    FROM att a LEFT JOIN windows w ON w.employee_id = a.employee_id AND w.day = a.day
    LEFT JOIN comp c ON c.employee_id = a.employee_id AND c.effective_from <= a.day AND (c.until IS NULL OR c.until > a.day)
    GROUP BY 1),
  insurable AS MATERIALIZED (   -- hợp đồng lao động từ đủ 1 tháng; hợp đồng thử việc không đóng
    SELECT employee_id, start_date, end_date FROM hr.contracts
    WHERE employee_id = ANY(ids) AND contract_type <> 'probation' AND (end_date IS NULL OR end_date + 1 >= start_date + interval '1 month')),
  insured_days AS MATERIALIZED (   -- ghép một lần theo nhân viên, không dò lại hợp đồng cho từng ngày công
    SELECT DISTINCT w.employee_id, w.day FROM windows w JOIN insurable i ON i.employee_id = w.employee_id
    WHERE w.day >= i.start_date AND (i.end_date IS NULL OR w.day <= i.end_date)),
  unpaid AS (                   -- số ngày làm việc không hưởng lương trong tháng dương lịch; sau ngày chốt thì căn cứ đơn nghỉ đã duyệt
    SELECT w.employee_id, count(*) AS days
    FROM windows w JOIN emp e ON e.id = w.employee_id
    LEFT JOIN att a ON a.employee_id = w.employee_id AND a.day = w.day
    LEFT JOIN lv ON lv.employee_id = w.employee_id AND lv.day = w.day
    LEFT JOIN insured_days d ON d.employee_id = w.employee_id AND d.day = w.day
    WHERE w.day >= v_month AND (
      w.day < e.hire_date OR w.day > e.termination_date
      OR d.day IS NULL
      OR (w.day <= v_to AND a.paid IS NOT TRUE) OR (w.day > v_to AND lv.paid_by_company IS FALSE))
    GROUP BY 1),
  x AS MATERIALIZED (
    SELECT e.id, e.org_unit_id, e.hire_date, coalesce(std.days, 0) AS std, p.*, cur.base_salary, cur.allowance,
      ct.start_date AS contract_start, coalesce(ct.end_date + 1 < ct.start_date + interval '3 months', false) AS short_contract, ct.contract_type,
      round(coalesce(p.base_sum / nullif(std.days, 0), 0)) AS base_pay, round(coalesce(p.allow_sum / nullif(std.days, 0), 0)) AS allowance_pay,
      coalesce(u.days, 0) < 14 AND EXISTS (SELECT 1 FROM insurable i WHERE i.employee_id = e.id AND i.start_date <= v_to
                                           AND (i.end_date IS NULL OR i.end_date >= v_month)) AS insured,
      (SELECT count(*) FROM hr.tax_dependents d WHERE d.employee_id = e.id AND d.from_month <= v_month
         AND (d.to_month IS NULL OR d.to_month >= v_month))::int AS dependents,
      EXISTS (SELECT 1 FROM hr.employee_identity n WHERE n.employee_id = e.id AND n.bank_account IS NOT NULL) AS has_bank,
      EXISTS (SELECT 1 FROM hr.payroll_periods q WHERE q.month = (v_month - interval '1 month')::date AND q.status IN ('approved','paid')
              AND e.hire_date <= q.to_date AND NOT EXISTS (SELECT 1 FROM hr.payroll_lines l WHERE l.month = q.month AND l.employee_id = e.id)) AS missed_before
    FROM emp e LEFT JOIN std ON std.employee_id = e.id LEFT JOIN pay p ON p.employee_id = e.id LEFT JOIN unpaid u ON u.employee_id = e.id
    LEFT JOIN comp cur ON cur.employee_id = e.id AND cur.effective_from <= e.last_day AND (cur.until IS NULL OR cur.until > e.last_day)
    LEFT JOIN LATERAL (SELECT * FROM hr.contracts c WHERE c.employee_id = e.id AND c.start_date <= e.last_day
                       AND (c.end_date IS NULL OR c.end_date >= e.last_day) ORDER BY c.start_date DESC LIMIT 1) ct ON true),
  ins AS (
    SELECT x.*, base_pay + allowance_pay AS gross,
      CASE WHEN insured THEN greatest(coalesce(base_salary + allowance, 0), pol.reference_salary) ELSE 0 END AS ins_salary FROM x),
  calc AS (
    SELECT ins.*, least(ins_salary, pol.cap_multiple * pol.reference_salary) AS s_base,
      least(ins_salary, pol.cap_multiple * pol.regional_minimum_wage) AS u_base FROM ins),
  c2 AS (
    SELECT calc.*, round(s_base * pol.ee_social) AS i_s, round(s_base * pol.ee_health) AS i_h, round(u_base * pol.ee_unemployment) AS i_u,
      round(s_base * pol.er_social) + round(s_base * pol.er_health) + round(u_base * pol.er_unemployment) AS er,
      CASE WHEN short_contract THEN 0 ELSE pol.personal_deduction + dependents * pol.dependent_deduction END AS ded FROM calc),
  c3 AS (SELECT c2.*, CASE WHEN short_contract THEN gross ELSE greatest(0, gross - i_s - i_h - i_u - ded) END AS taxable FROM c2),
  c4 AS (
    SELECT c3.*, CASE WHEN short_contract THEN CASE WHEN gross >= pol.flat_tax_threshold THEN round(gross * pol.flat_tax_rate) ELSE 0 END
                      ELSE round(hr.progressive_tax(taxable, pol.tax_brackets)) END AS tax FROM c3)
  SELECT v_month, id, org_unit_id, std, coalesce(paid_days, 0), coalesce(worked_days, 0), coalesce(leave_days, 0), coalesce(holiday_days, 0),
    coalesce(late_early, 0), coalesce(overtime, 0), coalesce(base_salary, 0), coalesce(allowance, 0), base_pay, allowance_pay, gross,
    insured, s_base, i_s, i_h, i_u, er, CASE WHEN short_contract THEN 'flat' ELSE 'progressive' END, dependents, ded, taxable, tax,
    gross - i_s - i_h - i_u - tax,
    array_remove(ARRAY[
      CASE WHEN base_salary IS NULL OR no_salary > 0 THEN 'Chưa có mức lương cho toàn bộ ngày công' END,
      CASE WHEN contract_type IS NULL THEN 'Không có hợp đồng còn hiệu lực' END,
      CASE WHEN std = 0 THEN 'Không có ngày công chuẩn' END,
      CASE WHEN no_data > 0 THEN format('%s ngày chưa đồng bộ chấm công', no_data) END,
      CASE WHEN pending > 0 THEN format('%s ngày chưa kết thúc ca', pending) END,
      CASE WHEN gross - i_s - i_h - i_u - tax < 0 THEN 'Lương không đủ trừ bảo hiểm' END], NULL),
    array_remove(ARRAY[
      CASE WHEN missing_punch > 0 THEN format('%s ngày thiếu một lần chấm, đang tính KHÔNG công', missing_punch) END,
      CASE WHEN absent > 0 THEN format('%s ngày vắng không phép', absent) END,
      CASE WHEN short_days > 0 THEN format('%s ngày có mặt dưới nửa ca nhưng vẫn tính đủ công', short_days) END,
      CASE WHEN overtime > 0 THEN format('%s phút làm thêm đã duyệt, chưa tính tiền', overtime) END,
      CASE WHEN NOT has_bank THEN 'Chưa có tài khoản ngân hàng' END,
      CASE WHEN contract_type <> 'probation' AND contract_start > v_from - 1 AND contract_start < v_month
        THEN 'Hợp đồng bắt đầu sau ngày chốt tháng trước: kiểm tra BHXH của tháng trước' END,
      CASE WHEN missed_before THEN 'Không có trong bảng lương kỳ trước: kiểm tra truy lĩnh' END], NULL)
  FROM c4;
END $$;

-- Dấu vết nội dung, để phát hiện số liệu đổi giữa lúc xem và lúc trình
CREATE FUNCTION hr.payroll_fingerprint(p_month date) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT md5(coalesce(string_agg(l::text, '|' ORDER BY employee_id), '')) FROM hr.payroll_lines l WHERE month = p_month AND hr.payroll_step('prepare') $$;

-- Tài khoản nhận lương: chỉ khi bảng lương đã được duyệt
CREATE FUNCTION hr.payroll_bank_accounts(p_month date) RETURNS TABLE (employee_id uuid, bank_name text, bank_account text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT l.employee_id, i.bank_name, i.bank_account FROM hr.payroll_lines l JOIN hr.payroll_periods p USING (month)
  LEFT JOIN hr.employee_identity i ON i.employee_id = l.employee_id
  WHERE l.month = p_month AND p.status IN ('approved','paid') AND hr.payroll_step('pay')
$$;

CREATE FUNCTION hr.guard_payroll_period() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE ok boolean; sub boolean; rev boolean; app boolean; ret boolean; pd boolean;
BEGIN
  IF current_user <> 'hr_app' THEN RETURN NEW; END IF;
  sub := (NEW.submitted_by, NEW.submitted_at) IS NOT DISTINCT FROM (OLD.submitted_by, OLD.submitted_at);
  rev := (NEW.reviewed_by, NEW.reviewed_at, NEW.review_note) IS NOT DISTINCT FROM (OLD.reviewed_by, OLD.reviewed_at, OLD.review_note);
  app := (NEW.approved_by, NEW.approved_at, NEW.approval_note) IS NOT DISTINCT FROM (OLD.approved_by, OLD.approved_at, OLD.approval_note);
  ret := (NEW.returned_by, NEW.returned_at, NEW.return_note) IS NOT DISTINCT FROM (OLD.returned_by, OLD.returned_at, OLD.return_note);
  pd := (NEW.paid_on, NEW.paid_marked_by) IS NOT DISTINCT FROM (OLD.paid_on, OLD.paid_marked_by);
  ok := CASE OLD.status || '>' || NEW.status
    WHEN 'draft>submitted' THEN NEW.submitted_by = hr.me() AND rev AND app AND ret AND pd AND hr.payroll_step('prepare')
      AND EXISTS (SELECT 1 FROM hr.payroll_lines WHERE month = OLD.month)
      AND NOT EXISTS (SELECT 1 FROM hr.payroll_lines WHERE month = OLD.month AND cardinality(blockers) > 0)
    WHEN 'submitted>reviewed' THEN NEW.reviewed_by = hr.me() AND sub AND app AND ret AND pd AND hr.payroll_step('review')
    WHEN 'reviewed>approved' THEN NEW.approved_by = hr.me() AND sub AND rev AND ret AND pd AND hr.payroll_step('approve')
    WHEN 'approved>paid' THEN NEW.paid_marked_by = hr.me() AND sub AND rev AND app AND ret AND hr.payroll_step('pay')
    WHEN 'submitted>draft' THEN NEW.returned_by = hr.me() AND pd AND NEW.submitted_by IS NULL AND NEW.reviewed_by IS NULL AND NEW.approved_by IS NULL
      AND (hr.payroll_step('review') OR OLD.submitted_by = hr.me())
    WHEN 'reviewed>draft' THEN NEW.returned_by = hr.me() AND pd AND NEW.submitted_by IS NULL AND NEW.reviewed_by IS NULL AND NEW.approved_by IS NULL
      AND hr.payroll_step('approve')
    ELSE false END;
  IF ok IS NOT TRUE THEN RAISE insufficient_privilege USING MESSAGE = 'sai bước quy trình bảng lương'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.payroll_periods FOR EACH ROW EXECUTE FUNCTION hr.guard_payroll_period();

-- ===== RLS =====
ALTER TABLE hr.payroll_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.tax_dependents ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.payroll_periods ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.payroll_lines ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.payroll_policies FOR SELECT USING ((SELECT hr.me()) IS NOT NULL);
CREATE POLICY i ON hr.payroll_policies FOR INSERT WITH CHECK (hr.has_perm('payroll.policy.approve') AND change_request_id IS NOT NULL);
CREATE POLICY r ON hr.tax_dependents FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('dependent.read')));
CREATE POLICY i ON hr.tax_dependents FOR INSERT WITH CHECK (
  hr.can('dependent.approve', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());
CREATE POLICY u ON hr.tax_dependents FOR UPDATE USING (
  hr.can('dependent.approve', employee_id) AND employee_id IS DISTINCT FROM hr.my_employee_id());
CREATE POLICY r ON hr.payroll_periods FOR SELECT USING ((SELECT hr.has_perm('payroll.read'))
  OR (status IN ('approved','paid') AND (SELECT hr.has_perm('payslip.read'))));
CREATE POLICY u ON hr.payroll_periods FOR UPDATE USING (
  hr.payroll_step('prepare') OR hr.payroll_step('review') OR hr.payroll_step('approve') OR hr.payroll_step('pay'));
-- Phiếu lương cá nhân chỉ hiện sau khi được duyệt, và chỉ của chính mình
CREATE POLICY r ON hr.payroll_lines FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('payroll.read'))
  OR (employee_id = (SELECT hr.my_employee_id()) AND (SELECT hr.has_perm('payslip.read'))
      AND month IN (SELECT p.month FROM hr.payroll_periods p WHERE p.status IN ('approved','paid'))));

REVOKE ALL ON FUNCTION hr.payroll_step(text), hr.assert_payroll_open(date,date,boolean), hr.lock_payroll_input(), hr.progressive_tax(numeric,jsonb),
  hr.payroll_calculate(date), hr.payroll_fingerprint(date), hr.payroll_bank_accounts(date), hr.guard_payroll_period() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.payroll_step(text), hr.payroll_calculate(date), hr.payroll_fingerprint(date), hr.payroll_bank_accounts(date) TO hr_app;
GRANT SELECT ON hr.payroll_policies, hr.tax_dependents, hr.payroll_periods, hr.payroll_lines TO hr_app;
GRANT INSERT ON hr.payroll_policies, hr.tax_dependents TO hr_app;
GRANT UPDATE (to_month) ON hr.tax_dependents TO hr_app;
GRANT UPDATE (status, submitted_by, submitted_at, reviewed_by, reviewed_at, review_note, approved_by, approved_at, approval_note,
  returned_by, returned_at, return_note, paid_on, paid_marked_by) ON hr.payroll_periods TO hr_app;
