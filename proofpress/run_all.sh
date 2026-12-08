#!/bin/sh
# geometry round-trip, the press acceptance drill, then the lending-kiosk
# service drill (shelf records, teacher licences, relay and offline class)
set -e
cd "$(dirname "$0")"
python3 tests/roundtrip.py
python3 demo/run_demo.py
python3 demo/run_kiosk_demo.py
