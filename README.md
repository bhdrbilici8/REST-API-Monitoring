# REST API Uptime & Latency Monitoring System

I built this project to see how polling intervals affect the way a monitor detects outages. It checks whether an API is responding and how long each reply takes. The dashboard shows the latest status and the incident history saved in SQLite. A Telegram bot can also send alerts when a service slows down, goes offline or recovers.

The project includes two simulated services, Payment API and Product API. The 27 automated tests, the [system checks R1 through R6](tests/results.csv) and the [experiment results](experiments/results/summary.md) show what was tested.

## Run the project on Windows

Open PowerShell in the project folder. You can also open the folder in Visual Studio Code and use its PowerShell terminal. Run the commands below from the folder that contains `src` and `tests`.

### 1. Prepare Python

Python 3.11 or newer is required. The project was verified with Python 3.12.10. Check the installed version with `py -3 --version`. If `.venv` already exists and its Python runs, skip the creation command. Run the dependency installation command on a fresh setup or when requirements change.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

### 2. Start the simulated services

In the first PowerShell terminal, run the following command. This server provides the local health endpoints that the monitor checks.

```powershell
.\.venv\Scripts\python.exe -m uvicorn tests.demo_api:app --host 127.0.0.1 --port 8001
```

Open the [payment health endpoint](http://127.0.0.1:8001/payment/health) to check that it returns `{"status":"healthy"}`.

### 3. Start the monitor

Open a second PowerShell terminal and run the command below to start the dashboard. To use Telegram during the demo, start the dashboard with the helper in the next section. If PowerShell says port 8000 or 8001 is already in use, check whether a copy of the project is running in another terminal. Press **Ctrl+C** in that terminal before starting it again.

```powershell
.\.venv\Scripts\python.exe -m uvicorn src.main:app --host 127.0.0.1 --port 8000
```

Open the [dashboard](http://127.0.0.1:8000/) in a browser. On a clean setup the dashboard opens with an empty service list and the monitor creates its local SQLite database. If **Payment API** is missing, choose **Add Service** and enter the following values. If the service already exists, use **Edit service** to check its settings.

1. **Service name** `Payment API`
2. **Health URL** `http://127.0.0.1:8001/payment/health`
3. **Check interval (s)** `3`
4. **Timeout (s)** `5`
5. **Slow threshold (ms)** `1000`

Save the settings. The 3 second interval makes status changes easier to show during the demo. Wait for **Normal**, then open **View details** to see the latency chart and incident history. To show a second monitored service, add **Product API** with `http://127.0.0.1:8001/product/health`.

## Connect Telegram for live alerts

1. Start the simulated services first. If the dashboard is already running, press **Ctrl+C** in its terminal. Use that terminal to run the command below.
2. Use your existing Telegram bot. If you need a bot for a different account, create one with `/newbot` in [@BotFather](https://t.me/BotFather). BotFather supplies the bot token. A valid token for the existing bot can be reused.
3. When PowerShell displays `Bot token (hidden)`, paste the token there and press **Enter**. The characters are hidden. Keep the token out of chat messages, project files and screenshots.
4. In Telegram, open the private chat with **your own bot**. If prompted, tap **Start**. Send the complete `/start` command and the new code shown in PowerShell as **one Telegram message**. Then return to PowerShell and press **Enter**. If the chat is not found, run the helper again and send its new command.
5. When PowerShell asks for confirmation, type `YES` and press **Enter** to allow real alerts in that chat. The helper looks up the chat ID and starts the dashboard on port 8000.

```powershell
.\.venv\Scripts\python.exe -m src.setup_telegram
```

If you close or restart the monitor, repeat this setup with the same bot and a fresh code to enable live alerts again. Keep both PowerShell servers open during the demonstration. Telegram Web can be closed after setup. Open the bot chat on your phone to see the alerts.

The helper fills the following variables for that process. The values below are blank examples for reference.

```text
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

## Demonstrate a change in service status

Use a third PowerShell terminal. Run these commands **one at a time** and wait for each new status in the dashboard before proceeding. Start from **Normal**. The first command makes the response slow. The second generates an HTTP 500 error. The third restores the healthy response.

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8001/control/payment/slow'
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8001/control/payment/error'
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8001/control/payment/normal'
```

The dashboard should show **Slow**, **Unavailable** and **Normal** in that order. With live alerts enabled, show one message for each change in the phone's bot chat. While the service remains unavailable, additional failed checks are recorded under the same incident.

To stop, press **Ctrl+C** in the monitor terminal first and then in the simulated services terminal. To restart, start the simulated services first, then start the monitor in the desired mode. The server starts with both simulated services healthy. Service settings and monitoring history persist in `data/monitor.db`.

## Repeat the tests

Use a separate terminal from the project folder. The automated tests use temporary data and simulated Telegram delivery.

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
```

Use the evidence column in [system test results](tests/results.csv) to locate the files for each check. The historical R4 integration record refers to the dashboard captures by their original names. The selected copies are `R4-overview.png` and `R4-detail.png`. The earlier R4 record has live delivery marked `PENDING`. The later R5 log and cropped phone screenshot record the completed live Telegram check.

## Stage 7 experiments

### Setup and commands

The measurements used one Windows 11 PC. The experiment runner starts the local test API and a separate monitor process for each trial. It uses a new temporary SQLite database for each trial. Stop the regular monitor and test API, close the dashboard, keep the PC awake and leave port 8001 free. Run the following commands in PowerShell from the project root.

```powershell
.\.venv\Scripts\python.exe -B -m experiments.run all
.\.venv\Scripts\python.exe -B -m experiments.run phone
```

For a fresh series, make a separate project copy and start with an empty `experiments/raw` directory there. Run `all` for the pilot, interval trials and capacity trials. Use `pilot`, `intervals` or `capacity` to run one group. If you run `all` in a copy that already has measurements, it replaces the pilot validation file and reuses valid interval and capacity trials. The local trials do not send Telegram messages. Run `phone` separately when your phone and bot chat are ready. To review the saved results, use the links below. See the [experiment guide](experiments/README.md) for more detail.

### How the timer and check counter worked

1. After the monitor process was ready, the runner set a shared time zero using Python's monotonic clock, `perf_counter()`. The test API and monitor used that origin. The phone stopwatch also used it during the Telegram trials. The runner saved the UTC reference and run ID in `run.json`.
2. Each service had a first check scheduled at time zero. Further slots followed at the configured interval until the trial ended. A slot was marked **Skipped** if the service's previous check still occupied it. The runner let active checks finish and reconciled the planned slots with the checks that started and the slots that were skipped.
3. The test API selected its behavior at request arrival. Fault windows were defined by the shared clock and recorded even when no request arrived. Each window included its start and excluded its end. The response selected at arrival applied to that request until it finished.
4. The runner joined the test API arrival to the scheduled check by service path and slot. For each outage window, detection delay was the time from fault onset to the first matching failure decision. A fault window with no matching failure was recorded as **Missed** and its delay field stayed empty.
5. The runner initialized CPU sampling before time zero and sampled only the monitor process once per second. The analysis reported mean CPU usage and mean and peak resident memory in MiB.

### Pilot, interval trials and capacity

1. **Pilot.** A 120 second trial used 5 second polling. It verified the fault and check logs, the resource samples and a recovery. The validated pilot recorded 24 starts, 120 resource samples and one recovery. Only the validation totals were kept for reference. See the [pilot validation](experiments/raw/pilot_validation.json).
2. **Interval trials.** Eight trials lasted 240 seconds each. Round A used 5, 15, 30 and 60 seconds in that order. Round B reversed the order. These intervals gave 48, 16, 8 and 4 planned slots per trial, respectively. The monitor timeout was 5 seconds and the slow response threshold was 1000 ms.
3. **Fault windows.** Relative to time zero, Round A used a slow response from 12 to 34 seconds, a short outage from 56 to 66, a longer outage from 92 to 157 and a timeout condition from 189 to 206. Round B shifted every window 20 seconds later. The test API used about 120 ms for a healthy HTTP 200 response, 2.5 seconds for a slow HTTP 200 response and about 350 ms for HTTP 500. The timeout condition delayed the reply by 7 seconds, beyond the monitor's 5 second limit.
4. **Capacity.** The runner monitored 1, 5, 10 and 20 healthy URLs on the same local server. Each run lasted 60 seconds with 5 second polling, giving 12 slots per URL. A run passed when every check succeeded, there were no skips and at least 95% of starts were within one second of schedule. The highest passing count was 10. At 20 URLs, 239 of 240 checks succeeded and one connection failure caused the run to fail. See the [capacity table](experiments/results/capacity.csv).

### How we measured alerts on the phone

1. Run `experiments.run phone` with the command above. Connect the existing bot using the hidden token prompt and the fresh `/start` message. Type `YES` in PowerShell to allow test alerts in your private bot chat. Keep that chat open on the phone.
2. In the **Stage 7 | Telegram phone timing** window, select **Start all three cycles**. If resuming, select **Start remaining cycles**. Each cycle lasts 40 seconds with 5 second polling. The test API starts returning HTTP 500 at second 12 and returns to healthy behavior at second 25. The desktop window displays the elapsed time, the cycle and the current fault state.
3. When the new `is unavailable` message appears in Telegram **on the phone**, click **Outage visible** or press **Space** on the computer. When the corresponding `recovered` message appears on the phone, click **Recovery visible** or press **R**. Use the new message for the current cycle. Leave any unseen or unmarked alert without a time.
4. The runner saves when the button or key was pressed, using the same time zero as the fault schedule. Subtract 12 seconds from the outage mark or 25 seconds from the recovery mark to get the time it took for that message to appear on the phone and be marked. The display shows tenths of a second. The result includes the time it took the observer to react. The runner also saves a separate time for when the Telegram API accepted the message.
5. **Example.** In the second valid phone cycle, the outage mark was recorded at 16.917 seconds. Subtracting the fault onset at second 12 gives 4.917 seconds, reported as 4.9 seconds. Telegram accepted the send 4.034 seconds after the fault began.
6. The measured times from outage onset to phone visibility were **5.4, 4.9 and 4.8 seconds**. The first recovery was seen without a stopwatch mark, so its visibility delay is blank. One interrupted attempt was preserved separately and excluded from the timing results. See the [phone timing table](experiments/results/phone_timing.csv) and [operator notes](experiments/raw/phone_operator_notes.txt).

### Evidence and analysis

The eight interval trials started 148 of 152 planned checks and recorded four skips. Of 24 outage or timeout windows, 18 were detected and six were missed. The 10 second outage was detected twice at 5 second polling and once at each other interval. The results describe this PC, these fault windows and one local test server.

The [raw records](experiments/raw/) contain the fault windows, check records, resource samples and phone observations for each run. To rebuild the five CSV tables and four figures from the saved measurements, install the plotting dependencies and run the analysis below. This updates `experiments/results` using the existing files in `experiments/raw`.

```powershell
.\.venv\Scripts\python.exe -m pip install -r experiments/requirements.txt
.\.venv\Scripts\python.exe -B -m experiments.analyse
```

See the [verified results](experiments/results/summary.md) and [tables and figures](experiments/results/).

## Handover

Use a clean project copy with the following contents.

1. Include `src/`, the English README and the base requirements for installation and operation.
2. Include the test scripts, `tests/results.csv` and the files named in its evidence column. This is the selected R1 through R6 evidence set.
3. Include the experiment scripts, experiment requirements, raw records and verified results under `experiments/`. Keep the failed capacity result, missed events, interrupted records and timing limitations with the results.
4. Keep the original project brief in the private working copy under `reference/`. Keep working plans, the local database, virtual environments, cache files, credentials, uncropped Telegram material and duplicate captures out of the handover.
5. Include the [final thesis](<report (thesis)/REST API Uptime and Latency Monitoring System.docx>) from `report (thesis)`.
6. From the clean copy, install the requirements, check the payment health endpoint and run the automated tests. For the experiment analysis, install the plotting requirements and regenerate the results from the included raw records.
