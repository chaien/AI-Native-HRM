-- CHẶNG 1: ONBOARDING. Bảng checklist mang cột phase để chặng nghỉ việc dùng lại:
-- quyền áp dụng luôn là phase || '.read' / '.manage' / '.template'.

CREATE TABLE hr.checklist_templates (
  code text PRIMARY KEY,
  phase text NOT NULL CHECK (phase IN ('onboarding')),
  name text NOT NULL
);

CREATE TABLE hr.checklist_template_tasks (
  template_code text NOT NULL REFERENCES hr.checklist_templates(code),
  position int NOT NULL,
  title text NOT NULL,
  description text,
  assignee text NOT NULL CHECK (assignee IN ('employee','manager','hr','unit')),
  assignee_unit_id uuid REFERENCES hr.org_units(id),
  due_offset_days int NOT NULL,     -- so với ngày vào làm; âm = trước ngày vào làm
  required boolean NOT NULL DEFAULT true,
  PRIMARY KEY (template_code, position),
  CHECK ((assignee = 'unit') = (assignee_unit_id IS NOT NULL))
);

CREATE TABLE hr.checklists (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  phase text NOT NULL CHECK (phase IN ('onboarding')),
  template_code text NOT NULL REFERENCES hr.checklist_templates(code),
  anchor_date date NOT NULL,
  status text NOT NULL DEFAULT 'in_progress' CHECK (status IN ('in_progress','completed','cancelled')),
  started_by uuid NOT NULL,
  started_at timestamptz NOT NULL DEFAULT now(),
  closed_by uuid,
  closed_at timestamptz,
  close_note text
);
CREATE UNIQUE INDEX checklist_one_active ON hr.checklists(employee_id, phase) WHERE status = 'in_progress';

-- Việc được sao chép từ mẫu lúc bắt đầu: sửa mẫu không ảnh hưởng checklist đang chạy
CREATE TABLE hr.checklist_tasks (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  checklist_id uuid NOT NULL REFERENCES hr.checklists(id),
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  phase text NOT NULL,
  title text NOT NULL,
  description text,
  assignee text NOT NULL CHECK (assignee IN ('employee','manager','hr','unit')),
  assignee_unit_id uuid REFERENCES hr.org_units(id),
  due_date date NOT NULL,
  required boolean NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done','skipped')),
  done_by uuid,
  done_at timestamptz,
  note text,
  CHECK ((assignee = 'unit') = (assignee_unit_id IS NOT NULL)),
  CHECK (status <> 'skipped' OR note IS NOT NULL),
  CHECK ((status = 'pending') = (done_by IS NULL))
);
CREATE INDEX ON hr.checklist_tasks(checklist_id);
CREATE INDEX ON hr.checklist_tasks(employee_id);
CREATE INDEX ON hr.checklist_tasks(assignee_unit_id);

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('task.work',false,'Xem và hoàn thành công việc được giao cho mình hoặc đơn vị mình'),
 ('onboarding.read',true,'Theo dõi tiến độ tiếp nhận nhân viên'),
 ('onboarding.manage',true,'Bắt đầu, điều chỉnh và kết thúc tiếp nhận nhân viên'),
 ('onboarding.template',false,'Tạo, sửa mẫu checklist tiếp nhận');
INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT v.* FROM (VALUES
 ('EMPLOYEE','task.work','COMPANY'), ('EMPLOYEE','onboarding.read','SELF'),
 ('MANAGER','onboarding.read','REPORTS'),
 ('HR_STAFF','onboarding.read','UNIT'), ('HR_STAFF','onboarding.manage','UNIT'),
 ('HR_DIRECTOR','onboarding.read','COMPANY'), ('HR_DIRECTOR','onboarding.manage','COMPANY'),
 ('HR_DIRECTOR','onboarding.template','COMPANY')) v(r,p,s)
JOIN hr.roles ON roles.code = v.r;

-- Việc giao cho tôi, tính một lần cho cả câu truy vấn. Người được giao xác định tại thời điểm xem:
-- đổi quản lý thì việc đi theo quản lý mới.
CREATE FUNCTION hr.my_task_ids(p_open_only boolean) RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  WITH me AS (SELECT e.id, e.org_unit_id FROM hr.employees e WHERE e.id = hr.my_employee_id() AND hr.has_perm('task.work')),
  mine AS (
    SELECT t.id, t.status, t.checklist_id FROM hr.checklist_tasks t JOIN me ON t.employee_id = me.id WHERE t.assignee = 'employee'
    UNION ALL SELECT t.id, t.status, t.checklist_id FROM hr.checklist_tasks t JOIN hr.employees e ON e.id = t.employee_id
      JOIN me ON e.manager_id = me.id WHERE t.assignee = 'manager'
    UNION ALL SELECT t.id, t.status, t.checklist_id FROM hr.checklist_tasks t JOIN me ON t.assignee_unit_id = me.org_unit_id
      WHERE t.assignee = 'unit')
  SELECT m.id FROM mine m JOIN hr.checklists c ON c.id = m.checklist_id
  WHERE NOT p_open_only OR (m.status = 'pending' AND c.status = 'in_progress')
