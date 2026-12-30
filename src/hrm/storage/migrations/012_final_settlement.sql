-- QUYẾT TOÁN KHI NGHỈ VIỆC, theo Bộ luật Lao động 2019:
--   Điều 48: thanh toán trong 14 ngày làm việc kể từ ngày chấm dứt hợp đồng, nên tách khỏi bảng lương tháng.
--   Khoản 3 Điều 113 và Điều 66, 67 Nghị định 145/2020: trả tiền phép năm chưa nghỉ.
-- Cùng quy trình với bảng lương: chuyên viên lương trình -> giám đốc nhân sự review -> tổng giám đốc duyệt -> đã trả.

CREATE TABLE hr.final_settlements (
  employee_id uuid PRIMARY KEY REFERENCES hr.employees(id),
  month date NOT NULL,                                  -- kỳ lương chứa ngày làm việc cuối
  last_day date NOT NULL,
  due_by date NOT NULL,
  wages jsonb,                                          -- một dòng lương như bảng lương; NULL = kỳ này đã nằm trong bảng lương tháng
  leave_earned numeric NOT NULL, leave_used numeric NOT NULL, leave_days numeric NOT NULL,
  leave_month_salary numeric NOT NULL, leave_month_days int NOT NULL,  -- lương hợp đồng và ngày công của tháng trước liền kề
  leave_pay numeric NOT NULL,
  net_total numeric NOT NULL,
  blockers text[] NOT NULL, warnings text[] NOT NULL,
  status text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','submitted','reviewed','approved','paid')),
  calculated_by uuid, calculated_at timestamptz,
  submitted_by uuid, submitted_at timestamptz, reviewed_by uuid, reviewed_at timestamptz, approved_by uuid, approved_at timestamptz,
  note text, returned_by uuid, paid_on date, paid_marked_by uuid,
  CHECK (status = 'draft' OR submitted_by IS NOT NULL),
  CHECK (status NOT IN ('reviewed','approved','paid') OR reviewed_by IS NOT NULL),
  CHECK (status NOT IN ('approved','paid') OR approved_by IS NOT NULL),
  CHECK (status <> 'paid' OR paid_on IS NOT NULL),
  CONSTRAINT settlement_three_people CHECK (reviewed_by <> submitted_by AND approved_by <> submitted_by AND approved_by <> reviewed_by)
);
CREATE INDEX ON hr.final_settlements(month);
ALTER TABLE hr.final_settlements ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.final_settlements FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('payroll.read')));
GRANT SELECT ON hr.final_settlements TO hr_app;         -- chỉ các hàm bên dưới được ghi

-- Phép tính của bảng lương tháng, tách ra để dùng chung cho một người (không đổi công thức)
CREATE FUNCTION hr.payroll_compute(p_month date, p_ids uuid[]) RETURNS SETOF hr.payroll_lines
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
#variable_conflict use_column
DECLARE
  v_month date := date_trunc('month', p_month)::date;
  v_from date := (v_month - interval '1 month')::date + 18;
  v_to date := v_month + 17;
  v_month_end date := (v_month + interval '1 month')::date - 1;
  pol hr.payroll_policies;
  ids uuid[] := p_ids;
