#!/system/bin/sh
# Keeps the V400 battery between 50% and 70%. A clean stop enables charging.
CAP=/sys/class/power_supply/battery/capacity
EN=/sys/class/power_supply/battery/charging_enabled
PID=/dev/glitch-charge.pid

if [ -f "$PID" ]; then
  old=$(cat "$PID" 2>/dev/null)
  if [ -n "$old" ] && [ -d "/proc/$old" ]; then
    exit 0
  fi
fi

echo $$ > "$PID"
trap '' HUP
trap 'echo 1 > "$EN"; rm -f "$PID"' INT TERM

note() {
  command log -t glitch-charge "$1" 2>/dev/null
}

note "control iniciado"

while true; do
  c=$(cat "$CAP" 2>/dev/null)
  e=$(cat "$EN" 2>/dev/null)
  case "$c" in
    ''|*[!0-9]*) c="" ;;
  esac
  if [ -n "$c" ]; then
    d=$e
    if [ "$c" -ge 70 ]; then
      d=0
    elif [ "$c" -le 50 ]; then
      d=1
    fi
    if [ "$d" != "$e" ]; then
      echo "$d" > "$EN"
      note "carga ${d} con bateria al ${c}%"
    fi
  fi
  sleep 60
done
