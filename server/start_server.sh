#!/usr/bin/env bash
cd "$(dirname "$0")"
case " $* " in *" --https "*) req=requirements-https.txt ;; *) req=requirements.txt ;; esac
python3 -m pip install -r "$req"
python3 run.py "$@"