BEGIN
  SELECT * INTO pol FROM hr.payroll_policies WHERE effective_from <= v_month ORDER BY effective_from DESC LIMIT 1;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Chưa có tham số bảo hiểm, thuế cho tháng này.'; END IF;
  RETURN QUERY
  WITH emp AS MATERIALIZED (
    SELECT e.*, least(v_to, coalesce(e.termination_date, v_to)) AS last_day FROM hr.employees e WHERE e.id = ANY(ids)),
  lv AS MATERIALIZED (
    SELECT l.employee_id, g::date AS day, lt.paid_by_company, lt.holiday_paid
    FROM hr.leave_requests l JOIN hr.leave_types lt ON lt.code = l.leave_type,
      generate_series(greatest(l.start_date, v_from)::timestamp, least(l.end_date, v_month_end)::timestamp, interval '1 day') g
    WHERE l.status = 'approved' AND l.start_date <= v_month_end AND l.end_date >= v_from AND l.employee_id = ANY(ids)),
  att AS MATERIALIZED (
    SELECT y.*, y.credit > 0 AS paid FROM (
      SELECT a.*, coalesce(CASE a.status WHEN 'leave' THEN lv.paid_by_company::int WHEN 'holiday' THEN coalesce(lv.holiday_paid, true)::int
                                         ELSE a.work_credit END, 0) AS credit
      FROM hr.attendance_days(ids, v_from, v_to) a LEFT JOIN lv ON lv.employee_id = a.employee_id AND lv.day = a.day) y),
  waiting AS (                -- giải trình và đơn nghỉ của kỳ này còn chờ quản lý duyệt
    SELECT employee_id, count(*) AS n FROM (
      SELECT r.target_employee_id AS employee_id FROM hr.change_requests r WHERE r.kind = 'attendance_correction' AND r.status = 'pending'
        AND (r.payload->>'work_date')::date BETWEEN v_from AND v_to
      UNION ALL SELECT l.employee_id FROM hr.leave_requests l WHERE l.status = 'pending' AND l.start_date <= v_to AND l.end_date >= v_from) q GROUP BY 1),
  windows AS MATERIALIZED (   -- cả kỳ lương lẫn tháng dương lịch (để xét 14 ngày của BHXH)
    SELECT w.employee_id, w.day
    FROM hr.shift_windows(ids, v_from, v_month_end) w WHERE w.scheduled),
  std AS (SELECT employee_id, count(*)::int AS days FROM windows WHERE day <= v_to GROUP BY 1),
  comp AS MATERIALIZED (      -- mỗi mức lương hiệu lực đến ngày trước mức kế tiếp
    SELECT c.employee_id, c.base_salary, c.allowance, c.effective_from,
      lead(c.effective_from) OVER (PARTITION BY c.employee_id ORDER BY c.effective_from) AS until
    FROM hr.compensation c WHERE c.employee_id = ANY(ids)),
  pay AS (
    SELECT a.employee_id,
      sum(a.credit) AS paid_days,
      count(*) FILTER (WHERE a.work_credit > 0)::int AS worked_days,
      count(*) FILTER (WHERE a.paid AND a.status = 'leave')::int AS leave_days,
      count(*) FILTER (WHERE a.paid AND a.status = 'holiday')::int AS holiday_days,
      sum(a.late_minutes + a.early_minutes)::int AS late_early, sum(a.overtime_minutes)::int AS overtime,
      coalesce(sum(c.base_salary * a.credit), 0) AS base_sum, coalesce(sum(c.allowance * a.credit), 0) AS allow_sum,
      count(*) FILTER (WHERE a.paid AND c.employee_id IS NULL) AS no_salary,
      count(*) FILTER (WHERE a.status = 'no_data') AS no_data, count(*) FILTER (WHERE a.status = 'pending') AS pending,
      count(*) FILTER (WHERE a.work_credit = 0.5)::int AS half_days, count(*) FILTER (WHERE a.work_credit = 0)::int AS lost_days
    FROM att a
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
    SELECT e.id, e.org_unit_id, e.hire_date, coalesce(std.days, 0) AS std, p.*, cur.base_salary, cur.allowance, coalesce(wt.n, 0) AS waiting,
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
    LEFT JOIN waiting wt ON wt.employee_id = e.id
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
  SELECT v_month, id, org_unit_id, std, coalesce(paid_days, 0)::numeric(5,1), coalesce(worked_days, 0), coalesce(leave_days, 0), coalesce(holiday_days, 0),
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
      CASE WHEN waiting > 0 THEN format('%s giải trình hoặc đơn nghỉ đang chờ quản lý duyệt', waiting) END,
      CASE WHEN half_days > 0 THEN format('%s ngày bị trừ nửa công (muộn, về sớm hoặc thiếu chấm, chưa được duyệt giải trình)', half_days) END,
      CASE WHEN lost_days > 0 THEN format('%s ngày bị trừ cả công (vắng, hoặc vừa muộn vừa về sớm, chưa có phép)', lost_days) END,
      CASE WHEN overtime > 0 THEN format('%s phút làm thêm đã duyệt, chưa tính tiền', overtime) END,
      CASE WHEN NOT has_bank THEN 'Chưa có tài khoản ngân hàng' END,
      CASE WHEN contract_type <> 'probation' AND contract_start > v_from - 1 AND contract_start < v_month
        THEN 'Hợp đồng bắt đầu sau ngày chốt tháng trước: kiểm tra BHXH của tháng trước' END,
      CASE WHEN missed_before THEN 'Không có trong bảng lương kỳ trước: kiểm tra truy lĩnh' END], NULL),
    coalesce(half_days, 0), coalesce(lost_days, 0)
  FROM c4;
