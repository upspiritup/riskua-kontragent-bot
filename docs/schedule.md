# Розклад завантажень наборів (завдання 1.10а)

Щоночі cron користувача `riskua` по черзі запускає `deploy/ingest-cron.sh` для ЄДР, реєстру
боржників, АМКУ, справ про банкрутство і фінзвітності, а щопонеділка — ще й для реєстру НАЗК.
Обгортка:

- не дає запустити той самий набір двічі одночасно (`flock`);
- пише вивід `docker compose run --rm ingest <набір>` у `~/riskua-logs/ingest-<набір>.log`
  (файл понад 5 МБ перейменовується в `.1`, лишається 4 старі);
- коли код виходу не 0, шле вам повідомлення в Telegram від імені бота RiskUA.

Чому cron, а не таймер systemd, — `docs/decisions.md` (21.12.2026). Усі команди нижче
виконуються на сервері від користувача `riskua`, у папці `~/riskua-kontragent-bot`.

## 1. Перед встановленням

```bash
cd ~/riskua-kontragent-bot
git pull && docker compose build     # новий код: обгортка і python -m riskua.bot.notify
timedatectl | grep 'Time zone'       # у якому часі працює cron (див. крок 4)
flock --version                      # util-linux: блокування запусків
crontab -l                           # що вже є в розкладі (може бути порожньо)
```

## 2. Ваш chat id для `RISKUA_ADMIN_CHAT_ID`

Бот може написати лише тому, хто вже писав йому сам. Chat id беремо з відповіді Telegram на
`getUpdates` — без сторонніх ботів. Поки бот RiskUA слухає Telegram, він сам забирає
повідомлення, і `getUpdates` поверне помилку 409 або порожній список. Тому бот на час кроку
зупиняємо. Старий бот (контейнер `riskua-bot`) уже зупинено, і нова версія взяла його токен:
окремо його не чіпаємо.

```bash
docker compose stop bot
```

Напишіть своєму боту RiskUA у Telegram будь-що, наприклад `/start`. Потім прочитайте відповідь
`getUpdates` одним разом. Токен береться з `.env` і на екран не виводиться:

```bash
token=$(grep -E '^RISKUA_BOT_TOKEN=' .env | cut -d= -f2-)
curl -s "https://api.telegram.org/bot${token}/getUpdates" | grep -o '"chat":{"id":-*[0-9]*' | sort -u
unset token
```

Вийде рядок на зразок `"chat":{"id":123456789`; число — ваш chat id. Порожньо — напишіть боту
ще раз і повторіть: Telegram тримає непрочитані повідомлення 24 години. Додайте число в `.env`
окремим рядком і запустіть бота знову. `printf` із `\n` на початку не дає новому рядку
приклеїтися до останнього (якщо `.env` не закінчується переводом рядка, `echo >>` дописав би
його в кінець рядка з паролем бази):

```bash
cp .env .env.bak-$(date +%F)                     # копія: у .env пароль бази, його не змінювати
printf '\nRISKUA_ADMIN_CHAT_ID=%s\n' 123456789 >> .env   # ваше число замість 123456789
tail -n 3 .env | grep -v -i -E 'password|token'   # перевірка: окремий рядок RISKUA_ADMIN_CHAT_ID
docker compose up -d bot
```

Перевірте сповіщення — прийде тестове повідомлення про «збій» ЄДР:

```bash
docker compose run --rm -T --no-deps bot python -m riskua.bot.notify edr 1; echo "код $?"
```

Код 0 — надіслано. Код 1 — причина в журналі вище (`admin_notify_failed`): найчастіше не задано
`RISKUA_ADMIN_CHAT_ID` або ви ще не писали боту.

## 3. Пробний запуск обгортки

АМКУ — найкоротший набір: якщо файли в `~/riskua-inbox/amcu` не змінювались, буде `unchanged`
за секунду.

```bash
mkdir -p ~/riskua-logs
deploy/ingest-cron.sh amcu; echo "код $?"
tail -n 20 ~/riskua-logs/ingest-amcu.log
```

