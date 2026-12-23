# Jay-Fund-Collector
# 금융투자협회 전자공시에서 펀드 자료를 받아 jay99-ux.github.io 저장소에 올립니다.
# (금융투자협회 사이트가 해외 GitHub 서버 접속을 막아서, 국내 PC가 대신 받아 올림)
# 매일 아침 작업 스케줄러가 실행합니다. 직접 실행해도 됩니다.
$ErrorActionPreference = "Stop"
$Here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$Repo  = "jay99-ux/jay99-ux.github.io"
$Url   = "https://dis.kofia.or.kr/proframeWeb/XMLSERVICES/"
$Log   = Join-Path $Here "log.txt"
$Codes = @(111,112,113,114,121,122,123,124,125,131,132,133,140,151,152,153,154,155,161,162,163,164,165,166,170,181,185,182,183,184,190,
           211,212,213,214,221,222,223,224,225,231,232,233,240,251,252,253,254,255,261,262,263,264,265,266,270,281,285,282,283,284,290)

function Write-Log($msg) {
  $line = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + "  " + $msg
  Write-Host $line
  Add-Content -Path $Log -Value $line -Encoding UTF8
}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Call-Kofia($svc, $fn, $dto, $fields) {
  $inner = ($fields.GetEnumerator() | ForEach-Object { "<$($_.Key)>$($_.Value)</$($_.Key)>" }) -join ""
  $body = "<?xml version=`"1.0`" encoding=`"utf-8`"?>`n<message><proframeHeader><pfmAppName>FS-DIS2</pfmAppName>" +
          "<pfmSvcName>$svc</pfmSvcName><pfmFnName>$fn</pfmFnName></proframeHeader><systemHeader></systemHeader>" +
          "<$dto>$inner</$dto></message>"
  $wc = New-Object System.Net.WebClient
  $wc.Encoding = [Text.Encoding]::UTF8
  $wc.Headers["Content-Type"] = "text/xml; charset=utf-8"
  $wc.Headers["Referer"] = "https://dis.kofia.or.kr/"
  $wc.Headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) jay-fund-collector"
  $text = $wc.UploadString($Url, "POST", $body)
  return [xml]$text
}

function Rows($xml, $tag, $keep) {
  $out = New-Object System.Collections.ArrayList
  foreach ($n in $xml.SelectNodes("//$tag")) {
    $o = [ordered]@{}
    foreach ($k in $keep) { $c = $n.SelectSingleNode($k); $o[$k] = if ($c) { $c.InnerText.Trim() } else { "" } }
    [void]$out.Add($o)
  }
  return ,$out
}

function Get-Token {
  $f = Join-Path $Here "token.dat"
  if (-not (Test-Path $f)) { throw "token.dat 이 없습니다. 설치.bat 을 먼저 실행하세요." }
  $sec = Get-Content $f | ConvertTo-SecureString
  $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}

function Upload($path, $obj, $token) {
  $json = $obj | ConvertTo-Json -Depth 6 -Compress
  $api = "https://api.github.com/repos/$Repo/contents/$path"
  $h = @{ Authorization = "Bearer $token"; "User-Agent" = "jay-fund-collector"; Accept = "application/vnd.github+json" }
  $sha = $null
  try { $sha = (Invoke-RestMethod -Uri $api -Headers $h -Method Get).sha } catch { }
  $payload = @{ message = "펀드 자료 업로드 (PC) $path"; content = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)) }
  if ($sha) { $payload.sha = $sha }
  $bodyBytes = [Text.Encoding]::UTF8.GetBytes(($payload | ConvertTo-Json -Compress))
  Invoke-RestMethod -Uri $api -Headers $h -Method Put -Body $bodyBytes -ContentType "application/json; charset=utf-8" | Out-Null
  Write-Log ("올림: $path (" + [math]::Round($json.Length / 1024) + " KB)")
}

# 0) 저장소에 더 새로운 수집기가 있으면 바꿔 끼우고 새 버전으로 실행 (고칠 때마다 파일을 다시 받지 않아도 되게)
if (-not $env:JAY_FUND_UPDATED) {
  try {
    $wc = New-Object System.Net.WebClient
    $wc.Encoding = [Text.Encoding]::UTF8
    $latest = $wc.DownloadString("https://raw.githubusercontent.com/$Repo/main/tools/pc/collect_funds.ps1?t=" + [DateTime]::Now.Ticks)
    $self = $MyInvocation.MyCommand.Path
    $current = [IO.File]::ReadAllText($self, [Text.Encoding]::UTF8)
    if ($latest.Length -gt 1000 -and $latest.Contains("Jay-Fund-Collector") -and $latest.TrimStart([char]0xFEFF) -ne $current.TrimStart([char]0xFEFF)) {
      [IO.File]::WriteAllText($self, $latest.TrimStart([char]0xFEFF), (New-Object Text.UTF8Encoding($true)))
      Write-Log "수집기를 최신 버전으로 업데이트했어요"
      $env:JAY_FUND_UPDATED = "1"
      & powershell -NoProfile -ExecutionPolicy Bypass -File $self
      exit $LASTEXITCODE
    }
  } catch { Write-Log ("업데이트 확인 건너뜀: " + $_.Exception.Message) }
}

try {
  Write-Log "===== 수집 시작"
  $token = Get-Token

  # 1) 자료가 있는 가장 최근 기준일 (주요증감펀드로 확인)
  $flowKeep = @("tmpV2","tmpV3","tmpV4","tmpV7","tmpV8","tmpV9","tmpV10")
  $base = $null; $first = $null
  for ($back = 0; $back -lt 10 -and -not $base; $back++) {
    $d = (Get-Date).AddDays(-$back)
    if ($d.DayOfWeek -eq "Saturday" -or $d.DayOfWeek -eq "Sunday") { continue }
    $ds = $d.ToString("yyyyMMdd")
    $x = Call-Kofia "DISMainFlucFundSO" "select" "DISCondFuncDTO" ([ordered]@{tmpV30=$ds; tmpV3=""; tmpV5=""; tmpV4=""; tmpV7="1"; tmpV9="1"; tmpV40="100000000"})
    $r = Rows $x "selectMeta" $flowKeep
    if ($r.Count -gt 0) { $base = $ds; $first = $r }
  }
  if (-not $base) { throw "최근 10일 안에 자료가 있는 기준일을 찾지 못했습니다" }
  Write-Log "기준일 $base"

  # 2) 순매수·순매도 (전일 / 전주말 / 전월말) — 펀드 유형별로 받아야 MMF에 묻히지 않음
  #    02 주식 03 혼합주식 04 혼합채권 01 채권 13 투자계약 06 파생 07 부동산 08 실물 09 재간접 11 특별자산 12 혼합자산 14 기업성장
  $types = @("02","03","04","01","13","06","07","08","09","11","12","14")
  $flows = [ordered]@{}
  foreach ($gb in @("1","2","3")) {
    $acc = New-Object System.Collections.ArrayList
    foreach ($ty in $types) {
      try {
        $x = Call-Kofia "DISMainFlucFundSO" "select" "DISCondFuncDTO" ([ordered]@{tmpV30=$base; tmpV3=$ty; tmpV5=""; tmpV4=""; tmpV7="1"; tmpV9=$gb; tmpV40="100000000"})
        foreach ($r in (Rows $x "selectMeta" $flowKeep)) { [void]$acc.Add($r) }
      } catch { Write-Log "  유형 $ty / $gb 실패: $($_.Exception.Message)" }
    }
    $flows[$gb] = $acc
  }
  Write-Log ("순매수·순매도 행: 전일 " + $flows["1"].Count + ", 전주말 " + $flows["2"].Count + ", 전월말 " + $flows["3"].Count)

  # 3) 주간 수익률 (기준가격등락률, 공모, 설정원본 100억 이상만 보관)
  $x = Call-Kofia "DISFundStdPrcRateSO" "select" "DISCondFuncDTO" ([ordered]@{tmpV30=$base; tmpV3=""; tmpV4=""; tmpV5=""; tmpV7="1"; tmpV11=""; tmpV12=""; tmpV50=""; tmpV51=""})
  $all = Rows $x "selectMeta" @("tmpV1","tmpV2","tmpV3","tmpV5","tmpV10","tmpV12","tmpV13")
  $x = $null
  $weekly = New-Object System.Collections.ArrayList
  foreach ($r in $all) { $v = 0.0; if ([double]::TryParse($r["tmpV5"], [ref]$v) -and $v -ge 10000) { [void]$weekly.Add($r) } }
  Write-Log ("주간 후보 " + $weekly.Count + " / 전체 " + $all.Count)

  Upload "data/funds/pc_daily.json" ([ordered]@{ base_date = $base; uploaded_at = (Get-Date -Format "yyyy-MM-ddTHH:mm:sszzz"); flows = $flows; weekly = $weekly }) $token

  # 4) 1개월·1년 수익률 (월 1회: 이번 달 자료를 아직 안 올렸을 때만)
  $month = (Get-Date).ToString("yyyyMM")
  $mark = Join-Path $Here "monthly_done.txt"
  $done = if (Test-Path $mark) { (Get-Content $mark -Raw).Trim() } else { "" }
  if ($done -ne $month) {
    $mrows = New-Object System.Collections.ArrayList
    $keep = @("fundNm","koreanShotNm","netAsstotAmt","ropGb1","ropGb5","ropGb10","riskRate","standardCd")
    foreach ($c in $Codes) {
      try {
        $x = Call-Kofia "DISFundMngResResSO" "fundROPCmp" "DISFundMngResResDTO" ([ordered]@{standardDt=$month; manageResBrnCd=$c; fundGb=""; mngScl="Y"; standardCurr=""})
        foreach ($r in (Rows $x "DISFundMngResResDTO" $keep)) { if ($r["fundNm"]) { $r["_code"] = "$c"; [void]$mrows.Add($r) } }
      } catch { Write-Log "  분류 $c 실패: $($_.Exception.Message)" }
      Start-Sleep -Milliseconds 300
    }
    Write-Log ("월간($month) 행 " + $mrows.Count)
    if ($mrows.Count -gt 0) {
      Upload "data/funds/pc_monthly.json" ([ordered]@{ month = $month; rows = $mrows }) $token
      Set-Content -Path $mark -Value $month
    } else { Write-Log "이번 달 운용실적이 아직 공시되지 않음 — 내일 다시 시도" }
  }

  # 5) 아침 갱신(6시 43분) 이후에 올렸으면 사이트 갱신을 한 번 더 요청
  $now = Get-Date
  if ($now.Hour -ge 7 -and $now.Hour -lt 22) {
    try {
      $h = @{ Authorization = "Bearer $token"; "User-Agent" = "jay-fund-collector"; Accept = "application/vnd.github+json" }
      Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/actions/workflows/daily.yml/dispatches" -Headers $h -Method Post -Body '{"ref":"main"}' -ContentType "application/json" | Out-Null
      Write-Log "사이트 갱신 요청함"
    } catch { Write-Log "사이트 갱신 요청 실패(토큰에 Actions 권한이 없으면 다음 아침 갱신 때 반영): $($_.Exception.Message)" }
  }
  Write-Log "===== 완료"
} catch {
  Write-Log ("!!!!! 실패: " + $_.Exception.Message)
  exit 1
}
