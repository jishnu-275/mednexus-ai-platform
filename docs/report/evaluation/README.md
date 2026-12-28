# Evaluation scripts for Chapter 8 (Results and Discussions)

These scripts produced every number in `../chapter8_results_discussions.tex`. They are evidence, not part of
the application. Run them against an **isolated copy of the application database**, never against `var/`:

```powershell
# 1. isolated app DB, working copy and outbox (point these anywhere outside var/)
$env:MEDNEXUS_APP_DB = "C:\eval\app.sqlite";  $env:MEDNEXUS_WORKING_DB = "C:\eval\hospital_working.sqlite"
$env:MEDNEXUS_BACKUP_DIR = "C:\eval\backups"; $env:MEDNEXUS_UPLOAD_DIR = "C:\eval\uploads"; $env:MEDNEXUS_OUTBOX_DIR = "C:\eval\outbox"
cd backend
.venv\Scripts\python -m app.cli seed-demo-users > C:\eval\creds.txt
.venv\Scripts\python -m uvicorn app.main:app --port 8011      # leave running for the HTTP scripts
$env:PYTHONPATH = (Get-Location)

# 2. in-process evaluations (read the supplied database read-only)
python ..\docs\report\evaluation\eval_sql_safety.py out_sql.json     # 8.1  safety layers by input class
python ..\docs\report\evaluation\eval_accuracy.py  out_acc.json rules hybrid   # 8.1.1 correctness by question class
python ..\docs\report\evaluation\eval_perf.py      out_perf.json http://127.0.0.1:8011 C:\eval\creds.txt   # 8.2
python ..\docs\report\evaluation\eval_model.py     out_model.json    # 8.3 model calls, 8.4 prompt injection (needs Ollama)

# 3. HTTP evaluations against the running isolated server
python ..\docs\report\evaluation\eval_battery.py out_battery.json http://127.0.0.1:8011 C:\eval\creds.txt 8011   # 8.5 / 8.6
python ..\docs\report\evaluation\memtest.py 8011 200                  # 8.5.2 memory under 4 x 200 MB bodies
```

`eval_battery.py` ends with a credential-stuffing case that uses up the sign-in allowance of the test machine's
address for ten minutes; restart the server before running anything else that signs in.

`results/` holds the raw output behind the chapter: `battery_before.json` (170 cases, first run, before the
fixes) and `battery_after.json` (173 cases, final code), plus the safety, accuracy and model results. The numbers
in Tables 8.1-8.6 and Figures 8.1-8.3 come from these files and from the alternating before/after timing runs
described in Section 8.2 (committed code against fixed code, three rounds each, same machine and conditions).

Timings depend on the machine. The ratios (for example schema linking being about half of a question's time
before the fix) are stable; absolute milliseconds are from one laptop.
