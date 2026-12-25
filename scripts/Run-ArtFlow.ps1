<#
.SYNOPSIS
  ArtFlow 一键脚本（兼容 Windows PowerShell 5.1 和 PowerShell 7）。

.DESCRIPTION
  执行环境：PowerShell（Windows）。容器相关操作通过 Docker Desktop（WSL2 后端）完成。
  每次运行都会按显存自动选择档位（config/profiles/<low|mid|high>.env），
  并把探测到的显卡信息写入 .artflow/runtime.env，再传给 docker compose。

  -Mode Doctor        只读体检：GPU / WSL / Docker / 容器内 GPU / UE / Git LFS / 磁盘 / 端口，
                      结果写到 docs/environment/<ARTFLOW_MACHINE>.md
  -Mode Build         构建镜像（comfyui / meshgen / blender / orchestrator / models）
  -Mode Models        按当前档位清单下载模型到 named volume（可重复执行，已下载的跳过）
  -Mode Run           启动服务并等待健康检查通过
  -Mode Smoke         冒烟测试：容器内 GPU、单元测试、健康检查、ComfyUI 真实出图、P2 概念图 / 无缝贴图真实任务、
                      P3 图生 3D 真实任务、P4 特效序列帧真实任务；
                      加 -WithUE 再验证 UE 里 import artflow；加 -Quick 跳过 P2 / P3 / P4 真实任务（省几分钟）
  -Mode UETest        在已打开的 UE 编辑器里跑回归测试，通过 Python Remote Execution 发送脚本：
                      -Phase P1（默认）规范检查：生成测试资产 → 检出 → 修复 → 撤销，结果 Saved/ArtFlow/validation_selftest.json
                      -Phase P2 概念图 / 贴图端到端：摆测试网格 → 截图 → 生成 → 导入 → 校验 metadata / 规范 / 耗时 / 撤销，
                                结果 Saved/ArtFlow/p2_selftest.json
                      -Phase P3 图生 3D 端到端：概念图 → meshgen → Blender → 导入 → 校验 LOD / 碰撞 / 尺寸 / 材质 / 规范 / 撤销，
                                结果 Saved/ArtFlow/p3_selftest.json
                      -Phase P4 特效端到端：/vfx → 导入图集 → MI → 复制 Niagara 模板 → 预览 Actor → 规范 / 撤销，
                                结果 Saved/ArtFlow/p4_selftest.json
                      -Phase P5 Agent 工具：注册数量 / 描述 / dry_run 检查 + Toolset 单元测试，
                                结果 Saved/ArtFlow/p5_selftest.json
                      -Phase P6 需求单入库：批量出图 → 审核通过 → 后台拉取器自动入库 → 校验，
                                结果 Saved/ArtFlow/p6_selftest.json
  -Mode Bench         P7 基准：按 benchmarks/props_20.yaml 逐个道具跑「概念图 → 出模 → Blender」，记录每步耗时和重试；
                      加 -WithUE 再在已打开的编辑器里逐个导入、建 MI、跑规范检查并回报 ue_* 耗时；
                      最后导出 timings.csv / manual_fix.csv，结果拷到 benchmarks/results/p7/<RunId>/。
                      -Tier simple,medium  -Only s01,c02  只跑一部分；-RunId 指定 / 续用一轮的 ID；-Resume 跳过已成功的道具；
                      -Resume 加 -Only 时重跑这几个（即使已成功），必须给 -RerunReason，旧结果留在 superseded 里；
                      -SkipRun 不再出图，只做 UE 导入和导出（服务端跑完后单独补 UE 导入时用）
  -Mode Report        读 benchmarks/results/p7/ 下所有轮次 + 人工基线，生成 docs/metrics.md 和 docs/img/metrics_*.png
  -Mode Stop          停止服务（保留数据卷）
  -Mode Logs          查看服务日志
  -Mode ExportModels  把模型卷打包成 tar（拷到另一台机器用）；-Archive 指定路径
  -Mode ImportModels  从 tar 恢复模型卷
  -Mode DifyUp        启动 Dify（services/dify，官方 compose + ArtFlow 覆盖，http://127.0.0.1:8090），等待健康
  -Mode DifyDown      停止 Dify（保留数据卷：账号、工作流、模型 Key 都还在）
  -Mode DifyClean     停止 Dify 并删除它的数据卷（账号 / 工作流 / Key 全部清空，不可恢复）；要输入 yes 确认，加 -Force 跳过
  -Mode DifyLogs      查看 Dify 日志

.EXAMPLE
  .\scripts\Run-ArtFlow.ps1 -Mode Smoke -WithUE
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Doctor', 'Build', 'Models', 'Run', 'Smoke', 'UETest', 'Bench', 'Report', 'Stop', 'Logs',
                 'ExportModels', 'ImportModels', 'DifyUp', 'DifyDown', 'DifyClean', 'DifyLogs')]
    [string]$Mode,
    [switch]$WithUE,
    [switch]$Quick,
    [switch]$Force,
    [ValidateSet('P1', 'P2', 'P3', 'P4', 'P5', 'P6')]
    [string]$Phase = 'P1',
    [string]$Archive,
    # P7 基准
    [string]$Tier = '',
    [string]$Only = '',
    [string]$RunId = '',
    [switch]$Resume,
    [string]$RerunReason = '',
    [switch]$SkipRun
)

$ErrorActionPreference = 'Stop'
$RepoRoot    = Split-Path -Parent $PSScriptRoot
$ComposeFile = Join-Path $RepoRoot 'services\compose.yaml'
$StateDir    = Join-Path $RepoRoot '.artflow'
$RuntimeEnv  = Join-Path $StateDir 'runtime.env'
$DotEnv      = Join-Path $RepoRoot '.env'
$UProject    = Join-Path $RepoRoot 'ue\ArtFlowDemo\ArtFlowDemo.uproject'
$CudaProbeImage = 'pytorch/pytorch:2.9.1-cuda12.8-cudnn9-runtime'
$UtilImage      = 'python:3.12.8-slim-bookworm'

# ---------------------------------------------------------------- 输出
function Write-Step([string]$Msg) { Write-Host "[ArtFlow] $Msg" -ForegroundColor Cyan }
function Write-Ok([string]$Msg)   { Write-Host "[ArtFlow]   OK   $Msg" -ForegroundColor Green }
function Write-Bad([string]$Msg)  { Write-Host "[ArtFlow]   FAIL $Msg" -ForegroundColor Red }
function Write-Note([string]$Msg) { Write-Host "[ArtFlow]   ..   $Msg" -ForegroundColor Yellow }

function Write-Utf8NoBom([string]$Path, [string[]]$Lines) {
    $dir = Split-Path -Parent $Path
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
    [IO.File]::WriteAllLines($Path, $Lines, (New-Object Text.UTF8Encoding($false)))
}

