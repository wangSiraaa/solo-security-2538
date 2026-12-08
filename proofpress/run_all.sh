#!/bin/sh
# geometry round-trip, the press acceptance drill, the lending-kiosk
# service drill (shelf records, teacher licences, relay and offline class),
# then the two regression checks from known_issues/
set -e
cd "$(dirname "$0")"
python3 tests/roundtrip.py
python3 demo/run_demo.py
python3 demo/run_kiosk_demo.py
cd ..
python3 known_issues/reading_position.py
python3 known_issues/mailbox_continuity.py
