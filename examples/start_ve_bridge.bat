@echo off
setlocal
:: Launch Visual-Environment with the Composites & Plastics configuration
:: and automatically register the pam-composites-mcp Python 3.8 live bridge.
::
:: Note for Job-Object / agent-daemon runners:
::   `set HOST_BATCH=1` before calling this script so VisualEnv.bat executes
::   `start /WAIT` and keeps VisualEnv.exe alive for the lifetime of the runner.

if "%VISUAL_ENVIRONMENT_HOME%"=="" (
    set "VISUAL_ENVIRONMENT_HOME=C:\Program Files\ESI Group\Visual-Environment\18.0"
)
if "%PAM_COMPOSITES_HOME%"=="" (
    set "PAM_COMPOSITES_HOME=C:\Program Files\ESI Group\PAM-COMPOSITES\2022.0"
)
if "%VRTM_SOLVERPATH%"=="" (
    if exist "%PAM_COMPOSITES_HOME%\RTMSolver\bin\pamcmxdmp.bat" (
        set "VRTM_SOLVERPATH=%PAM_COMPOSITES_HOME%\RTMSolver\bin\pamcmxdmp.bat"
    )
)
if "%PAM_VE_ACTIVE_APP%"=="" (
    set "ACTIVE_APP=VisualRTM"
) else (
    set "ACTIVE_APP=%PAM_VE_ACTIVE_APP%"
)

set "VE_BAT=%VISUAL_ENVIRONMENT_HOME%\Windows-x64\VisualEnvironment.bat"
for %%I in ("%~dp0..\src\pam_composites_mcp\ve_plugin\ve_live_bridge.py") do set "BRIDGE_PY=%%~fI"

if not exist "%VE_BAT%" (
    echo ERROR: VisualEnvironment.bat not found at "%VE_BAT%"
    exit /b 1
)

call "%VE_BAT%" -activeconfig Trade:CompositesandPlastics -activeapp %ACTIVE_APP% -sessionrun "%BRIDGE_PY%" %*
endlocal