# 调原生命令：PS 5.1 在 $ErrorActionPreference=Stop 时会把 stderr 当成异常，这里临时放宽
function Invoke-Native {
    param([string]$Exe, [string[]]$ArgList, [switch]$Capture)
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Capture) {
            $out = & $Exe @ArgList 2>&1 | ForEach-Object { "$_" }
            return @{ Code = $LASTEXITCODE; Out = ($out -join "`n").Trim() }
        }
        & $Exe @ArgList | Out-Host
        return @{ Code = $LASTEXITCODE; Out = '' }
    } catch {
        return @{ Code = -1; Out = "$_" }
    } finally {
        $ErrorActionPreference = $old
    }
}

# ---------------------------------------------------------------- 配置
function Read-EnvFile([string]$Path) {
    $map = [ordered]@{}
    if (-not (Test-Path $Path)) { return $map }
    foreach ($line in Get-Content -Path $Path -Encoding UTF8) {
        $t = $line.Trim()
        if ($t -eq '' -or $t.StartsWith('#')) { continue }
        $i = $t.IndexOf('=')
        if ($i -lt 1) { continue }
        $map[$t.Substring(0, $i).Trim()] = $t.Substring($i + 1).Trim().Trim('"')
    }
    return $map
}

function Get-Cfg($Cfg, [string]$Key, [string]$Default) {
    if ($Cfg.Contains($Key) -and $Cfg[$Key] -ne '') { return $Cfg[$Key] }
    return $Default
}

function Initialize-DotEnv {
    if (-not (Test-Path $DotEnv)) {
        Copy-Item (Join-Path $RepoRoot '.env.example') $DotEnv
        Write-Note '没有 .env，已从 .env.example 复制一份。换机器时请检查 ARTFLOW_MACHINE / EXCHANGE_DIR。'
    }
    return Read-EnvFile $DotEnv
}

function Get-GpuInfo {
    $r = Invoke-Native 'nvidia-smi' @('--query-gpu=name,memory.total,driver_version', '--format=csv,noheader,nounits') -Capture
    if ($r.Code -ne 0 -or -not $r.Out) { throw "nvidia-smi 不可用：$($r.Out)。请先安装 NVIDIA 驱动。" }
    $parts = ($r.Out -split "`n")[0].Split(',') | ForEach-Object { $_.Trim() }
    return @{ Name = $parts[0]; VramMB = [int]$parts[1]; Driver = $parts[2] }
}

function Resolve-ProfileName($Cfg, [int]$VramMB) {
    $p = (Get-Cfg $Cfg 'ARTFLOW_PROFILE' 'auto').ToLower()
    if ($p -in @('low', 'mid', 'high')) { return $p }
    if ($VramMB -lt 12000) { return 'low' }
    if ($VramMB -lt 20000) { return 'mid' }
    return 'high'
}

# 每个模式开头调用：读 .env、探测显卡、选档位、写 runtime.env、建交换目录
function Initialize-Runtime {
    $cfg = Initialize-DotEnv
    $gpu = Get-GpuInfo
    $profileName = Resolve-ProfileName $cfg $gpu.VramMB
    $profileFile = Join-Path $RepoRoot "config\profiles\$profileName.env"
    $exchange = Get-Cfg $cfg 'EXCHANGE_DIR' 'E:\ArtFlow\exchange'
    if (-not (Test-Path $exchange)) { New-Item -ItemType Directory -Force $exchange | Out-Null }
    Write-Utf8NoBom $RuntimeEnv @(
        '# 由 Run-ArtFlow.ps1 自动生成，勿手改、勿提交',
        "ARTFLOW_GPU_NAME=$($gpu.Name)",
        "ARTFLOW_GPU_VRAM_MB=$($gpu.VramMB)",
        "ARTFLOW_PROFILE_RESOLVED=$profileName"
    )
    $machine = Get-Cfg $cfg 'ARTFLOW_MACHINE' $env:COMPUTERNAME
    Write-Step "机器=$machine  GPU=$($gpu.Name) $([math]::Round($gpu.VramMB / 1024, 1))GB  档位=$profileName"
    return @{ Cfg = $cfg; Gpu = $gpu; Profile = $profileName; ProfileFile = $profileFile;
              Exchange = $exchange; Machine = $machine }
}

function Invoke-Compose($Rt, [string[]]$ComposeArgs, [switch]$Capture) {
    $all = @('compose', '-f', $ComposeFile, '--env-file', $Rt.ProfileFile, '--env-file', $DotEnv,
             '--env-file', $RuntimeEnv) + $ComposeArgs
    return Invoke-Native 'docker' $all -Capture:$Capture
}

# 本机要启动的服务：.env 里填了 COMFYUI_URL / MESHGEN_URL 时，对应生成服务在远端，本机不启动
function Get-LocalServices($Rt) {
    $svc = @()
    if (-not (Get-Cfg $Rt.Cfg 'COMFYUI_URL' '')) { $svc += 'comfyui' }
    if (-not (Get-Cfg $Rt.Cfg 'MESHGEN_URL' '')) { $svc += 'meshgen' }
    return $svc + @('blender', 'orchestrator')
}

# 本分支对应的引擎版本：以 .uproject 的 EngineAssociation 为准，脚本里不写死
function Get-UEVersion { return (Get-Content $UProject -Raw -Encoding UTF8 | ConvertFrom-Json).EngineAssociation }

# 引擎自带的 python.exe：5.8 在 Python3\Win64，5.9 起多了一层版本目录（Python3\3.13\Win64）
function Get-UEPython([string]$UERoot) {
    $base = Join-Path $UERoot 'Engine\Binaries\ThirdParty\Python3'
    $hit = @("$base\Win64\python.exe", "$base\*\Win64\python.exe") | ForEach-Object { Get-Item $_ -ErrorAction SilentlyContinue } |
        Select-Object -First 1
    if (-not $hit) { throw "引擎目录里没有自带的 python.exe：$base" }
    return $hit.FullName
}

