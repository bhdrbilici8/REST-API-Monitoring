# Stage 7 experiment

Run the commands below from the project folder in PowerShell. Use the existing Python virtual environment. Keep the PC awake, close the dashboard and other work, and leave local port 8001 available. The monitor worker uses a new temporary SQLite database for each trial.

## Local measurements

```powershell
.\.venv\Scripts\python.exe -B -m experiments.run all
```

The `all` command runs the two minute pilot, then the eight interval trials and four capacity trials. You can also run each group with `pilot`, `intervals` or `capacity`. A validated pilot is required before either main group. Only the pilot validation totals are saved.

Use an empty `experiments/raw` directory in a separate project copy for a fresh set of measurements. With existing records, `all` replaces the pilot validation file and reuses valid main trials. To work with the saved measurements, use the analysis command under Results.

1. Round A uses 5, 15, 30 and 60 s in that order. Round B reverses the order. Each trial lasts 240 s. The fault windows are fixed in [protocol.py](protocol.py). The start of each window is inclusive and its end is exclusive.
2. Capacity uses 1, 5, 10 and 20 distinct healthy URLs on one local server. Each step lasts 60 s with 5 s polling. A step passes with all 12 slots per path started, zero skips, all checks successful and at least 95% starting within 1 s of their scheduled time.
3. Live Telegram delivery is disabled in both groups. The runner retains notification decisions locally. It joins scheduled checks to HTTP arrivals and uses the response selected at arrival, even when the response finishes after the window closes.
4. The runner checks the complete slot grid and fault log after each trial, drains active checks and samples only the monitor process. Valid trials are reused when a group resumes. Interrupted attempts are retained and the automatic group makes one retry per interrupted trial on each invocation. A missed fault counts as a measured outcome.

## Phone timing

```powershell
.\.venv\Scripts\python.exe -B -m experiments.run phone
```

Paste the bot token only in the hidden PowerShell prompt. Send the complete `/start` command shown by the prompt to your own private bot chat, press Enter in PowerShell and type `YES` there to authorize the test messages. Keep the chat open on your phone.

In the stopwatch window, select **Start all three cycles**. If resuming after an interruption, select **Start remaining cycles**. The runner reuses the completed phone cycles. Each cycle lasts 40 s with 5 s polling. HTTP 500 starts at 12 s and the service is restored at 25 s. Watch the phone. When the matching cycle's outage message appears, press **Space**. When the recovery appears, press **R**. The **Outage visible** and **Recovery visible** buttons do the same as the keys. Leave any unseen message unmarked. The stopwatch and the fault schedule use the same clock. The display shows tenths of a second, and the recorded time includes the observer's reaction time. The runner records Telegram API acceptance separately.

## Results

```powershell
.\.venv\Scripts\python.exe -m pip install -r experiments/requirements.txt
.\.venv\Scripts\python.exe -B -m experiments.analyse
```

Each run in `raw/` has its own ID, validation record, fault windows, joined checks and per second CPU and RSS samples. Phone runs also record the stopwatch observations. The analysis verifies those records again and writes English tables, a summary and four figures to `results/`. It leaves the measurement files unchanged. Empty detection or visibility delays mean missed or unverified observations as shown in the status columns.
