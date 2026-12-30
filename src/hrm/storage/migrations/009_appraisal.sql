-- CHẶNG 5: ĐÁNH GIÁ ĐỊNH KỲ NỬA NĂM, XẾP LOẠI A/B/C, GOM DẦN LÊN THEO TUYẾN QUẢN LÝ.
-- Nhân viên tự đánh giá -> quản lý trực tiếp xếp loại và nộp cả nhóm -> cấp trên gom các nhóm bên dưới rồi nộp tiếp
-- -> đủ toàn công ty: giám đốc nhân sự review -> tổng giám đốc duyệt một lần.
-- Ứng dụng chỉ có quyền ĐỌC các bảng này; mọi thay đổi đi qua các hàm bên dưới, hàm tự kiểm quyền.

CREATE TABLE hr.appraisal_cycles (
  code text PRIMARY KEY CHECK (code ~ '^20\d\d-H[12]$'),
  from_date date NOT NULL,
  to_date date NOT NULL,
  self_due date NOT NULL,
  manager_due date NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','reviewed','approved')),
  opened_by uuid NOT NULL, opened_at timestamptz NOT NULL DEFAULT now(),
  reviewed_by uuid, reviewed_at timestamptz, review_note text,
  approved_by uuid, approved_at timestamptz, approval_note text,
  CHECK (manager_due >= self_due),
  CHECK (status = 'open' OR reviewed_by IS NOT NULL),
  CHECK (status <> 'approved' OR approved_by IS NOT NULL),
  CONSTRAINT appraisal_reviewer_is_not_approver CHECK (approved_by <> reviewed_by)
);
CREATE TABLE hr.appraisals (
  cycle text NOT NULL REFERENCES hr.appraisal_cycles(code),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  manager_id uuid NOT NULL REFERENCES hr.employees(id),
  self_rating text CHECK (self_rating IN ('A','B','C')), self_comment text, self_at timestamptz,
  final_rating text CHECK (final_rating IN ('A','B','C')), final_feedback text,      -- chỉ có sau khi tổng giám đốc duyệt
  PRIMARY KEY (cycle, employee_id),
  CHECK (employee_id <> manager_id)
);
CREATE INDEX ON hr.appraisals(cycle, manager_id);
CREATE INDEX ON hr.appraisals(employee_id);
-- Tách bảng: người được đánh giá không bao giờ đọc được dòng này của mình
CREATE TABLE hr.appraisal_ratings (
  cycle text NOT NULL,
  employee_id uuid NOT NULL,
  manager_id uuid NOT NULL REFERENCES hr.employees(id),
  rating text NOT NULL CHECK (rating IN ('A','B','C')),
  feedback text NOT NULL,               -- gửi nhân viên sau khi duyệt
  internal_comment text,
  recommendation text NOT NULL DEFAULT 'none' CHECK (recommendation IN ('none','raise','grade','raise_and_grade')),
  rated_by uuid NOT NULL, rated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (cycle, employee_id),
  FOREIGN KEY (cycle, employee_id) REFERENCES hr.appraisals(cycle, employee_id) ON DELETE CASCADE,
  CONSTRAINT c_has_no_recommendation CHECK (rating <> 'C' OR recommendation = 'none')
);
-- Mỗi quản lý một bộ hồ sơ: nhóm trực tiếp + các bộ hồ sơ của quản lý cấp dưới
CREATE TABLE hr.appraisal_batches (
  cycle text NOT NULL REFERENCES hr.appraisal_cycles(code),
  manager_id uuid NOT NULL REFERENCES hr.employees(id),
  parent_id uuid REFERENCES hr.employees(id),
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','submitted')),
  submitted_at timestamptz, note text,
  returned_by uuid, returned_at timestamptz, return_note text,
  PRIMARY KEY (cycle, manager_id)
);
CREATE INDEX ON hr.appraisal_batches(cycle, parent_id);

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('appraisal.read',true,'Xem hồ sơ đánh giá định kỳ'),
 ('appraisal.self',true,'Tự đánh giá'),
 ('appraisal.rate',true,'Xếp loại nhân viên do mình quản lý TRỰC TIẾP, gom và nộp lên cấp trên'),
 ('appraisal.manage',false,'Mở kỳ đánh giá, cập nhật danh sách tham gia'),
 ('appraisal.review',false,'Review kết quả đánh giá toàn công ty'),
 ('appraisal.approve',false,'Phê duyệt kết quả đánh giá toàn công ty'),
 ('appraisal.result',true,'Xem kết quả đã duyệt và đề xuất tăng lương, tăng bậc');
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['appraisal.read','appraisal.self']),
 ('MANAGER','REPORTS',ARRAY['appraisal.read','appraisal.rate','appraisal.result']),
 ('CNB','COMPANY',ARRAY['appraisal.result']),
 ('HR_DIRECTOR','COMPANY',ARRAY['appraisal.read','appraisal.result','appraisal.manage','appraisal.review']),
 ('CEO','COMPANY',ARRAY['appraisal.read','appraisal.result','appraisal.approve'])) v(r,s,ps) CROSS JOIN unnest(ps) p JOIN hr.roles ON roles.code = v.r;