function Find-UERoot($Cfg) {
    $ver = Get-UEVersion
    $explicit = Get-Cfg $Cfg 'UE_ROOT' ''
    if ($explicit) {
        # 每个引擎版本一个分支，.env 却常常是从另一份检出拷来的：版本对不上就不用它，免得拿错引擎打开工程
        $bv = Join-Path $explicit 'Engine\Build\Build.version'
        if (-not (Test-Path $bv)) { return $explicit }
        $v = Get-Content $bv -Raw | ConvertFrom-Json
        $actual = "$($v.MajorVersion).$($v.MinorVersion)"
        if ($ver -notmatch '^\d+\.\d+$' -or $actual -eq $ver) { return $explicit }
        Write-Note ".env 的 UE_ROOT 是 UE $actual，本分支的工程要 UE $ver，改为自动查找"
    }
    $dat = Join-Path $env:ProgramData 'Epic\UnrealEngineLauncher\LauncherInstalled.dat'
    if (Test-Path $dat) {
        $hit = (Get-Content $dat -Raw | ConvertFrom-Json).InstallationList |
            Where-Object { $_.AppName -eq "UE_$ver" } | Select-Object -First 1
        if ($hit) { return $hit.InstallLocation }
    }
    $reg = Get-ItemProperty "HKLM:\SOFTWARE\EpicGames\Unreal Engine\$ver" -ErrorAction SilentlyContinue
    if ($reg) { return $reg.InstalledDirectory }
    # 不是 Launcher 装的引擎（拷贝安装、自编译）登记在这里，双击 .uproject 也靠它找引擎
    $builds = Get-ItemProperty 'HKCU:\SOFTWARE\Epic Games\Unreal Engine\Builds' -ErrorAction SilentlyContinue
    if ($builds -and $builds.PSObject.Properties[$ver]) { return ($builds.$ver -replace '/', '\') }
    return $null
}

function Test-Port([int]$Port) {
    $c = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    return [bool]$c
}

# ---------------------------------------------------------------- 模式
function Invoke-Doctor {
    $rows = New-Object System.Collections.ArrayList
    function Add-Row([string]$Item, [bool]$Ok, [string]$Detail) {
        [void]$rows.Add([pscustomobject]@{ Item = $Item; Ok = $Ok; Detail = $Detail })
        if ($Ok) { Write-Ok "$Item：$Detail" } else { Write-Bad "$Item：$Detail" }
    }
    $rt = Initialize-Runtime

    $os = Get-CimInstance Win32_OperatingSystem
    Add-Row 'Windows' $true "$($os.Caption) $($os.Version)"
    $mem = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB, 1)
    Add-Row 'CPU / 内存' $true "$((Get-CimInstance Win32_Processor | Select-Object -First 1).Name) / $mem GB"
    Add-Row 'GPU' $true "$($rt.Gpu.Name)，$($rt.Gpu.VramMB) MiB，驱动 $($rt.Gpu.Driver) → 档位 $($rt.Profile)"

    $env:WSL_UTF8 = '1'
    $wsl = Invoke-Native 'wsl' @('--version') -Capture
    Add-Row 'WSL' ($wsl.Code -eq 0) (($wsl.Out -split "`n")[0])

    $dv = Invoke-Native 'docker' @('version', '--format', '{{.Server.Version}}') -Capture
    Add-Row 'Docker Engine' ($dv.Code -eq 0) $dv.Out
    $cv = Invoke-Native 'docker' @('compose', 'version', '--short') -Capture
    Add-Row 'Docker Compose' ($cv.Code -eq 0) $cv.Out

    Write-Note "容器内 GPU 检测（首次会拉取 $CudaProbeImage）..."
    $g = Invoke-Native 'docker' @('run', '--rm', '--gpus', 'all', $CudaProbeImage, 'nvidia-smi',
        '--query-gpu=name,memory.total', '--format=csv,noheader') -Capture
    Add-Row '容器内 GPU 直通' ($g.Code -eq 0) (($g.Out -split "`n")[-1])

    $ue = Find-UERoot $rt.Cfg
    $ueOk = $ue -and (Test-Path (Join-Path $ue 'Engine\Binaries\Win64\UnrealEditor.exe'))
    $mcp = $ue -and (Test-Path (Join-Path $ue 'Engine\Plugins\Experimental\ModelContextProtocol'))
    if ($ueOk) { Add-Row "UE $(Get-UEVersion)" $true "$ue（Unreal MCP 插件：$(if ($mcp) {'有'} else {'没有'})）" }
    else { Add-Row "UE $(Get-UEVersion)" $false "未找到。请用 Epic Launcher 安装 $(Get-UEVersion)，或在 .env 里填 UE_ROOT" }

    $lfs = Invoke-Native 'git' @('lfs', 'version') -Capture
    Add-Row 'Git LFS' ($lfs.Code -eq 0) $lfs.Out

    foreach ($d in @((Split-Path -Qualifier $RepoRoot), 'C:') | Select-Object -Unique) {
        $disk = Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='$d'"
        $free = [math]::Round($disk.FreeSpace / 1GB, 1)
        Add-Row "磁盘 $d" ($free -gt 60) "剩余 $free GB（模型约需 40–60 GB，Docker 数据默认在 C 盘）"
    }

    $ports = @{ 8000 = 'Unreal MCP'; [int](Get-Cfg $rt.Cfg 'COMFYUI_PORT' '8188') = 'ComfyUI';
                [int](Get-Cfg $rt.Cfg 'ORCHESTRATOR_PORT' '8765') = 'orchestrator' }
    $busy = @($ports.Keys | Where-Object { Test-Port $_ } | ForEach-Object { "$_($($ports[$_]))" })
    Add-Row '端口占用' $true $(if ($busy.Count) { "已监听：$($busy -join ', ')（如果是 ArtFlow 自己的服务则正常）" } else { '8000/8188/8765 均空闲' })

    $md = @(
        "# 机器体检：$($rt.Machine)", '',
        "> 由 ``scripts/Run-ArtFlow.ps1 -Mode Doctor`` 生成于 $(Get-Date -Format 'yyyy-MM-dd HH:mm')。选型分析见 [../environment.md](../environment.md)。", '',
        '| 项目 | 结果 | 详情 |', '|---|---|---|'
    )
    foreach ($r in $rows) {
        $mark = if ($r.Ok) { '✅' } else { '❌' }
        $md += "| $($r.Item) | $mark | $($r.Detail -replace '\|', '/') |"
    }
    $out = Join-Path $RepoRoot "docs\environment\$($rt.Machine).md"
    Write-Utf8NoBom $out $md
    Write-Step "体检结果已写入 $out"
    if ($rows | Where-Object { -not $_.Ok }) { exit 1 }
}

function Invoke-Build {
    $rt = Initialize-Runtime
    Write-Step '构建镜像（首次需下载基础镜像和依赖，约 10–30 分钟）'
    $r = Invoke-Compose $rt @('--profile', 'tools', 'build', 'comfyui', 'meshgen', 'blender', 'orchestrator', 'models')
    if ($r.Code -ne 0) { throw "镜像构建失败（exit $($r.Code)）" }
    Write-Ok '镜像构建完成'
}

function Invoke-Models {
    $rt = Initialize-Runtime
    Write-Step "下载档位 $($rt.Profile) 所需模型到卷 artflow_models（HF_ENDPOINT=$(Get-Cfg $rt.Cfg 'HF_ENDPOINT' '官方')）"
    $r = Invoke-Compose $rt @('--profile', 'tools', 'run', '--rm', 'models', "/manifests/$($rt.Profile).txt")
    if ($r.Code -ne 0) { throw '模型下载有失败项，见上方日志' }
    Write-Ok '模型就绪'
}

function Invoke-Run($Rt) {
    if (-not $Rt) { $Rt = Initialize-Runtime }
    $svc = Get-LocalServices $Rt
    Write-Step "启动 $($svc -join ' + ')，等待健康检查（ComfyUI 首次启动约 1–3 分钟）"
    # 先停掉改成远端的那些本机容器，避免白占显存
    $remote = @('comfyui', 'meshgen') | Where-Object { $_ -notin $svc }
    if ($remote) { [void](Invoke-Compose $Rt (@('stop') + $remote) -Capture) }
    $r = Invoke-Compose $Rt (@('up', '-d', '--wait', '--wait-timeout', '600') + $svc)
    if ($r.Code -ne 0) { throw '服务启动失败，运行 -Mode Logs 查看日志' }
    $cu = Get-Cfg $Rt.Cfg 'COMFYUI_URL' ''
    $mu = Get-Cfg $Rt.Cfg 'MESHGEN_URL' ''
    if ($cu) { Write-Ok "ComfyUI      远端 $cu" } else { Write-Ok "ComfyUI      http://127.0.0.1:$(Get-Cfg $Rt.Cfg 'COMFYUI_PORT' '8188')" }
    if ($mu) { Write-Ok "meshgen      远端 $mu" } else { Write-Ok "meshgen      http://127.0.0.1:$(Get-Cfg $Rt.Cfg 'MESHGEN_PORT' '8190')/health" }
    Write-Ok "orchestrator http://127.0.0.1:$(Get-Cfg $Rt.Cfg 'ORCHESTRATOR_PORT' '8765')/health"
    return $Rt
}

function Invoke-UESmoke($Rt) {
    $ue = Find-UERoot $Rt.Cfg
    if (-not $ue) { return @{ Ok = $false; Detail = "未找到 UE $(Get-UEVersion)" } }
    $exe = Join-Path $ue 'Engine\Binaries\Win64\UnrealEditor-Cmd.exe'
    $script = Join-Path $RepoRoot 'scripts\ue_smoke.py'
    $result = Join-Path $RepoRoot 'ue\ArtFlowDemo\Saved\ArtFlow\ue_smoke.json'
    $log = Join-Path $StateDir 'ue_smoke.log'
    if (Test-Path $result) { Remove-Item $result -Force }
    Write-Note "无头启动 UE $(Get-UEVersion) 执行 import artflow（首次打开工程较慢，可能需要几分钟）"
    $ueArgs = @("`"$UProject`"", '-run=pythonscript', "-script=`"$script`"", '-unattended', '-nopause',
                '-nosplash', '-NullRHI', '-stdout', '-FullStdOutLogOutput')
    $p = Start-Process -FilePath $exe -ArgumentList $ueArgs -NoNewWindow -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError "$log.err"
    if (-not $p.WaitForExit(1800 * 1000)) { $p.Kill(); return @{ Ok = $false; Detail = "超时，日志：$log" } }
    if (-not (Test-Path $result)) { return @{ Ok = $false; Detail = "没有生成结果文件（exit $($p.ExitCode)），日志：$log" } }
    $j = Get-Content $result -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($j.ok) {
        return @{ Ok = $true; Detail = "artflow $($j.version)，UE $($j.engine)，Python $($j.python)，MCP 插件已启用=$($j.mcp_plugin_enabled)" }
    }
    return @{ Ok = $false; Detail = "import 失败：$($j.error)" }
}

function Invoke-Smoke {
    $rt = Initialize-Runtime
    $results = New-Object System.Collections.ArrayList
    function Add-Result([string]$Name, [bool]$Ok, [string]$Detail) {
        [void]$results.Add([pscustomobject]@{ Step = $Name; Ok = $Ok; Detail = $Detail })
        if ($Ok) { Write-Ok "$Name：$Detail" } else { Write-Bad "$Name：$Detail" }
    }

    try { Invoke-Run $rt | Out-Null; Add-Result '服务启动' $true 'comfyui / orchestrator healthy' }
    catch { Add-Result '服务启动' $false "$_" }

    $g = Invoke-Compose $rt @('exec', '-T', 'comfyui', 'python', '-c',
        'import torch;print(torch.cuda.is_available(), torch.cuda.get_device_name(0), torch.__version__, torch.version.cuda)') -Capture
    Add-Result '容器内 GPU（torch）' ($g.Code -eq 0 -and $g.Out -match '^True') (($g.Out -split "`n")[-1])

    # pytest.ini 的 addopts 已含 -q，这里不要再加（-qq 会隐藏汇总行）
    $t = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'pytest') -Capture
    $tLine = @($t.Out -split "`n" | Where-Object { $_ -match '(passed|failed|error)' }) | Select-Object -Last 1
    Add-Result 'orchestrator 单元测试' ($t.Code -eq 0) "$tLine"

    # P7 report.py：合成数据覆盖「有基线 / 无基线 / 人工修整缺失 / 冷启动 / 重试」，用 orchestrator 镜像一次性跑
    $rp = Invoke-Compose $rt @('run', '--rm', '--no-deps', '-T', '-v', "${RepoRoot}:/repo:ro", '-e', 'PYTHONDONTWRITEBYTECODE=1',
        '--entrypoint', 'python', 'orchestrator', '-m', 'pytest', '/repo/benchmarks/test_report.py', '-q',
        '-p', 'no:cacheprovider', '-W', 'ignore::UserWarning') -Capture
    $rpLine = @($rp.Out -split "`n" | Where-Object { $_ -match '(passed|failed|error)' }) | Select-Object -Last 1
    Add-Result 'P7 report.py 单元测试' ($rp.Code -eq 0) "$rpLine"

    # UE 侧 Python 的纯逻辑单元测试（规则引擎、配置、报告），unreal 模块用 mock 顶替，在容器里跑
    $pyImage = "$(Get-Cfg $rt.Cfg 'DOCKER_REGISTRY_PREFIX' '')python:3.12.8-slim-bookworm"
    $u = Invoke-Native 'docker' @('run', '--rm', '-v', "${RepoRoot}:/src:ro", '-e', 'PYTHONDONTWRITEBYTECODE=1', '-w', '/src',
        $pyImage, 'python', '-m', 'unittest', 'discover', '-s', 'tests/ue_python') -Capture
    $uLine = @($u.Out -split "`n" | Where-Object { $_ -match '^(Ran |OK|FAILED)' }) -join ' '
    Add-Result 'UE Python 单元测试（容器）' ($u.Code -eq 0) "$uLine"

    $orch = "http://127.0.0.1:$(Get-Cfg $rt.Cfg 'ORCHESTRATOR_PORT' '8765')"
    try {
        $h = Invoke-RestMethod "$orch/health" -TimeoutSec 15
        Add-Result '健康检查' ([bool]$h.comfyui.ok) "ComfyUI $($h.comfyui.version)，$($h.comfyui.device)，空闲显存 $($h.comfyui.vram_free_mb) MB"
    } catch { Add-Result '健康检查' $false "$_" }

    Write-Note 'ComfyUI 冒烟出图（低显存档位首张图含模型加载，可能需要几分钟）'
    try {
        $s = Invoke-RestMethod "$orch/smoke/comfyui" -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 1800
        $png = Join-Path $rt.Exchange ($s.image -replace '/', '\')
        Add-Result 'ComfyUI 出图' (Test-Path $png) "$png（$($s.width)x$($s.height)，$($s.steps) 步，用时 $($s.duration_s)s，job_id=$($s.job_id)）"
    } catch {
        $detail = "$_"
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) { $detail = $_.ErrorDetails.Message }
        Add-Result 'ComfyUI 出图' $false $detail
    }

    if ($Quick) {
        Write-Note '跳过 P2 真实任务（-Quick）'
    } else {
        Write-Note 'P2 真实任务：无缝贴图 + 概念图（合成控制图，各约 1 分钟）'
        $p2 = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'python', '-m', 'app.p2_smoke') -Capture
        $p2Line = @($p2.Out -split "`n" | Where-Object { $_.StartsWith('{') }) | Select-Object -Last 1
        if ($p2Line) {
            $p2j = $p2Line | ConvertFrom-Json
            foreach ($k in @('texture', 'concept')) {
                $r = $p2j.$k
                if ($r) {
                    Add-Result "P2 $k" ($r.status -eq 'done') "$($r.job_id) $($r.status)，生成 $($r.generate_s)s，服务端合计 $($r.total_server_s)s $($r.error)"
                }
            }
        } else {
            Add-Result 'P2 真实任务' $false ((($p2.Out -split "`n") | Select-Object -Last 3) -join ' ')
        }
    }

    # ---- P3：meshgen / blender ----
    if ('meshgen' -in (Get-LocalServices $rt)) {
        $m = Invoke-Compose $rt @('exec', '-T', 'meshgen', 'pytest') -Capture
        $mLine = @($m.Out -split "`n" | Where-Object { $_ -match '(passed|failed|error)' }) | Select-Object -Last 1
        Add-Result 'meshgen 单元测试' ($m.Code -eq 0) "$mLine"
    }
    try {
        $h = Invoke-RestMethod "$orch/health" -TimeoutSec 30
        $mg = $h.mesh.meshgen; $bl = $h.mesh.blender
        Add-Result 'meshgen 可达' ([bool]$mg.ok) "$($mg.url) 后端=$($mg.backend) offload=$($mg.offload) $($mg.error)"
        Add-Result 'blender 可达' ([bool]$bl.ok) "$($bl.blender) coacd=$($bl.coacd) $($bl.error)"
    } catch { Add-Result 'meshgen / blender 可达' $false "$_" }
    if ($Quick) {
        Write-Note '跳过 P3 真实任务（-Quick）'
    } else {
        Write-Note 'P3 真实任务：ComfyUI 出一张道具图 → Hunyuan3D → Blender（约 3–6 分钟）'
        $p3 = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'python', '-m', 'app.p3_smoke') -Capture
        $p3Line = @($p3.Out -split "`n" | Where-Object { $_.StartsWith('{') }) | Select-Object -Last 1
        if ($p3Line) {
            $r = ($p3Line | ConvertFrom-Json).mesh
            Add-Result 'P3 图生 3D' ($r.status -eq 'done') "$($r.job_id) $($r.status)，服务端合计 $($r.total_server_s)s；$($r.meshgen) $($r.error)"
        } else {
            Add-Result 'P3 图生 3D' $false ((($p3.Out -split "`n") | Select-Object -Last 3) -join ' ')
        }
    }

    # ---- P4：特效序列帧 ----
    if ($Quick) {
        Write-Note '跳过 P4 真实任务（-Quick）'
    } else {
        Write-Note 'P4 真实任务：魔法光圈 8 帧 → Flipbook 图集（约 1–2 分钟）'
        $p4 = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'python', '-m', 'app.p4_smoke') -Capture
        $p4Line = @($p4.Out -split "`n" | Where-Object { $_.StartsWith('{') }) | Select-Object -Last 1
        if ($p4Line) {
            $r = ($p4Line | ConvertFrom-Json).magic_ring
            Add-Result 'P4 特效序列帧' ($r.status -eq 'done') "$($r.job_id) $($r.status)，$($r.flipbook)，生成 $($r.generate_s)s，服务端合计 $($r.total_server_s)s $($r.error)"
        } else {
            Add-Result 'P4 特效序列帧' $false ((($p4.Out -split "`n") | Select-Object -Last 3) -join ' ')
        }
    }

    # ---- P6：需求单批量出图 / 审核 / Dify ----
    $d = Invoke-Native 'docker' @('run', '--rm', '-v', "${RepoRoot}:/src:ro", '-e', 'PYTHONDONTWRITEBYTECODE=1', '-w', '/src',
        $pyImage, 'python', '-m', 'unittest', 'discover', '-s', 'services/dify/tests') -Capture
    $dLine = @($d.Out -split "`n" | Where-Object { $_ -match '^(Ran |OK|FAILED)' }) -join ' '
    Add-Result 'Dify 代码节点 / DSL 单元测试（容器）' ($d.Code -eq 0) "$dLine"
    if ($Quick) {
        Write-Note '跳过 P6 真实批量出图（-Quick）'
    } else {
        Write-Note 'P6 真实任务：批量出图 2 张（15 步）→ 重复提交去重 → 审核通过 → 待导入队列（约 1–2 分钟）'
        $p6 = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'python', '-m', 'app.p6_smoke') -Capture
        $p6Line = @($p6.Out -split "`n" | Where-Object { $_.StartsWith('{') }) | Select-Object -Last 1
        if ($p6Line) {
            $r = $p6Line | ConvertFrom-Json
            Add-Result 'P6 批量出图 + 审核' ($p6.Code -eq 0) "$($r.batch_id) 出图 $($r.done)/$($r.items)，去重=$($r.dedup_ok)，待导入 $($r.pending_after_approve)，用时 $($r.batch_wall_s)s"
        } else {
            Add-Result 'P6 批量出图 + 审核' $false ((($p6.Out -split "`n") | Select-Object -Last 3) -join ' ')
        }
    }
    if (Test-Path $DifyEnv) {
        $difyPort = (Read-EnvFile $DifyEnv)['EXPOSE_NGINX_PORT']
        try {
            $s = Invoke-RestMethod "http://127.0.0.1:$difyPort/console/api/setup" -TimeoutSec 5
            Add-Result 'Dify 在线' $true "http://127.0.0.1:$difyPort 初始化=$($s.step)"
            $ssrf = Invoke-DifyCompose @('exec', '-T', 'api', 'curl', '-s', '-o', '/dev/null', '-w', '%{http_code}', '-x',
                                         'http://ssrf_proxy:3128', 'http://host.docker.internal:8765/health') -Capture
            Add-Result 'Dify → orchestrator（经 SSRF 代理）' ($ssrf.Out -eq '200') "HTTP $($ssrf.Out)"
            if (Get-Cfg $rt.Cfg 'DIFY_APP_KEY' '') {
                Write-Note 'Dify 工作流真实运行：LLM 拆解 2 个道具 → 批量出图（约 1–3 分钟）'
                $ds = Invoke-Native 'python' @((Join-Path $RepoRoot 'scripts\dify_smoke.py'), '--quick') -Capture
                $dsLine = @($ds.Out -split "`n" | Where-Object { $_.StartsWith('{') }) | Select-Object -Last 1
                Add-Result 'Dify 工作流（LLM → 批量出图）' ($ds.Code -eq 0) "$dsLine"
            } else {
                Write-Note '没填 DIFY_APP_KEY，跳过 Dify 工作流真实运行（见 services/dify/README.md）'
            }
        } catch { Write-Note 'Dify 没启动，跳过（需要时 -Mode DifyUp）' }
    }

    if ($WithUE) {
        $u = Invoke-UESmoke $rt
        Add-Result 'UE import artflow' $u.Ok $u.Detail
    } else {
        Write-Note '跳过 UE 检查（加 -WithUE 开启）'
    }

    $summary = [pscustomobject]@{ time = (Get-Date -Format s); machine = $rt.Machine; gpu = $rt.Gpu.Name;
                                  profile = $rt.Profile; results = $results }
    Write-Utf8NoBom (Join-Path $StateDir 'smoke-last.json') @(($summary | ConvertTo-Json -Depth 4))
    $failed = @($results | Where-Object { -not $_.Ok })
    Write-Host ''
    if ($failed.Count) { Write-Bad "冒烟测试：$($failed.Count) 项失败 / 共 $($results.Count) 项"; exit 1 }
    Write-Ok "冒烟测试全部通过（$($results.Count) 项）"
}

