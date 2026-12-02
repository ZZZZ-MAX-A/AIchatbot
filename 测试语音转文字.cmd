@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
pushd "%~dp0"
if not exist "tools\asr\.venv\Scripts\python.exe" goto missing_python
"tools\asr\.venv\Scripts\python.exe" "scripts\asr_quick_transcribe.py" %*
set "asr_result=%errorlevel%"
goto finished
:missing_python
echo 独立语音识别环境尚未安装，请查看 docs\local-asr-runbook.md。
set "asr_result=1"
:finished
echo.
echo 转写文字与运行日志保存在 output\asr-transcripts 内的本次时间文件夹。
echo 如有错误，请保留运行日志.log，便于排查。
popd
echo 按任意键关闭此窗口。
pause >nul
exit /b %asr_result%
