-- CHẶNG 2: THỬ VIỆC.
-- Quy trình: quản lý trực tiếp TRÌNH -> giám đốc nhân sự REVIEW -> tổng giám đốc PHÊ DUYỆT.
-- in_progress -> submitted -> reviewed -> passed | failed; bước 2 và 3 có thể trả lại về in_progress.

CREATE TABLE hr.probations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  start_date date NOT NULL,
  end_date date NOT NULL,
  goals text[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'in_progress'
    CHECK (status IN ('in_progress','submitted','reviewed','passed','failed','cancelled')),
  feedback text,                    -- nhận xét gửi nhân viên, chỉ có sau khi phê duyệt
  cancel_reason text,
  started_by uuid NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  closed_at timestamptz,
  CHECK (end_date >= start_date),
  CONSTRAINT probation_max_2_months CHECK (end_date < start_date + interval '2 months')
);
CREATE UNIQUE INDEX probation_one_active ON hr.probations(employee_id) WHERE status IN ('in_progress','submitted','reviewed');
CREATE INDEX ON hr.probations(employee_id);

-- Hợp đồng thử việc theo cùng giới hạn (NOT VALID: không xét lại dữ liệu cũ)
ALTER TABLE hr.contracts ADD CONSTRAINT probation_contract_max_2_months
  CHECK (contract_type <> 'probation' OR end_date < start_date + interval '2 months') NOT VALID;

-- Mỗi lần trình là một dòng: bị trả lại thì trình dòng mới, lịch sử được giữ nguyên
CREATE TABLE hr.probation_evaluations (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  probation_id bigint NOT NULL REFERENCES hr.probations(id),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  recommendation text NOT NULL CHECK (recommendation IN ('pass','fail')),
  goal_results jsonb NOT NULL DEFAULT '[]',
  internal_comment text NOT NULL,       -- chỉ quản lý, nhân sự, tổng giám đốc xem
  employee_feedback text NOT NULL,      -- chuyển cho nhân viên sau khi phê duyệt
  submitted_by uuid NOT NULL,
  submitted_at timestamptz NOT NULL DEFAULT now(),
  review_decision text CHECK (review_decision IN ('endorse','return')),
  review_note text,
  reviewed_by uuid,
  reviewed_at timestamptz,
  approval_decision text CHECK (approval_decision IN ('approve','return')),
  approval_note text,
  approved_by uuid,
  approved_at timestamptz,
  CHECK ((review_decision IS NULL) = (reviewed_by IS NULL)),
  CHECK ((approval_decision IS NULL) = (approved_by IS NULL)),
  CHECK (approval_decision IS NULL OR review_decision = 'endorse'),
  CONSTRAINT reviewer_is_not_approver CHECK (approved_by <> reviewed_by)
);
CREATE INDEX ON hr.probation_evaluations(probation_id);

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('probation.read',true,'Theo dõi thử việc và kết quả đánh giá'),
 ('probation.manage',true,'Mở, huỷ kỳ thử việc'),
 ('probation.submit',true,'Trình đánh giá thử việc (chỉ với nhân viên do mình quản lý TRỰC TIẾP)'),
 ('probation.review',true,'Review đánh giá thử việc trước khi trình tổng giám đốc'),
 ('probation.approve',true,'Phê duyệt kết quả thử việc');
INSERT INTO hr.roles VALUES ('CEO','Tổng giám đốc','Phê duyệt kết quả thử việc; xem hồ sơ cơ bản và báo cáo toàn công ty');
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT v.* FROM (VALUES
 ('EMPLOYEE','probation.read','SELF'),
 ('MANAGER','probation.read','REPORTS'), ('MANAGER','probation.submit','REPORTS'),
 ('HR_STAFF','probation.read','UNIT'), ('HR_STAFF','probation.manage','UNIT'),
 ('HR_DIRECTOR','probation.read','COMPANY'), ('HR_DIRECTOR','probation.manage','COMPANY'), ('HR_DIRECTOR','probation.review','COMPANY'),
 ('CEO','org.read','COMPANY'), ('CEO','report.read','COMPANY'), ('CEO','employee.read','COMPANY'),
 ('CEO','probation.read','COMPANY'), ('CEO','probation.approve','COMPANY')) v(r,p,s)
JOIN hr.roles ON roles.code = v.r;

