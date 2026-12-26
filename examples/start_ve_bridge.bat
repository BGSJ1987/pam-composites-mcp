@echo off
setlocal
:: Launch Visual-Environment with the Composites & Plastics configuration
:: and automatically register the pam-composites-mcp Python 3.8 live bridge.

if "%VISUAL_ENVIRONMENT_HOME%"=="" (
    set "VISUAL_ENVIRONMENT_HOME=C:\Program Files\ESI Group\Visual-Environment\18.0"
)

set "VE_BAT=%VISUAL_ENVIRONMENT_HOME%\Windows-x64\VisualEnvironment.bat"
set "BRIDGE_PY=%~dp0..\src\pam_composites_mcp\ve_plugin\ve_live_bridge.py"

if not exist "%VE_BAT%" (
    echo ERROR: VisualEnvironment.bat not found at "%VE_BAT%"
    exit /b 1
)

call "%VE_BAT%" -activeconfig Trade:CompositesandPlastics -sessionrun "%BRIDGE_PY%" %*
endlocal
