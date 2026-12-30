-- LỚP LƯU TRỮ: bảng dữ liệu.
-- Nguyên tắc: mỗi NHÓM DỮ LIỆU có độ nhạy khác nhau nằm ở một bảng riêng, để
-- Row-Level Security (002) kiểm soát được cả "dòng nào" lẫn "nhóm trường nào".

CREATE TABLE hr.org_units (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  code text NOT NULL UNIQUE,
  name text NOT NULL,
  parent_id uuid REFERENCES hr.org_units(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (parent_id <> id)
);
CREATE INDEX ON hr.org_units(parent_id);

CREATE SEQUENCE hr.employee_code_seq;

-- Thông tin cơ bản (danh bạ nội bộ)
CREATE TABLE hr.employees (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  code text NOT NULL UNIQUE,
  full_name text NOT NULL,
  work_email text UNIQUE,
  job_title text NOT NULL,
  org_unit_id uuid NOT NULL REFERENCES hr.org_units(id),
  manager_id uuid REFERENCES hr.employees(id),
  hire_date date NOT NULL,
  termination_date date,          -- ngày làm việc cuối cùng
  termination_reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (manager_id <> id),
  CHECK (termination_date >= hire_date)
);
CREATE INDEX ON hr.employees(org_unit_id);
CREATE INDEX ON hr.employees(manager_id);

-- Dữ liệu cá nhân
CREATE TABLE hr.employee_personal (
  employee_id uuid PRIMARY KEY REFERENCES hr.employees(id),
  date_of_birth date,
  gender text,
  phone text,
  personal_email text,
  address text,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Dữ liệu định danh và tài khoản nhận lương (rất nhạy cảm)
CREATE TABLE hr.employee_identity (
  employee_id uuid PRIMARY KEY REFERENCES hr.employees(id),
  national_id text UNIQUE,
  tax_code text,
  social_insurance_no text,
  bank_name text,
  bank_account text,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hr.contracts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  contract_no text NOT NULL UNIQUE,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  contract_type text NOT NULL CHECK (contract_type IN ('probation','fixed_term','indefinite')),
  start_date date NOT NULL,
  end_date date,
  created_by uuid NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (end_date >= start_date),
  CHECK (contract_type = 'indefinite' OR end_date IS NOT NULL),
  CHECK (contract_type <> 'indefinite' OR end_date IS NULL)
);
CREATE INDEX ON hr.contracts(employee_id);

CREATE TABLE hr.leave_types (
  code text PRIMARY KEY,
  name text NOT NULL,
  annual_days numeric,            -- NULL: không giới hạn theo quỹ
  prorated boolean NOT NULL DEFAULT false
);
CREATE TABLE hr.holidays (day date PRIMARY KEY, name text NOT NULL);

-- Ghi đè quỹ phép cho từng người; không có dòng thì dùng công thức chung
CREATE TABLE hr.leave_entitlements (
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  leave_type text NOT NULL REFERENCES hr.leave_types(code),
  year int NOT NULL,
  days numeric NOT NULL CHECK (days >= 0),
  PRIMARY KEY (employee_id, leave_type, year)
);

CREATE TABLE hr.leave_requests (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  leave_type text NOT NULL REFERENCES hr.leave_types(code),
  start_date date NOT NULL,
  end_date date NOT NULL,
  working_days int NOT NULL CHECK (working_days > 0),
  reason text,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','cancelled')),
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid,
  decided_at timestamptz,
  decision_note text,
  CHECK (end_date >= start_date),
  CONSTRAINT leave_no_overlap EXCLUDE USING gist
    (employee_id WITH =, daterange(start_date, end_date, '[]') WITH &&)
    WHERE (status IN ('pending','approved'))
);

-- ===== Phân quyền =====
CREATE TABLE hr.users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  username text NOT NULL UNIQUE,
  external_id text NOT NULL UNIQUE,   -- định danh bất biến do IdP cấp (sub/oid)
  display_name text NOT NULL,
  employee_id uuid UNIQUE REFERENCES hr.employees(id),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','locked')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hr.permissions (
  code text PRIMARY KEY,
  description text NOT NULL,
  -- true: quyền áp trên từng nhân viên nên cần phạm vi dữ liệu; false: chỉ dùng COMPANY
  employee_scoped boolean NOT NULL
);

CREATE TABLE hr.roles (
  code text PRIMARY KEY,
  name text NOT NULL,
  description text NOT NULL DEFAULT ''
);

CREATE TABLE hr.role_grants (
  role_code text NOT NULL REFERENCES hr.roles(code),
  permission text NOT NULL REFERENCES hr.permissions(code),
  scope text NOT NULL CHECK (scope IN ('SELF','REPORTS','UNIT','COMPANY')),
  PRIMARY KEY (role_code, permission, scope)
);

CREATE TABLE hr.user_roles (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id uuid NOT NULL REFERENCES hr.users(id),
  role_code text NOT NULL REFERENCES hr.roles(code),
  org_unit_id uuid REFERENCES hr.org_units(id),  -- mốc cho phạm vi UNIT; NULL: đơn vị của chính user
  valid_from date NOT NULL DEFAULT current_date,
  valid_to date,
  CHECK (valid_to >= valid_from),
  UNIQUE NULLS NOT DISTINCT (user_id, role_code, org_unit_id)
);

-- ===== Yêu cầu thay đổi cần hai người (người đề nghị khác người duyệt) =====
CREATE TABLE hr.change_kinds (
  kind text PRIMARY KEY,
  name text NOT NULL,
  propose_permission text NOT NULL REFERENCES hr.permissions(code),
  approve_permission text NOT NULL REFERENCES hr.permissions(code)
);

CREATE TABLE hr.change_requests (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind text NOT NULL REFERENCES hr.change_kinds(kind),
  target_employee_id uuid REFERENCES hr.employees(id),
  target_user_id uuid REFERENCES hr.users(id),
  summary text NOT NULL,          -- không chứa giá trị nhạy cảm
  payload jsonb NOT NULL,
  reason text NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','cancelled')),
  requested_by uuid NOT NULL REFERENCES hr.users(id),
  requested_at timestamptz NOT NULL DEFAULT now(),
  decided_by uuid REFERENCES hr.users(id),
  decided_at timestamptz,
  decision_note text,
  CONSTRAINT four_eyes CHECK (status NOT IN ('approved','rejected')
                              OR (decided_by IS NOT NULL AND decided_by <> requested_by))
);
CREATE INDEX ON hr.change_requests(status);

CREATE TABLE hr.compensation (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id uuid NOT NULL REFERENCES hr.employees(id),
  base_salary numeric(18,2) NOT NULL CHECK (base_salary >= 0),
  allowance numeric(18,2) NOT NULL DEFAULT 0 CHECK (allowance >= 0),
  currency text NOT NULL DEFAULT 'VND',
  effective_from date NOT NULL,
  change_request_id bigint NOT NULL REFERENCES hr.change_requests(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (employee_id, effective_from)
);

-- ===== Nhật ký: chỉ ghi thêm =====
CREATE TABLE hr.audit_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  user_id uuid,
  external_id text,
  client_id text,
  tool text NOT NULL,
  args jsonb NOT NULL,
  outcome text NOT NULL CHECK (outcome IN ('ok','denied','invalid','error')),
  detail text
);
CREATE INDEX ON hr.audit_log(at);
CREATE INDEX ON hr.audit_log(user_id, at);