CREATE FUNCTION hr.appraisal_error(p text) RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN RAISE EXCEPTION USING ERRCODE = 'HR001', MESSAGE = p; END $$;
CREATE FUNCTION hr.appraisal_require(p_perm text) RETURNS void LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM hr.my_grants() g WHERE g.permission = p_perm AND g.scope = 'COMPANY') THEN
    RAISE insufficient_privilege USING MESSAGE = 'cần quyền ' || p_perm || ' toàn công ty'; END IF;
END $$;
-- Khoá kỳ rồi trả về; mọi thao tác ghi trong một kỳ chạy tuần tự
CREATE FUNCTION hr.appraisal_lock(p_cycle text, p_status text) RETURNS hr.appraisal_cycles
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.appraisal_cycles;
BEGIN
  SELECT * INTO c FROM hr.appraisal_cycles WHERE code = p_cycle FOR UPDATE;
  IF NOT FOUND THEN PERFORM hr.appraisal_error('Không có kỳ đánh giá ' || p_cycle || '.'); END IF;
  IF c.status <> p_status THEN PERFORM hr.appraisal_error(format('Chưa đúng bước: kỳ %s đang ở trạng thái %s.', p_cycle, c.status)); END IF;
  RETURN c;
END $$;

-- Người tham gia: đang làm việc, đã qua thử việc, có quản lý trực tiếp
CREATE FUNCTION hr.appraisal_exclusion(p_employee uuid, p_to date) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT CASE
    WHEN e.manager_id IS NULL THEN 'không có quản lý trực tiếp'
    WHEN e.hire_date > p_to THEN 'vào làm sau kỳ đánh giá'
    WHEN EXISTS (SELECT 1 FROM hr.probations p WHERE p.employee_id = e.id AND p.status IN ('in_progress','submitted','reviewed')) THEN 'đang thử việc'
    WHEN NOT EXISTS (SELECT 1 FROM hr.contracts c WHERE c.employee_id = e.id AND c.contract_type <> 'probation' AND c.start_date <= p_to)
      THEN 'chưa có hợp đồng chính thức trong kỳ' END
  FROM hr.employees e WHERE e.id = p_employee
$$;

