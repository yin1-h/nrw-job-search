@echo off
rem Daily job search (run by the Windows task "NRW job search"): student jobs + full-time jobs in NRW + Germany-wide knowledge-graph jobs, no Claude.
rem New jobs then show up in the job board (start_ui.bat) with the "new" badge. Log: data\daily_search.log
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ===== %date% %time% ===== >> data\daily_search.log
python job_search.py --config config_student.yaml --no-llm >> data\daily_search.log 2>&1
python job_search.py --config config.yaml --no-llm >> data\daily_search.log 2>&1
python job_search.py --config config_germany.yaml --no-llm >> data\daily_search.log 2>&1
echo ===== finished %time% ===== >> data\daily_search.log