function Invoke-UETest {
    $rt = Initialize-Runtime
    $ue = Find-UERoot $rt.Cfg
    if (-not $ue) { throw "未找到 UE $(Get-UEVersion)" }
    $py = Get-UEPython $ue
    $exec = Join-Path $RepoRoot 'scripts\ue_exec.py'
    $env:UE_ROOT = $ue
    if ($Phase -eq 'P2') { Invoke-UETestP2 $py $exec; return }
    if ($Phase -eq 'P3') { Invoke-UETestP3 $py $exec; return }
    if ($Phase -eq 'P4') { Invoke-UETestP4 $py $exec; return }
    if ($Phase -eq 'P6') { Invoke-UETestP6 $py $exec; return }
    if ($Phase -eq 'P5') {
        Write-Step '在已打开的 UE 编辑器里运行 P5 Agent 工具冒烟测试（会重建 /Game/ArtFlow/Tests/Agent）'
        $r = Invoke-Native $py @($exec, '-f', (Join-Path $RepoRoot 'scripts\ue_p5_test.py'))
        if ($r.Code -ne 0) { Write-Bad 'P5 冒烟测试未通过（详情见 Saved/ArtFlow/p5_selftest.json）'; exit 1 }
        Write-Ok 'P5 冒烟测试通过'
        return
    }
    Write-Step '在已打开的 UE 编辑器里运行 P1 规范检查回归测试（会删除并重建 /Game/ArtFlow/Tests 等测试目录）'
    $r = Invoke-Native $py @($exec, '-f', (Join-Path $RepoRoot 'scripts\ue_p1_test.py'))
    if ($r.Code -ne 0) { Write-Bad 'UE 回归测试未通过（详情见上方输出与 Saved/ArtFlow/validation_selftest.json）'; exit 1 }
    Write-Ok 'UE 回归测试通过'
}

