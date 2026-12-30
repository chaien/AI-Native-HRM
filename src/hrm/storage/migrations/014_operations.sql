-- MÀN HÌNH VẬN HÀNH: dịch vụ web riêng (src/hrm/ops), không đi qua MCP.
-- Nối database bằng role hr_ops: KHÔNG có quyền trên bảng nào, chỉ gọi được bốn hàm hr.ops_* dưới đây.
-- Các hàm chỉ trả số đếm, số đo máy chủ, và tên tài khoản đã truy cập hôm nay: không có hồ sơ, số tiền hay nội dung người dùng nhập.

INSERT INTO hr.permissions(code, employee_scoped, description) VALUES ('ops.view',false,'Xem màn hình vận hành hệ thống');
INSERT INTO hr.roles VALUES ('OPERATOR','Vận hành hệ thống','Xem tình trạng hệ thống trên màn hình vận hành; không xem dữ liệu nhân sự');
INSERT INTO hr.role_grants(role_code, permission, scope) VALUES ('OPERATOR','ops.view','COMPANY');

-- Khác hr.begin_session: chỉ mở phiên cho người có ops.view, và không kích hoạt việc nghiệp vụ đến hạn (chạy được trong giao dịch chỉ đọc)
CREATE FUNCTION hr.ops_session(p_external_id text) RETURNS TABLE (username text, display_name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE u hr.users;
BEGIN
  PERFORM set_config('hr.user_id', '', true);
  SELECT * INTO u FROM hr.users x WHERE x.external_id = p_external_id AND x.status = 'active';
  IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM hr.grants_of(u.id) g WHERE g.permission = 'ops.view') THEN RETURN; END IF;
  PERFORM set_config('hr.user_id', u.id::text, true);
  RETURN QUERY SELECT u.username, u.display_name;
END $$;

CREATE FUNCTION hr.ops_log_login(p_external_id text) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE ok boolean := EXISTS (SELECT 1 FROM hr.ops_session(p_external_id));
BEGIN
  INSERT INTO hr.audit_log(user_id, external_id, client_id, tool, args, outcome)
    VALUES ((SELECT id FROM hr.users WHERE external_id = p_external_id), p_external_id, 'ops', 'ops:login', '{}', CASE WHEN ok THEN 'ok' ELSE 'denied' END);
  RETURN ok;
END $$;

-- Số đo của máy chủ do agent gửi về (deploy/agent). Máy trên Google Cloud thì đọc thẳng từ Cloud Monitoring, không lưu ở đây.
CREATE TABLE hr.server_metrics (
  server text NOT NULL CHECK (server ~ '^[a-z0-9][a-z0-9.-]{0,62}$'),
  at timestamptz NOT NULL DEFAULT now(),
  cpu real NOT NULL CHECK (cpu BETWEEN 0 AND 100),
  mem real NOT NULL CHECK (mem BETWEEN 0 AND 100),
  disk real NOT NULL CHECK (disk BETWEEN 0 AND 100),      -- phân vùng đầy nhất
  PRIMARY KEY (server, at)
);
ALTER TABLE hr.server_metrics ENABLE ROW LEVEL SECURITY;   -- không có policy: chỉ vào được qua hai hàm dưới

CREATE FUNCTION hr.ops_record_metrics(p_server text, p_cpu real, p_mem real, p_disk real) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog
AS $$
  DELETE FROM hr.server_metrics WHERE server = p_server AND at < now() - interval '30 days';
  INSERT INTO hr.server_metrics(server, cpu, mem, disk) VALUES (p_server, p_cpu, p_mem, p_disk) ON CONFLICT DO NOTHING;
$$;

CREATE FUNCTION hr.ops_facts() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog
AS $$
DECLARE
  m0 date := date_trunc('month', current_date);