END $$;

CREATE OR REPLACE FUNCTION hr.payroll_calculate(p_month date) RETURNS void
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
  ids := ARRAY(SELECT id FROM hr.employees WHERE hire_date <= v_to AND (termination_date IS NULL OR termination_date >= v_from)
    AND id NOT IN (SELECT employee_id FROM hr.final_settlements WHERE month = v_month));   -- đã tách ra quyết toán riêng

  INSERT INTO hr.payroll_lines SELECT * FROM hr.payroll_compute(v_month, ids);
  UPDATE hr.payroll_lines l SET warnings = l.warnings || 'Nghỉ việc trong kỳ này: cần quyết toán riêng (settlement_calculate) để kịp hạn 14 ngày làm việc'::text
    FROM hr.employees e WHERE l.month = v_month AND e.id = l.employee_id AND e.termination_date <= v_to;
END $$;

CREATE FUNCTION hr.settlement_due(p_last_day date) RETURNS date
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT d::date FROM generate_series(p_last_day + 1, p_last_day + 90, interval '1 day') d
  WHERE extract(isodow FROM d) < 6 AND NOT EXISTS (SELECT 1 FROM hr.holidays WHERE day = d::date) ORDER BY d OFFSET 13 LIMIT 1
$$;

-- Phép năm tới ngày nghỉ: số ngày cả năm / 12 x số tháng thực làm; tháng có từ 50% ngày làm việc trở lên tính là một tháng. Không làm tròn.
CREATE FUNCTION hr.final_leave(p_employee uuid, p_last_day date, OUT earned numeric, OUT used numeric, OUT unused numeric)
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE e hr.employees; v_year int := extract(year FROM p_last_day); y0 date := make_date(v_year, 1, 1); months int; full_days numeric; span int := 12;
BEGIN
  SELECT * INTO e FROM hr.employees WHERE id = p_employee;
  SELECT count(*) INTO months FROM (
    SELECT 1 FROM hr.shift_windows(ARRAY[p_employee], y0, (date_trunc('month', p_last_day) + interval '1 month')::date - 1) w WHERE w.scheduled
    GROUP BY date_trunc('month', w.day) HAVING count(*) FILTER (WHERE w.day BETWEEN e.hire_date AND p_last_day) * 2 >= count(*)) m;
  SELECT days INTO full_days FROM hr.leave_entitlements WHERE employee_id = p_employee AND leave_type = 'annual' AND year = v_year;
  IF FOUND THEN                             -- quỹ nhập tay của năm vào làm chỉ ứng với các tháng từ khi vào
    IF extract(year FROM e.hire_date) = v_year THEN span := 13 - extract(month FROM e.hire_date)::int; END IF;
  ELSE
    SELECT annual_days + CASE WHEN prorated THEN greatest(0, v_year - extract(year FROM e.hire_date)::int) / 3 ELSE 0 END INTO full_days
      FROM hr.leave_types WHERE code = 'annual';
  END IF;
  earned := round(coalesce(full_days, 0) * least(months, span) / span, 2);
  SELECT count(DISTINCT w.day) INTO used FROM hr.shift_windows(ARRAY[p_employee], y0, p_last_day) w
    JOIN hr.leave_requests l ON l.employee_id = w.employee_id AND w.day BETWEEN l.start_date AND l.end_date
    WHERE w.scheduled AND NOT w.holiday AND l.status = 'approved' AND l.leave_type = 'annual';
  unused := greatest(0, earned - used);
END $$;