function Invoke-UETestP2($Py, $Exec) {
    Write-Step 'P2 端到端：编辑器里摆测试网格 → 截图 → 生成概念图 + 贴图 → 导入 → 校验（需要服务已启动，约 2–4 分钟）'
    # 先按依赖顺序热重载 P2 模块，改完代码不用重启编辑器就能复测
    $code = 'import importlib, artflow.client as a, artflow.capture.materials as b, artflow.capture.scene_capture as c, ' +
            'artflow.importers.generated as d, artflow.generate as e, artflow.selftest_p2 as t' + "`n" +
            'for m in (a, b, c, d, e, t): importlib.reload(m)' + "`n" + 't.start()'
    Invoke-UETestAsync $Py $Exec 'P2' 'p2_selftest.json' $code @('concept', 'texture')
}

function Invoke-UETestP3($Py, $Exec) {
    Write-Step 'P3 端到端：ComfyUI 出概念图 → 图生 3D → Blender → 导入 → 校验 LOD / 碰撞 / 尺寸 / 材质 / 规范 / 撤销（需要服务已启动，约 3–5 分钟）'
    $code = 'import importlib, artflow.client as a, artflow.importers.generated as b, artflow.materials.masters as c, ' +
            'artflow.importers.mesh as d, artflow.generate as e, artflow.selftest_p3 as t' + "`n" +
            'for m in (a, b, c, d, e, t): importlib.reload(m)' + "`n" + 't.start()'
    Invoke-UETestAsync $Py $Exec 'P3' 'p3_selftest.json' $code @()
}

