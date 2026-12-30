# Stage 7 measurement results

The two minute pilot passed the validation checks. Its samples were discarded before analysis.

## 1. Outage detection delay

| Interval (s) | Round A short / longer / timeout (s) | Round B short / longer / timeout (s) |
| --- | --- | --- |
| 5 | 4.360 / 3.352 / 6.009 | 4.378 / 3.368 / 6.029 |
| 15 | 4.376 / 13.376 / 11.014 | Missed / 8.356 / 6.003 |
| 30 | 4.368 / 28.365 / Missed | Missed / 8.371 / 6.009 |
| 60 | 4.371 / 28.364 / Missed | Missed / 8.384 / Missed |

Missed events (6 of 24): A at 30 s (timeout condition); A at 60 s (timeout condition); B at 60 s (short outage); B at 60 s (timeout condition); B at 30 s (short outage); B at 15 s (short outage).

Round A detected 10 of 12 fault windows. Delays among detected events ranged from 3.352 to 28.365 s.
Round B detected 8 of 12 fault windows. Delays among detected events ranged from 3.368 to 8.384 s.

## 2. Monitor CPU and RAM

| Round | Interval (s) | Started / skipped | Mean CPU (%) | Mean / peak RSS (MiB) |
| --- | --- | --- | --- | --- |
| A | 5 | 46 / 2 | 0.2625 | 53.67 / 54.25 |
| A | 15 | 16 / 0 | 0.0725 | 54.48 / 54.74 |
| A | 30 | 8 / 0 | 0.0925 | 54.32 / 54.39 |
| A | 60 | 4 / 0 | 0.0788 | 54.13 / 54.18 |
| B | 60 | 4 / 0 | 0.1121 | 54.10 / 54.11 |
| B | 30 | 8 / 0 | 0.0779 | 54.26 / 54.40 |
| B | 15 | 16 / 0 | 0.1313 | 53.92 / 54.37 |
| B | 5 | 46 / 2 | 0.1708 | 54.41 / 54.46 |

Round A mean CPU ranged from 0.0725% to 0.2625%. Mean resident memory ranged from 53.67 to 54.48 MiB.
Round B mean CPU ranged from 0.0779% to 0.1708%. Mean resident memory ranged from 53.92 to 54.41 MiB.

CPU samples measure the monitor process. One fully used logical CPU counts as 100 percent.
Resource values include instrumentation in the monitor worker. The test server runs separately.

## 3. Detection of the 10 second outage

* 5 s: 2/2 (100%). Round A detected, Round B detected.
* 15 s: 1/2 (50%). Round A detected, Round B missed.
* 30 s: 1/2 (50%). Round A detected, Round B missed.
* 60 s: 1/2 (50%). Round A detected, Round B missed.

## 4. Concurrent monitoring capacity

Highest passing count tested on this PC: 10. The distinct local URLs share one test server.

| Paths | Starts / scheduled | Successful | Failed | Skipped | Starts within 1 s | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 12 / 12 | 12 | 0 | 0 | 100.00% | Pass |
| 5 | 60 / 60 | 60 | 0 | 0 | 100.00% | Pass |
| 10 | 120 / 120 | 120 | 0 | 0 | 100.00% | Pass |
| 20 | 240 / 240 | 239 | 1 | 0 | 100.00% | Fail |

At 20 paths the failed check count was 1. Connection errors: 1. Timeouts: 0.

## 5. Visible Telegram alert delay

| Cycle | Telegram API acceptance after fault onset (s) | Visible on phone after fault onset (s) |
| --- | --- | --- |
| phone1 | 3.876 | 5.4 |
| phone2 | 4.034 | 4.9 |
| phone3 | 3.827 | 4.8 |

Phone observations use one shared stopwatch. Display resolution is 0.1 s and operator reaction time is included. The raw logs retain recovery observations and API outcomes separately.

## Scope of the evidence

The results describe two short runs per interval on one PC with controlled local faults. Capacity describes the passing path counts tested on one local server. Longer operation, other computers and independent remote servers were outside the measurement scope.