CREATE FUNCTION hr.settlement_compute(p_employee uuid) RETURNS hr.final_settlements
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE e hr.employees; s hr.final_settlements; l hr.payroll_lines; v_prev date; c hr.compensation; debt numeric; in_payroll boolean;
BEGIN
  SELECT * INTO e FROM hr.employees WHERE id = p_employee;
  IF e.termination_date IS NULL THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Nhân viên này chưa có quyết định nghỉ việc.'; END IF;
  IF e.termination_date > current_date THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = format('Tính quyết toán được từ ngày làm việc cuối (%s).', to_char(e.termination_date, 'DD/MM/YYYY')); END IF;
  s.employee_id := e.id; s.last_day := e.termination_date; s.due_by := hr.settlement_due(e.termination_date);
  s.month := date_trunc('month', e.termination_date - 18 + interval '1 month')::date;
  s.blockers := '{}'; s.warnings := '{}'; s.status := 'draft';

  -- Kỳ này đã trình trong bảng lương tháng thì không trả lần hai
  in_payroll := EXISTS (SELECT 1 FROM hr.payroll_periods p JOIN hr.payroll_lines x USING (month) WHERE p.month = s.month AND p.status <> 'draft' AND x.employee_id = e.id);
  IF in_payroll THEN s.warnings := s.warnings || 'Lương kỳ cuối đã nằm trong bảng lương tháng: chỉ quyết toán tiền phép; kiểm tra có trả thừa ngày sau khi nghỉ không'::text;
  ELSE
    SELECT * INTO l FROM hr.payroll_compute(s.month, ARRAY[e.id]);
    s.wages := to_jsonb(l); s.blockers := l.blockers; s.warnings := s.warnings || l.warnings;
    IF EXISTS (SELECT 1 FROM hr.etl_runs WHERE source = 'simulated' AND from_date <= s.month + 17 AND to_date >= (s.month - interval '1 month')::date + 18) THEN
      s.warnings := s.warnings || 'Kỳ này có dữ liệu chấm công GIẢ LẬP; không dùng để trả lương thật'::text; END IF;
  END IF;

  SELECT * INTO s.leave_earned, s.leave_used, s.leave_days FROM hr.final_leave(e.id, e.termination_date);
  v_prev := (date_trunc('month', e.termination_date) - interval '1 month')::date;
  SELECT * INTO c FROM hr.compensation WHERE employee_id = e.id AND effective_from <= (v_prev + interval '1 month')::date - 1 ORDER BY effective_from DESC LIMIT 1;
  IF NOT FOUND THEN         -- vào làm ngay trong tháng nghỉ
    SELECT * INTO c FROM hr.compensation WHERE employee_id = e.id AND effective_from <= e.termination_date ORDER BY effective_from DESC LIMIT 1; END IF;
  s.leave_month_salary := coalesce(c.base_salary + c.allowance, 0);
  SELECT count(*) INTO s.leave_month_days FROM hr.shift_windows(ARRAY[e.id], v_prev, (v_prev + interval '1 month')::date - 1) w WHERE w.scheduled;
  s.leave_pay := round(coalesce(s.leave_month_salary / nullif(s.leave_month_days, 0), 0) * s.leave_days);
  IF s.leave_days > 0 AND s.leave_pay = 0 THEN s.blockers := s.blockers || 'Không tính được tiền phép: thiếu mức lương hoặc ngày công'::text; END IF;
  -- Tiền phép trong mức của khoản 3 Điều 113 được miễn thuế thu nhập cá nhân (Nghị định 253/2026) nên cộng thẳng vào số thực nhận
  s.net_total := coalesce(l.net, 0) + s.leave_pay;

  IF EXISTS (SELECT 1 FROM hr.leave_requests WHERE employee_id = e.id AND status = 'pending' AND leave_type = 'annual' AND start_date <= e.termination_date) THEN
    s.blockers := s.blockers || 'Còn đơn nghỉ phép năm chờ duyệt'::text; END IF;
  IF (SELECT contract_type FROM hr.contracts WHERE employee_id = e.id AND start_date <= e.termination_date ORDER BY start_date DESC LIMIT 1) = 'probation' AND s.leave_days > 0 THEN
    s.warnings := s.warnings || 'Nghỉ trong thời gian thử việc: kiểm tra có phải trả tiền phép không'::text; END IF;
  SELECT coalesce(sum(amount), 0) INTO debt FROM hr.offboarding_items WHERE employee_id = e.id AND status <> 'done';
  IF debt > 0 THEN s.warnings := s.warnings || format('Còn công nợ %s đồng, KHÔNG tự trừ vào quyết toán', debt); END IF;
  RETURN s;
