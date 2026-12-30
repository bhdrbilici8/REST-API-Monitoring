"""Record three phone observations on the same stopwatch as fault onset."""

import asyncio
import os
from time import perf_counter
import tkinter as tk

from src.setup_telegram import configure
from .protocol import write_csv


class PhoneStopwatch:
    def __init__(self, count):
        self.window = tk.Tk()
        self.window.title("Stage 7 | Telegram phone timing")
        self.window.geometry("550x300")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.closed = False
        self.ready = False
        self.trial = None
        self.clock = tk.StringVar(value="Ready")
        self.status = tk.StringVar(value="Open the private bot chat on your phone.")
        self.record = tk.StringVar(value="Watch the phone throughout each cycle.")
        tk.Label(self.window, textvariable=self.clock, font=("Segoe UI", 26)).pack(pady=(15, 4))
        tk.Label(self.window, textvariable=self.status, font=("Segoe UI", 13)).pack()
        tk.Label(self.window, textvariable=self.record, wraplength=500).pack(pady=8)
        label = "Start all three cycles" if count == 3 else f"Start remaining cycles ({count})"
        self.start = tk.Button(self.window, text=label, command=self.arm)
        self.start.pack(pady=5)
        self.outage = tk.Button(self.window, text="Outage visible (Space)", state="disabled",
                                command=lambda: self.mark("outage"))
        self.outage.pack(pady=3)
        self.recovery = tk.Button(self.window, text="Recovery visible (R)", state="disabled",
                                  command=lambda: self.mark("recovery"))
        self.recovery.pack(pady=3)
        self.window.bind("<space>", self.outage_key)
        self.window.bind("<KeyPress-r>", lambda _: self.mark("recovery"))

    def outage_key(self, _event):
        if self.ready:
            self.mark("outage")
            return "break"

    def close(self):
        self.closed = True

    def arm(self):
        self.ready = True
        self.start.configure(state="disabled")
        self.window.focus_set()

    def set_trial(self, trial, origin):
        self.trial = trial
        self.origin = origin
        self.observations = {}
        self.record.set("Record each alert at the moment you see it on your phone.")

    def mark(self, kind):
        if self.trial is None or kind in self.observations:
            return
        offset = perf_counter() - self.origin
        fault = self.trial.windows[0]
        earliest = fault.start if kind == "outage" else fault.end
        if earliest <= offset < self.trial.duration:
            self.observations[kind] = offset
            self.record.set(f"{kind.capitalize()} marked at {offset:.1f} s on this stopwatch.")

    async def wait_ready(self):
        while not self.ready:
            self.update()
            await asyncio.sleep(0.025)

    def update(self):
        self.window.update()
        if self.closed:
            raise RuntimeError("The operator closed the stopwatch.")

    async def observe(self, duration):
        fault = self.trial.windows[0]
        while (offset := perf_counter() - self.origin) < duration:
            state = "Waiting for fault" if offset < fault.start else (
                "HTTP 500 active" if offset < fault.end else "Fault cleared")
            self.status.set(state)
            self.clock.set(f"{self.trial.key.upper()}   {max(0, offset):05.1f} s")
            self.outage.configure(state="normal" if offset >= fault.start and
                                  "outage" not in self.observations else "disabled")
            self.recovery.configure(state="normal" if offset >= fault.end and
                                    "recovery" not in self.observations else "disabled")
            self.update()
            await asyncio.sleep(0.025)
        self.trial = None
        self.outage.configure(state="disabled")
        self.recovery.configure(state="disabled")

    def save(self, output, run_id):
        write_csv(output / "phone.csv", [
            {"run_id": run_id, "kind": kind, "observed_offset_s": self.observations.get(kind),
             "method": "Shared PC stopwatch and operator key or click",
             "display_resolution_s": 0.1, "reaction_time_included": True}
            for kind in ("outage", "recovery")
        ])


async def run_phone(trials, root):
    from .run import run_group, valid_runs

    pending = [trial for trial in trials if not valid_runs(root, trial)]
    if not pending:
        print("All three phone cycles have valid records.", flush=True)
        return
    if len(pending) < len(trials):
        print("Completed phone cycles are preserved. Only pending cycles will run.", flush=True)
    trials = pending
    print("Telegram phone timing. Up to two real messages per remaining cycle.", flush=True)
    try:
        if not await configure():
            print("Setup stopped. No phone timing alerts triggered.", flush=True)
            return
        observer = PhoneStopwatch(len(trials))
        try:
            await observer.wait_ready()
            await run_group(trials, root, observer=observer, retry=False)
            assert all(valid_runs(root, trial) for trial in trials)
            print("Phone timing cycles recorded. An unmarked alert remains unverified.", flush=True)
        finally:
            observer.window.destroy()
    finally:
        os.environ.pop("TELEGRAM_BOT_TOKEN", None)
        os.environ.pop("TELEGRAM_CHAT_ID", None)
