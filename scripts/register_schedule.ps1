# 파이프라인(pipeline/orchestrate.py)을 Windows 작업 스케줄러에 등록한다.
#   powershell -ExecutionPolicy Bypass -File scripts\register_schedule.ps1            # 매주 월요일 06:00
#   powershell -ExecutionPolicy Bypass -File scripts\register_schedule.ps1 -Remove    # 등록 해제
# 바뀐 데이터가 없으면 학습·예측은 건너뛰므로 자주 돌려도 1분 안쪽이다. Docker(MySQL)가 떠 있어야 한다.
param(
    [string]$Day = "Monday",
    [string]$At = "06:00",
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$name = "kbo-data-lab-pipeline"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    "등록 해제: $name"
    return
}

$pipeline = Join-Path $PSScriptRoot "..\pipeline" | Resolve-Path
$python = Join-Path $pipeline ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "가상환경이 없습니다: $python (pipeline/README.md)" }

$action = New-ScheduledTaskAction -Execute $python -Argument "orchestrate.py --trigger schedule" -WorkingDirectory $pipeline
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $At
# 노트북이 꺼져 있어 시간을 놓치면 켜고 로그인한 뒤 실행하고, 배터리일 때도 돈다. 4시간 넘으면 멈춘다
# (단계 제한 시간과 재시도를 다 써도 넘지 않는 값).
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Description "kbo-data-lab: 적재 -> 변환 -> 집계 -> 학습 -> 예측 -> 검증 (이력은 pipeline_runs)" -Force | Out-Null
"등록: $name (매주 $Day $At). 이력: pipeline\.venv\Scripts\python pipeline\orchestrate.py --history"
