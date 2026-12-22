#!/usr/bin/env bash
# Runs the companion service and the Discord bot in one container, in one Python 3.12 environment.
# See deploy/hosted.md. Everything is logged to the console. When either of the two ends, or the host stops
# the container (SIGTERM, Ctrl+C), the other one is stopped too and the script exits.
#
# Settings, as environment variables: PYTHON (default python3), READY_TIMEOUT_S (default 60).
set -u
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

export NEURO_HOSTED="${NEURO_HOSTED:-1}"
export PYTHONUNBUFFERED=1
# Inside this folder, so that the model survives a restart wherever memory/ does.
export FASTEMBED_CACHE_PATH="${FASTEMBED_CACHE_PATH:-$PWD/.cache/fastembed}"
export PATH="$PWD/bin:$PATH" # a static ffmpeg can be uploaded to bin/

PYTHON="${PYTHON:-python3}"
READY_TIMEOUT_S="${READY_TIMEOUT_S:-60}"
STOP_TIMEOUT_S=8 # hosts usually kill the container 10 s after asking it to stop
service_pid=""
bot_pid=""

say() { echo "start_hosted: $*" >&2; }

alive() { [ -n "$1" ] && kill -0 "$1" 2>/dev/null; }

cleanup() {
    trap - EXIT
    trap '' INT TERM # once is enough
    # Both at once: they do not need each other to stop.
    alive "$bot_pid" && kill -TERM "$bot_pid" 2>/dev/null
    alive "$service_pid" && kill -TERM "$service_pid" 2>/dev/null
    local deadline=$((SECONDS + STOP_TIMEOUT_S))
    while { alive "$bot_pid" || alive "$service_pid"; } && [ "$SECONDS" -lt "$deadline" ]; do
        sleep 0.2
    done
    alive "$bot_pid" && kill -KILL "$bot_pid" 2>/dev/null
    alive "$service_pid" && kill -KILL "$service_pid" 2>/dev/null
    wait
    say "stopped"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
    say "$PYTHON must be Python 3.12: davey 0.1.7 and discord.py 2.7.1 are pinned for it"
    exit 1
fi

# stdout is dropped because the service prints its access token there; its log goes to stderr.
"$PYTHON" -m core.companion_service >/dev/null &
service_pid=$!

# Ask the way the bot does. A service.json left by a container that was killed does not answer.
ready='
import asyncio, sys
from core.config import load_config
from core.service_link import find_service
sys.exit(asyncio.run(find_service(load_config())) is None)
'
deadline=$((SECONDS + READY_TIMEOUT_S))
until "$PYTHON" -c "$ready"; do
    if ! alive "$service_pid"; then
        wait "$service_pid"
        code=$?
        say "the companion service did not start (exit code $code)"
        exit "$((code ? code : 1))"
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
        say "the companion service was not ready after $READY_TIMEOUT_S s"
        exit 1
    fi
    sleep 1
done

"$PYTHON" -m discord_bot.bot &
bot_pid=$!

wait -n "$service_pid" "$bot_pid"
code=$?
if alive "$service_pid"; then say "the bot ended (exit code $code)"; else say "the companion service ended (exit code $code)"; fi
exit "$code"
