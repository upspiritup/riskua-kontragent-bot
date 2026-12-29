#!/usr/bin/env bash
# Завантаження набору за розкладом: deploy/ingest-cron.sh edr|debtors|amcu|bankruptcy|finstat|nazk.
#
# - Один запуск набору за раз: якщо попередній ще триває, новий не стартує (flock), а сповіщає.
# - Вивід docker compose — у $RISKUA_LOG_DIR/ingest-<набір>.log (типово ~/riskua-logs). Файл,
#   більший за 5 МБ, перейменовується в .1, лишається 4 старі.
# - Код виходу не 0 — сповіщення адміну в Telegram: python -m riskua.bot.notify у контейнері
#   бота (токен і RISKUA_ADMIN_CHAT_ID — з .env). Коди: 1 — збій, 2 — рядків поменшало понад
#   10 % (у фінзвітності — файл без звітів), 75 — попередній запуск ще триває, 137 — процес
#   зупинено (пам'ять), інші — Docker.
#
# Встановлення й перевірка — docs/schedule.md.
set -u

dataset=${1:?набір: edr, debtors, amcu, bankruptcy, finstat або nazk}
repo=$(cd "$(dirname "$0")/.." && pwd)
log_dir=${RISKUA_LOG_DIR:-$HOME/riskua-logs}
log="$log_dir/ingest-$dataset.log"
max_log_bytes=$((5 * 1024 * 1024))
keep_logs=4
busy=75 # EX_TEMPFAIL: попередній запуск того самого набору ще триває

say() {
    printf '%s %s: %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$dataset" "$*" >>"$log"
}

rotate() {
    [ -f "$log" ] && [ "$(stat -c %s "$log")" -gt "$max_log_bytes" ] || return 0
    for i in $(seq $((keep_logs - 1)) -1 1); do
        if [ -f "$log.$i" ]; then mv -f "$log.$i" "$log.$((i + 1))"; fi
    done
    mv -f "$log" "$log.1"
}

notify() {
    # --no-deps: інакше docker compose спершу запустив би міграції.
    docker compose run --rm -T --no-deps bot python -m riskua.bot.notify "$dataset" "$1" \
        >>"$log" 2>&1 || say "сповіщення адміну не надіслано"
}

mkdir -p "$log_dir"
rotate
cd "$repo" || exit 1
exec 9>"$log_dir/ingest-$dataset.lock"
if ! flock -n 9; then
    say "попередній запуск ще триває, пропускаю"
    notify "$busy"
    exit "$busy"
fi
say "старт"
docker compose run --rm -T ingest "$dataset" >>"$log" 2>&1
code=$?
say "код виходу $code"
if [ "$code" -ne 0 ]; then notify "$code"; fi
exit "$code"
