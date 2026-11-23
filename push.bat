@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

REM ============================================================
REM  push.bat  -  one-click commit + push
REM  Usage:  push.bat [commit message]
REM  Example: push.bat add plant physiology topics
REM ============================================================

if not exist ".git" (
    echo [ERROR] This folder is not a git repo yet.
    echo         Run these first:
    echo           git init
    echo           git remote add origin https://github.com/YOUR_NAME/bio-chem-reading.git
    echo           git fetch ^&^& git branch -M main
    pause
    exit /b 1
)

if not defined GIT_AUTHOR_NAME (
    echo [INFO] First time? Setting your git identity...
    set /p GIT_AUTHOR_NAME=Your GitHub username: 
    git config user.name "%GIT_AUTHOR_NAME%"
    set /p GIT_AUTHOR_EMAIL=Your email: 
    git config user.email "%GIT_AUTHOR_EMAIL%"
)

set "MSG=%*"
if "%MSG%"=="" set "MSG=daily update %date% %time:~0,5%"

echo.
echo === Committing: %MSG% ===
git add .
git commit -m "%MSG%"
if errorlevel 1 echo [INFO] Nothing new to commit. Pushing anyway...

echo === Pushing to GitHub ===
git push
if errorlevel 1 (
    echo.
    echo [ERROR] Push failed.
    echo   - If it asks for password: use a Personal Access Token, not your login password.
    echo   - If remote rejected: run "git pull --rebase" then push again.
    pause
    exit /b 1
)

echo.
echo [OK] Pushed. GitHub Actions will run at 09:00 Beijing time,
echo      or trigger manually on the Actions page.
timeout /t 3 >nul
