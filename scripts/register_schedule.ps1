# 파이프라인(pipeline/orchestrate.py)을 Windows 작업 스케줄러에 등록한다.
#   powershell -ExecutionPolicy Bypass -File scripts\register_schedule.ps1            # 매주 월요일 06:00
#   powershell -ExecutionPolicy Bypass -File scripts\register_schedule.ps1 -Remove    # 등록 해제
# 로그인할 때도 실행하되, 이번 주(월요일 06:00 이후) 예약 실행이 이미 성공했으면 바로 끝난다(--weekly).
# 그래서 06:00에 PC가 꺼져 있었거나 실행이 실패했으면 다음에 켜고 로그인할 때 그 주 실행을 따라잡는다.
# 새 데이터셋 버전(시즌 중 갱신)은 자동으로 반영하고, master면 lock 파일만 커밋한다(--apply-dataset, push는 안 함).
# 창 없이(pythonw) 돌고 출력은 pipeline/logs/scheduled.log, 이력은 pipeline_runs에 남는다.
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
$python = Join-Path $pipeline ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $python)) { throw "가상환경이 없습니다: $python (pipeline/README.md)" }

$action = New-ScheduledTaskAction -Execute $python -Argument "orchestrate.py --trigger schedule --weekly --apply-dataset" -WorkingDirectory $pipeline
$weekly = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $At
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$logon.Delay = "PT2M"   # 로그인 직후 Docker가 뜰 시간을 조금 준다 (그 뒤로도 DB 연결을 5분 가까이 재시도)
# 노트북이 꺼져 있어 시간을 놓치면 켜고 로그인한 뒤 실행하고, 배터리일 때도 돈다. 4시간 넘으면 멈춘다
# (단계 제한 시간과 재시도를 다 써도 넘지 않는 값).
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($weekly, $logon) -Settings $settings `
    -Description "kbo-data-lab: 적재 -> 변환 -> 집계 -> 학습 -> 예측 -> 검증 (이력은 pipeline_runs)" -Force | Out-Null
"등록: $name (매주 $Day $At + 로그인할 때 따라잡기). 이력: pipeline\.venv\Scripts\python pipeline\orchestrate.py --history"