function Invoke-UETestP4($Py, $Exec) {
    Write-Step 'P4 端到端：/vfx 出序列帧 → 导入图集 → MI → 复制 Niagara 模板 → 预览 Actor → 校验 metadata / 规范 / 撤销（需要服务已启动，约 2–3 分钟）'
    $code = 'import importlib, artflow.client as a, artflow.importers.generated as b, artflow.materials.masters as c, ' +
            'artflow.importers.vfx as d, artflow.vfx.niagara as n, artflow.generate as e, artflow.selftest_p4 as t' + "`n" +
            'for m in (a, b, c, n, d, e, t): importlib.reload(m)' + "`n" + 't.start()'
    Invoke-UETestAsync $Py $Exec 'P4' 'p4_selftest.json' $code @()
}

function Invoke-UETestP6($Py, $Exec) {
    Write-Step 'P6 端到端：批量出图 2 张 → 审核通过 → 后台拉取器自动入库 → 校验目录 / metadata / 规范 / 回报 / 租约（约 2–3 分钟）'
    $code = 'import importlib, artflow.client as a, artflow.importers.generated as b, artflow.autoimport as c, ' +
            'artflow.selftest_p6 as t' + "`n" +
            'for m in (a, b, c, t): importlib.reload(m)' + "`n" + 't.start()'
    Invoke-UETestAsync $Py $Exec 'P6' 'p6_selftest.json' $code @()
}

