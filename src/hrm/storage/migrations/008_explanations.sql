-- GIẢI TRÌNH CÔNG VÀ TRỪ CÔNG (sửa quy tắc của chặng 3 và 4).
-- Đi muộn quá 30 phút (ca chuẩn: sau 8:30) hoặc về sớm quá 30 phút (trước 16:30) mà giải trình không được duyệt: trừ nửa công.
-- Vi phạm cả hai mốc: phải nghỉ phép bù, không có phép được duyệt thì trừ một công.

UPDATE hr.change_kinds SET name = 'Giải trình công' WHERE kind = 'attendance_correction';
UPDATE hr.permissions SET description = 'Giải trình đi muộn, về sớm, quên chấm công' WHERE code = 'attendance.correct.propose';
UPDATE hr.permissions SET description = 'Duyệt giải trình công' WHERE code = 'attendance.correct.approve';
-- Giải trình đi muộn/về sớm không cần sửa giờ
ALTER TABLE hr.attendance_corrections DROP CONSTRAINT attendance_corrections_check;
ALTER TABLE hr.payroll_lines ALTER COLUMN paid_days TYPE numeric(5,1);
ALTER TABLE hr.payroll_lines ADD COLUMN half_days int NOT NULL DEFAULT 0, ADD COLUMN lost_days int NOT NULL DEFAULT 0;

DROP FUNCTION hr.attendance_days(uuid[],date,date);
CREATE FUNCTION hr.attendance_days(p_employees uuid[], p_from date, p_to date)
RETURNS TABLE (employee_id uuid, day date, shift_code text, status text, check_in timestamptz, check_out timestamptz, corrected boolean,
               late_minutes int, early_minutes int, worked_minutes int, overtime_minutes int,
               work_credit numeric, late_limit timestamptz, early_limit timestamptz)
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
      s_start + interval '30 minutes' AS late_limit, s_end - interval '30 minutes' AS early_limit,
      -- Chỉ có một lần chấm: nửa đầu ca là giờ vào, nửa sau ca là giờ ra
      coalesce(c.check_in, CASE WHEN p.first_at < p.last_at OR p.first_at < s_start + (s_end - s_start) / 2 THEN p.first_at END) AS t_in,
      coalesce(c.check_out, CASE WHEN p.first_at < p.last_at OR p.last_at >= s_start + (s_end - s_start) / 2 THEN p.last_at END) AS t_out,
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
              WHERE oe.employee_id = st.employee_id), 0)::int,
    -- Công của ngày: vi phạm một mốc trừ nửa công (giải trình được duyệt thì không trừ); vi phạm cả hai mốc thì mất công, phải nghỉ phép bù.
    -- Thiếu giờ vào/ra được coi là vi phạm mốc phía đó.
    CASE WHEN st.status IN ('ok','late_or_early','missing_punch','absent') THEN
      CASE (coalesce(t_in >= late_limit + interval '1 minute', true))::int + (coalesce(t_out < early_limit, true))::int
        WHEN 0 THEN 1 WHEN 1 THEN CASE WHEN st.corrected THEN 1 ELSE 0.5 END ELSE 0 END END,
    late_limit, early_limit
  FROM st
$$;
REVOKE ALL ON FUNCTION hr.attendance_days(uuid[],date,date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.attendance_days(uuid[],date,date) TO hr_app;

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
