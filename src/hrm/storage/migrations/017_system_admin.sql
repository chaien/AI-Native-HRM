-- QUẢN TRỊ HỆ THỐNG: tạo tài khoản và cấp năm vai trò quản trị, kỹ thuật mà không qua duyệt.
-- Dùng để dựng bộ máy quản trị ban đầu; vai trò nghiệp vụ (nhân sự, lương, duyệt) vẫn cần hai người.

-- Có giá trị = tài khoản do quản trị hệ thống tạo thẳng; NULL = tạo qua đề nghị và duyệt, hoặc bằng dòng lệnh
ALTER TABLE hr.users ADD COLUMN created_by uuid REFERENCES hr.users(id);

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('access.system',false,'Tạo tài khoản và cấp vai trò quản trị, kỹ thuật cho tài khoản đó, không qua duyệt');
INSERT INTO hr.roles VALUES ('SYSTEM_ADMIN','Quản trị hệ thống',
 'Tạo tài khoản và gán ACCESS_ADMIN, ACCESS_APPROVER, AUDITOR, ETL_SERVICE, OPERATOR cho tài khoản đó, không cần duyệt; không xem dữ liệu nhân sự');
INSERT INTO hr.role_grants(role_code, permission, scope) VALUES
 ('SYSTEM_ADMIN','access.system','COMPANY'), ('SYSTEM_ADMIN','access.read','COMPANY');

-- Database tự giữ giới hạn: tài khoản tạo thẳng không gắn được với nhân viên (nếu gắn sẽ đọc được hồ sơ, lương của người đó),
-- chỉ năm vai trò, chỉ cho tài khoản được tạo thẳng, không cho chính mình.
CREATE POLICY i_system ON hr.users FOR INSERT WITH CHECK (
  hr.has_perm('access.system') AND created_by = hr.me() AND employee_id IS NULL AND status = 'active');
CREATE POLICY i_system ON hr.user_roles FOR INSERT WITH CHECK (
  hr.has_perm('access.system') AND user_id <> hr.me() AND org_unit_id IS NULL
  AND role_code IN ('ACCESS_ADMIN','ACCESS_APPROVER','AUDITOR','ETL_SERVICE','OPERATOR')
  AND EXISTS (SELECT 1 FROM hr.users u WHERE u.id = user_id AND u.created_by IS NOT NULL));

-- Tài khoản đầu tiên. Chưa có mật khẩu nên chưa ai vào được cho tới khi chạy `hrm set-password system`
-- (hoặc `hrm bootstrap-user system --external-id ...` nếu đăng nhập qua IdP).
-- Database cũ đã có người tên system thì giữ nguyên người đó, không tự cấp quyền.
WITH u AS (
  INSERT INTO hr.users(username, external_id, display_name) VALUES ('system','local:system','Quản trị hệ thống')
  ON CONFLICT DO NOTHING RETURNING id),
r AS (INSERT INTO hr.user_roles(user_id, role_code) SELECT id, 'SYSTEM_ADMIN' FROM u)
INSERT INTO hr.audit_log(tool, args, outcome) SELECT 'cli:migrate', '{"username":"system","roles":["SYSTEM_ADMIN"]}', 'ok' FROM u;