-- Lập hoặc cập nhật danh sách theo nhân sự hiện tại (người mới, người nghỉ, đổi quản lý)
CREATE FUNCTION hr.appraisal_sync(p_cycle text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.appraisal_cycles;
BEGIN
  PERFORM hr.appraisal_require('appraisal.manage');
  c := hr.appraisal_lock(p_cycle, 'open');
  CREATE TEMP TABLE IF NOT EXISTS appraisal_eligible (id uuid PRIMARY KEY, manager_id uuid) ON COMMIT DROP;
  TRUNCATE pg_temp.appraisal_eligible;
  INSERT INTO pg_temp.appraisal_eligible SELECT e.id, e.manager_id FROM hr.employees e
    WHERE (e.termination_date IS NULL OR e.termination_date >= current_date) AND hr.appraisal_exclusion(e.id, c.to_date) IS NULL;
  -- Người đã được xếp loại trong bộ hồ sơ đã nộp thì giữ nguyên
  DELETE FROM hr.appraisals a WHERE a.cycle = p_cycle AND NOT EXISTS (SELECT 1 FROM pg_temp.appraisal_eligible x WHERE x.id = a.employee_id)
    AND NOT EXISTS (SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle = a.cycle AND r.employee_id = a.employee_id);
  DELETE FROM hr.appraisal_ratings r USING pg_temp.appraisal_eligible x WHERE r.cycle = p_cycle AND r.employee_id = x.id AND r.manager_id <> x.manager_id
    AND NOT EXISTS (SELECT 1 FROM hr.appraisal_batches b WHERE b.cycle = p_cycle AND b.manager_id = r.manager_id AND b.status = 'submitted');
  UPDATE hr.appraisals a SET manager_id = x.manager_id FROM pg_temp.appraisal_eligible x
    WHERE a.cycle = p_cycle AND a.employee_id = x.id AND a.manager_id <> x.manager_id
      AND NOT EXISTS (SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle = p_cycle AND r.employee_id = a.employee_id);
  INSERT INTO hr.appraisals(cycle, employee_id, manager_id) SELECT p_cycle, x.id, x.manager_id FROM pg_temp.appraisal_eligible x ON CONFLICT DO NOTHING;
  -- Bộ hồ sơ của mọi quản lý trên tuyến
  INSERT INTO hr.appraisal_batches(cycle, manager_id)
    WITH RECURSIVE m AS (SELECT manager_id AS id FROM hr.appraisals WHERE cycle = p_cycle
                         UNION SELECT e.manager_id FROM hr.employees e JOIN m ON m.id = e.id WHERE e.manager_id IS NOT NULL)
    SELECT p_cycle, id FROM m ON CONFLICT DO NOTHING;
  UPDATE hr.appraisal_batches b SET parent_id = e.manager_id FROM hr.employees e
    WHERE b.cycle = p_cycle AND e.id = b.manager_id AND b.parent_id IS DISTINCT FROM e.manager_id;
  LOOP
    DELETE FROM hr.appraisal_batches b WHERE b.cycle = p_cycle
      AND NOT EXISTS (SELECT 1 FROM hr.appraisals a WHERE a.cycle = p_cycle AND a.manager_id = b.manager_id)
      AND NOT EXISTS (SELECT 1 FROM hr.appraisal_batches k WHERE k.cycle = p_cycle AND k.parent_id = b.manager_id);
    EXIT WHEN NOT FOUND;
  END LOOP;
  -- Bộ đã nộp mà nay thiếu người hoặc có nhóm dưới chưa nộp thì mở lại, lan lên trên
  LOOP
    UPDATE hr.appraisal_batches b SET status = 'open', returned_by = hr.me(), returned_at = now(), return_note = 'Danh sách tham gia đã thay đổi'
    WHERE b.cycle = p_cycle AND b.status = 'submitted' AND (
      EXISTS (SELECT 1 FROM hr.appraisal_batches k WHERE k.cycle = p_cycle AND k.parent_id = b.manager_id AND k.status = 'open')
      OR EXISTS (SELECT 1 FROM hr.appraisals a WHERE a.cycle = p_cycle AND a.manager_id = b.manager_id
                 AND EXISTS (SELECT 1 FROM pg_temp.appraisal_eligible x WHERE x.id = a.employee_id)
                 AND NOT EXISTS (SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle = p_cycle AND r.employee_id = a.employee_id)));
    EXIT WHEN NOT FOUND;
  END LOOP;
END $$;

CREATE FUNCTION hr.appraisal_open(p_cycle text, p_self_due date, p_manager_due date) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE y int := left(p_cycle, 4)::int; h1 boolean := right(p_cycle, 1) = '1'; f date; t date;
BEGIN
  PERFORM hr.appraisal_require('appraisal.manage');
  f := make_date(y, CASE WHEN h1 THEN 1 ELSE 7 END, 1); t := CASE WHEN h1 THEN make_date(y, 6, 30) ELSE make_date(y, 12, 31) END;
  IF current_date < date_trunc('month', t) THEN PERFORM hr.appraisal_error('Chỉ mở kỳ đánh giá từ tháng cuối của kỳ.'); END IF;
  IF p_self_due < current_date THEN PERFORM hr.appraisal_error('Hạn tự đánh giá đã qua.'); END IF;
  IF EXISTS (SELECT 1 FROM hr.appraisal_cycles WHERE code = p_cycle) THEN PERFORM hr.appraisal_error('Kỳ này đã được mở.'); END IF;
  INSERT INTO hr.appraisal_cycles(code, from_date, to_date, self_due, manager_due, opened_by) VALUES (p_cycle, f, t, p_self_due, p_manager_due, hr.me());
  PERFORM hr.appraisal_sync(p_cycle);
END $$;

CREATE FUNCTION hr.appraisal_self(p_cycle text, p_rating text, p_comment text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  IF NOT hr.has_perm('appraisal.self') THEN RAISE insufficient_privilege; END IF;
  PERFORM hr.appraisal_lock(p_cycle, 'open');
  IF EXISTS (SELECT 1 FROM hr.appraisal_ratings WHERE cycle = p_cycle AND employee_id = hr.my_employee_id()) THEN
    PERFORM hr.appraisal_error('Quản lý đã xếp loại nên không sửa được bản tự đánh giá.'); END IF;
  UPDATE hr.appraisals SET self_rating = p_rating, self_comment = p_comment, self_at = now() WHERE cycle = p_cycle AND employee_id = hr.my_employee_id();
  IF NOT FOUND THEN PERFORM hr.appraisal_error('Bạn không thuộc danh sách đánh giá của kỳ này.'); END IF;
END $$;

CREATE FUNCTION hr.appraisal_rate(p_cycle text, p_employee uuid, p_rating text, p_feedback text, p_internal text, p_recommendation text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.appraisal_cycles; a hr.appraisals;
BEGIN
  c := hr.appraisal_lock(p_cycle, 'open');
  SELECT * INTO a FROM hr.appraisals WHERE cycle = p_cycle AND employee_id = p_employee;
  IF a.manager_id IS DISTINCT FROM hr.my_employee_id() OR a.manager_id IS NULL OR NOT hr.has_perm('appraisal.rate') THEN
    PERFORM hr.appraisal_error('Chỉ quản lý trực tiếp của nhân viên trong kỳ này được xếp loại.'); END IF;
  IF EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle AND manager_id = a.manager_id AND status = 'submitted') THEN
    PERFORM hr.appraisal_error('Bạn đã nộp kết quả của nhóm; cấp trên phải trả lại thì mới sửa được.'); END IF;
  IF a.self_at IS NULL AND current_date <= c.self_due THEN
    PERFORM hr.appraisal_error(format('Nhân viên chưa tự đánh giá; hãy chờ tới hết ngày %s.', to_char(c.self_due, 'DD/MM/YYYY'))); END IF;
  INSERT INTO hr.appraisal_ratings VALUES (p_cycle, p_employee, a.manager_id, p_rating, p_feedback, p_internal, p_recommendation, hr.me(), now())
  ON CONFLICT (cycle, employee_id) DO UPDATE SET manager_id = excluded.manager_id, rating = excluded.rating, feedback = excluded.feedback,
    internal_comment = excluded.internal_comment, recommendation = excluded.recommendation, rated_by = excluded.rated_by, rated_at = now();
END $$;

CREATE FUNCTION hr.appraisal_submit(p_cycle text, p_note text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE b hr.appraisal_batches; miss text;
BEGIN
  PERFORM hr.appraisal_lock(p_cycle, 'open');
  SELECT * INTO b FROM hr.appraisal_batches WHERE cycle = p_cycle AND manager_id = hr.my_employee_id();
  IF b.manager_id IS NULL OR NOT hr.has_perm('appraisal.rate') THEN PERFORM hr.appraisal_error('Bạn không có nhóm nào phải đánh giá trong kỳ này.'); END IF;
  IF b.status = 'submitted' THEN PERFORM hr.appraisal_error('Bạn đã nộp rồi.'); END IF;
  SELECT string_agg(e.code, ', ' ORDER BY e.code) INTO miss FROM hr.appraisals a JOIN hr.employees e ON e.id = a.employee_id
    WHERE a.cycle = p_cycle AND a.manager_id = b.manager_id AND (e.termination_date IS NULL OR e.termination_date >= current_date)
      AND NOT EXISTS (SELECT 1 FROM hr.appraisal_ratings r WHERE r.cycle = p_cycle AND r.employee_id = a.employee_id);
  IF miss IS NOT NULL THEN PERFORM hr.appraisal_error('Chưa xếp loại: ' || miss || '.'); END IF;
  SELECT string_agg(hr.employee_label(k.manager_id), ', ' ORDER BY 1) INTO miss FROM hr.appraisal_batches k
    WHERE k.cycle = p_cycle AND k.parent_id = b.manager_id AND k.status = 'open';
  IF miss IS NOT NULL THEN PERFORM hr.appraisal_error('Quản lý cấp dưới chưa nộp: ' || miss || '.'); END IF;
  UPDATE hr.appraisal_batches SET status = 'submitted', submitted_at = now(), note = p_note WHERE cycle = p_cycle AND manager_id = b.manager_id;
END $$;

-- Trả lại bộ hồ sơ của một quản lý: mở lại bộ đó và mọi bộ phía trên đã gom nó
CREATE FUNCTION hr.appraisal_return(p_cycle text, p_manager uuid, p_note text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.appraisal_cycles; mine uuid := hr.my_employee_id(); chain uuid[]; ok boolean;
BEGIN
  SELECT * INTO c FROM hr.appraisal_cycles WHERE code = p_cycle FOR UPDATE;
  WITH RECURSIVE up AS (SELECT manager_id, parent_id FROM hr.appraisal_batches WHERE cycle = p_cycle AND manager_id = p_manager
    UNION SELECT b.manager_id, b.parent_id FROM hr.appraisal_batches b JOIN up ON up.parent_id = b.manager_id WHERE b.cycle = p_cycle)
  SELECT array_agg(manager_id) INTO chain FROM up;
  ok := CASE c.status
    WHEN 'reviewed' THEN EXISTS (SELECT 1 FROM hr.my_grants() g WHERE g.permission = 'appraisal.approve' AND g.scope = 'COMPANY')
    WHEN 'open' THEN
      (mine = ANY(chain) AND mine <> p_manager AND hr.has_perm('appraisal.rate')
        AND EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle AND manager_id = mine AND status = 'open'))
      OR (EXISTS (SELECT 1 FROM hr.my_grants() g WHERE g.permission = 'appraisal.review' AND g.scope = 'COMPANY')
        AND NOT EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle AND status = 'open'))
    ELSE false END;
  IF ok IS NOT TRUE THEN PERFORM hr.appraisal_error('Bạn không trả lại được bộ hồ sơ này ở bước hiện tại.'); END IF;
  IF NOT EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle AND manager_id = p_manager AND status = 'submitted') THEN
    PERFORM hr.appraisal_error('Quản lý này chưa nộp.'); END IF;
  UPDATE hr.appraisal_batches SET status = 'open', returned_by = hr.me(), returned_at = now(),
    return_note = CASE WHEN manager_id = p_manager THEN p_note ELSE 'Mở lại vì nhóm bên dưới bị trả lại' END
  WHERE cycle = p_cycle AND manager_id = ANY(chain) AND status = 'submitted';
  UPDATE hr.appraisal_cycles SET status = 'open', reviewed_by = NULL, reviewed_at = NULL, review_note = NULL WHERE code = p_cycle AND status = 'reviewed';
END $$;

CREATE FUNCTION hr.appraisal_review(p_cycle text, p_note text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$ BEGIN
  PERFORM hr.appraisal_require('appraisal.review');
  PERFORM hr.appraisal_lock(p_cycle, 'open');
  IF EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle AND status = 'open')
     OR NOT EXISTS (SELECT 1 FROM hr.appraisal_batches WHERE cycle = p_cycle) THEN
    PERFORM hr.appraisal_error('Chưa gom đủ: còn quản lý chưa nộp kết quả. Xem appraisal_progress.'); END IF;
  UPDATE hr.appraisal_cycles SET status = 'reviewed', reviewed_by = hr.me(), reviewed_at = now(), review_note = p_note WHERE code = p_cycle;
END $$;

CREATE FUNCTION hr.appraisal_approve(p_cycle text, p_note text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE c hr.appraisal_cycles;
BEGIN
  PERFORM hr.appraisal_require('appraisal.approve');
  c := hr.appraisal_lock(p_cycle, 'reviewed');
  IF c.reviewed_by = hr.me() THEN PERFORM hr.appraisal_error('Người đã review không được đồng thời là người duyệt.'); END IF;
  UPDATE hr.appraisals a SET final_rating = r.rating, final_feedback = r.feedback FROM hr.appraisal_ratings r
    WHERE a.cycle = p_cycle AND r.cycle = p_cycle AND r.employee_id = a.employee_id;
  UPDATE hr.appraisal_cycles SET status = 'approved', approved_by = hr.me(), approved_at = now(), approval_note = p_note WHERE code = p_cycle;
END $$;

-- Kết quả đã duyệt, làm căn cứ đề xuất tăng lương/bậc; không kèm nhận xét, không gồm chính người xem
CREATE FUNCTION hr.appraisal_results(p_employee uuid) RETURNS TABLE (cycle text, employee_id uuid, rating text, recommendation text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT r.cycle, r.employee_id, r.rating, r.recommendation FROM hr.appraisal_ratings r JOIN hr.appraisal_cycles c ON c.code = r.cycle AND c.status = 'approved'
  WHERE (p_employee IS NULL OR r.employee_id = p_employee) AND r.employee_id IS DISTINCT FROM hr.my_employee_id()
    AND r.employee_id IN (SELECT hr.visible_employees('appraisal.result'))
$$;
-- Quản lý phải chấm nhưng không có tài khoản đang mở với quyền appraisal.rate: kỳ sẽ bị kẹt
CREATE FUNCTION hr.appraisal_unready_managers(p_cycle text) RETURNS TABLE (manager text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT hr.employee_label(b.manager_id) FROM hr.appraisal_batches b WHERE b.cycle = p_cycle AND b.status = 'open' AND hr.has_perm('appraisal.manage')
    AND NOT EXISTS (SELECT 1 FROM hr.users u, hr.grants_of(u.id) g WHERE u.employee_id = b.manager_id AND u.status = 'active' AND g.permission = 'appraisal.rate')
  ORDER BY 1
$$;

ALTER TABLE hr.appraisal_cycles ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.appraisals ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.appraisal_ratings ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.appraisal_batches ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.appraisal_cycles FOR SELECT USING ((SELECT hr.me()) IS NOT NULL);
CREATE POLICY r ON hr.appraisals FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('appraisal.read')));
CREATE POLICY r ON hr.appraisal_batches FOR SELECT USING (manager_id = (SELECT hr.my_employee_id())
  OR (manager_id IN (SELECT hr.visible_employees('appraisal.read'))));
-- Cấp trên chỉ thấy xếp loại sau khi quản lý cấp dưới đã nộp
CREATE POLICY r ON hr.appraisal_ratings FOR SELECT USING (
  employee_id IN (SELECT hr.visible_employees('appraisal.read')) AND employee_id IS DISTINCT FROM (SELECT hr.my_employee_id())
  AND (manager_id = (SELECT hr.my_employee_id())
       OR (cycle, manager_id) IN (SELECT b.cycle, b.manager_id FROM hr.appraisal_batches b WHERE b.status = 'submitted')));

REVOKE ALL ON FUNCTION hr.appraisal_error(text), hr.appraisal_require(text), hr.appraisal_lock(text,text), hr.appraisal_exclusion(uuid,date),
  hr.appraisal_sync(text), hr.appraisal_open(text,date,date), hr.appraisal_self(text,text,text), hr.appraisal_rate(text,uuid,text,text,text,text),
  hr.appraisal_submit(text,text), hr.appraisal_return(text,uuid,text), hr.appraisal_review(text,text), hr.appraisal_approve(text,text),
  hr.appraisal_results(uuid), hr.appraisal_unready_managers(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.appraisal_sync(text), hr.appraisal_open(text,date,date), hr.appraisal_self(text,text,text),
  hr.appraisal_rate(text,uuid,text,text,text,text), hr.appraisal_submit(text,text), hr.appraisal_return(text,uuid,text),
  hr.appraisal_review(text,text), hr.appraisal_approve(text,text), hr.appraisal_results(uuid), hr.appraisal_unready_managers(text) TO hr_app;
GRANT SELECT ON hr.appraisal_cycles, hr.appraisals, hr.appraisal_ratings, hr.appraisal_batches TO hr_app;
