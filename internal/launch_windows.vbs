#!/bin/bash
# launch_linux.sh
# Double-click this in your file manager to open Foyer.
# If double-clicking asks "Run or Edit?" — choose Run.

cd "$(dirname "$0")"
python3 main.py &
