INSERT INTO hr.permissions(code, employee_scoped, description) VALUES
 ('org.read',false,'Xem cơ cấu tổ chức'),
 ('org.write',false,'Tạo, đổi tên đơn vị; đề nghị chuyển đơn vị cha'),
 ('org.approve',false,'Duyệt chuyển đơn vị cha'),
 ('employee.read',true,'Xem thông tin cơ bản của nhân viên'),
 ('employee.personal.read',true,'Xem dữ liệu cá nhân (ngày sinh, điện thoại, địa chỉ)'),
 ('employee.identity.read',true,'Xem CCCD, mã số thuế, BHXH, tài khoản ngân hàng'),
 ('employee.create',true,'Tạo hồ sơ nhân viên mới trong đơn vị thuộc phạm vi'),
 ('employee.write',true,'Sửa họ tên, email công việc, chức danh'),
 ('employee.personal.write',true,'Sửa dữ liệu cá nhân'),
 ('employee.identity.propose',true,'Đề nghị sửa dữ liệu định danh, tài khoản ngân hàng'),
 ('employee.identity.approve',true,'Duyệt sửa dữ liệu định danh, tài khoản ngân hàng'),
 ('employee.transfer.propose',true,'Đề nghị điều chuyển đơn vị, quản lý, chức danh'),
 ('employee.transfer.approve',true,'Duyệt điều chuyển'),
 ('employee.terminate.propose',true,'Đề nghị cho nghỉ việc'),
 ('employee.terminate.approve',true,'Duyệt nghỉ việc'),
 ('contract.read',true,'Xem hợp đồng lao động'),
 ('contract.write',true,'Thêm hợp đồng lao động'),
 ('compensation.read',true,'Xem lương và phụ cấp'),
 ('compensation.propose',true,'Đề nghị thay đổi lương'),
 ('compensation.approve',true,'Duyệt thay đổi lương'),
 ('leave.read',true,'Xem đơn nghỉ và quỹ phép'),
 ('leave.request',true,'Tạo đơn nghỉ'),
 ('leave.approve',true,'Duyệt đơn nghỉ (không tự duyệt)'),
 ('leave.manage',true,'Đặt quỹ phép riêng và khai báo ngày lễ'),
 ('report.read',false,'Chạy báo cáo tổng hợp (số liệu vẫn theo phạm vi dữ liệu)'),
 ('access.read',false,'Xem người dùng, vai trò, quyền'),
 ('access.manage',false,'Đề nghị cấp/thu quyền; khoá/mở tài khoản'),
 ('access.approve',false,'Duyệt thay đổi quyền'),
 ('audit.read',false,'Tra cứu nhật ký truy cập');

INSERT INTO hr.change_kinds VALUES
 ('compensation_change','Thay đổi lương','compensation.propose','compensation.approve'),
 ('identity_update','Sửa định danh/tài khoản ngân hàng','employee.identity.propose','employee.identity.approve'),
 ('transfer','Điều chuyển','employee.transfer.propose','employee.transfer.approve'),
 ('termination','Nghỉ việc','employee.terminate.propose','employee.terminate.approve'),
 ('org_move','Chuyển đơn vị cha','org.write','org.approve'),
 ('user_create','Tạo tài khoản truy cập','access.manage','access.approve'),
 ('role_assign','Gán vai trò','access.manage','access.approve'),
 ('role_revoke','Thu hồi vai trò','access.manage','access.approve'),
 ('role_save','Tạo/sửa định nghĩa vai trò','access.manage','access.approve');

INSERT INTO hr.roles VALUES
 ('EMPLOYEE','Nhân viên','Tự phục vụ: hồ sơ, lương, phép của chính mình'),
 ('MANAGER','Quản lý','Nhân viên dưới quyền theo tuyến quản lý; không xem lương'),
 ('HR_STAFF','Chuyên viên nhân sự','Hồ sơ trong đơn vị được phân công; không xem lương'),
 ('CNB','Chuyên viên lương thưởng','Xem và đề nghị thay đổi lương toàn công ty'),
 ('HR_DIRECTOR','Giám đốc nhân sự','Xem toàn bộ hồ sơ và duyệt thay đổi nhân sự'),
 ('ACCESS_ADMIN','Quản trị quyền','Đề nghị cấp quyền, khoá tài khoản; không xem dữ liệu nhân sự'),
 ('ACCESS_APPROVER','Duyệt quyền','Duyệt thay đổi quyền; không xem dữ liệu nhân sự'),
 ('AUDITOR','Kiểm toán','Tra cứu nhật ký và cấu hình quyền');

INSERT INTO hr.role_grants(role_code, permission, scope)
SELECT r, p, s FROM (VALUES
 ('EMPLOYEE','SELF',ARRAY['employee.read','employee.personal.read','employee.personal.write','employee.identity.read',
   'employee.identity.propose','contract.read','compensation.read','leave.read','leave.request']),
 ('EMPLOYEE','UNIT',ARRAY['employee.read']),
 ('EMPLOYEE','COMPANY',ARRAY['org.read']),
 ('MANAGER','REPORTS',ARRAY['employee.read','leave.read','leave.approve','employee.transfer.propose']),
 ('MANAGER','COMPANY',ARRAY['org.read','report.read']),
 ('HR_STAFF','UNIT',ARRAY['employee.read','employee.create','employee.write','employee.personal.read','employee.personal.write',
   'employee.identity.read','employee.identity.propose','employee.transfer.propose','employee.terminate.propose',
   'contract.read','contract.write','leave.read','leave.manage']),
 ('HR_STAFF','COMPANY',ARRAY['org.read','org.write','report.read']),
 ('CNB','COMPANY',ARRAY['org.read','report.read','employee.read','contract.read','compensation.read','compensation.propose']),
 ('HR_DIRECTOR','COMPANY',ARRAY['org.read','org.write','org.approve','report.read','employee.read','employee.personal.read',
   'employee.identity.read','employee.identity.approve','employee.transfer.approve','employee.terminate.approve',
   'contract.read','compensation.read','compensation.approve','leave.read','leave.approve','leave.manage']),
 ('ACCESS_ADMIN','COMPANY',ARRAY['org.read','access.read','access.manage']),
 ('ACCESS_APPROVER','COMPANY',ARRAY['org.read','access.read','access.approve']),
 ('AUDITOR','COMPANY',ARRAY['audit.read','access.read'])
) v(r,s,ps), unnest(ps) p;

INSERT INTO hr.leave_types VALUES
 ('annual','Phép năm',12,true),
 ('sick','Nghỉ ốm',NULL,false),
 ('unpaid','Nghỉ không lương',NULL,false),
 ('wedding','Nghỉ kết hôn',3,false),
 ('maternity','Thai sản',NULL,false);
