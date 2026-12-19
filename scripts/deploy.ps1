# scripts/deploy.ps1 - Push NEU-Compass from PC dev box to the NAS.
#
# What this does (in order):
#   1. Pre-flight: verify Tailscale, WSL, NAS SSH reachable, NAS dirs exist
#   2. tar-pipe working tree → ${NasUser}@${NasHost}:${NasPath}/
#   3. scp .env             → ${NasUser}@${NasHost}:${NasPath}/.env
#   4. (opt-in) tar-pipe runtime data via WSL → ${NasPath}/runtime-data/
#   5. ssh nas "docker compose up -d [--build]"
#   6. Verify API readiness, read-only deep-link resolution, Co-op, and the
#      web front end (R7): its health, and a deep link answered with the app
#      and its security headers
#
# Why tar-pipe instead of rsync?
#   The UGREEN DXP NAS wraps /usr/bin/rsync with an ACL that only allows
#   paths configured as rsync modules — arbitrary destinations like
#   /volume1/docker/neu-compass/ get "invalid path" errors. tar-pipe over
#   ssh bypasses that wrapper entirely. Cost: no delta sync. For the small
#   working tree this is fine; the big runtime-data is opt-in via -SyncData.
#
# Usage:
#   scripts\deploy.ps1                      # code + .env + compose up --build
#   scripts\deploy.ps1 -SyncData            # ALSO push ~/neu-compass-data
#   scripts\deploy.ps1 -SkipCode            # data-only push (rare)
#   scripts\deploy.ps1 -NoBuild             # skip docker rebuild
#   scripts\deploy.ps1 -DryRun              # report what would happen, no transfer
#   scripts\deploy.ps1 -Force               # skip the confirmation prompt
#
# First-time NAS setup (already done — kept here for reference):
#   ssh ${NasUser}@${NasHost} 'mkdir -p /volume1/docker/neu-compass/{runtime-data,cloudflared}'
#   scp -O ~/.cloudflared/{cert.pem,*.json,config.yml} ${NasUser}@${NasHost}:/volume1/docker/neu-compass/cloudflared/
#   # Edit NAS config.yml: change service URLs from http://localhost:... to
#   # http://api:8000 and http://web:8080 (compose service names).
#   ssh -t ${NasUser}@${NasHost} sudo usermod -aG docker ${NasUser}
#
# The NAS's host and account have no default: pass -NasHost and -NasUser, or set them
# (in your PowerShell $PROFILE, say, to avoid passing them each time). Without both
# the script stops before it connects to anything.
#   $env:NEU_NAS_HOST = '<nas-host>'
#   $env:NEU_NAS_USER = '<nas-user>'
#   $env:NEU_NAS_PATH = '/volume1/docker/neu-compass'   # optional; this is the default

