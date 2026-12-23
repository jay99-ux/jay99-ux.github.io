# 처음 한 번 실행: GitHub 토큰 저장 + 매일 아침 자동 실행 등록 + 바로 한 번 수집
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
trap { Write-Host ""; Write-Host ("오류: " + $_.Exception.Message) -ForegroundColor Red; Read-Host "Enter 를 누르면 닫혀요"; exit 1 }
Write-Host ""
Write-Host "== Jay 펀드 자료 수집기 설치 ==" -ForegroundColor Cyan
Write-Host "GitHub 토큰(github_pat_...)을 붙여 넣고 Enter 를 누르세요. (화면에는 보이지 않아요)"
$sec = Read-Host -AsSecureString "토큰"
$sec | ConvertFrom-SecureString | Set-Content (Join-Path $Here "token.dat")
Write-Host "토큰을 이 PC의 내 계정에서만 풀 수 있게 암호화해 저장했어요 (token.dat)." -ForegroundColor Green

$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ("-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"" + (Join-Path $Here "collect_funds.ps1") + "`"")
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 6:20am
$set     = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
Register-ScheduledTask -TaskName "Jay 펀드 자료 수집" -Action $action -Trigger $trigger -Settings $set -Description "금융투자협회 펀드 자료를 받아 jay99-ux.github.io 에 올림" -Force | Out-Null
Write-Host "작업 스케줄러에 등록했어요: 평일 오전 6시 20분 (PC가 꺼져 있었으면 켜진 뒤 바로 실행)" -ForegroundColor Green

Write-Host ""
Write-Host "지금 한 번 수집해 볼게요. 처음에는 월간 자료까지 받아서 3~5분 걸려요..." -ForegroundColor Cyan
& (Join-Path $Here "collect_funds.ps1")
$ok = ($LASTEXITCODE -eq 0)
Write-Host ""
if ($ok) { Write-Host "성공했어요. 이 창은 닫아도 됩니다." -ForegroundColor Green }
else { Write-Host "수집 중 오류가 났어요. 위의 '실패' 줄을 캡처해서 보내 주세요. (토큰은 화면에 나오지 않아요)" -ForegroundColor Red }
Write-Host "아무 키나 누르면 닫혀요 (여기에 아무것도 붙여 넣지 마세요)"; [void][Console]::ReadKey($true)
