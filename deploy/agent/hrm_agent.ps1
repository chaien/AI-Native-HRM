<#
Đo CPU, RAM, ổ đĩa của máy Windows và gửi về màn hình vận hành mỗi phút. Không cần cài thêm phần mềm.
Cần Windows 10, Windows Server 2016 trở lên. Mở PowerShell bằng "Run as administrator" rồi chạy:

    powershell -ExecutionPolicy Bypass -File hrm_agent.ps1 -Install -Url https://van-hanh.congty.vn -Name may-cham-cong
    powershell -ExecutionPolicy Bypass -File hrm_agent.ps1 -Uninstall

Chỉ gửi ba con số phần trăm và tên máy. Không nhận lệnh từ ngoài, không mở cổng, chạy bằng tài khoản ít quyền LOCAL SERVICE.
#>
param([switch]$Install, [switch]$Uninstall, [string]$Url, [string]$Name, [string]$Dir = "$env:ProgramFiles\HrmAgent", [int]$Loops = 0, [int]$Pause = 10)
$ErrorActionPreference = 'Stop'
$Task = 'HRM Agent'
$Config = Join-Path $Dir 'agent.json'
$Log = Join-Path $Dir 'agent.log'

function Write-Log([string]$Text) {
    if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 1MB) { Clear-Content $Log }
    Add-Content -Path $Log -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Text" -Encoding UTF8
}

function Get-Cpu { [double]((Get-CimInstance Win32_Processor | Measure-Object LoadPercentage -Average).Average) }

function Get-MemAndDisk {
    $os = Get-CimInstance Win32_OperatingSystem
    # DriveType 3 = ổ cứng gắn trong; bỏ qua USB, CD, ổ mạng. Lấy ổ đầy nhất.
    $full = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Where-Object { $_.Size -gt 0 } |
        ForEach-Object { 100 * (1 - $_.FreeSpace / $_.Size) } | Measure-Object -Maximum
    @{ mem = 100 * (1 - $os.FreePhysicalMemory / $os.TotalVisibleMemorySize); disk = [double]$full.Maximum }
}

function Start-Agent {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = 'SilentlyContinue'
    $c = Get-Content $Config -Raw -Encoding UTF8 | ConvertFrom-Json
    $state = ''; $n = 0
    while ($true) {
        try {
            # Đo CPU sáu lần trong một phút rồi lấy trung bình; lần đầu chỉ đo một lần để báo ngay
            $samples = if ($state) { 1..6 | ForEach-Object { Start-Sleep -Seconds $Pause; Get-Cpu } } else { Get-Cpu }
            $m = Get-MemAndDisk
            $body = @{ server = $c.name; cpu = [math]::Round(($samples | Measure-Object -Average).Average, 1); mem = [math]::Round($m.mem, 1); disk = [math]::Round($m.disk, 1) }
            Invoke-RestMethod -Method Post -Uri "$($c.url)/api/metrics" -Headers @{ Authorization = "Bearer $($c.token)" } -ContentType 'application/json' `
                -Body ($body | ConvertTo-Json -Compress) -TimeoutSec 15 -UseBasicParsing | Out-Null
            $now = 'OK'
        } catch { $now = "LOI $($_.Exception.Message)" }
        if ($now -ne $state) { Write-Log $now }     # chỉ ghi khi đổi trạng thái
        if ($now -ne 'OK' -and -not $state) { Start-Sleep -Seconds $Pause }
        $state = $now
        $n++; if ($Loops -and $n -ge $Loops) { return }
    }
}

function Assert-Admin {
    $me = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Hãy mở PowerShell bằng "Run as administrator" rồi chạy lại.' }
}

function Remove-Agent {
    if (Get-ScheduledTask -TaskName $Task -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $Task
        Unregister-ScheduledTask -TaskName $Task -Confirm:$false
    }
}

function Install-Agent {
    $Url = $Url.TrimEnd('/')
    if ($Url -notmatch '^https://[^/\s]+$') { throw 'Cần -Url dạng https://van-hanh.congty.vn' }
    if ($Name -cnotmatch '^[a-z0-9][a-z0-9.-]{0,62}$') { throw 'Cần -Name chỉ gồm chữ thường không dấu, số, dấu chấm, gạch.' }
    $secure = Read-Host "Dán mã của máy $Name (lệnh: hrm agent-token $Name)" -AsSecureString     # không hiện, không lưu vào lịch sử lệnh
    $token = (New-Object Net.NetworkCredential('', $secure)).Password.Trim()
    if ($token -notmatch '^[0-9a-f]{64}$') { throw 'Mã không đúng dạng: phải là 64 ký tự 0-9, a-f.' }

    Remove-Agent
    New-Item -ItemType Directory -Force $Dir | Out-Null
    # Chỉ SYSTEM, Administrators và LOCAL SERVICE đọc được thư mục (có mã của máy); LOCAL SERVICE chỉ ghi được nhật ký
    icacls $Dir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' '*S-1-5-19:(OI)(CI)RX' | Out-Null
    if ($LASTEXITCODE) { throw 'Không đặt được quyền cho thư mục cài đặt.' }
    $target = Join-Path $Dir 'hrm_agent.ps1'
    if ($PSCommandPath -ne $target) { Copy-Item $PSCommandPath $target -Force }
    @{ url = $Url; name = $Name; token = $token } | ConvertTo-Json | Set-Content $Config -Encoding UTF8
    Set-Content $Log '' -Encoding UTF8
    icacls $Log /grant '*S-1-5-19:M' | Out-Null
    if ($LASTEXITCODE) { throw 'Không đặt được quyền cho tệp nhật ký.' }

    $exe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $action = New-ScheduledTaskAction -Execute $exe -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$target`""
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
    $who = New-ScheduledTaskPrincipal -UserId 'LOCALSERVICE' -LogonType ServiceAccount
    Register-ScheduledTask -TaskName $Task -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings -Principal $who | Out-Null
    Start-ScheduledTask -TaskName $Task

    foreach ($i in 1..30) {      # chờ lần gửi đầu tiên của chính tác vụ vừa cài
        Start-Sleep -Seconds 2
        $line = Get-Content $Log -Encoding UTF8 | Where-Object { $_ } | Select-Object -Last 1
        if ($line -match ' OK$') { Write-Host "Xong. $Name đã gửi được số liệu và sẽ tự chạy khi máy khởi động."; return }
        if ($line) { throw "Đã cài nhưng chưa gửi được: $line. Agent sẽ tự thử lại; xem $Log" }
    }
    throw "Đã cài nhưng tác vụ '$Task' không chạy. Kiểm tra trong Task Scheduler."
}

if ($Install) { Assert-Admin; Install-Agent }
elseif ($Uninstall) { Assert-Admin; Remove-Agent; if (Test-Path $Config) { Remove-Item $Dir -Recurse -Force }; Write-Host 'Đã gỡ.' }
else { Start-Agent }