END $$;

CREATE FUNCTION hr.settlement_calculate(p_employee uuid) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE s hr.final_settlements; v_month date;
BEGIN
  IF NOT hr.payroll_step('prepare') OR NOT EXISTS (SELECT 1 FROM hr.my_grants() g WHERE g.permission = 'attendance.read' AND g.scope = 'COMPANY') THEN
    RAISE insufficient_privilege; END IF;
  SELECT date_trunc('month', termination_date - 18 + interval '1 month')::date INTO v_month FROM hr.employees WHERE id = p_employee FOR UPDATE;
  -- Không chạy chen với việc trình bảng lương của cùng kỳ
  PERFORM 1 FROM hr.payroll_periods WHERE month = v_month FOR UPDATE;
  IF EXISTS (SELECT 1 FROM hr.final_settlements WHERE employee_id = p_employee AND status <> 'draft') THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Quyết toán đã trình, không tính lại được; cần trả lại trước.'; END IF;
  s := hr.settlement_compute(p_employee);
  s.calculated_by := hr.me(); s.calculated_at := clock_timestamp();
  DELETE FROM hr.final_settlements WHERE employee_id = p_employee;
  INSERT INTO hr.final_settlements SELECT s.*;
END $$;

CREATE FUNCTION hr.settlement_step(p_employee uuid, p_action text, p_note text, p_paid_on date) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE s hr.final_settlements; n hr.final_settlements; need text; want text;
BEGIN
  SELECT * INTO s FROM hr.final_settlements WHERE employee_id = p_employee FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Chưa có quyết toán; chuyên viên lương cần chạy settlement_calculate.'; END IF;
  SELECT a, b INTO need, want FROM (VALUES ('submit','prepare','draft'), ('review','review','submitted'), ('approve','approve','reviewed'), ('pay','pay','approved'),
    ('return', CASE s.status WHEN 'reviewed' THEN 'approve' ELSE 'review' END, CASE s.status WHEN 'reviewed' THEN 'reviewed' ELSE 'submitted' END)) v(k,a,b) WHERE k = p_action;
  IF need IS NULL OR NOT hr.payroll_step(need) THEN RAISE insufficient_privilege; END IF;
  IF s.status <> want THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = format('Chưa đúng bước: quyết toán đang ở trạng thái %s.', s.status); END IF;
  IF p_action = 'return' THEN
    IF coalesce(trim(p_note), '') = '' THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Cần ghi lý do khi trả lại.'; END IF;
    UPDATE hr.final_settlements SET status = 'draft', submitted_by = NULL, submitted_at = NULL, reviewed_by = NULL, reviewed_at = NULL, note = p_note, returned_by = hr.me()
      WHERE employee_id = p_employee;
    RETURN 'draft';
  END IF;
  IF hr.me() IN (s.submitted_by, s.reviewed_by) AND p_action IN ('review','approve') THEN
    RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Người trình, review và duyệt phải là ba người khác nhau.'; END IF;
  IF p_action IN ('submit','review','approve') THEN     -- công, phép, lương có thể đã đổi từ lúc tính
    n := hr.settlement_compute(p_employee);
    IF (n.month, n.last_day, n.wages - 'warnings', n.leave_days, n.leave_pay, n.net_total) IS DISTINCT FROM (s.month, s.last_day, s.wages - 'warnings', s.leave_days, s.leave_pay, s.net_total) THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Dữ liệu đã thay đổi từ lúc tính. ' || CASE p_action WHEN 'submit' THEN 'Hãy chạy lại settlement_calculate và xem lại.' ELSE 'Hãy trả lại để tính lại.' END; END IF;
    IF cardinality(n.blockers) > 0 THEN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Còn lỗi phải xử lý: ' || array_to_string(n.blockers, '; '); END IF;
  END IF;
  CASE p_action
  WHEN 'submit' THEN UPDATE hr.final_settlements SET status = 'submitted', submitted_by = hr.me(), submitted_at = now() WHERE employee_id = p_employee; RETURN 'submitted';
  WHEN 'review' THEN UPDATE hr.final_settlements SET status = 'reviewed', reviewed_by = hr.me(), reviewed_at = now(), note = p_note WHERE employee_id = p_employee; RETURN 'reviewed';
  WHEN 'approve' THEN UPDATE hr.final_settlements SET status = 'approved', approved_by = hr.me(), approved_at = now(), note = coalesce(p_note, note) WHERE employee_id = p_employee; RETURN 'approved';
  WHEN 'pay' THEN
    IF p_paid_on IS NULL OR p_paid_on NOT BETWEEN s.approved_at::date AND current_date THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Ngày trả phải từ ngày duyệt đến hôm nay.'; END IF;
    UPDATE hr.final_settlements SET status = 'paid', paid_on = p_paid_on, paid_marked_by = hr.me() WHERE employee_id = p_employee; RETURN 'paid';
  END CASE;