У журналі мають бути рядки `amcu: старт`, вивід завантаження (`ingest_finished`) і
`amcu: код виходу 0`. Якщо скрипт «Permission denied» — `chmod +x deploy/ingest-cron.sh`.

## 4. Розклад

Рядки розкладу — у `deploy/crontab`: ЄДР о 00:10, боржники о 01:10, АМКУ о 02:10, справи про
банкрутство о 03:10, фінзвітність о 04:10 за часом сервера. У UTC це 02:10–06:10 за Києвом
узимку і 03:10–07:10 улітку; якщо сервер у київському часі — 00:10–04:10. Обидва варіанти —
ніч, і набори не завантажуються одночасно.

```bash
crontab -l > ~/crontab.backup 2>/dev/null; (crontab -l 2>/dev/null; cat deploy/crontab) | crontab -
crontab -l
```

Виконуйте один раз: повторний запуск допише ті самі рядки ще раз. Змінити час чи прибрати
розклад — `crontab -e`, рядки з `ingest-cron.sh`.

Якщо розклад уже встановлено, а в `deploy/crontab` з'явився новий набір (справи про банкрутство,
завдання 1.5в), допишіть лише його рядок:

```bash
crontab -l > ~/crontab.backup; (crontab -l; grep 'ingest-cron.sh bankruptcy' deploy/crontab) | crontab -
crontab -l
```

Так само для фінзвітності (крок Д5а): `grep 'ingest-cron.sh finstat' deploy/crontab`.

Реєстру НАЗК (крок Д6б, щопонеділка о 04:40) потрібен ключ відбитка ПІБ. Він створюється
на сервері, одразу йде в `.env` і на екран не виводиться; копія `.env` — перед зміною:

```bash
cp .env .env.bak-$(date +%F)
key=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
printf '\nRISKUA_PERSON_KEY=%s\n' "$key" >> .env && unset key
grep -c '^RISKUA_PERSON_KEY=' .env    # 1: ключ записано один раз
crontab -l > ~/crontab.backup
(crontab -l; grep 'ingest-cron.sh nazk' deploy/crontab) | crontab -
```

## 5. Наступного ранку: чи cron справді працює

Журнали обгортки — у кожному набору рядки `старт` і `код виходу` з сьогоднішньою нічною датою:

```bash
tail -n 5 ~/riskua-logs/ingest-*.log
```

Журнал завантажень у базі — лише читання:

```bash
docker compose exec -T db psql -U riskua riskua -c "
  SELECT dataset, status, started_at, finished_at, source_modified_at::date AS file_date
  FROM dataset_runs WHERE started_at > now() - interval '1 day' ORDER BY started_at;"
```

Дивіться на `started_at` і `finished_at`: для кожного з чотирьох наборів має бути рядок із
сьогоднішньою ніччю (база показує час в UTC) і статусом `loaded` чи `unchanged`. `file_date` —
дата файла в джерелі, вона буває давньою (боржники — 13.11.2026), і це нормально: застарілість
рахується від останньої вдалої перевірки джерела, тобто від `finished_at` (`docs/decisions.md`,
21.12.2026).

Рядків немає — перевірте, що розклад на місці (`crontab -l`), cron працює
(`systemctl status cron`) і шлях у рядках розкладу правильний: `ls ~/riskua-kontragent-bot/deploy/ingest-cron.sh`.
Чи cron узагалі запускав завдання: `grep CRON /var/log/syslog | tail` (може знадобитися `sudo`).

## Що означають сповіщення

| Код | Що сталося | Що робити |
| --- | --- | --- |
| 1 | збій завантаження; таблиці лишилися старими | причина — у `~/riskua-logs/ingest-<набір>.log` (`ingest_failed`) |
| 2 | рядків поменшало понад 10 %, таблиці не замінено | `ingest_rejected` у журналі: скільки рядків; для АМКУ — чи не зник старий знімок із папки |
| 75 | попередній запуск того самого набору ще триває | `docker ps`: чи не завис контейнер `ingest` |
| 137 | процес зупинено, найімовірніше забракло пам'яті | `free -m`, `docker stats`; перенести набір на інший час |
| інший | помилка запуску Docker | вивід Docker — у журналі набору |