function Invoke-UETestAsync($Py, $Exec, [string]$Name, [string]$File, [string]$Code, [string[]]$SummaryKeys) {
    $result = Join-Path $RepoRoot "ue\ArtFlowDemo\Saved\ArtFlow\$File"
    if (Test-Path $result) { Remove-Item $result -Force }
    $r = Invoke-Native $Py @($Exec, '-c', $Code)
    if ($r.Code -ne 0) { Write-Bad '发起自测失败（编辑器没开或 Python Remote Execution 未启用）'; exit 1 }
    # 生成在编辑器里异步进行，这里只轮询结果文件，不占用编辑器
    $deadline = (Get-Date).AddMinutes(30)
    $j = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        if (Test-Path $result) {
            $j = Get-Content $result -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($j.status -eq 'finished') { break }
        }
    }
    if (-not $j -or $j.status -ne 'finished') { Write-Bad "等待超时，结果文件：$result"; exit 1 }
    foreach ($c in $j.checks) {
        $d = ($c.detail | ConvertTo-Json -Compress -Depth 4)
        if ($c.pass) { Write-Ok "$($c.check)  $d" } else { Write-Bad "$($c.check)  $d" }
    }
    $sums = @()
    if ($SummaryKeys.Count) { foreach ($k in $SummaryKeys) { if ($j.summary.$k) { $sums += ,@($k, $j.summary.$k) } } }
    elseif ($j.summary) { $sums += ,@($Name, $j.summary) }
    foreach ($p in $sums) {
        $s = $p[1]
        Write-Note "$($p[0]) $($s.job_id)：UE 侧总耗时 $($s.elapsed_s)s，服务端合计 $($s.total_server_s)s → $($s.folder)"
    }
    if ($j.error) { Write-Bad $j.error }
    if (-not $j.ok) { Write-Bad "$Name 端到端自测未通过（$result）"; exit 1 }
    Write-Ok "$Name 端到端自测通过"
}

function Invoke-ModelArchive([bool]$Export) {
    $rt = Initialize-Runtime
    $path = $Archive
    if (-not $path) { $path = Join-Path (Split-Path -Parent $rt.Exchange) 'artflow_models.tar' }
    $dir = Split-Path -Parent $path
    $name = Split-Path -Leaf $path
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
    if ($Export) {
        Write-Step "打包模型卷 → $path（几 GB 到几十 GB，耗时取决于磁盘）"
        $cmd = "tar -cf /backup/$name -C /models ."
    } else {
        if (-not (Test-Path $path)) { throw "找不到 $path" }
        Write-Step "从 $path 恢复模型卷"
        $cmd = "tar -xf /backup/$name -C /models"
    }
    $r = Invoke-Native 'docker' @('run', '--rm', '-v', 'artflow_models:/models', '-v', "${dir}:/backup",
        $UtilImage, 'sh', '-c', $cmd)
    if ($r.Code -ne 0) { throw '打包 / 恢复失败' }
    Write-Ok '完成'
}

# ---------------------------------------------------------------- Dify（P6）
# 独立 compose 项目 artflow-dify：官方 upstream/docker-compose.yaml + 我们的 compose.override.yaml。
# Dify 的服务会把 upstream/.env 当 env_file 读，所以根配置必须放在 upstream/.env（由模板生成，不提交）。
$DifyDir      = Join-Path $RepoRoot 'services\dify'
$DifyUpstream = Join-Path $DifyDir 'upstream'
$DifyEnv      = Join-Path $DifyUpstream '.env'

function New-RandomHex([int]$Bytes = 32) {
    $b = New-Object byte[] $Bytes
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
    return -join ($b | ForEach-Object { $_.ToString('x2') })
}

function Initialize-DifyEnv {
    if (Test-Path $DifyEnv) { return }
    $cfg = Initialize-DotEnv
    $pip = Get-Cfg $cfg 'PIP_INDEX_URL' ''
    if ($pip -eq 'https://pypi.org/simple') { $pip = '' }
    $lines = foreach ($line in Get-Content (Join-Path $DifyDir 'dify.env.template') -Encoding UTF8) {
        while ($line.Contains('__RANDOM__')) {
            $i = $line.IndexOf('__RANDOM__')
            $line = $line.Substring(0, $i) + (New-RandomHex) + $line.Substring($i + 10)
        }
        $line.Replace('__PIP_MIRROR__', $pip)
    }
    Write-Utf8NoBom $DifyEnv $lines
    Write-Note "已生成 $DifyEnv（随机密钥，只在本机；删掉它再运行会重新生成，但已有数据卷里的账号要用旧密钥才能解密）"
}

function Invoke-DifyCompose([string[]]$ComposeArgs, [switch]$Capture) {
    $all = @('compose', '-p', 'artflow-dify', '--project-directory', $DifyUpstream,
             '-f', (Join-Path $DifyUpstream 'docker-compose.yaml'), '-f', (Join-Path $DifyDir 'compose.override.yaml'),
             '--env-file', $DifyEnv) + $ComposeArgs
    return Invoke-Native 'docker' $all -Capture:$Capture
}

function Invoke-DifyUp {
    Initialize-DifyEnv
    $port = (Read-EnvFile $DifyEnv)['EXPOSE_NGINX_PORT']
    if (-not $port) { $port = '8090' }
    Write-Step "启动 Dify 1.20.0（首次要拉 10 个左右镜像，约 3–4GB）→ http://127.0.0.1:$port"
    $r = Invoke-DifyCompose @('up', '-d')
    if ($r.Code -ne 0) { throw 'Dify 启动失败，运行 -Mode DifyLogs 查看日志' }
    $deadline = (Get-Date).AddMinutes(10)
    while ((Get-Date) -lt $deadline) {
        try {
            $s = Invoke-RestMethod "http://127.0.0.1:$port/console/api/setup" -TimeoutSec 5
            Write-Ok "Dify 已就绪（初始化状态：$($s.step)）"
            if ($s.step -ne 'finished') { Write-Note "首次使用：浏览器打开 http://127.0.0.1:$port/install 创建管理员账号" }
            return
        } catch { Start-Sleep -Seconds 5 }
    }
    throw "等待 Dify 就绪超时（10 分钟），运行 -Mode DifyLogs 查看"
}

function Invoke-DifyClean {
    if (-not $Force) {
        Write-Bad '将删除 Dify 的全部数据卷：管理员账号、导入的工作流、填过的模型 Key、运行记录，不可恢复。'
        $ans = Read-Host '确认请输入 yes'
        if ($ans -ne 'yes') { Write-Note '已取消'; return }
    }
    if (-not (Test-Path $DifyEnv)) { Initialize-DifyEnv }
    $r = Invoke-DifyCompose @('down', '-v', '--remove-orphans')
    if ($r.Code -ne 0) { throw '清理失败' }
    Write-Ok 'Dify 已停止，数据卷已删除（镜像保留；要删镜像用 docker image prune）'
}