[CmdletBinding()]
param(
    [string]$NasHost     = $env:NEU_NAS_HOST,
    [string]$NasUser     = $env:NEU_NAS_USER,
    [string]$NasPath     = $(if ($env:NEU_NAS_PATH) { $env:NEU_NAS_PATH } else { '/volume1/docker/neu-compass' }),
    [string]$WslDistro   = 'Ubuntu-24.04',
    [string]$WslDataDir  = '~/neu-compass-data',
    [ValidateRange(1, 3600)]
    [int]$ReadyTimeoutSeconds = 180,
    [switch]$SyncData,                     # opt-in: also push runtime-data (~2.3GB)
    [switch]$SkipCode,
    [switch]$NoBuild,
    [switch]$DryRun,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$missing = @(
    if ([string]::IsNullOrWhiteSpace($NasHost)) { '-NasHost (or $env:NEU_NAS_HOST)' }
    if ([string]::IsNullOrWhiteSpace($NasUser)) { '-NasUser (or $env:NEU_NAS_USER)' }
)
if ($missing.Count -gt 0) {
    Write-Host "  X no NAS to deploy to: set $($missing -join ' and ')" -ForegroundColor Red
    exit 1
}
$ProjectRoot   = 'H:\neu-compass'
$WslProject    = '/mnt/h/neu-compass'
$NasTarget     = "${NasUser}@${NasHost}"
# The web front end's port on the NAS (docker-compose.yml: web, 8510:8080) and the API its build calls (R7).
$WebPort       = 8510
$WebApi        = 'https://api.neu-compass.me'

# Every value of a response header, by its name in any case: PS5 maps a header to a string, PS7 to a string array.
function Get-HeaderValues($Response, [string]$Name) {
    @($Response.Headers.Keys | Where-Object { $_ -ieq $Name } | ForEach-Object { $Response.Headers[$_] } | ForEach-Object { $_ })
}

# A Content-Security-Policy's directives by name, each with its sources: read so, a policy whose directives come in
# another order, or with another source beside the API, is still read right (review B36). A directive given twice
# counts the first time, as browsers enforce it (recheck R1).
function Get-PolicyDirectives([string]$Policy) {
    $directives = @{}
    foreach ($part in $Policy -split ';') {
        $tokens = @($part.Trim() -split '\s+' | Where-Object { $_ })
        if ($tokens.Count -gt 0 -and -not $directives.ContainsKey($tokens[0].ToLowerInvariant())) {
            $directives[$tokens[0].ToLowerInvariant()] = @($tokens | Select-Object -Skip 1)
        }
    }
    return $directives
}

Write-Host ''
Write-Host '=== NEU-Compass deploy ===' -ForegroundColor Cyan
Write-Host "  target  : $NasTarget"
Write-Host "  path    : $NasPath"
Write-Host "  code    : $(if ($SkipCode) {'SKIP'} else {'sync'})"
Write-Host "  .env    : $(if ($SkipCode) {'SKIP'} else {'sync'})"
Write-Host "  data    : $(if ($SyncData) {'sync (~2.3GB)'} else {'skip (-SyncData to include)'})"
Write-Host "  build   : $(if ($NoBuild) {'skip'} else {'docker compose up -d --build'})"
Write-Host "  dry-run : $DryRun"
Write-Host ''

# === 1) Pre-flight ===
Write-Host '[1/5] Pre-flight' -ForegroundColor Yellow

# Tailscale connectivity (best-effort: Windows tailscale.exe optional)
if (Get-Command tailscale.exe -ErrorAction SilentlyContinue) {
    & tailscale.exe status > $null 2>&1
    if ($LASTEXITCODE -eq 0) { Write-Host '  OK tailscale up' } else { Write-Host '  ! tailscale CLI reports not up (continuing)' -ForegroundColor Yellow }
} else {
    Write-Host '  - tailscale CLI not in PATH (relying on DNS)' -ForegroundColor DarkGray
}

# Native ssh (Windows OpenSSH) to NAS — used for .env scp, compose, health probe
# A failure is reported below, not raised: under 'Stop', Windows PowerShell 5.1 would end the script at ssh's
# first line on stderr, before the fix is shown.
$ErrorActionPreference = 'Continue'
$sshTest = & ssh -o BatchMode=yes -o ConnectTimeout=5 "$NasTarget" 'echo ok' 2>&1
$sshExit = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($sshExit -ne 0 -or ($sshTest -join '') -notmatch 'ok') {
    Write-Host "  X cannot SSH to $NasTarget (key auth required, no password prompt)" -ForegroundColor Red
    Write-Host ('    fix: type %USERPROFILE%\.ssh\id_ed25519.pub | ssh {0} "..."' -f $NasTarget) -ForegroundColor DarkGray
    exit 1
}
Write-Host "  OK native ssh -> $NasTarget"

# WSL ssh (needed only for tar-pipe code + data; uses key copied into WSL home)
if (-not $SkipCode -or $SyncData) {
    $wslSsh = wsl -d $WslDistro -e ssh -o BatchMode=yes -o ConnectTimeout=5 "$NasTarget" 'echo ok' 2>&1
    if ($LASTEXITCODE -ne 0 -or ($wslSsh -join '') -notmatch 'ok') {
        Write-Host "  X WSL ssh to $NasTarget failed (need ~/.ssh/id_ed25519 inside WSL too)" -ForegroundColor Red
        Write-Host '    fix: cp /mnt/c/Users/*/.ssh/id_ed25519* ~/.ssh/ && chmod 600 ~/.ssh/id_ed25519' -ForegroundColor DarkGray
        exit 1
    }
    Write-Host "  OK WSL ssh -> $NasTarget"
}

# NAS target dirs — writability included: UGOS reboots reset ownership of
# /volume1/docker/neu-compass to root:root, which makes the tar-pipe fail
# midway with a confusing error. Catch it here with the fix command.
$dirCheck = & ssh "$NasTarget" "test -d '$NasPath' && test -d '$NasPath/runtime-data' && test -d '$NasPath/cloudflared' && test -w '$NasPath' && echo ok" 2>&1
if (($dirCheck -join '') -notmatch 'ok') {
    Write-Host "  X NAS dirs missing or not writable under $NasPath" -ForegroundColor Red
    Write-Host "    if this follows a NAS reboot, run:" -ForegroundColor DarkGray
    Write-Host "    ssh -t $NasTarget sudo chown -R ${NasUser}:docker $NasPath" -ForegroundColor DarkGray
    exit 1
}
Write-Host "  OK NAS dirs at $NasPath (writable)"

# .env present locally
if (-not $SkipCode -and -not (Test-Path (Join-Path $ProjectRoot '.env'))) {
    Write-Host '  X local .env missing — cannot deploy secrets' -ForegroundColor Red
    exit 1
}
if (-not $SkipCode) { Write-Host '  OK local .env present' }

# === 2) Confirmation ===
if (-not $Force -and -not $DryRun) {
    Write-Host ''
    $answer = Read-Host "Proceed with deploy? [y/N]"
    if ($answer -notmatch '^[Yy]') {
        Write-Host 'Aborted.' -ForegroundColor Yellow
        exit 0
    }
}

# Exclusion list for code tar — mirrors .dockerignore, but for web/: the web
# image builds on the NAS from web/'s sources, so only what a checkout installs
# or builds there stays out (R7; web/.dockerignore keeps the same out of that
# image). node_modules at any depth; e2e's browser alone is ~120MB.
$tarExcludes = @(
    '--exclude=.git',
    '--exclude=.venv',
    '--exclude=__pycache__',
    '--exclude=*.py[cod]',
    '--exclude=.pytest_cache',
    '--exclude=.mypy_cache',
    '--exclude=.ruff_cache',
    '--exclude=.coverage',
    '--exclude=*.db',
    '--exclude=*.db-*',
    '--exclude=*.faiss',
    '--exclude=faiss_index',
    '--exclude=.env',
    '--exclude=web/.env.*',
    '--exclude=*.log',
    '--exclude=*.ipynb',
    '--exclude=.ipynb_checkpoints',
    '--exclude=node_modules',
    '--exclude=web/dist',
    '--exclude=web/dist-dev-api',
    '--exclude=web/coverage',
    '--exclude=web/.vite',
    '--exclude=web/*.tsbuildinfo',
    '--exclude=web/artifacts',
    '--exclude=web/tools/e2e/.browsers',
    '--exclude=web/tools/e2e/test-results',
    '--exclude=web/tools/e2e/playwright-report',
    # What lives at the root only, as .dockerignore names it: anchored (tar's
    # names start with ./), so that no folder of web/'s sources, from which the
    # NAS builds the web image, is left out for sharing a name (review B36).
    '--anchored',
    '--exclude=./tests',
    '--exclude=./eval',
    '--exclude=./docs',
    '--exclude=./backups',
    '--exclude=./data/raw',
    '--exclude=./data/processed',
    '--exclude=./data/ground_truth',
    '--exclude=./data/coop_seed/curated.json',
    '--exclude=./runtime-data',
    '--exclude=./cloudflared',
    '--exclude=./scripts/.stack_pids',
    '--no-anchored'
) -join ' '

# === 3) Code: tar -czf - | ssh "tar -xzf - -C dest" ===
if (-not $SkipCode) {
    Write-Host ''
    Write-Host '[2/5] tar-pipe code -> NAS' -ForegroundColor Yellow
    if ($DryRun) {
        # tar --totals writes "Total bytes written" to stderr after packing — gives a real size estimate
        $est = wsl -d $WslDistro -e bash -lc "cd $WslProject && tar $tarExcludes --totals -czf /dev/null . 2>&1 | grep -i 'Total bytes'"
        Write-Host "  would tar-pipe code: $est"
    } else {
        # -m on extract: don't restore mtimes. WSL's clock habitually runs
        # a few seconds ahead of the NAS, and the NAS-side tar treated
        # "time stamp N s in the future" as a fatal warning — every deploy
        # right after an edit died on it. Extraction time is fine for
        # mtimes here; nothing consumes them.
        $tarCmd = "cd $WslProject && tar $tarExcludes -czf - . | ssh $NasTarget 'tar -xzmf - -C $NasPath/ && echo OK'"
        $out = wsl -d $WslDistro -e bash -lc "$tarCmd" 2>&1
        if ($LASTEXITCODE -ne 0 -or ($out -join '') -notmatch 'OK') {
            Write-Host "  X tar-pipe failed: $out" -ForegroundColor Red
            exit 1
        }
        Write-Host '  OK code transferred'
    }
}

# === 4) .env: native scp -O ===
if (-not $SkipCode) {
    Write-Host ''
    Write-Host '[3/5] scp .env -> NAS' -ForegroundColor Yellow
    if ($DryRun) {
        Write-Host '  (dry-run skipped)'
    } else {
        & scp -O (Join-Path $ProjectRoot '.env') "${NasTarget}:${NasPath}/.env" 2>&1 | Out-Null
        if ($LASTEXITCODE -ne 0) { Write-Host '  X scp .env failed' -ForegroundColor Red; exit 1 }
        Write-Host '  OK .env transferred'
    }
}

# === 5) runtime-data: opt-in tar-pipe (no compression — ONNX FP16 doesn't compress) ===
if ($SyncData) {
    Write-Host ''
    Write-Host "[4/5] tar-pipe runtime-data ($WslDataDir) -> NAS (~2.3GB)" -ForegroundColor Yellow
    if ($DryRun) {
        wsl -d $WslDistro -e bash -lc "du -sh $WslDataDir/courses.db $WslDataDir/faiss_index $WslDataDir/onnx" | ForEach-Object { Write-Host "  $_" }
        Write-Host '  (dry-run: would transfer above)'
    } else {
        # Sync everything in ~/neu-compass-data/ except local benchmark artifacts
        # (eval_results/, TOP-LEVEL *.json probes, raw/). Picks up new dirs like
        # openvino/ automatically without needing this script edited each time.
        #
        # CRITICAL: the json exclude must be anchored to ./*.json (top level
        # only). A bare --exclude='*.json' matched at ANY depth and silently
        # dropped faiss_index/id_map.json (FaissIndex.load hard-requires it;
        # a STALE copy mis-maps int ids -> wrong courses with no error) and
        # every OpenVINO model dir's config.json (from_pretrained refuses to
        # load -> api crash-loops, and cloudflared, which waits for it, never starts).
        # NEVER ship the dev courses.db over production: the NAS copy holds
        # user-generated rows (users / coop / organic query_log) that exist
        # NOWHERE else. Index/model artifacts still sync; DB changes travel
        # via explicit scripts (seed_*, backfill_*) run in the container.
        $dataCmd = "cd $WslDataDir && tar --anchored --exclude='./eval_results' --exclude='./*.json' --exclude='./raw' --exclude='./courses.db' --exclude='./courses.db-*' -cf - . 2>/dev/null | ssh $NasTarget 'tar -xmf - -C $NasPath/runtime-data/ && echo OK'"
        $out = wsl -d $WslDistro -e bash -lc "$dataCmd" 2>&1
        if ($LASTEXITCODE -ne 0 -or ($out -join '') -notmatch 'OK') {
            Write-Host "  X runtime-data tar-pipe failed: $out" -ForegroundColor Red
            exit 1
        }
        Write-Host '  OK runtime-data transferred'
    }
} else {
    Write-Host '[4/5] runtime-data skipped (pass -SyncData to include)' -ForegroundColor DarkGray
}

# === 6) docker compose ===
Write-Host ''
Write-Host '[5/5] docker compose on NAS' -ForegroundColor Yellow
if ($DryRun) {
    Write-Host '  (dry-run skipped)'
} else {
    $composeCmd = if ($NoBuild) { 'docker compose up -d' } else { 'docker compose up -d --build' }
    # Keep compose in the foreground and preserve its actual exit status.
    # 中文：不接远端 tail 管道，否则 tail 成功会掩盖 compose 失败。
    & ssh "$NasTarget" "cd '$NasPath' && $composeCmd"
    if ($LASTEXITCODE -ne 0) { Write-Host '  X docker compose failed' -ForegroundColor Red; exit 1 }

    # Read-only probes: do not call /search or /chat (query_log / Gemini).
    # 中文：只读验收，不污染真实查询日志，也不消耗 Gemini 配额。
    Write-Host ''
    Write-Host "  Probing API + deep links + Co-op + web (${ReadyTimeoutSeconds}s timeout) " -NoNewline
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    $ok = $false
    $pendingCheck = 'API readiness'
    $lastProbeError = ''
    while ((Get-Date) -lt $deadline) {
        try {
            $pendingCheck = 'API readiness'
            $r = Invoke-WebRequest "http://${NasHost}:8000/ready" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
            $readyBody = $r.Content | ConvertFrom-Json -ErrorAction Stop
            if ($r.StatusCode -ne 200 -or $readyBody.status -ne 'ready' -or
                [int]$readyBody.courses_indexed -le 0 -or [int]$readyBody.bm25_corpus -le 0) {
                throw 'API is not ready or its retrieval indexes are empty'
            }

            $pendingCheck = 'deep-link resolution'
            $resolved = Invoke-WebRequest "http://${NasHost}:8000/resolve/course?ref=CS-5800" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
            $resolveBody = $resolved.Content | ConvertFrom-Json -ErrorAction Stop
            $matches = @($resolveBody.matches | Where-Object {
                $_.primary_code -eq 'CS 5800' -and $_.course_id
            })
            if ($resolved.StatusCode -ne 200 -or $matches.Count -eq 0) {
                throw 'CS-5800 deep link did not resolve to the catalog course'
            }

            $pendingCheck = 'Co-op moderation schema'
            $coop = Invoke-WebRequest "http://${NasHost}:8000/coop" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
            if ($coop.StatusCode -ne 200 -or -not $coop.Content.Trim().StartsWith('[')) {
                throw 'Co-op listing unavailable; confirm the v1.3 moderation migration'
            }
            $null = $coop.Content | ConvertFrom-Json -ErrorAction Stop
            # The public list now degrades to seeds instead of 503 before the
            # v1.3 migration, so read the schema state from the header.
            # PS5 headers map to strings, PS7 to string arrays: compare all.
            # 中文：迁移前公开列表会降级为只有种子而不是 503，所以改读响应头。
            $moderation = @($coop.Headers.Keys | Where-Object { $_ -ieq 'X-Coop-Moderation' } |
                ForEach-Object { $coop.Headers[$_] })
            if ($moderation -notcontains 'available') {
                throw 'Co-op moderation schema missing on the server; apply the v1.3 migration (public list is seeds-only until then)'
            }

            # R7: the web front end. Its health check, then a deep link: the
            # app's index.html (web/deploy/nginx.conf), with the build's
            # security headers, its policy naming the API the build calls.
            $pendingCheck = 'web health'
            $webHealth = Invoke-WebRequest "http://${NasHost}:${WebPort}/healthz" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
            if ($webHealth.StatusCode -ne 200 -or $webHealth.Content.Trim() -ne 'ok') {
                throw 'web health endpoint did not return 200/ok'
            }

            $pendingCheck = 'web deep link'
            $page = Invoke-WebRequest "http://${NasHost}:${WebPort}/course/CS-5800" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
            if ($page.StatusCode -ne 200 -or -not $page.Content.Contains('<div id="root"></div>')) {
                throw 'web did not answer a deep link with the app'
            }
            $policy = @(Get-HeaderValues $page 'Content-Security-Policy' | Where-Object {
                $directives = Get-PolicyDirectives $_
                # 'none' beside another source is ignored by browsers: framing must be 'none' alone.
                ($directives['connect-src'] -contains $WebApi) -and ((@($directives['frame-ancestors']) -join ' ') -eq "'none'")
            })
            if ($policy.Count -eq 0) {
                throw "web page has no Content-Security-Policy for $WebApi"
            }
            if ((Get-HeaderValues $page 'X-Content-Type-Options') -notcontains 'nosniff' -or
                (Get-HeaderValues $page 'Referrer-Policy') -notcontains 'strict-origin-when-cross-origin') {
                throw 'web page lacks nosniff or its referrer policy'
            }

            $ok = $true
            break
        } catch {
            $lastProbeError = $_.Exception.Message
        }
        Write-Host -NoNewline '.'
        Start-Sleep -Seconds 3
    }
    Write-Host ''
    if ($ok) {
        Write-Host '  OK API ready + deep-link resolution + Co-op available + web serving' -ForegroundColor Green
    } else {
        Write-Host "  X deploy checks failed: $pendingCheck ($lastProbeError)" -ForegroundColor Red
        Write-Host "    ssh $NasTarget 'cd $NasPath && docker compose logs --tail=100 api web'" -ForegroundColor DarkGray
        exit 1
    }
}

Write-Host ''
Write-Host '=== Deploy done ===' -ForegroundColor Green
Write-Host ''
Write-Host '  Public:'
Write-Host '    https://api.neu-compass.me/health'
Write-Host '    https://compass.neu-compass.me (the web front end)'
Write-Host ''
Write-Host "  Logs:  ssh $NasTarget 'cd $NasPath && docker compose logs -f api'"
Write-Host ''