END $$;

-- Tài khoản nhận tiền: chỉ sau khi tổng giám đốc duyệt
CREATE FUNCTION hr.settlement_bank(p_employee uuid) RETURNS TABLE (bank_name text, bank_account text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT i.bank_name, i.bank_account FROM hr.final_settlements s JOIN hr.employee_identity i USING (employee_id)
  WHERE s.employee_id = p_employee AND s.status IN ('approved','paid') AND hr.payroll_step('pay')
$$;

-- Đổi ngày nghỉ thì bản nháp quyết toán không còn đúng; bản đã trình phải trả lại trước
CREATE FUNCTION hr.settlement_guard_last_day() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  IF NEW.termination_date IS DISTINCT FROM OLD.termination_date THEN
    IF EXISTS (SELECT 1 FROM hr.final_settlements WHERE employee_id = NEW.id AND status <> 'draft') THEN
      RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = 'Quyết toán nghỉ việc đã trình nên không đổi được ngày nghỉ.'; END IF;
    DELETE FROM hr.final_settlements WHERE employee_id = NEW.id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER settlement_last_day BEFORE UPDATE OF termination_date ON hr.employees FOR EACH ROW EXECUTE FUNCTION hr.settlement_guard_last_day();

-- Cho lệnh `hrm check` soát trước khi mở cho người dùng
CREATE FUNCTION hr.deploy_status(OUT migrations text[], OUT demo_users int, OUT access_admins int, OUT access_approvers int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT ARRAY(SELECT name FROM hr.schema_migrations ORDER BY name), (SELECT count(*)::int FROM hr.users WHERE external_id LIKE 'demo-%' AND status = 'active'),
    (SELECT count(DISTINCT u.id)::int FROM hr.users u JOIN hr.user_roles r ON r.user_id = u.id WHERE r.role_code = 'ACCESS_ADMIN' AND u.status = 'active'),
    (SELECT count(DISTINCT u.id)::int FROM hr.users u JOIN hr.user_roles r ON r.user_id = u.id WHERE r.role_code = 'ACCESS_APPROVER' AND u.status = 'active')
$$;
REVOKE ALL ON FUNCTION hr.deploy_status() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.deploy_status() TO hr_app;

REVOKE ALL ON FUNCTION hr.payroll_compute(date,uuid[]), hr.settlement_due(date), hr.final_leave(uuid,date), hr.settlement_compute(uuid), hr.settlement_calculate(uuid),
  hr.settlement_step(uuid,text,text,date), hr.settlement_bank(uuid), hr.settlement_guard_last_day() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.settlement_due(date), hr.settlement_calculate(uuid), hr.settlement_step(uuid,text,text,date), hr.settlement_bank(uuid) TO hr_app;
-- final_leave không tự kiểm quyền: bọc lại cho ứng dụng
CREATE FUNCTION hr.leave_at_exit(p_employee uuid, p_last_day date) RETURNS TABLE (earned numeric, used numeric, unused numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT f.* FROM hr.final_leave(p_employee, p_last_day) f WHERE hr.can('leave.read', p_employee) $$;
REVOKE ALL ON FUNCTION hr.leave_at_exit(uuid,date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.leave_at_exit(uuid,date) TO hr_app;