BEGIN
  IF hr.has_perm('ops.view') IS NOT TRUE THEN RAISE insufficient_privilege USING MESSAGE = 'cần quyền ops.view'; END IF;
  RETURN jsonb_build_object(
    'now', now(),
    'people', (SELECT jsonb_build_object(
        'total', count(*) FILTER (WHERE hire_date <= current_date AND (termination_date IS NULL OR termination_date >= current_date)),
        'joined_month', count(*) FILTER (WHERE hire_date BETWEEN m0 AND current_date),
        'joining_soon', count(*) FILTER (WHERE hire_date > current_date),
        'added_7d', count(*) FILTER (WHERE created_at >= current_date - 6)) FROM hr.employees),
    'joined', (SELECT jsonb_agg(jsonb_build_object('month', m::date, 'count', (SELECT count(*) FROM hr.employees e
        WHERE e.hire_date >= m::date AND e.hire_date < (m + interval '1 month')::date AND e.hire_date <= current_date)) ORDER BY m)
      FROM generate_series(m0::timestamp - interval '11 months', m0::timestamp, '1 month') m),
    -- Người dùng truy cập hôm nay, kể cả vào màn hình này; không gồm tác vụ tự động
    'access', (SELECT coalesce(jsonb_agg(x ORDER BY x.last DESC), '[]') FROM (
        SELECT u.display_name AS name, u.username, min(l.at) AS first, max(l.at) AS last, count(*) AS calls,
          count(*) FILTER (WHERE l.outcome = 'denied') AS denied, bool_or(l.client_id = 'ops') AS ops, bool_or(l.client_id IS DISTINCT FROM 'ops') AS claude
        FROM hr.audit_log l LEFT JOIN hr.users u ON u.id = l.user_id
        WHERE l.at >= current_date::timestamptz AND l.client_id IS DISTINCT FROM 'cli' AND l.external_id IS NOT NULL
        GROUP BY l.external_id, u.display_name, u.username ORDER BY 4 DESC LIMIT 500) x),
    'servers', (SELECT coalesce(jsonb_agg(x ORDER BY x.name), '[]') FROM (
        SELECT s.server AS name, max(b.last) AS last, coalesce(jsonb_agg(jsonb_build_object('at', b.t, 'cpu', b.cpu, 'mem', b.mem, 'disk', b.disk) ORDER BY b.t) FILTER (WHERE b.t > now() - interval '24 hours'), '[]') AS points,
          (SELECT to_jsonb(n) FROM (SELECT cpu, mem, disk FROM hr.server_metrics z WHERE z.server = s.server ORDER BY at DESC LIMIT 1) n) AS current,
          (SELECT jsonb_build_object('cpu', max(cpu), 'mem', max(mem), 'disk', max(disk)) FROM hr.server_metrics z
            WHERE z.server = s.server AND z.at > now() - interval '24 hours') AS peak,
          (SELECT avg(cpu) FROM hr.server_metrics z WHERE z.server = s.server AND z.at > now() - interval '15 minutes') AS cpu_15m
        FROM (SELECT DISTINCT server FROM hr.server_metrics WHERE at > now() - interval '7 days') s
        LEFT JOIN LATERAL (SELECT date_bin('15 minutes', at, '2020-01-01') AS t, round(avg(cpu)::numeric,1) AS cpu, round(avg(mem)::numeric,1) AS mem,
            round(avg(disk)::numeric,1) AS disk, max(at) AS last FROM hr.server_metrics z
            WHERE z.server = s.server AND z.at > now() - interval '7 days' GROUP BY 1) b ON true
        GROUP BY s.server) x),
    'system', jsonb_build_object(
      'errors_24h', (SELECT count(*) FROM hr.audit_log WHERE at >= now() - interval '24 hours' AND outcome = 'error'),
      'etl_ok', (SELECT max(at) FROM hr.audit_log WHERE tool IN ('cli:etl-attendance','attendance_sync_run') AND outcome = 'ok'),
      'etl_error', (SELECT max(at) FROM hr.audit_log WHERE tool = 'cli:etl-attendance' AND outcome = 'error'),
      'migrations', (SELECT migrations FROM hr.deploy_status())));
END $$;

REVOKE ALL ON FUNCTION hr.ops_session(text), hr.ops_log_login(text), hr.ops_record_metrics(text,real,real,real), hr.ops_facts() FROM PUBLIC;
GRANT USAGE ON SCHEMA hr TO hr_ops;
GRANT EXECUTE ON FUNCTION hr.ops_session(text), hr.ops_log_login(text), hr.ops_record_metrics(text,real,real,real), hr.ops_facts() TO hr_ops;
