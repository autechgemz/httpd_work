#!/usr/bin/env python3
import argparse
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib import error, request

GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"


def fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def fmt_time(dt: datetime) -> str:
    return dt.strftime("%H:%M:%S.") + f"{dt.microsecond // 1000:03d}"


def fmt_date(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


def main() -> None:
    ap = argparse.ArgumentParser(description="Continuous HTTP status checker")
    ap.add_argument("url", nargs="?", default="http://localhost:8080/")
    ap.add_argument("-i", "--interval", type=float, default=1.0,
                    help="Seconds between request launches (default: 1.0)")
    ap.add_argument("-t", "--timeout", type=float, default=5.0,
                    help="Per-request timeout seconds (default: 5.0)")
    ap.add_argument("-w", "--workers", type=int, default=32,
                    help="Max concurrent in-flight requests (default: 32)")
    ap.add_argument("--header-every", type=int, default=30,
                    help="Re-print header every N lines (default: 30, 0 to disable)")
    ap.add_argument("--color", choices=["auto", "always", "never"], default="auto",
                    help="Colorize status (default: auto = TTY only)")
    args = ap.parse_args()

    use_color = (args.color == "always" or
                 (args.color == "auto" and sys.stdout.isatty()))

    start_mono = time.monotonic()
    results: list[tuple[int | None, float, str | None]] = []
    results_lock = threading.Lock()
    print_lock = threading.Lock()
    stop = threading.Event()

    print(f"Target   : {args.url}")
    print(f"Interval : {args.interval}s   Timeout: {args.timeout}s   Workers: {args.workers}")
    print(f"Start    : {fmt_ts(datetime.now())}")
    print("Press Ctrl+C to stop.")
    header = (f"{'#':>5}  {'DATE':<10}  {'SENT':<12}  {'RECV':<12}  "
              f"{'Diff(s)':>7}  {'Elapsed(s)':>10}  {'STATUS':<6}  NOTE")
    sep = "-" * len(header)

    def print_header() -> None:
        print(sep)
        print(header)
        print(sep)

    print_header()
    printed_lines = 0

    def fire(req_id: int) -> None:
        sent_dt = datetime.now()
        sent_elapsed = time.monotonic() - start_mono
        t0 = time.monotonic()
        code: int | None = None
        err_name: str | None = None
        note = ""
        try:
            req = request.Request(args.url, method="GET",
                                  headers={"User-Agent": "check_status.py"})
            with request.urlopen(req, timeout=args.timeout) as resp:
                resp.read()
                code = resp.status
        except error.HTTPError as e:
            code = e.code
            note = f"HTTPError {e.reason}"
        except Exception as e:
            err_name = type(e).__name__
            note = f"{err_name}: {e}"
        duration = time.monotonic() - t0
        recv_dt = datetime.now()

        with results_lock:
            results.append((code, duration, err_name))

        is_ok = code is not None and 200 <= code < 400
        status_str = str(code) if code is not None else "FAIL"
        mark = " " if is_ok else "*"
        status_field = f"{status_str} {mark}"
        if use_color:
            color = GREEN if is_ok else RED
            status_field = f"{color}{status_field:<6}{RESET}"
        else:
            status_field = f"{status_field:<6}"
        with print_lock:
            nonlocal printed_lines
            print(f"{req_id:>5}  {fmt_date(sent_dt):<10}  "
                  f"{fmt_time(sent_dt):<12}  {fmt_time(recv_dt):<12}  "
                  f"{duration:>7.3f}  {sent_elapsed:>10.3f}  "
                  f"{status_field}  {note}",
                  flush=True)
            printed_lines += 1
            if args.header_every > 0 and printed_lines % args.header_every == 0:
                print_header()

    def summarize() -> None:
        with results_lock:
            total = len(results)
            if total == 0:
                print("\nNo results collected.")
                return
            ok = sum(1 for c, _, _ in results if c is not None and 200 <= c < 400)
            ng = total - ok
            durations = sorted(d for _, d, _ in results)
            status_counts: dict[str, int] = {}
            for c, _, e in results:
                key = str(c) if c is not None else f"FAIL({e})"
                status_counts[key] = status_counts.get(key, 0) + 1

        def pct(p: float) -> float:
            idx = min(len(durations) - 1, int(len(durations) * p))
            return durations[idx]

        elapsed = time.monotonic() - start_mono
        print("\n" + "-" * 72)
        print(f"Total    : {total}   OK(2xx/3xx): {ok}   NG: {ng}   Elapsed: {elapsed:.1f}s")
        print(f"Latency  : p50={pct(0.50)*1000:.1f}ms  "
              f"p95={pct(0.95)*1000:.1f}ms  "
              f"max={durations[-1]*1000:.1f}ms")
        print("Status breakdown:")
        for k, v in sorted(status_counts.items()):
            print(f"  {k:<30} {v}")

    signal.signal(signal.SIGINT, lambda *_: stop.set())

    counter = 0
    pool = ThreadPoolExecutor(max_workers=args.workers)
    try:
        next_fire = time.monotonic()
        while not stop.is_set():
            counter += 1
            pool.submit(fire, counter)
            next_fire += args.interval
            sleep_for = next_fire - time.monotonic()
            if sleep_for > 0:
                stop.wait(sleep_for)
    finally:
        pool.shutdown(wait=True)
        summarize()


if __name__ == "__main__":
    main()
