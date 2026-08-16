@echo off
REM ============================================================
REM  Mock ERP 启动脚本（3C 电子元器件采购）
REM
REM  用法：
REM    start_mock_erp.bat          启动服务（端口 8081）
REM    start_mock_erp.bat seed     重新灌种子数据（幂等）
REM    start_mock_erp.bat test     跑全部测试
REM ============================================================
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

if /i "%~1"=="seed" (
    echo [1/1] 重新生成种子数据...
    python seed.py
    goto :eof
)

if /i "%~1"=="test" (
    echo [1/3] 校验器单测...
    python test_alternative_check.py
    echo.
    echo [2/3] 冒烟测试...
    python smoke.py
    echo.
    echo [3/3] API 契约测试...
    python test_api_contract.py
    goto :eof
)

echo ============================================================
echo  Mock ERP - 3C 电子元器件采购
echo ============================================================
echo.

if not exist "erp.db" (
    echo [初始化] 未找到 erp.db，正在生成种子数据...
    python seed.py
    echo.
)

echo [启动] http://127.0.0.1:8081
echo [文档] http://127.0.0.1:8081/docs
echo [停止] Ctrl+C
echo.
python -m uvicorn app.main:app --port 8081 --host 127.0.0.1

endlocal