-- Người đang đăng nhập có được làm bước p_step với nhân viên này không. Không ai xử lý hồ sơ của chính mình.
CREATE FUNCTION hr.can_probation(p_step text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT p_employee IS DISTINCT FROM hr.my_employee_id() AND hr.can('probation.' || p_step, p_employee)
    AND (p_step <> 'submit' OR EXISTS (SELECT 1 FROM hr.employees WHERE id = p_employee AND manager_id = hr.my_employee_id()))
$$;
CREATE FUNCTION hr.has_official_contract(p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT hr.can('probation.read', p_employee) AND EXISTS (
        SELECT 1 FROM hr.contracts WHERE employee_id = p_employee AND contract_type <> 'probation') $$;

-- Từng bước chỉ ghi được phần của mình, đúng lúc, đứng tên mình
CREATE FUNCTION hr.guard_probation_evaluation() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE st text;
BEGIN
  IF current_user <> 'hr_app' THEN RETURN NEW; END IF;
  SELECT status INTO st FROM hr.probations WHERE id = NEW.probation_id AND employee_id = NEW.employee_id;
  IF TG_OP = 'INSERT' THEN
    IF st IS DISTINCT FROM 'in_progress' OR NEW.submitted_by IS DISTINCT FROM hr.me()
       OR NEW.reviewed_by IS NOT NULL OR NEW.approved_by IS NOT NULL OR NOT hr.can_probation('submit', NEW.employee_id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'không được trình đánh giá'; END IF;
  ELSIF st = 'submitted' AND OLD.reviewed_by IS NULL THEN
    IF NEW.reviewed_by IS DISTINCT FROM hr.me() OR NEW.approved_by IS NOT NULL OR NOT hr.can_probation('review', NEW.employee_id) THEN
      RAISE insufficient_privilege USING MESSAGE = 'không được review'; END IF;
  ELSIF st = 'reviewed' AND OLD.approved_by IS NULL THEN
    IF NEW.approved_by IS DISTINCT FROM hr.me() OR NOT hr.can_probation('approve', NEW.employee_id)
       OR (NEW.review_decision, NEW.review_note, NEW.reviewed_by, NEW.reviewed_at)
          IS DISTINCT FROM (OLD.review_decision, OLD.review_note, OLD.reviewed_by, OLD.reviewed_at) THEN
      RAISE insufficient_privilege USING MESSAGE = 'không được phê duyệt'; END IF;
  ELSE RAISE insufficient_privilege USING MESSAGE = 'sai bước quy trình';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE INSERT OR UPDATE ON hr.probation_evaluations FOR EACH ROW EXECUTE FUNCTION hr.guard_probation_evaluation();

-- Trạng thái chỉ chuyển được khi lần trình mới nhất đã mang đúng quyết định của chính người đang thao tác
CREATE FUNCTION hr.guard_probation() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$
DECLARE ev hr.probation_evaluations; ok boolean;
BEGIN
  IF current_user <> 'hr_app' THEN RETURN NEW; END IF;
  SELECT * INTO ev FROM hr.probation_evaluations WHERE probation_id = OLD.id ORDER BY id DESC LIMIT 1;
  ok := CASE OLD.status || '>' || NEW.status
    WHEN 'in_progress>in_progress' THEN hr.can_probation('submit', OLD.employee_id) OR hr.can_probation('manage', OLD.employee_id)
    WHEN 'in_progress>submitted' THEN ev.submitted_by = hr.me() AND ev.reviewed_by IS NULL
    WHEN 'submitted>reviewed' THEN ev.reviewed_by = hr.me() AND ev.review_decision = 'endorse'
    WHEN 'submitted>in_progress' THEN ev.reviewed_by = hr.me() AND ev.review_decision = 'return'
    WHEN 'reviewed>passed' THEN ev.approved_by = hr.me() AND ev.approval_decision = 'approve' AND ev.recommendation = 'pass'
    WHEN 'reviewed>failed' THEN ev.approved_by = hr.me() AND ev.approval_decision = 'approve' AND ev.recommendation = 'fail'
    WHEN 'reviewed>in_progress' THEN ev.approved_by = hr.me() AND ev.approval_decision = 'return'
    ELSE NEW.status = 'cancelled' AND OLD.status IN ('in_progress','submitted','reviewed') AND hr.can_probation('manage', OLD.employee_id)
  END;
  IF ok IS NOT TRUE THEN RAISE insufficient_privilege USING MESSAGE = 'sai bước quy trình thử việc'; END IF;
  IF NEW.goals IS DISTINCT FROM OLD.goals AND OLD.status <> 'in_progress' THEN
    RAISE insufficient_privilege USING MESSAGE = 'không được sửa mục tiêu sau khi trình'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.probations FOR EACH ROW EXECUTE FUNCTION hr.guard_probation();

ALTER TABLE hr.probations ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.probation_evaluations ENABLE ROW LEVEL SECURITY;
CREATE POLICY r ON hr.probations FOR SELECT USING (employee_id IN (SELECT hr.visible_employees('probation.read')));
CREATE POLICY i ON hr.probations FOR INSERT WITH CHECK (
  status = 'in_progress' AND started_by = hr.me() AND hr.can_probation('manage', employee_id));
CREATE POLICY u ON hr.probations FOR UPDATE USING (
  hr.can_probation('manage', employee_id) OR hr.can_probation('submit', employee_id)
  OR hr.can_probation('review', employee_id) OR hr.can_probation('approve', employee_id));
-- Người đang thử việc không bao giờ đọc được bản đánh giá nội bộ về mình
CREATE POLICY r ON hr.probation_evaluations FOR SELECT USING (
  employee_id IN (SELECT hr.visible_employees('probation.read')) AND employee_id IS DISTINCT FROM (SELECT hr.my_employee_id()));
CREATE POLICY i ON hr.probation_evaluations FOR INSERT WITH CHECK (hr.can_probation('submit', employee_id));
CREATE POLICY u ON hr.probation_evaluations FOR UPDATE USING (
  hr.can_probation('review', employee_id) OR hr.can_probation('approve', employee_id));

REVOKE ALL ON FUNCTION hr.can_probation(text,uuid), hr.has_official_contract(uuid), hr.guard_probation(), hr.guard_probation_evaluation() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.can_probation(text,uuid), hr.has_official_contract(uuid) TO hr_app;
GRANT SELECT, INSERT ON hr.probations, hr.probation_evaluations TO hr_app;
GRANT UPDATE (goals, status, feedback, cancel_reason, closed_at) ON hr.probations TO hr_app;
GRANT UPDATE (review_decision, review_note, reviewed_by, reviewed_at, approval_decision, approval_note, approved_by, approved_at)
  ON hr.probation_evaluations TO hr_app;