$$;
-- Không ai tự quản lý checklist của chính mình
CREATE FUNCTION hr.can_manage_checklist(p_phase text, p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT p_employee IS DISTINCT FROM hr.my_employee_id() AND hr.can(p_phase || '.manage', p_employee) $$;

-- Hồ sơ đã đủ chưa: chỉ trả có/không, không trả giá trị (HR theo dõi được mà không thấy lương)
CREATE FUNCTION hr.onboarding_readiness(p_employee uuid)
RETURNS TABLE (manager boolean, personal_info boolean, identity_and_bank boolean, contract boolean, compensation boolean, system_account boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
  SELECT e.manager_id IS NOT NULL,
    EXISTS (SELECT 1 FROM hr.employee_personal WHERE employee_id = e.id AND date_of_birth IS NOT NULL AND phone IS NOT NULL),
    EXISTS (SELECT 1 FROM hr.employee_identity WHERE employee_id = e.id AND national_id IS NOT NULL AND bank_account IS NOT NULL),
    EXISTS (SELECT 1 FROM hr.contracts WHERE employee_id = e.id),
    EXISTS (SELECT 1 FROM hr.compensation WHERE employee_id = e.id),
    EXISTS (SELECT 1 FROM hr.users WHERE employee_id = e.id AND status = 'active')
  FROM hr.employees e WHERE e.id = p_employee AND hr.can('onboarding.read', e.id)
$$;

CREATE FUNCTION hr.guard_checklist_task() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog
AS $$ BEGIN
  IF TG_OP = 'UPDATE' AND (NEW.checklist_id, NEW.employee_id, NEW.phase, NEW.title, NEW.description, NEW.assignee, NEW.assignee_unit_id, NEW.due_date, NEW.required)
     IS DISTINCT FROM (OLD.checklist_id, OLD.employee_id, OLD.phase, OLD.title, OLD.description, OLD.assignee, OLD.assignee_unit_id, OLD.due_date, OLD.required)
  THEN RAISE insufficient_privilege USING MESSAGE = 'nội dung công việc là bất biến'; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER guard BEFORE UPDATE ON hr.checklist_tasks FOR EACH ROW EXECUTE FUNCTION hr.guard_checklist_task();

-- Checklist đã đóng thì khoá mọi việc bên trong; việc phải khớp nhân viên của checklist
CREATE FUNCTION hr.checklist_open(p_checklist uuid, p_employee uuid, p_phase text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$ SELECT EXISTS (SELECT 1 FROM hr.checklists WHERE id = p_checklist AND employee_id = p_employee
                     AND phase = p_phase AND status = 'in_progress') $$;

ALTER TABLE hr.checklist_templates ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.checklist_template_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.checklists ENABLE ROW LEVEL SECURITY;
ALTER TABLE hr.checklist_tasks ENABLE ROW LEVEL SECURITY;

CREATE POLICY r ON hr.checklist_templates FOR SELECT USING (hr.has_perm(phase || '.manage') OR hr.has_perm(phase || '.template'));
CREATE POLICY i ON hr.checklist_templates FOR INSERT WITH CHECK (hr.has_perm(phase || '.template'));
CREATE POLICY u ON hr.checklist_templates FOR UPDATE USING (hr.has_perm(phase || '.template'));
-- Bảng con: quyền suy ra từ mẫu cha (chính sách của bảng cha áp dụng trong subquery)
CREATE POLICY r ON hr.checklist_template_tasks FOR SELECT USING (
  EXISTS (SELECT 1 FROM hr.checklist_templates t WHERE t.code = template_code));
CREATE POLICY i ON hr.checklist_template_tasks FOR INSERT WITH CHECK (
  EXISTS (SELECT 1 FROM hr.checklist_templates t WHERE t.code = template_code AND hr.has_perm(t.phase || '.template')));
CREATE POLICY d ON hr.checklist_template_tasks FOR DELETE USING (
  EXISTS (SELECT 1 FROM hr.checklist_templates t WHERE t.code = template_code AND hr.has_perm(t.phase || '.template')));

-- Đọc danh sách: dạng "IN (SELECT ...)" không tương quan để PostgreSQL chỉ tính phạm vi một lần
CREATE POLICY r ON hr.checklists FOR SELECT USING (
  phase = 'onboarding' AND employee_id IN (SELECT hr.visible_employees('onboarding.read')));
CREATE POLICY i ON hr.checklists FOR INSERT WITH CHECK (
  hr.can_manage_checklist(phase, employee_id) AND started_by = hr.me() AND status = 'in_progress');
CREATE POLICY u ON hr.checklists FOR UPDATE USING (status = 'in_progress' AND hr.can_manage_checklist(phase, employee_id))
  WITH CHECK (status IN ('completed','cancelled') AND closed_by = hr.me() AND hr.can_manage_checklist(phase, employee_id));

CREATE POLICY r ON hr.checklist_tasks FOR SELECT USING (
  id IN (SELECT hr.my_task_ids(false)) OR
  (phase = 'onboarding' AND employee_id IN (SELECT hr.visible_employees('onboarding.read'))));
CREATE POLICY i ON hr.checklist_tasks FOR INSERT WITH CHECK (
  status = 'pending' AND hr.can_manage_checklist(phase, employee_id) AND hr.checklist_open(checklist_id, employee_id, phase));
CREATE POLICY u ON hr.checklist_tasks FOR UPDATE
  USING (hr.checklist_open(checklist_id, employee_id, phase) AND
    (hr.can_manage_checklist(phase, employee_id) OR (status = 'pending' AND id IN (SELECT hr.my_task_ids(true)))))
  WITH CHECK ((done_by IS NULL OR done_by = hr.me()) AND
    (hr.can_manage_checklist(phase, employee_id) OR (status = 'done' AND id IN (SELECT hr.my_task_ids(true)))));

REVOKE ALL ON FUNCTION hr.my_task_ids(boolean), hr.can_manage_checklist(text,uuid), hr.onboarding_readiness(uuid),
  hr.guard_checklist_task(), hr.checklist_open(uuid,uuid,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hr.my_task_ids(boolean), hr.can_manage_checklist(text,uuid), hr.onboarding_readiness(uuid),
  hr.checklist_open(uuid,uuid,text) TO hr_app;
GRANT SELECT, INSERT ON hr.checklist_templates, hr.checklist_template_tasks, hr.checklists, hr.checklist_tasks TO hr_app;
GRANT UPDATE (name) ON hr.checklist_templates TO hr_app;
GRANT DELETE ON hr.checklist_template_tasks TO hr_app;
GRANT UPDATE (status, closed_by, closed_at, close_note) ON hr.checklists TO hr_app;
GRANT UPDATE (status, done_by, done_at, note) ON hr.checklist_tasks TO hr_app;

INSERT INTO hr.checklist_templates VALUES ('CHUAN','onboarding','Tiếp nhận tiêu chuẩn');
INSERT INTO hr.checklist_template_tasks(template_code, position, title, description, assignee, due_offset_days, required) VALUES
 ('CHUAN',1,'Gửi thư mời nhận việc và hướng dẫn ngày đầu',NULL,'hr',-7,true),
 ('CHUAN',2,'Đề nghị tạo tài khoản và cấp quyền hệ thống','Người quản trị quyền dùng access_user_create_propose','hr',-5,true),
 ('CHUAN',3,'Chuẩn bị chỗ ngồi, máy tính, thẻ ra vào',NULL,'hr',-2,true),
 ('CHUAN',4,'Phân công người hướng dẫn và kế hoạch tuần đầu',NULL,'manager',-2,true),
 ('CHUAN',5,'Nộp hồ sơ giấy tờ bản gốc','CCCD, bằng cấp, số BHXH, tài khoản nhận lương','employee',0,true),
 ('CHUAN',6,'Ký hợp đồng và ghi nhận trên hệ thống','Dùng contract_add','hr',0,true),
 ('CHUAN',7,'Kiểm tra, bổ sung thông tin cá nhân','Dùng employee_update và employee_identity_propose','employee',3,true),
 ('CHUAN',8,'Đọc và cam kết nội quy, an toàn thông tin',NULL,'employee',3,true),
 ('CHUAN',9,'Thống nhất mục tiêu công việc giai đoạn đầu',NULL,'manager',7,true),
 ('CHUAN',10,'Trao đổi sau 30 ngày làm việc',NULL,'manager',30,false);