# ---------------------------------------------------------------- P7 基准与报告
function Invoke-Bench {
    $rt = Initialize-Runtime
    $port = Get-Cfg $rt.Cfg 'ORCHESTRATOR_PORT' '8765'
    try { $h = Invoke-RestMethod "http://127.0.0.1:$port/health" -TimeoutSec 5 }
    catch { throw "orchestrator 不可达（http://127.0.0.1:$port），先运行 -Mode Run" }
    if ([version]$h.version -lt [version]'0.7.0') { throw "orchestrator 版本 $($h.version) 太旧，没有基准接口：先 -Mode Build 再 -Mode Run" }
    if (-not $RunId) { $script:RunId = "p7_$(Get-Date -Format 'yyyyMMdd_HHmm')_$($rt.Machine)" }
    $src = Join-Path $rt.Exchange "bench\$RunId"
    $dst = Join-Path $RepoRoot "benchmarks\results\p7\$RunId"
    Write-Step "基准 $RunId  （交换目录 $src → 仓库 $dst）"

    if (-not $SkipRun) {
        $a = @('exec', '-T', 'orchestrator', 'python', '-m', 'app.bench', 'run', '--run-id', $RunId)
        if ($Tier)   { $a += @('--tier', $Tier) }
        if ($Only)   { $a += @('--only', $Only) }
        if ($Resume) { $a += '--resume' }
        if ($RerunReason) { $a += @('--rerun-reason', $RerunReason) }
        Write-Note '逐个道具出概念图 → 出模 → Blender；每个道具约 1.5–2 分钟，20 个约 40–60 分钟。中断后加 -Resume -RunId 同一个 ID 续跑'
        $r = Invoke-Compose $rt $a
        if ($r.Code -eq 2) { throw '没有选中任何道具，检查 -Tier / -Only' }
        if ($r.Code -ne 0) { Write-Bad '有道具在重试后仍失败（见上方 attempt 行），继续导入成功的那些' }
        else { Write-Ok '服务端全部道具完成' }
    }

    if ($WithUE) {
        $ue = Find-UERoot $rt.Cfg
        if (-not $ue) { throw "未找到 UE $(Get-UEVersion)" }
        $env:UE_ROOT = $ue
        $py = Get-UEPython $ue
        $exec = Join-Path $RepoRoot 'scripts\ue_exec.py'
        $status = Join-Path $RepoRoot 'ue\ArtFlowDemo\Saved\ArtFlow\bench_import.json'
        if (Test-Path $status) { Remove-Item $status -Force }
        $code = 'import importlib, artflow.client as a, artflow.importers.generated as b, artflow.materials.masters as c, ' +
                'artflow.importers.mesh as d, artflow.autoimport as e, artflow.bench as t' + "`n" +
                'for m in (a, b, c, d, e, t): importlib.reload(m)' + "`n" + "t.start('$RunId')"
        Write-Step 'UE 侧：逐个导入 → 建 MI → 规范检查 → 回报 ue_* 耗时（编辑器保持可操作）'
        $r = Invoke-Native $py @($exec, '-c', $code)
        if ($r.Code -ne 0) { throw '发起 UE 导入失败（编辑器没开或 Python Remote Execution 未启用）' }
        $deadline = (Get-Date).AddMinutes(30)
        $j = $null
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Seconds 5
            if (Test-Path $status) {
                $j = Get-Content $status -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($j.status -eq 'finished') { break }
            }
        }
        if (-not $j -or $j.status -ne 'finished') { Write-Bad "UE 导入等待超时，状态文件：$status" }
        else {
            foreach ($x in $j.results) {
                $c = $x.validation_counts
                $msg = "$($x.id) $($x.asset)  导入 $($x.steps_s.ue_import)s  LOD $($x.lod_tris -join '/')  检查 E$($c.error)/W$($c.warning)"
                if ($x.ok) { Write-Ok $msg } else { Write-Bad "$($x.id) $($x.asset)  $($x.error)" }
            }
        }
    } else {
        Write-Note '没加 -WithUE：跳过 UE 导入。之后可以 -Mode Bench -SkipRun -WithUE -RunId 同一个 ID 补上'
    }

    # 作者在仓库里填过的 manual_fix.csv 先放回交换目录，export 合并时保留这些内容
    $mf = Join-Path $dst 'manual_fix.csv'
    if (Test-Path $mf) { Copy-Item $mf (Join-Path $src 'manual_fix.csv') -Force }
    $r = Invoke-Compose $rt @('exec', '-T', 'orchestrator', 'python', '-m', 'app.bench', 'export', '--run-id', $RunId)
    if ($r.Code -ne 0) { throw '导出失败' }
    New-Item -ItemType Directory -Force $dst | Out-Null
    foreach ($f in @('results.json', 'timings.csv', 'manual_fix.csv', 'ue_import.json')) {
        $p = Join-Path $src $f
        if (Test-Path $p) { Copy-Item $p $dst -Force }
    }
    if (Test-Path (Join-Path $src 'thumbs')) { Copy-Item (Join-Path $src 'thumbs') $dst -Recurse -Force }
    Write-Ok "结果已拷到 $dst"
    Write-Note "下一步：在 $mf 里填 manual_fix_min / usable / fixed_what，然后 -Mode Report"
}

function Invoke-Report {
    $rt = Initialize-Runtime
    Write-Step '生成 docs/metrics.md（容器内一次性运行 benchmarks/report.py，仓库只在这一步挂进容器）'
    $a = @('run', '--rm', '--no-deps', '-T', '-v', "${RepoRoot}:/repo", '--entrypoint', 'python', 'orchestrator',
           '/repo/benchmarks/report.py', '--repo', '/repo')
    if ($RunId) { $a += @('--run-id', $RunId) }
    $r = Invoke-Compose $rt $a
    if ($r.Code -ne 0) { throw 'report.py 运行失败' }
    Write-Ok "已生成 $(Join-Path $RepoRoot 'docs\metrics.md')"
}

Push-Location $RepoRoot
try {
    switch ($Mode) {
        'DifyUp'       { Invoke-DifyUp }
        'DifyDown'     { if (-not (Test-Path $DifyEnv)) { Initialize-DifyEnv }; [void](Invoke-DifyCompose @('down')); Write-Ok 'Dify 已停止（数据卷保留）' }
        'DifyClean'    { Invoke-DifyClean }
        'DifyLogs'     { Initialize-DifyEnv; [void](Invoke-DifyCompose @('logs', '--tail', '200')) }
        'Doctor'       { Invoke-Doctor }
        'Build'        { Invoke-Build }
        'Models'       { Invoke-Models }
        'Run'          { Invoke-Run $null | Out-Null }
        'Smoke'        { Invoke-Smoke }
        'UETest'       { Invoke-UETest }
        'Bench'        { Invoke-Bench }
        'Report'       { Invoke-Report }
        'Stop'         { $rt = Initialize-Runtime; [void](Invoke-Compose $rt @('down')); Write-Ok '已停止（数据卷保留）' }
        'Logs'         { $rt = Initialize-Runtime; [void](Invoke-Compose $rt @('logs', '--tail', '200')) }
        'ExportModels' { Invoke-ModelArchive $true }
        'ImportModels' { Invoke-ModelArchive $false }
    }
} finally {
    Pop-Location
}
