@echo off
setlocal
set "ONE_MIND_SERVER=%~dp0server.py"
if not exist "%ONE_MIND_SERVER%" set "ONE_MIND_SERVER=%USERPROFILE%\Documents\ChatGPT\Video\1mind-parser\server.py"
if not exist "%ONE_MIND_SERVER%" goto missing_files

where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -B "%ONE_MIND_SERVER%" --open
goto finished

:python
where python.exe >nul 2>nul
if errorlevel 1 goto missing_python
python -B "%ONE_MIND_SERVER%" --open
goto finished

:finished
if not errorlevel 1 exit /b 0
pause
exit /b 1

:missing_files
echo 1mind: Extract the entire 1mind-parser ZIP, then run this file from the extracted folder.
pause
exit /b 1

:missing_python
echo 1mind: Python 3.10 or later is required.
pause
exit /b 1
