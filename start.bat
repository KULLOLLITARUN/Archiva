@echo off
setlocal
cd /d "%~dp0"

echo ==============================================
echo           Archiva - Startup
echo ==============================================
echo.

if not exist ".env" (
    echo [X] .env file not found. Copy .env.example and fill in your keys.
    exit /b 1
)
if not exist "venv\Scripts\activate.bat" (
    echo [X] No venv found. Run: python -m venv venv ^&^& pip install -r requirements.txt
    exit /b 1
)

:: -- Stop servers left from last time ---------------------------------------
echo - Stopping any existing servers...
set "stopped="
taskkill /F /FI "WINDOWTITLE eq Archiva Backend" >nul 2>&1
taskkill /F /FI "WINDOWTITLE eq Archiva Frontend" >nul 2>&1
for /f "tokens=2,5" %%a in ('netstat -ano ^| findstr "LISTENING" ^| findstr ":8000 :3000 "') do call :stop_port %%a %%b
:: Give Windows a moment to free the ports, only if something was using them.
if defined stopped ping -n 2 127.0.0.1 >nul

call "venv\Scripts\activate.bat"

:: -- Documents in test_docs\ ------------------------------------------------
:: The backend loads the library from Postgres itself. This step only adds new
:: files from test_docs\, so it is skipped when that folder is empty. Files
:: already in the library are recognised by their content and not added twice.
dir /b /a-d "test_docs" 2>nul | findstr "." >nul
if not errorlevel 1 (
    echo - Adding new files from test_docs\ ...
    python load_docs.py
    if errorlevel 1 (
        echo.
        echo [X] Document ingestion failed and no usable store was created.
        echo     Add supported files to test_docs\ and run start.bat again,
        echo     or upload documents directly via the /upload endpoint.
        exit /b 1
    )
)

:: -- Frontend dependencies (only if node_modules is missing) ----------------
if not exist "frontend\node_modules" (
    echo - Installing frontend dependencies...
    pushd frontend
    call npm install --silent
    popd
)

:: -- Start both at once -----------------------------------------------------
:: The page shows "Connecting..." until the backend answers, so the frontend
:: has no reason to wait for it. The backend has no login, so it listens on
:: this PC only (127.0.0.1), not on the network.
echo - Starting FastAPI backend and React frontend...
start "Archiva Backend" cmd /k "uvicorn main:app --host 127.0.0.1 --port 8000"
start "Archiva Frontend" /d "%~dp0frontend" cmd /k "npm run dev"

:: One curl keeps retrying for up to a minute. (Starting PowerShell for every
:: try, as before, was slower than the check itself.)
echo - Waiting for the backend...
curl -s -f -o nul -m 5 --retry 60 --retry-delay 1 --retry-connrefused --retry-max-time 60 http://127.0.0.1:8000/health
if errorlevel 1 (
    echo   [!] The backend has not answered yet. Its window says why.
) else (
    echo   [OK] Backend is ready!
)

echo.
echo ==============================================
echo   Open       http://localhost:3000
echo   Backend    http://localhost:8000
echo.
echo   Close the two newly opened console windows to stop the servers.
echo ==============================================
exit /b 0

:: %1 = address:port, %2 = process id. findstr also matches 80001 or a remote
:: port, so compare the end of the address before stopping anything.
:stop_port
set "addr=%~1"
if not "%addr:~-5%"==":8000" if not "%addr:~-5%"==":3000" exit /b 0
taskkill /PID %2 /F >nul 2>&1 && set "stopped=1"
exit /b 0
